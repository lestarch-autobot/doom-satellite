"""Python handle on the Linux DOOM engine. The engine keeps global state, so use one instance per process."""

import ctypes as C
import os
import pathlib
import struct

import numpy as np

from .games import game

W, VIEW_H, H = 320, 168, 200
UP, DOWN, LEFT, RIGHT, STRAFE_L, STRAFE_R, USE, FIRE, SHIFT = 0xAD, 0xAF, 0xAC, 0xAE, 0xA0, 0xA1, 0xA2, 0xA3, 0xB6
ESCAPE, ENTER = 0x1B, 0x0D
MF_SHOOTABLE = 0x4
WALL_KINDS = ("wall", "door", "locked door", "switch", "exit switch", "ledge")
WEIGHTS = pathlib.Path(__file__).with_name("net.pt")  # the trained network that comes with this package
_LIB = pathlib.Path(__file__).parents[1] / "engine/build/libdoomenv.so"


class State(C.Structure):
    _fields_ = [(n, C.c_float) for n in ("x", "y", "z", "angle", "momx", "momy")] + [
        (n, C.c_int)
        for n in (
            "health armor ammo weapon keys leveltime episode map in_level menu dead kills items secrets "
            "sector_special damagecount forwardmove sidemove angleturn onground playing"
        ).split()
    ]


class Sprite(C.Structure):
    _fields_ = (
        [("name", C.c_char * 8)]
        + [(n, C.c_float) for n in ("depth", "gx", "gy")]
        + [(n, C.c_int) for n in ("flags", "x1", "x2", "y1", "y2", "pixels")]
    )


def wad_lumps(path):
    """Yield (name, bytes) for each lump of a WAD."""
    data = pathlib.Path(path).read_bytes()
    _, count, table = struct.unpack_from("<4sii", data)
    for i in range(count):
        pos, size, name = struct.unpack_from("<ii8s", data, table + 16 * i)
        yield name.rstrip(b"\0").decode("ascii", "replace"), data[pos : pos + size]


def palette(path):
    return next(np.frombuffer(d[:768], np.uint8).reshape(256, 3) for n, d in wad_lumps(path) if n == "PLAYPAL")


def key_events(old, new):
    """Key changes in the order to send them. The engine stops reading keys for the tic at the first release, so presses go first."""
    return [(1, k) for k in sorted(set(new) - set(old))] + [(0, k) for k in sorted(set(old) - set(new))]


class DoomEnv:
    def __init__(self, wad, episode=1, map_=1, skill=3, fps=30.0, monsters=True):
        self._lib = lib = C.CDLL(os.environ.get("DOOMENV_LIB", str(_LIB)))
        lib.env_teleport.argtypes = [C.c_float] * 3
        self._ms, self._frames, self._held = 1000.0 / fps, 0, set()

        def view(name, ctype, shape):
            fn = getattr(lib, name)
            fn.restype = C.POINTER(ctype)
            return np.ctypeslib.as_array(fn(), shape)

        if not monsters:
            lib.env_no_monsters()
        if lib.env_init(str(wad).encode(), episode, map_, skill):
            lib.env_error.restype = C.c_char_p
            raise ValueError(lib.env_error().decode(errors="replace"))
        look = game(wad)
        kept = lib.env_set_look(" ".join(look.doors).encode(), " ".join(look.slime).encode(), " ".join(look.switches).encode())
        if kept != len(look.switches) * 65536 + len(look.doors) * 256 + len(look.slime):
            raise ValueError(f"{wad} lacks a slime floor of {look.name}, or {look.name} names more than the engine keeps")
        self.pixels = view("env_pixels", C.c_ubyte, (H, W))
        self.masks = view("env_masks", C.c_ubyte, (VIEW_H, W))
        self.wall_depth = view("env_wall_depth", C.c_float, (W,))
        self.block_depth = view("env_block_depth", C.c_float, (W,))
        self.drop_depth = view("env_drop_depth", C.c_float, (W,))
        self.wall_kind = view("env_wall_kind", C.c_ubyte, (W,))
        self.block_kind = view("env_block_kind", C.c_ubyte, (W,))
        self.slime = view("env_slime", C.c_ubyte, (42, 80))
        self.wall_top = view("env_wall_top", C.c_int, (W,))
        self.wall_bottom = view("env_wall_bottom", C.c_int, (W,))
        lib.env_sprites.restype = C.POINTER(Sprite)
        self._state = State()

    def step(self, labels=True):
        """Render the next frame at the Teensy's frame rate; the engine runs the tics due by then."""
        n = self._frames = self._frames + 1
        self._lib.env_step(int(n * self._ms) - int((n - 1) * self._ms), int(labels))
        return self.state()

    def state(self):
        self._lib.env_state(C.byref(self._state))
        return self._state

    def press(self, pressed, code):
        self._lib.env_key(int(pressed), int(code))

    def hold(self, keys):
        """Press and release keys so that exactly `keys` are down."""
        for pressed, k in key_events(self._held, keys):
            self._lib.env_key(pressed, k)
        self._held = set(keys)

    def sprites(self, min_pixels=1):
        p = self._lib.env_sprites()
        return [p[i] for i in range(self._lib.env_sprite_count()) if p[i].pixels >= min_pixels]

    def new_game(self, map_, skill=3, episode=1):
        self._lib.env_new_game(skill, episode, map_)

    def shuffle_textures(self, seed):
        """Give walls and floors random textures; 0 restores the real ones."""
        self._lib.env_shuffle_textures(seed)

    def swap_switches(self, seed):
        """Draw each kind of switch with the art of another one, at random. Undone by `shuffle_textures(0)`."""
        self._lib.env_swap_switches(seed)

    def bounds(self):
        b = (C.c_float * 4)()
        self._lib.env_bounds(b)
        return list(b)

    def vertices(self):
        v, out = (C.c_float * 2)(), []
        for i in range(self._lib.env_vertex_count()):
            self._lib.env_vertex(i, v)
            out.append(tuple(v))
        return np.array(out)

    def fixtures(self):
        """Doors and switches: kind, middle x and y, and the direction they face."""
        v, out = (C.c_float * 4)(), []
        for i in range(self._lib.env_line_count()):
            kind = self._lib.env_line(i, v)
            if kind:
                out.append((kind, *v))
        return np.array(out).reshape(-1, 5)

    def teleport(self, x, y, angle):
        return bool(self._lib.env_teleport(x, y, angle))

    def set_player(self, health, armor, weapon=-1, ammo=50):
        self._lib.env_set_player(health, armor, weapon, ammo)
