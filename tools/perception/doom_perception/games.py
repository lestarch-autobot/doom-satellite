"""Everything that differs between the games this plays. Sprite and digit names are the same in all of them."""

import dataclasses
import pathlib

LIMIT = 16  # names of each sort the engine keeps, as in doom_env.c


@dataclasses.dataclass(frozen=True)
class Game:
    name: str
    doors: tuple  # a wall that opens is drawn as a door when its texture's name contains one of these
    slime: tuple  # floors that look like slime
    switches: tuple  # switch art a picture set may swap in, named without SW1 or SW2; none means all of it
    close_foes: bool  # its enemies strike only from close by, so the pilot backs off them and turns round when struck from out of sight
    train: tuple  # levels the network learns from, as episode * 10 + map; E1M1 is kept out of both games for scoring


DOOM = Game("doom", ("DOOR",), ("NUKAGE1", "NUKAGE2", "NUKAGE3"), (), False, (12, 13, 14, 15, 16, 17, 18, 19))
# Chex Quest keeps DOOM's names and draws other things under them: BIGDOOR2 is cave rock and DOORHI a plain
# grey panel like many walls, so neither counts as a door; its slime is also BLOOD and LAVA.
CHEX = Game(
    "chex",
    ("BIGDOOR1", "BIGDOOR4", "BIGDOOR5", "BIGDOOR6", "DOORBLU2", "BRNBIG", "BRNSMAL2", "CEMENT3", "LITE5", "LITESTON", "LITE2",
     "SKINTEK1", "SKINFACE", "SKSNAKE1", "SKSPINE2"),
    ("NUKAGE1", "NUKAGE2", "NUKAGE3", "BLOOD1", "BLOOD2", "BLOOD3", "LAVA1", "LAVA2", "LAVA3", "LAVA4"),
    ("BRCOM", "BRN1", "BRN2", "BRNGN", "BROWN", "COMM", "COMP", "METAL", "STARG", "STON1", "STONE", "STRTN", "BLUE", "HOT",
     "SKIN", "WOOD"),  # its other SW1 textures are bare walls and photographs
    True,  # with chex.deh; the few that throw from afar are rare
    (12, 13, 14, 15),
)  # fmt: skip
GAMES = (DOOM, CHEX)


def game(wad):
    """The game a WAD holds, told by its file name as the engine does."""
    return CHEX if pathlib.Path(wad).name.lower() == "chex.wad" else DOOM
