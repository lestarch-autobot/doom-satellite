import unittest
import unittest.mock
from dataclasses import replace

import numpy as np

from doom_perception import env, games, localize, pilot
from doom_perception.labels import COLUMN_X
from doom_perception.localize import LATEST, Localizer, wiggle
from doom_perception.world import World

SAFE = {env.UP, env.DOWN, env.LEFT, env.RIGHT, env.STRAFE_L, env.STRAFE_R, env.USE, env.FIRE, env.SHIFT}


def view(distance=200.0, objects=()):
    n = len(COLUMN_X)
    return dict(
        wall=np.full(n, distance), block=np.full(n, distance), block_sd=np.full(n, 0.03), block_kind=np.zeros(n, int), objects=list(objects)
    )


class PilotKeys(unittest.TestCase):
    def fly(self, percept, hud, steps=400):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        return [set(p.step((0.0, 0.0, 0.0), percept, hud)) for _ in range(steps)]

    def test_only_game_keys_are_ever_pressed(self):
        for distance in (20.0, 60.0, 400.0):
            for keys in self.fly(view(distance), dict(health=100, ammo=50, armor=0)):
                self.assertLessEqual(keys, SAFE)

    def test_fires_at_an_enemy_ahead_but_not_without_ammo(self):
        foe = dict(cls=0, depth=200.0, x=159.5, width=40.0)
        self.assertTrue(any(env.FIRE in k for k in self.fly(view(400.0, [foe]), dict(health=100, ammo=50, armor=0), 30)))
        self.assertFalse(any(env.FIRE in k for k in self.fly(view(400.0, [foe]), dict(health=100, ammo=0, armor=0), 30)))

    def test_without_a_number_for_ammo_it_only_punches_what_it_can_reach(self):
        for depth, fights in ((300.0, False), (50.0, True)):
            foe = dict(cls=0, depth=depth, x=159.5, width=40.0)
            keys = self.fly(view(400.0, [foe]), dict(health=100, ammo=None, armor=0), 60)
            self.assertEqual(any(env.FIRE in k for k in keys[20:]), fights)

    def test_does_not_fire_when_the_blast_could_kill(self):
        for degrees, barrel, enemy, health in ((45, 120.0, 300.0, 30), (0, 90.0, 50.0, 40)):
            pose, hud = (0.0, 0.0, np.radians(degrees)), dict(health=health, ammo=50, armor=0)
            seen = view(900.0, [dict(cls=0, depth=enemy, x=159.5, width=40.0), dict(cls=pilot.BARREL, depth=barrel, x=159.5, width=30.0)])
            p = pilot.Pilot(pose)
            self.assertFalse(any(env.FIRE in p.step(pose, seen, hud) for _ in range(30)))

    def test_struck_from_out_of_sight_it_turns_round_only_where_enemies_strike_from_close_by(self):
        full, hurt = dict(health=100, ammo=50, armor=0), dict(health=88, ammo=50, armor=0)
        p = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)
        p.step((0.0, 0.0, 0.0), view(400.0), full)
        p.step((0.0, 0.0, 0.0), view(400.0), {**hurt, "health": None})  # an unread number is not a blow
        self.assertEqual(p.turn_round, 0)
        p.step((0.0, 0.0, 0.0), view(400.0), hurt)
        self.assertEqual(p.turn_round, p.t + pilot.TURN_ROUND)
        for _ in range(pilot.TURN_ROUND - 1):
            self.assertEqual(p.step((0.0, 0.0, 0.0), view(400.0), hurt), {env.LEFT})
        seen = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)  # the enemy that struck is in the picture: fight it instead
        foe = dict(cls=0, depth=60.0, x=40.0, width=40.0)
        seen.step((0.0, 0.0, 0.0), view(400.0, [foe]), full)
        seen.step((0.0, 0.0, 0.0), view(400.0, [foe]), hurt)
        self.assertEqual(seen.turn_round, 0)

    def test_backs_away_from_an_enemy_close_by_unless_the_fist_is_out(self):
        foe, hud = dict(cls=0, depth=60.0, x=159.5, width=40.0), dict(health=100, ammo=50, armor=0)
        for depth, ammo, backs in ((60.0, 50, True), (150.0, 50, False), (60.0, None, False)):
            p = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)
            keys = [p.step((0.0, 0.0, 0.0), view(400.0, [{**foe, "depth": depth}]), {**hud, "ammo": ammo}) for _ in range(40)]
            self.assertEqual(all(env.DOWN in k for k in keys[20:]), backs)
            self.assertEqual(any(env.DOWN in k for k in keys[20:]), backs)

    def test_doom_never_reaches_the_rule_for_close_enemies(self):
        self.assertFalse(games.game("/x/doom1.wad").close_foes)
        self.assertTrue(games.game("/x/chex.wad").close_foes)
        foe = dict(cls=0, depth=60.0, x=159.5, width=40.0)
        with unittest.mock.patch.object(pilot.Pilot, "_struck", side_effect=AssertionError("reached")):
            p = pilot.Pilot((0.0, 0.0, 0.0))
            for i in range(120):
                keys = p.step((0.0, 0.0, 0.0), view(400.0, [foe] if i > 60 else []), dict(health=100 - i // 10, ammo=50, armor=0))
                self.assertNotIn(env.DOWN, keys if i > 60 else ())
        self.assertEqual((p.turn_round, p.health), (0, None))

    def test_a_new_level_starts_the_rule_afresh(self):
        old = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)
        old.step((0.0, 0.0, 0.0), view(400.0), dict(health=100, ammo=50, armor=0))
        old.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0))
        self.assertGreater(old.turn_round, 0)
        new = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)  # play.py makes one for each level
        new.step((0.0, 0.0, 0.0), view(400.0), dict(health=40, ammo=50, armor=0))  # less than the last level began with
        self.assertEqual((new.turn_round, new.health), (0, 40))

    def test_forgets_a_barrel_that_is_gone(self):
        p, hud = pilot.Pilot((0.0, 0.0, 0.0)), dict(health=100, ammo=50, armor=0)
        p.step((0.0, 0.0, 0.0), view(900.0, [dict(cls=pilot.BARREL, depth=60.0, x=159.5, width=30.0)]), hud)
        foe = dict(cls=0, depth=300.0, x=159.5, width=40.0)
        self.assertTrue(any(env.FIRE in p.step((0.0, 0.0, 0.0), view(900.0, [foe]), hud) for _ in range(60)))

    def test_a_lost_press_does_not_write_a_switch_off(self):
        p, seen = pilot.Pilot((0.0, 0.0, 0.0)), view(40.0)
        seen["block_kind"][24:56] = pilot.EXIT
        for _ in range(12):
            p.world.update((0.0, 0.0, 0.0), seen["block"], seen["block_kind"], seen["block_sd"])
        known = lambda: len(p.world.landmarks((pilot.EXIT, pilot.SWITCH), 6, p.world.retry > p.world.t))  # noqa: E731
        self.assertEqual(known(), 1)
        p.world.pressed((43.0, 0.0))
        p.world.pressed((43.0, 24.0))
        p.world.pressed((43.0, -24.0))
        self.assertEqual(known(), 0)
        p.world.t += 460
        self.assertEqual(known(), 1)

    def test_off_the_map_it_lets_go_of_everything(self):
        for x in (4095.0, 4097.0, -4097.0, float("nan")):
            p = pilot.Pilot((0.0, 0.0, 0.0))
            self.assertEqual(p.step((x, 0.0, 0.0), view(), dict(health=100, ammo=50, armor=0)), set())
            self.assertTrue(p.lost)

    def test_time_at_one_switch_is_not_charged_to_the_next(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        for goal, waits in ((500.0, 120), (-500.0, 120), (500.0, 1)):
            p.goal, p.goal_kind = np.array([goal, 0.0]), "switch"
            done = [p._stay(120) for _ in range(waits)]
        self.assertEqual(done, [True])

    def test_steps_away_from_a_close_barrel_in_the_line_of_fire(self):
        foe = dict(cls=0, depth=300.0, x=159.5, width=40.0)
        for depth, x, fires in ((60.0, 159.5, False), (250.0, 159.5, True), (60.0, 20.0, True)):
            barrel = dict(cls=pilot.BARREL, depth=depth, x=x, width=30.0)
            keys = self.fly(view(400.0, [foe, barrel]), dict(health=100, ammo=50, armor=0), 30)
            self.assertEqual(any(env.FIRE in k for k in keys), fires)
            self.assertEqual(env.DOWN in keys[-1], not fires)


class Doors(unittest.TestCase):
    """The pilot faces a door 50 units ahead along x, with its goal on the door."""

    def setUp(self):
        self.p = pilot.Pilot((0.0, 0.0, 0.0))
        self.p.t, self.p.goal, self.p.goal_kind, self.p.path = 100, np.array([52.0, 0.0]), "door", [np.array([52.0, 0.0])]
        self.p._use(pilot.DOOR, (0.0, 0.0, 0.0), 50.0)

    def test_walks_through_an_opened_door_and_counts_the_doorway_as_done(self):
        self.assertIsNotNone(self.p.through)
        self.p.t += 40
        self.assertIn(env.UP, self.p._go_through((20.0, 0.0, 0.0), view(300.0), 300.0))
        self.assertIsNone(self.p._go_through((105.0, 0.0, 0.0), view(300.0), 300.0))
        for post in (-34.0, 34.0):
            self.assertTrue(self.p.world.been((52.0, post)))

    def test_writes_off_a_door_that_stays_shut_twice(self):
        for _ in range(2):
            self.p.t += 100
            self.assertIsNone(self.p._go_through((0.0, 0.0, 0.0), view(45.0), 45.0))
            self.p._use(pilot.DOOR, (0.0, 0.0, 0.0), 50.0)
        self.assertTrue(self.p.world.shut[tuple(self.p.world.cell((54.0, 0.0)))])

    def test_writes_off_a_shut_door_it_is_pressed_against(self):
        self.p.through = None
        for _ in range(2):
            self.p.t += 100
            self.p._use(pilot.DOOR, (36.0, 0.0, 0.0), 16.0)
            self.p.t += 76
            self.assertIsNone(self.p._go_through((36.0, 0.0, 0.0), view(16.0), 16.0))
        self.assertTrue(self.p.world.shut[tuple(self.p.world.cell((56.0, 0.0)))])

    def test_ignores_a_door_the_route_does_not_lead_through(self):
        self.p.through, self.p.goal_kind, self.p.path = None, "explore", [np.array([-40.0, 0.0]), np.array([-80.0, 0.0])]
        self.p.t += 100
        self.p._use(pilot.DOOR, (0.0, 0.0, 0.0), 50.0)
        self.assertIsNone(self.p.through)


class Map(unittest.TestCase):
    def test_wall_ahead_is_an_obstacle_and_the_floor_before_it_is_open(self):
        w = World(0.0, 0.0)
        for _ in range(10):
            w.update((0.0, 0.0, 0.0), np.full(len(COLUMN_X), 200.0), np.zeros(len(COLUMN_X), int))
        self.assertGreater(w.odds[tuple(w.cell((203.0, 0.0)))], 0.5)
        self.assertLess(w.odds[tuple(w.cell((100.0, 0.0)))], -0.4)

    def test_a_blurry_distance_puts_no_wall_on_the_map(self):
        w = World(0.0, 0.0)
        n = len(COLUMN_X)
        for _ in range(10):
            w.update((0.0, 0.0, 0.0), np.full(n, 300.0), np.zeros(n, int), np.full(n, 0.5))
        self.assertFalse((w.odds > 0.5).any())

    def test_slime_ahead_costs_more_than_plain_floor_but_can_be_crossed(self):
        n = len(COLUMN_X)
        slime = np.zeros((42, 80))
        slime[:, :40] = 1  # the left half of the picture
        w = World(0.0, 0.0)
        for _ in range(10):
            w.update((0.0, 0.0, 0.0), np.full(n, 400.0), np.zeros(n, int))
            w.see_slime((0.0, 0.0, 0.0), slime, np.full(n, 400.0))
        cost, _ = w.costs()
        left, right = cost[tuple(w.cell((150.0, 60.0)))], cost[tuple(w.cell((150.0, -60.0)))]
        self.assertGreater(right, 0)
        self.assertGreater(left, right + 5)

    def test_slime_behind_a_wall_is_not_put_on_the_map(self):
        w = World(0.0, 0.0)
        w.see_slime((0.0, 0.0, 0.0), np.ones((42, 80)), np.full(len(COLUMN_X), 80.0))
        self.assertLessEqual(w.slime[tuple(w.cell((150.0, 0.0)))], 0)


class Motion(unittest.TestCase):
    """The filter's copy of the engine's movement rules."""

    def run_keys(self, keys, tics):
        where = Localizer((0.0, 0.0, 0.0), np.zeros((256, 3), np.uint8))
        guess = where.bank[0]
        guess.down = frozenset(keys)
        return where._tics(guess, (), tics)

    def test_running_and_walking_top_speed(self):
        for keys, thrust in (({env.UP}, 25), ({env.UP, env.SHIFT}, 50)):
            _, f = self.run_keys(keys, 200)
            self.assertAlmostEqual(f["v"][0], thrust * 2048 / 65536 * 0.90625 / (1 - 0.90625), places=2)

    def test_turning_starts_slowly(self):
        _, slow = self.run_keys({env.LEFT}, 5)
        _, more = self.run_keys({env.LEFT}, 7)
        self.assertEqual((slow["h"], more["h"]), (5, 9))

    def test_a_key_change_in_the_middle_of_missed_pictures(self):
        where = Localizer((0.0, 0.0, 0.0), np.zeros((256, 3), np.uint8))
        _, f = where._tics(where.bank[0], [(2, (1, env.LEFT)), (4, (0, env.LEFT))], 6)
        self.assertEqual(f["h"], 2)

    def test_measures_how_late_keys_take_effect(self):
        """Pictures of a striped wall all round, turned by a made-up engine that takes keys a fixed number of frames late."""
        stripes = np.random.default_rng(0).integers(0, 256, (200, 4096), np.uint8).repeat(3, axis=1)[:, :4096]
        columns = np.arctan((159.5 - np.arange(320)) / 160)
        for late in (1, 3, 5):
            where = Localizer((0.0, 0.0, 0.0), np.arange(256)[:, None].repeat(3, 1))
            sent, heading = [], 0.0
            turner = Localizer((0.0, 0.0, 0.0), np.zeros((256, 3), np.uint8)).bank[0]
            n = 0
            while (keys := wiggle(n)) is not None:
                at = np.round((heading + columns) / (2 * np.pi) * 4096).astype(int) % 4096
                where.update(stripes[:, at], view(200.0))
                where.sent(keys)
                sent.append(keys)
                now = sent[n - late + 1] if n >= late - 1 else set()
                turner.down = frozenset(now)
                _, f = where._tics(turner, (), 1)
                turner.h, turner.turning = f["h"], f["turning"]
                heading, n = f["h"] * 2 * np.pi * 320 / 65536, n + 1
            self.assertEqual(int(np.argmax(where.late)) + 1, late)
            self.assertEqual(where.bank[0].h, turner.h)
            self.assertLessEqual(where.delay, LATEST + 1)

    def test_remembers_a_limited_number_of_pictures(self):
        with unittest.mock.patch.object(localize, "MAX_PLACES", 5):
            where = Localizer((0.0, 0.0, 0.0), np.arange(256)[:, None].repeat(3, 1))
            for k in range(60):
                where.bank = [replace(where.bank[0], p=np.array([100.0 * k, 0.0]))]
                where.update(np.random.default_rng(k).integers(0, 256, (200, 320), np.uint8), view(200.0))
                where.sent(())
            self.assertEqual(len(where.places), 5)


if __name__ == "__main__":
    unittest.main()
