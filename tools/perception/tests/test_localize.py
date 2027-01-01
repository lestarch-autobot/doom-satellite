import os
import unittest

import numpy as np

from doom_perception import env, fly, localize
from doom_perception.hud import Hud
from doom_perception.localize import FRICTION, PUSHED, Guess, Localizer, WallMap
from doom_perception.pilot import Pilot


def bump(free, picture, frames=1, wall=16.0):
    """Where the 'something got in the way' reading puts a player whose keys give the speed `free`, when the picture says it moved by `picture` and shows a wall `wall` ahead."""
    g = Guess(np.zeros(2), np.zeros(2), 0, np.eye(4) * 1e-2)
    free = np.array(free, float)
    fields = dict(push=np.zeros(2), air=False, v=free, free=free, h=0, turning=0, down=frozenset(), queue=())
    moved = free / FRICTION * frames
    walls = np.stack([np.full(len(WallMap.TANGENT), wall), wall * WallMap.TANGENT], 1)
    sure = np.eye(2) * 100.0  # a picture that leaves no doubt
    out = Localizer._fuse(g, np.eye(2), moved, frames, fields, 0.0, 0.0, np.array(picture, float), sure, 0.0, 0.0, True, walls)
    return out[-1]


class NoRunWithoutKeys(unittest.TestCase):
    def test_a_standing_player_is_not_carried_by_the_picture(self):
        for frames in (1, 2, 3):
            guess = bump((0.0, 0.0), (8.5, 0.7), frames)
            self.assertLessEqual(np.hypot(*guess.p), PUSHED * frames + 1e-9)
            self.assertLessEqual(np.hypot(*guess.v), PUSHED)
            self.assertTrue(guess.held)

    def test_with_room_ahead_the_picture_is_believed(self):
        """Down stairs a player is in the air and keeps its speed with no key held."""
        guess = bump((0.0, 0.0), (7.0, 0.0), wall=300.0)
        self.assertFalse(guess.held)
        self.assertAlmostEqual(guess.p[0], 7.0, delta=0.5)

    def test_a_player_stopped_short_is_left_where_the_picture_puts_it(self):
        guess = bump((8.0, 0.0), (3.0, 0.5))
        self.assertFalse(guess.held)
        self.assertAlmostEqual(guess.p[0], 3.0, delta=0.5)

    def test_a_small_push_is_kept(self):
        guess = bump((0.0, 0.0), (0.6, -0.3))
        self.assertFalse(guess.held)
        np.testing.assert_allclose(guess.p, (0.6, -0.3), atol=0.05)


@unittest.skipUnless(os.environ.get("CHEX"), "set CHEX to chex.wad, with chex.deh beside it")
class DoorOpensInTheFace(unittest.TestCase):
    def test_belief_stays_put_while_the_door_opens(self):
        """Start 3000 of Chex E1M1: the player stands against a door from picture 321, keys up, and the door starts to rise at 326."""
        wad, seed = os.environ["CHEX"], 3000
        rng = np.random.default_rng(seed)
        e = env.DoomEnv(wad, 1, 1, 3)
        link, hud = fly.KeyLink(e, rng, 0), Hud(wad)
        for _ in range(45 + int(rng.integers(0, 40))):
            s = e.step()
        start = np.array([s.x, s.y, s.angle])
        pilot, locate = Pilot(start, seed), Localizer(start, env.palette(wad))
        truth, belief = [], []
        for f in range(345):
            percept = fly.true_percept(e, s)
            pose = locate.update(e.pixels, percept, 1)
            pilot.delay = locate.delay
            keys = localize.wiggle(f)
            if keys is None:
                keys = pilot.step(pose, percept, hud.read(e.pixels))
            truth.append((s.x, s.y))
            belief.append(pose[:2])
            locate.sent(keys)
            link.send(f, keys)
            link.deliver(f + 1)
            s = e.step()
        truth, belief = np.array(truth), np.array(belief)
        still = slice(322, 345)
        self.assertLess(np.ptp(truth[still], 0).max(), 1.0, "the flight no longer stands at the door in these pictures")
        self.assertLess(np.hypot(*(belief[still] - belief[322]).T).max(), 20.0)  # it ran 189 units on before the fix
        self.assertLess(np.hypot(*(belief - truth).T).max(), 25.0)


if __name__ == "__main__":
    unittest.main()
