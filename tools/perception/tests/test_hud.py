import struct
import tempfile
import unittest

import numpy as np

from doom_perception.hud import FACE, FIELDS, Hud


def patch(value, width, offset):
    """A digit picture filled with one colour, in the WAD's column format."""
    columns = [struct.pack("<BBx", 0, 16) + bytes([value]) * 16 + b"\0\xff"] * width
    starts = [8 + 4 * width + i * len(columns[0]) for i in range(width)]
    return struct.pack("<4h", width, 16, offset, 0) + struct.pack(f"<{width}i", *starts) + b"".join(columns)


class StatusBar(unittest.TestCase):
    def setUp(self):
        lumps = [(b"STTNUM%d" % i, patch(100 + i, 11 if i == 1 else 14, -1 if i == 1 else 0)) for i in range(10)]
        lumps += [(b"STFTL00", patch(50, 24, 0)), (b"STFTR00", patch(51, 24, 0)), (b"STFKILL0", patch(52, 24, 0))]
        lumps += [(b"STFTL10", b"\0" * 4), (b"STFTR10", struct.pack("<4h", 24, 16, 0, 0)), (b"STFTL20", patch(53, 24, 400))]  # damaged
        body, table = b"", b""
        for name, data in lumps:
            table += struct.pack("<ii8s", 12 + len(body), len(data), name)
            body += data
        with tempfile.NamedTemporaryFile(suffix=".wad") as f:
            f.write(struct.pack("<4sii", b"IWAD", len(lumps), 12 + len(body)) + body + table)
            f.flush()
            self.hud = Hud(f.name)

    def read(self, name, text):
        frame = np.zeros((200, 320), np.uint8)
        right, top = FIELDS[name]
        for place, c in enumerate(reversed(text)):
            left = right - 14 * (place + 1)
            narrow = c == "1"
            frame[top : top + 16, left + narrow : left + narrow + (11 if narrow else 14)] = 100 + int(c)
        return self.hud.read(frame)[name]

    def test_every_kind_of_number(self):
        for name in FIELDS:
            for text in ("0", "1", "9", "10", "11", "19", "57", "100", "101", "200"):
                self.assertEqual(self.read(name, text), int(text), (name, text))

    def test_no_status_bar(self):
        self.assertEqual(self.hud.read(np.zeros((200, 320), np.uint8)), dict.fromkeys([*FIELDS, "face"]))

    def test_which_way_the_face_looks(self):
        for colour, look in ((50, "left"), (51, "right"), (52, "ahead"), (60, None)):
            frame = np.zeros((200, 320), np.uint8)
            frame[FACE[1] : FACE[1] + 16, FACE[0] : FACE[0] + 24] = colour
            self.assertEqual(self.hud.read(frame)["face"], look)

    def test_a_damaged_face_picture_is_left_out_and_one_off_the_frame_never_matches(self):
        self.assertEqual(len(self.hud.faces), 4)
        self.assertIsNone(self.hud.read(np.full((200, 320), 53, np.uint8))["face"])


if __name__ == "__main__":
    unittest.main()
