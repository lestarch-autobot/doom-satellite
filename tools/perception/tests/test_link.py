import socket
import threading
import time
import unittest

import numpy as np

from doom_perception.env import ENTER, FIRE, UP
from doom_perception.link import CHUNK, KEY, WHOLE, FrameInput, ahead, chunks
from doom_perception.play import ALLOWED, PLAY_KEYS, Keys


def picture(seed):
    return np.random.default_rng(seed).integers(0, 256, (200, 320), np.uint8)


class Frames(unittest.TestCase):
    def setUp(self):
        self.input = FrameInput("127.0.0.1:0")
        self.addCleanup(self.input.sock.close)

    def feed(self, datagrams):
        return [got for d in datagrams if (got := self.input._take(d)) is not None]

    def test_chunks_make_the_frame_again(self):
        pal = np.zeros((256, 3), np.uint8)
        got = self.feed(chunks(7, picture(1), pal))
        self.assertEqual([seq for seq, _ in got], [7])
        np.testing.assert_array_equal(got[0][1], picture(1))

    def test_chunks_in_any_order(self):
        got = self.feed(reversed(list(chunks(7, picture(1)))))
        np.testing.assert_array_equal(got[0][1], picture(1))

    def test_repeated_chunk_does_not_hide_a_missing_one(self):
        parts = list(chunks(7, picture(1)))
        self.assertEqual(self.feed([parts[0], *parts[:-2], parts[-1]]), [])
        np.testing.assert_array_equal(self.feed([parts[-2]])[0][1], picture(1))

    def test_late_chunk_does_not_disturb_the_newer_frame(self):
        old, new = list(chunks(7, picture(1))), list(chunks(8, picture(2)))
        got = self.feed([*old[:-1], *new[:5], old[-1], *new[5:]])
        self.assertEqual([seq for seq, _ in got], [8])
        np.testing.assert_array_equal(got[0][1], picture(2))

    def test_sender_restart(self):
        self.feed(chunks(5000, picture(1)))
        got = self.feed([*chunks(0, picture(2)), *chunks(1, picture(3))])
        self.assertEqual([seq for seq, _ in got], [1])

    def whole(self, *seqs):
        return [seq for seq, _ in self.feed(WHOLE.pack(b"DFRM", q, 320, 200) + bytes(64000) for q in seqs)]

    def test_late_and_repeated_whole_frames_are_dropped(self):
        self.assertEqual(self.whole(9, 10, 9, 10, 11), [9, 10, 11])

    def test_one_wild_sequence_number_is_ignored(self):
        self.assertEqual(self.whole(9, 3_000_000_000, 10, 11), [9, 10, 11])

    def test_sequence_number_wraps(self):
        top = (1 << 32) - 1
        self.assertEqual(self.whole(top - 1, top, 0, 1), [top - 1, top, 0, 1])
        self.assertEqual(ahead(1, top), 2)

    def test_overlapping_chunks_are_not_a_whole_frame(self):
        body = bytes(1000)
        self.assertEqual(self.feed(CHUNK.pack(b"DSF1", 7, 320, 200, i, 1000, 0, 0) + body for i in range(64)), [])

    def test_other_traffic_does_not_hold_up_the_timeout(self):
        stop, to = threading.Event(), self.input.sock.getsockname()
        other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(other.close)

        def send():
            while not stop.wait(0.01):
                other.sendto(WHOLE.pack(b"DPAL", 1, 256, 3) + bytes(768), to)

        sender = threading.Thread(target=send)
        sender.start()
        begun = time.monotonic()
        try:
            self.assertIsNone(self.input.newest(0.2))
        finally:
            stop.set()
            sender.join()
        self.assertLess(time.monotonic() - begun, 1)

    def test_forwarded_whole_frame(self):
        got = self.feed([WHOLE.pack(b"DFRM", 9, 320, 200) + picture(3).tobytes()])
        np.testing.assert_array_equal(got[0][1], picture(3))

    def test_malformed_datagrams_are_ignored(self):
        body = bytes(100)
        bad = [
            b"",
            b"DSF1",
            b"DFRM" + body,
            CHUNK.pack(b"DSF1", 1, 320, 200, 0, 99, 0, 0) + body,
            CHUNK.pack(b"DSF1", 1, 640, 400, 0, 100, 0, 0) + body,
            CHUNK.pack(b"DSF1", 1, 320, 200, 63950, 100, 0, 0) + body,
        ]
        self.assertEqual(self.feed(bad), [])


class Lost:
    """A socket whose datagrams go nowhere, or fail."""

    def __init__(self, error=None):
        self.error = error

    def sendto(self, *_):
        if self.error:
            raise self.error


class KeyPackets(unittest.TestCase):
    def setUp(self):
        self.engine = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.engine.close)
        self.engine.bind(("127.0.0.1", 0))
        self.engine.settimeout(0.2)

    def keys(self, armed=True):
        keys = Keys("127.0.0.1:%d" % self.engine.getsockname()[1], armed)
        self.addCleanup(keys.sock.close)
        return keys

    def received(self):
        out = []
        try:
            while True:
                out.append(KEY.unpack(self.engine.recv(64)))
        except TimeoutError:
            return out

    def test_changes_are_sent_presses_twice_and_letting_go_releases_all(self):
        keys = self.keys()
        keys.hold({UP})
        keys.hold({UP, FIRE})
        keys.hold(())
        self.assertEqual(
            self.received(), [(b"DKEY", 1, UP), (b"DKEY", 1, FIRE), (b"DKEY", 1, UP), (b"DKEY", 0, FIRE), (b"DKEY", 0, UP)]
        )

    def held(self):
        down = set()
        for _, pressed, k in self.received():
            (down.add if pressed else down.discard)(k)
        return down

    def test_a_lost_release_is_repeated_within_a_second(self):
        keys = self.keys()
        keys.hold({UP, FIRE})
        real, keys.sock = keys.sock, Lost()
        keys.hold({FIRE})
        keys.sock = real
        for _ in range(30):
            keys.hold({FIRE})
        self.assertEqual(self.held(), {FIRE})

    def test_a_failed_send_is_tried_again(self):
        keys = self.keys()
        keys.hold({UP})
        real, keys.sock = keys.sock, Lost(OSError())
        keys.hold(())
        keys.sock = real
        keys.hold(())
        self.assertEqual(self.held(), set())

    def test_release_lets_go_of_every_key(self):
        keys = self.keys()
        keys.release(1)
        self.assertEqual({(pressed, k) for _, pressed, k in self.received()}, {(0, k) for k in ALLOWED})

    def test_unlisted_keys_are_never_sent_and_menu_keys_never_repeated(self):
        keys = self.keys()
        for _ in range(60):
            keys.hold({ord("y"), 0xFF, ENTER})
        sent = [k for _, _, k in self.received()]
        self.assertEqual(sent.count(ENTER), 1)
        self.assertLessEqual(set(sent), {ENTER, *PLAY_KEYS})

    def test_watch_only_sends_nothing(self):
        keys = self.keys(armed=False)
        keys.hold({UP})
        keys.hold(())
        keys.release(1)
        self.assertEqual(self.received(), [])


if __name__ == "__main__":
    unittest.main()
