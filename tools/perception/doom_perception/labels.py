"""What the perception network is asked to find, and how engine truth maps onto it."""

import numpy as np

from .env import MF_SHOOTABLE

CLASSES = ("zombie", "sergeant", "imp", "demon", "baron", "barrel", "projectile", "health", "armor", "ammo", "weapon", "key")
ENEMIES = CLASSES[:5]
_SPRITES = {
    "POSS": 0, "SPOS": 1, "TROO": 2, "SARG": 3, "BOSS": 4, "BAR1": 5, "BAL1": 6, "BAL7": 6, "MISL": 6,
    "STIM": 7, "MEDI": 7, "BON1": 7, "SOUL": 7, "MEGA": 7, "BON2": 8, "ARM1": 8, "ARM2": 8,
    "CLIP": 9, "AMMO": 9, "SHEL": 9, "SBOX": 9, "ROCK": 9, "BROK": 9, "CELL": 9, "CELP": 9,
    "SHOT": 10, "MGUN": 10, "LAUN": 10, "PLAS": 10, "BFUG": 10, "CSAW": 10, "BPAK": 10,
    "BKEY": 11, "RKEY": 11, "YKEY": 11, "BSKU": 11, "RSKU": 11, "YSKU": 11,
}  # fmt: skip
COLUMNS = 80
COLUMN_X = np.arange(COLUMNS) * 4 + 2
MAX_OBJECTS = 24
FOCAL = 160.0
# Typical unobstructed area, in square map units, used to judge how much of an enemy is showing.
_AREA = {0: 900, 1: 900, 2: 1100, 3: 1700, 4: 2300, 5: 600}

OBJECT = np.dtype(
    [("cls", "i1"), ("faint", "?"), ("cx", "f4"), ("cy", "f4"), ("w", "f4"), ("h", "f4"), ("depth", "f4"), ("pixels", "i4")]
)
RECORD = np.dtype(
    [
        ("pixels", "u1", (168, 320)),
        ("wall", "f4", COLUMNS),
        ("block", "f4", COLUMNS),
        ("wall_kind", "u1", COLUMNS),
        ("block_kind", "u1", COLUMNS),
        ("objects", OBJECT, MAX_OBJECTS),
        ("slime", "u1", (42, 80)),  # visible slime pixels in each 4x4 cell
        ("drop", "f4", COLUMNS),  # distance to the nearest step down too tall to climb back up; 0 where none shows
        ("map", "i4"),
        ("pose", "f4", 3),
        ("damage", "i4"),
        ("real_look", "?"),  # false when textures are shuffled or from another game: only distances can be learned
        ("real_things", "?"),  # false when the sprites are not DOOM's
    ]
)


def sprite_class(sprite):
    c = _SPRITES.get(sprite.name[:4].decode("ascii", "replace"), -1)
    if c in _AREA and not sprite.flags & MF_SHOOTABLE:
        return -1
    return c


def record(env, state):
    """One training record for the frame the engine just drew."""
    r = np.zeros((), RECORD)
    r["pixels"] = env.pixels[:168]
    r["wall"], r["block"] = env.wall_depth[COLUMN_X], env.block_depth[COLUMN_X]
    r["wall_kind"], r["block_kind"] = env.wall_kind[COLUMN_X], env.block_kind[COLUMN_X]
    r["map"], r["pose"], r["damage"] = state.map, (state.x, state.y, state.angle), state.damagecount
    r["slime"], r["drop"] = env.slime, env.drop_depth[COLUMN_X]
    r["objects"]["cls"] = -1
    found = [(sprite_class(s), s) for s in env.sprites(4)]
    found = sorted((f for f in found if f[0] >= 0), key=lambda f: f[1].depth)[:MAX_OBJECTS]
    for i, (c, s) in enumerate(found):
        expected = _AREA.get(c, 150) * (FOCAL / s.depth) ** 2
        faint = s.pixels < 12 or (c in _AREA and s.pixels < 0.25 * min(expected, 168 * 320 / 3))
        r["objects"][i] = (c, faint, (s.x1 + s.x2) / 2, (s.y1 + s.y2) / 2, s.x2 - s.x1 + 1, s.y2 - s.y1 + 1, s.depth, s.pixels)
    return r
