"""DoomFrameReader.py: Python implementation of Components.DoomFrameReader (fprime-python)

Reads the downsampled DOOM frames unpacked from the hub by Components.FrameBufferAdapter and reports frame statistics
as telemetry. The handlers run on the F Prime thread that invokes the port (the hub receive path), holding the
interpreter lock, so the per-frame work is kept to C-speed operations on the pixel memoryview.

Optionally forwards every frame and palette as UDP datagrams to the viewer (tools/doom-satellite-tools
doom-satellite-view) at the host:port named by the DOOM_FRAME_SINK environment variable, and prints a status line
every STATUS_PERIOD frames so the counters are visible on the console (the coprocessor has no telemetry downlink of
its own).

Also receives the native 320x200 frame that Components.FrameStreamer on DoomFlight streams as raw UDP chunks
(DOOM_STREAM_BIND, default 0.0.0.0:50601, "none" to disable), reassembles each frame by sequence number and byte
offset on a daemon thread, tolerates loss (an incomplete frame is retired when a newer one starts) and forwards the
complete frames and their palettes to the same viewer sink. Counters and the 10 s frame rate go to the console:
``incomplete`` counts frames lost on the link (some chunks arrived, not all), ``behind`` the engine frames between
the frames received, from the gaps in their sequence numbers. FrameStreamer numbers every engine frame it draws and
sends only those the link can take, so ``behind`` is what the stream skipped at the source plus what the link lost
whole, and a frame rate below the engine's shows up there and not in ``incomplete``.
The stream port is open to the network, so a chunk is taken only if it is exactly one FrameStreamer can send
(STREAM_WIDTH x STREAM_HEIGHT, on the chunk grid, the right length for its place); anything else is counted in
``refused`` and nothing is allocated for it. A frame is complete when every chunk of the grid has arrived.
"""
import os
import socket
import struct
import sys
import threading
import time
import traceback

from DoomFrameReaderBaseAc import DoomFrameReaderBase

# BT.601 luma weights, used to turn each palette entry into a 0-255 brightness
LUMA_WEIGHTS = (0.299, 0.587, 0.114)
# Datagram layouts shared with the viewer: magic, frame number, width, height, then the pixels / the RGB palette
FRAME_HEADER = struct.Struct("<4sIHH")
FRAME_MAGIC = b"DFRM"
PALETTE_MAGIC = b"DPAL"
PALETTE_BYTES = 3 * 256
STATUS_PERIOD = 30
# Components.FrameStreamer chunk header (big-endian): magic, frameSeq, width, height, offset, length, kind, flags
CHUNK_HEADER = struct.Struct(">4sIHHIHBB")
CHUNK_MAGIC = b"DSF1"
CHUNK_KIND_PIXELS = 0
CHUNK_KIND_PALETTE = 1
# A sequence step this large or backwards is the sender restarting its count, not frames missed (10 minutes at 30 Hz)
STREAM_RESTART_GAP = 18000
STREAM_DEFAULT_BIND = "0.0.0.0:50601"
STREAM_STATUS_SECONDS = 10.0
# After this long without a chunk the numbers of the frames before it mean nothing: the sender may have restarted
# its count (a Teensy takes seconds to boot; a running stream sends 46 chunks every 33 ms)
STREAM_QUIET_SECONDS = 0.5
STREAM_LATE_WINDOW = 8  # chunks this far behind the current frame are stragglers; further back = sender restarted
# The only frame FrameStreamer sends (Doom.FRAME_WIDTH x Doom.FRAME_HEIGHT) and its chunking: a datagram of at most
# 1472 bytes, i.e. CHUNK_PAYLOAD_BYTES of pixels after the header, cut at multiples of that from offset 0
STREAM_WIDTH = 320
STREAM_HEIGHT = 200
STREAM_FRAME_BYTES = STREAM_WIDTH * STREAM_HEIGHT
STREAM_CHUNK_BYTES = 1472 - CHUNK_HEADER.size
STREAM_CHUNKS = -(-STREAM_FRAME_BYTES // STREAM_CHUNK_BYTES)
STREAM_REPORTED_ERRORS = 5  # tracebacks printed for datagrams that raised; later ones are only counted


class StreamFrame:
    """One native frame being reassembled from FrameStreamer chunks"""

    __slots__ = ("seq", "pixels", "chunks", "palette")

    def __init__(self, seq):
        self.seq = seq
        self.pixels = bytearray(STREAM_FRAME_BYTES)
        self.chunks = set()  # index on the chunk grid of every pixel chunk stored
        self.palette = None

    def complete(self):
        return self.palette is not None and len(self.chunks) == STREAM_CHUNKS


class DoomFrameReader(DoomFrameReaderBase):
    """Reads frames and palettes; see DoomFrameReader.fpp for the interface"""

    def __init__(self):
        super().__init__()
        self.frames_read = 0
        self.palettes_read = 0
        # 256-byte translation table: palette index -> brightness, None until a palette arrives
        self.brightness_table = None
        self.sink = None
        self.sink_address = None
        sink = os.environ.get("DOOM_FRAME_SINK")
        if sink:
            host, _, port = sink.rpartition(":")
            self.sink_address = (host or "127.0.0.1", int(port))
            self.sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            print(f"frameReader: forwarding frames to udp://{self.sink_address[0]}:{self.sink_address[1]}",
                  flush=True)
        # Native 320x200 stream from Components.FrameStreamer (raw UDP chunks), reassembled on a daemon thread
        self.stream_frames = 0
        self.stream_incomplete = 0
        self.stream_behind = 0
        self.stream_refused = 0
        self.stream_errors = 0
        self.stream_chunks = 0
        self.stream_bytes = 0
        self.stream_last_seq = None
        self.stream_current = None  # StreamFrame being reassembled
        self.stream_heard = time.monotonic()  # arrival of the last chunk taken
        self.stream_window_start = time.monotonic()
        self.stream_window_frames = 0
        stream_bind = os.environ.get("DOOM_STREAM_BIND", STREAM_DEFAULT_BIND)
        if stream_bind and stream_bind != "none":
            host, _, port = stream_bind.rpartition(":")
            self.stream_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.stream_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            self.stream_sock.bind((host or "0.0.0.0", int(port)))
            print(f"frameReader: native frame stream on udp://{stream_bind}", flush=True)
            threading.Thread(target=self._stream_loop, name="frameStream", daemon=True).start()

    def _stream_loop(self):
        """Receive FrameStreamer chunks for ever: no datagram may end this thread, or the frame path stops for good"""
        while True:
            try:
                self._stream_chunk(self.stream_sock.recv(2048))
            except Exception as error:  # pylint: disable=broad-except
                self.stream_errors += 1
                if self.stream_errors <= STREAM_REPORTED_ERRORS:
                    traceback.print_exc()
                    sys.stderr.flush()
                if isinstance(error, OSError):
                    time.sleep(0.1)  # a failing socket must not spin this thread

    def _stream_chunk(self, data):
        """Reassemble by (seq, offset); a newer frame retires an incomplete older one"""
        if len(data) < CHUNK_HEADER.size:
            self.stream_refused += 1
            return
        magic, seq, width, height, offset, length, kind, _flags = CHUNK_HEADER.unpack_from(data)
        if kind == CHUNK_KIND_PALETTE:
            expected = PALETTE_BYTES if offset == 0 else None
        elif kind == CHUNK_KIND_PIXELS and offset % STREAM_CHUNK_BYTES == 0 and offset < STREAM_FRAME_BYTES:
            expected = min(STREAM_CHUNK_BYTES, STREAM_FRAME_BYTES - offset)
        else:
            expected = None
        if (magic != CHUNK_MAGIC or (width, height) != (STREAM_WIDTH, STREAM_HEIGHT) or length != expected
                or len(data) != CHUNK_HEADER.size + length):
            self.stream_refused += 1
            return
        payload = data[CHUNK_HEADER.size:]
        self.stream_chunks += 1
        self.stream_bytes += len(data)
        now = time.monotonic()
        if now - self.stream_heard > STREAM_QUIET_SECONDS:
            # A frame half received before the pause is not finished with chunks from after it, and chunks numbered
            # just below the last frame are not taken for stragglers: a restarted sender starts again from 1
            if self.stream_current is not None:
                self.stream_incomplete += 1
                self.stream_current = None
            self.stream_last_seq = None
        self.stream_heard = now
        current = self.stream_current
        if (current is None and self.stream_last_seq is not None
                and (self.stream_last_seq - seq) & 0xFFFFFFFF < STREAM_LATE_WINDOW):
            return  # late or repeated chunk of a frame already forwarded, or of one before it
        if current is None or seq != current.seq:
            if current is not None and not current.complete():
                behind = (current.seq - seq) & 0xFFFFFFFF
                if 0 < behind < STREAM_LATE_WINDOW:
                    return  # late chunk of a frame already superseded
                self.stream_incomplete += 1  # newer frame, or the sender restarted its sequence
            current = self.stream_current = StreamFrame(seq)
        if kind == CHUNK_KIND_PALETTE:
            current.palette = payload
        else:
            # A chunk delivered twice is stored twice and counted once, so it cannot stand in for one that was lost
            current.pixels[offset: offset + length] = payload
            current.chunks.add(offset // STREAM_CHUNK_BYTES)
        if current.complete():
            self.stream_frames += 1
            self.stream_window_frames += 1
            if self.stream_last_seq is not None:
                gap = (current.seq - self.stream_last_seq) & 0xFFFFFFFF
                if 1 < gap < STREAM_RESTART_GAP:
                    self.stream_behind += gap - 1
            self.stream_last_seq = current.seq
            self._forward(FRAME_HEADER.pack(PALETTE_MAGIC, current.seq, 256, 3) + current.palette)
            self._forward(FRAME_HEADER.pack(FRAME_MAGIC, current.seq, STREAM_WIDTH, STREAM_HEIGHT)
                          + bytes(current.pixels))
            self.stream_current = None
            if now - self.stream_window_start >= STREAM_STATUS_SECONDS:
                fps = self.stream_window_frames / (now - self.stream_window_start)
                print(f"frameStream: frames={self.stream_frames} incomplete={self.stream_incomplete} behind={self.stream_behind} "
                      f"refused={self.stream_refused} errors={self.stream_errors} "
                      f"chunks={self.stream_chunks} bytes={self.stream_bytes} lastSeq={self.stream_last_seq} "
                      f"{fps:.1f} fps", flush=True)
                self.stream_window_start = now
                self.stream_window_frames = 0

    def _forward(self, payload):
        """Best-effort datagram to the viewer; a missing viewer is not an error"""
        if self.sink is not None:
            try:
                self.sink.sendto(payload, self.sink_address)
            except OSError:
                pass

    def frameIn_handler(self, portNum, frameNumber, width, height, pixels):
        """Read one frame: width * height palette indices in the caller's buffer, valid only during this call"""
        count = width * height
        size = pixels.getSize()
        if count == 0 or size < count:
            self.log_WARNING_LO_FrameRejected(width, height, size)
            return
        indices = pixels.getData()[:count].tobytes()
        self.frames_read += 1
        mean_pixel = sum(indices) / count
        mean_brightness = None
        self.tlmWrite_FramesRead(self.frames_read)
        self.tlmWrite_LastFrame(frameNumber)
        self.tlmWrite_MeanPixel(mean_pixel)
        if self.brightness_table is not None:
            mean_brightness = sum(indices.translate(self.brightness_table)) / count
            self.tlmWrite_MeanBrightness(mean_brightness)
        self._forward(FRAME_HEADER.pack(FRAME_MAGIC, frameNumber, width, height) + indices)
        if self.frames_read % STATUS_PERIOD == 0:
            brightness = "n/a" if mean_brightness is None else f"{mean_brightness:.1f}"
            print(f"frameReader: FramesRead={self.frames_read} LastFrame={frameNumber} {width}x{height} "
                  f"PalettesRead={self.palettes_read} MeanPixel={mean_pixel:.1f} MeanBrightness={brightness}",
                  flush=True)

    def paletteIn_handler(self, portNum, palette):
        """Rebuild the brightness table from the 256 RGB triples of the palette"""
        rgb = bytes(palette.get_rgb())
        table = bytearray(256)
        for entry in range(256):
            table[entry] = min(
                255,
                int(sum(weight * rgb[3 * entry + channel] for channel, weight in enumerate(LUMA_WEIGHTS))),
            )
        self.brightness_table = bytes(table)
        self.palettes_read += 1
        self.tlmWrite_PalettesRead(self.palettes_read)
        self._forward(FRAME_HEADER.pack(PALETTE_MAGIC, self.palettes_read, 256, 3) + rgb[:PALETTE_BYTES])
