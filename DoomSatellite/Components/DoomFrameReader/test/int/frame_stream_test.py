"""Integration test for the native frame stream of Components.DoomFrameReader: real FrameStreamer chunks in, frames out.

Starts the built DoomCoprocessor (fsw_main.py), sends it the UDP chunks Components.FrameStreamer sends (and ones it
never would) and checks the frames that reach the viewer sink. No Teensy is involved.

Run after building the deployment and its Python module (`fprime-util generate native`, `fprime-util build native`
in DoomSatellite/DoomCoprocessor, `cmake --build build-fprime-automatic-native --target fprime_py`):
    pytest DoomSatellite/Components/DoomFrameReader/test/int/frame_stream_test.py
DOOM_COPROCESSOR_MAIN names fsw_main.py when it is not under build-artifacts/python.
"""
import os
import pathlib
import random
import resource
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

REPOSITORY = pathlib.Path(__file__).resolve().parents[5]
FSW_MAIN = pathlib.Path(os.environ.get("DOOM_COPROCESSOR_MAIN", REPOSITORY / "build-artifacts/python/fsw_main.py"))
CHUNK = struct.Struct(">4sIHHIHBB")  # magic, sequence, width, height, offset, length, kind, flags
WHOLE = struct.Struct("<4sIHH")  # magic, sequence, width, height
PIXELS, PALETTE = 0, 1
WIDTH, HEIGHT = 320, 200
ROOM = 1472 - CHUNK.size
# Less than the 4.3 GB a 65535 x 65535 frame would need, so an allocation of that size fails instead of being
# absorbed by a machine with memory to spare
ADDRESS_SPACE_LIMIT = 3 << 30


def free_port():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def picture(seq):
    """64,000 pixels that differ from frame to frame and from chunk to chunk, and are never zero"""
    return bytes(1 + (seq + at // ROOM + at) % 255 for at in range(WIDTH * HEIGHT))


def palette(seq):
    return bytes((seq + i) % 256 for i in range(768))


class Coprocessor:
    """A running DoomCoprocessor, its stream port and the frames it forwards to the viewer sink"""

    def __init__(self):
        self.sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sink.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sink.bind(("127.0.0.1", 0))
        self.stream = ("127.0.0.1", free_port())
        self.out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.process = subprocess.Popen(
            [sys.executable, str(FSW_MAIN), "-a", "127.0.0.1", "-p", str(free_port()), "-u", str(free_port()),
             "-k", f"127.0.0.1:{free_port()}", "-s", f"127.0.0.1:{self.stream[1]}",
             "-f", f"127.0.0.1:{self.sink.getsockname()[1]}"],
            cwd=FSW_MAIN.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_LIMIT, ADDRESS_SPACE_LIMIT)))
        self.output = []
        for line in self.process.stdout:  # every socket is bound once the key bridge, constructed last, says so
            self.output.append(line)
            if "keyBridge: listening" in line:
                break
        else:
            raise RuntimeError("DoomCoprocessor exited before its sockets were bound:\n" + "".join(self.output))
        threading.Thread(target=lambda: self.output.extend(self.process.stdout), daemon=True).start()

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        for sock in (self.sink, self.out):
            sock.close()

    def send(self, datagram):
        self.out.sendto(datagram, self.stream)
        time.sleep(0.0003)  # the reader is a Python thread: do not outrun its socket buffer

    def chunks(self, seq):
        """The datagrams FrameStreamer sends for one frame: the palette, then the pixels in ROOM-byte pieces"""
        pixels = picture(seq)
        datagrams = [CHUNK.pack(b"DSF1", seq, WIDTH, HEIGHT, 0, 768, PALETTE, 0) + palette(seq)]
        for at in range(0, len(pixels), ROOM):
            piece = pixels[at: at + ROOM]
            last = 1 if at + ROOM >= len(pixels) else 0
            datagrams.append(CHUNK.pack(b"DSF1", seq, WIDTH, HEIGHT, at, len(piece), PIXELS, last) + piece)
        return datagrams

    def frame(self, seq, lose=(), twice=()):
        """Send one frame; `lose` and `twice` are indices into its datagrams (0 is the palette)"""
        for index, datagram in enumerate(self.chunks(seq)):
            if index not in lose:
                self.send(datagram)
                if index in twice:
                    self.send(datagram)

    def forwarded(self, seconds=0.5):
        """(sequence, pixels) of every frame that reaches the sink until it has been quiet for `seconds`"""
        frames = []
        self.sink.settimeout(seconds)
        try:
            while True:
                datagram = self.sink.recv(70000)
                if datagram[:4] == b"DFRM":
                    frames.append((WHOLE.unpack_from(datagram)[1], datagram[WHOLE.size:]))
        except socket.timeout:
            return frames

    def assert_still_forwards(self, first):
        """Two fresh frames go through whole: the reader thread is alive and kept no state from what came before"""
        self.frame(first)
        self.frame(first + 1)
        assert self.forwarded(1.0) == [(first, picture(first)), (first + 1, picture(first + 1))]
        assert self.process.poll() is None


@pytest.fixture
def coprocessor():
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    running = Coprocessor()
    yield running
    running.close()


def test_frames_are_reassembled(coprocessor):
    """Every chunk once, in order: the frame is forwarded with the pixels that were sent"""
    coprocessor.assert_still_forwards(1)


def test_frame_with_a_lost_chunk_is_not_forwarded(coprocessor):
    coprocessor.frame(1, lose={4})
    coprocessor.frame(2)
    assert coprocessor.forwarded() == [(2, picture(2))]


def test_duplicate_chunk_does_not_stand_in_for_a_lost_one(coprocessor):
    """One chunk lost and another delivered twice: the byte count is that of a whole frame, the picture has a hole"""
    coprocessor.frame(1, lose={4}, twice={6})
    assert coprocessor.forwarded() == []
    coprocessor.assert_still_forwards(2)


def test_duplicate_chunks_of_a_whole_frame_are_harmless(coprocessor):
    """Chunks delivered twice, the last one included (it arrives after the frame was forwarded)"""
    coprocessor.frame(1, twice={0, 1, 20, 45})
    coprocessor.frame(2)
    assert coprocessor.forwarded() == [(1, picture(1)), (2, picture(2))]


def test_huge_dimensions_are_refused_without_allocating(coprocessor):
    """One 20-byte header claiming 65535 x 65535 (4.3 GB) used to stop the stream for good"""
    coprocessor.assert_still_forwards(1)
    coprocessor.send(CHUNK.pack(b"DSF1", 77, 65535, 65535, 0, 0, PIXELS, 0))
    coprocessor.send(CHUNK.pack(b"DSF1", 78, 65535, 65535, 0, ROOM, PIXELS, 0) + bytes(ROOM))
    time.sleep(0.5)
    coprocessor.assert_still_forwards(100)
    assert "Error" not in "".join(coprocessor.output)


@pytest.mark.parametrize("name, datagram", [
    ("another size", CHUNK.pack(b"DSF1", 9, 80, 50, 0, ROOM, PIXELS, 0) + bytes(ROOM)),
    ("swapped size", CHUNK.pack(b"DSF1", 9, HEIGHT, WIDTH, 0, ROOM, PIXELS, 0) + bytes(ROOM)),
    ("offset off the chunk grid", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 100, ROOM, PIXELS, 0) + bytes(ROOM)),
    ("offset past the frame", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 45 * ROOM, ROOM, PIXELS, 0) + bytes(ROOM)),
    ("offset far past the frame", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0xFFFFFFFF, 0, PIXELS, 0)),
    ("short chunk", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, ROOM, 100, PIXELS, 0) + bytes(100)),
    ("long last chunk", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 44 * ROOM, ROOM, PIXELS, 1) + bytes(ROOM)),
    ("length beyond the datagram", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, ROOM, PIXELS, 0) + bytes(10)),
    ("bytes after the chunk", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, ROOM, PIXELS, 0) + bytes(ROOM + 1)),
    ("datagram longer than any chunk", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, ROOM, PIXELS, 0) + bytes(4000)),
    ("short palette", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, 300, PALETTE, 0) + bytes(300)),
    ("palette at an offset", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 3, 768, PALETTE, 0) + bytes(768)),
    ("unknown kind", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, ROOM, 2, 0) + bytes(ROOM)),
    ("wrong magic", CHUNK.pack(b"DSF2", 9, WIDTH, HEIGHT, 0, ROOM, PIXELS, 0) + bytes(ROOM)),
    ("header cut short", CHUNK.pack(b"DSF1", 9, WIDTH, HEIGHT, 0, ROOM, PIXELS, 0)[:19]),
    ("empty", b""),
])
def test_datagrams_the_streamer_cannot_send_are_refused(coprocessor, name, datagram):
    """Each is dropped whole: sent among the chunks of frame 9, it leaves that frame as it was sent"""
    good = coprocessor.chunks(9)
    for chunk in good[:10]:
        coprocessor.send(chunk)
    coprocessor.send(datagram)
    for chunk in good[10:]:
        coprocessor.send(chunk)
    assert coprocessor.forwarded() == [(9, picture(9))], name
    coprocessor.assert_still_forwards(20)


def test_random_datagrams_do_not_stop_the_stream(coprocessor):
    """Noise, and valid headers with random fields, of every length up to a full datagram"""
    source = random.Random(20261231)
    for _ in range(3000):
        size = source.choice((0, 1, 19, 20, 21, 788, ROOM + 20, 1472, source.randrange(1473)))
        noise = bytes(source.getrandbits(8) for _ in range(size))
        if source.random() < 0.5 and size >= CHUNK.size:
            header = CHUNK.pack(b"DSF1", source.getrandbits(32), source.choice((WIDTH, 0, 65535)),
                                source.choice((HEIGHT, 0, 65535)), source.choice((0, ROOM, source.getrandbits(32))),
                                source.choice((size - CHUNK.size, ROOM, 768, source.getrandbits(16))),
                                source.getrandbits(8), source.getrandbits(8))
            noise = header + noise[CHUNK.size:]
        coprocessor.out.sendto(noise, coprocessor.stream)
    time.sleep(1.0)
    coprocessor.forwarded(0.2)  # a random header can be a valid chunk of some frame; none can complete one
    # Frames numbered far from anything the noise left in progress
    coprocessor.assert_still_forwards(0x40000000)
    assert "Traceback" not in "".join(coprocessor.output)


def test_sender_restarting_its_count(coprocessor):
    """The Teensy rebooted: the numbers start again far below the last one and the frames are still forwarded"""
    for seq in (5000, 5001, 1, 2):
        coprocessor.frame(seq)
    assert [seq for seq, _ in coprocessor.forwarded()] == [5000, 5001, 1, 2]


def test_sender_restarting_within_its_first_frames(coprocessor):
    """A frame half received from one run is not finished with the chunks of the same number from the next run"""
    for seq in (1, 2, 3, 4):
        coprocessor.frame(seq)
    old = coprocessor.chunks(5)
    for chunk in old[:20]:
        coprocessor.send(chunk)
    first = coprocessor.forwarded()
    assert [seq for seq, _ in first] == [1, 2, 3, 4]
    time.sleep(0.2)  # with the 0.5 s above, longer than STREAM_QUIET_SECONDS: the Teensy boots

    def later(seq):  # the new run draws other pictures under the same numbers
        return [chunk[:CHUNK.size] + bytes(255 - value for value in chunk[CHUNK.size:])
                for chunk in coprocessor.chunks(seq)]

    for seq in (1, 2, 3, 4):
        for chunk in later(seq):
            coprocessor.send(chunk)
    for chunk in later(5)[2:]:  # its palette and first pixel chunk are lost
        coprocessor.send(chunk)
    for chunk in later(6):
        coprocessor.send(chunk)
    second = coprocessor.forwarded()
    assert [seq for seq, _ in second] == [1, 2, 3, 4, 6]
    for seq, pixels in second:
        assert pixels == bytes(255 - value for value in picture(seq))
