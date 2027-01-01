"""The frame and key datagrams used between the Teensy and the ground (FrameStreamer, DoomFrameReader and DoomKeyBridge)."""

import contextlib
import socket
import struct
import time

import numpy as np

CHUNK = struct.Struct(">4sIHHIHBB")  # magic, sequence, width, height, offset, length, kind, flags
WHOLE = struct.Struct("<4sIHH")  # magic, sequence, width, height
KEY = struct.Struct(">4sBB")  # magic, pressed, key code
PIXELS, PALETTE, LAST = 0, 1, 1
MAX_DATAGRAM = 1472
LATE = 30  # a frame fewer than this many behind is late; an older one means the sender restarted
JUMP = 900  # a frame further ahead than this (30 s) is as suspect as a restart


def address(text):
    host, port = text.rsplit(":", 1)
    return host, int(port)


def ahead(seq, last):
    """How many frames `seq` is past `last`, negative if before it. Sequence numbers wrap at 32 bits."""
    return (seq - last + (1 << 31)) % (1 << 32) - (1 << 31)


def chunks(seq, frame, pal=None):
    """Split a palette-index frame, and optionally its palette, the way FrameStreamer does."""
    parts = [(PIXELS, np.ascontiguousarray(frame).tobytes())]
    if pal is not None:
        parts.insert(0, (PALETTE, np.asarray(pal, np.uint8).tobytes()))
    room = MAX_DATAGRAM - CHUNK.size
    for kind, data in parts:
        for at in range(0, len(data), room):
            piece = data[at : at + room]
            last = LAST if at + room >= len(data) else 0
            yield CHUNK.pack(b"DSF1", seq, frame.shape[1], frame.shape[0], at, len(piece), kind, last) + piece


class FrameInput:
    """Receives frames either straight from the Teensy (DSF1 chunks) or forwarded whole by DoomFrameReader (DFRM)."""

    def __init__(self, bind, copy_to=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sock.bind(address(bind))
        self.copy_to = address(copy_to) if copy_to else None
        self.seq, self.data, self.got = None, None, None  # the frame being put together from chunks
        self.last = self.odd = None  # the last frame handed on, and the last one refused as out of sequence

    def _receive(self):
        d = self.sock.recv(65535)
        if self.copy_to:
            with contextlib.suppress(OSError):  # the viewer must not be able to stop the player
                self.sock.sendto(d, self.copy_to)
        return self._take(d)

    def _take(self, d):
        if d[:4] == b"DFRM" and len(d) >= WHOLE.size:
            _, seq, w, h = WHOLE.unpack_from(d)
            if (w, h) == (320, 200) and len(d) == WHOLE.size + w * h:
                return self._in_sequence(seq, np.frombuffer(d, np.uint8, offset=WHOLE.size).reshape(h, w))
        elif d[:4] == b"DSF1" and len(d) > CHUNK.size:
            _, seq, w, h, at, n, kind, _ = CHUNK.unpack_from(d)
            if kind != PIXELS or (w, h) != (320, 200) or n != len(d) - CHUNK.size or at + n > w * h:
                return None
            if self.seq is not None and -LATE < ahead(seq, self.seq) < 0:
                return None
            if seq != self.seq:
                self.seq, self.data, self.got = seq, np.zeros(w * h, np.uint8), np.zeros(w * h, bool)
            self.data[at : at + n] = np.frombuffer(d, np.uint8, offset=CHUNK.size)
            self.got[at : at + n] = True
            if self.got.all():
                return self._in_sequence(seq, self.data.reshape(h, w).copy())
        return None

    def _in_sequence(self, seq, frame):
        """Drop repeated and late frames. Believe a restart or a long jump only when the frame after it agrees."""
        step = 1 if self.last is None else ahead(seq, self.last)
        if -LATE < step <= 0:
            return None
        if not 0 < step <= JUMP and (self.odd is None or not 0 < ahead(seq, self.odd) <= LATE):
            self.odd = seq
            return None
        self.last, self.odd = seq, None
        return seq, frame

    def newest(self, timeout):
        """Wait for a frame, then skip to the newest one already received. None if none is complete in time, whatever else arrives."""
        found, end = None, time.monotonic() + timeout
        try:
            while (left := end - time.monotonic()) > 0:
                self.sock.settimeout(0 if found else left)
                found = self._receive() or found
        except (TimeoutError, BlockingIOError):
            pass
        return found
