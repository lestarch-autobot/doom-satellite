import os
import pathlib
import unittest
import unittest.mock
from dataclasses import replace

import numpy as np

from doom_perception import env, games, localize, pilot
from doom_perception.labels import COLUMN_X
from doom_perception.localize import LATEST, Localizer, wiggle
from doom_perception.world import CELL, DROWN, FALL, KEY_GONE, KEY_SIGHTINGS, MAX_KEYS, SHORE, SLIME, SOUND, UNTRODDEN, WADE, N, World

_LIB = pathlib.Path(env.__file__).parents[1] / "engine/build/libdoomenv.so"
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

    def test_a_damaging_floor_does_not_keep_it_turning_on_the_spot(self):
        # Ten losses of health in 352 pictures. A floor's amount at a floor's beat: the first loss begins a turn, the second ends it, and
        # no other begins. Off the beat, another amount, or a blow: one turn after another.
        # With armour the floor takes less health and some armour: 4 and 1 of 5. Four health with the armour untouched is a blow.
        floor = ((10, 0, 32, 1, 32), (5, 0, 34, 1, 34), (20, 0, 24, 1, 24), (4, 1, 28, 1, 28), (7, 3, 32, 1, 32))
        blows = ((10, 0, 23, 3, 225), (10, 0, 37, 3, 225), (12, 0, 32, 4, 258), (24, 0, 32, 4, 258), (4, 0, 28, 4, 298))
        for lost, saved, every, turns, turning in (*floor, *blows):
            p, health, armour, begun, turned = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True), 300, 100 if saved else 0, set(), 0
            p.step((0.0, 0.0, 0.0), view(400.0), dict(health=health, ammo=50, armor=armour))
            for i in range(1, 353):
                if i % every == 0 and i <= 10 * every:
                    health, armour = health - lost, armour - saved
                p.step((0.0, 0.0, 0.0), view(400.0), dict(health=health, ammo=50, armor=armour))
                turned += p.t < p.turn_round
                begun.add(p.turn_round if p.turn_round > p.t else 0)
            self.assertEqual((len(begun - {0}), turned), (turns, turning), (lost, every))

    def test_a_slow_player_still_knows_a_damaging_floor_by_its_beat(self):
        # The floor hurts every 32 pictures of the game, whether the player saw one in two or one in three of them.
        for saw_one_in in (1, 2, 3):
            p, health, begun = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True), 300, set()
            for drawn in range(0, 352, saw_one_in):
                health -= 10 * sum(i % 32 == 0 for i in range(max(drawn - saw_one_in, 0) + 1, drawn + 1))
                p.step((0.0, 0.0, 0.0), view(400.0), dict(health=health, ammo=50, armor=0), saw_one_in)
                begun.add(p.turn_round if p.turn_round > p.t else 0)
            self.assertEqual(len(begun - {0}), 1, saw_one_in)

    def test_backs_away_from_an_enemy_close_by_unless_the_fist_is_out(self):
        foe, hud = dict(cls=0, depth=60.0, x=159.5, width=40.0), dict(health=100, ammo=50, armor=0)
        for depth, ammo, behind, drops, backs in (
            (60.0, 50, "walked", False, True),
            (150.0, 50, "walked", False, False),
            (60.0, None, "walked", False, False),
            (60.0, 50, "unknown", True, False),
            (60.0, 50, "seen", True, True),
            (60.0, 50, "seen", False, False),  # a network that reports no drops: the floor seen may lie below a ledge
            (60.0, 50, "drop", True, False),
            (60.0, 50, "slime", False, False),
        ):
            p = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)
            if behind in ("seen", "drop"):
                p.world.mark(p.world.odds, (-80.0, 0.0), 6, -3.0)
            if behind in ("walked", "slime"):
                p.world.mark(p.world.visited, (-80.0, 0.0), 6)
            if behind == "drop":
                p.world.mark(p.world.fall, (-48.0, 0.0), 0, 1.0)
            if behind == "slime":
                p.world.mark(p.world.slime, (-24.0, 0.0), 0, 1.0)
            keys = []
            for _ in range(40):  # it gets somewhere when it backs away, or it would take the floor behind for a wall
                pose = (-2.0 * sum(env.DOWN in k for k in keys), 0.0, 0.0)
                keys.append(p.step(pose, {**view(400.0, [{**foe, "depth": depth}]), **({"slime": np.zeros((50, len(COLUMN_X))), "drop": np.zeros(len(COLUMN_X))} if drops else {})}, {**hud, "ammo": ammo}))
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
        self.assertEqual((p.turn_round, p.struck_health), (0, None))

    def test_a_new_level_starts_the_rule_afresh(self):
        old = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)
        old.step((0.0, 0.0, 0.0), view(400.0), dict(health=100, ammo=50, armor=0))
        old.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0))
        self.assertGreater(old.turn_round, 0)
        new = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True)  # play.py makes one for each level
        new.step((0.0, 0.0, 0.0), view(400.0), dict(health=40, ammo=50, armor=0))  # less than the last level began with
        self.assertEqual((new.turn_round, new.struck_health, new.struck < 0), (0, 40, True))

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

    def test_a_switch_it_could_not_get_in_front_of_is_tried_again_as_soon_every_time(self):
        p, seen = pilot.Pilot((0.0, 0.0, 0.0)), view(40.0)
        seen["block_kind"][24:56] = pilot.EXIT
        for _ in range(12):
            p.world.update((0.0, 0.0, 0.0), seen["block"], seen["block_kind"], seen["block_sd"])
        known = lambda: len(p.world.landmarks((pilot.EXIT, pilot.SWITCH), 6, p.world.retry > p.world.t))  # noqa: E731
        for _ in range(4):  # a press that did happen waits four times as long each time; one that did not happen does not
            for y in (0.0, 24.0, -24.0):
                p.world.missed((43.0, y), (0.0, 40.0))
            self.assertEqual(known(), 0)
            p.world.t += 160
            self.assertEqual(known(), 1)
        here, there = (p.world.penalty[tuple(p.world.cell(v))] for v in ((0.0, 40.0), (0.0, -40.0)))
        self.assertGreater(here, there)  # the next try comes from another side

    def test_off_the_map_it_lets_go_of_everything(self):
        for x in (N * CELL / 2 - 1, N * CELL / 2 + 1, -N * CELL / 2 - 1, float("nan")):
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


class TurnToABlow(unittest.TestCase):
    """Hit from out of view, the pilot turns the way the marine's face looks."""

    def fly(self, faces, percept=None, ammo=50):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        return [set(p.step((0.0, 0.0, 0.0), percept or view(400.0), dict(health=80, ammo=ammo, armor=0, face=f))) for f in faces]

    def turns(self, keys):
        return [k & {env.LEFT, env.RIGHT} for k in keys]

    def test_turns_the_way_the_face_looks(self):
        for look, key in (("left", env.LEFT), ("right", env.RIGHT)):
            self.assertTrue(all(t == {key} for t in self.turns(self.fly([look] * 20))))

    def test_other_faces_and_bad_values_start_no_turn(self):
        calm = self.turns(self.fly([None] * 20))
        for look in ("ahead", "up", 3, b"left", ["left"]):  # "ahead" is also the face for a floor that hurts
            self.assertEqual(self.turns(self.fly([look] * 20)), calm)
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0))  # no face at all
        self.assertEqual(p.turning, 0)

    def test_an_enemy_in_view_comes_first(self):
        foe = dict(cls=0, depth=200.0, x=159.5, width=40.0)
        keys = self.fly(["left"] * 30, view(400.0, [foe]))
        self.assertTrue(any(env.FIRE in k for k in keys))
        self.assertFalse(any(env.LEFT in k for k in keys))
        self.assertEqual(self.fly(["left"] * 30, view(400.0, [foe]), ammo=0), self.fly([None] * 30, view(400.0, [foe]), ammo=0))

    def test_a_turn_that_finds_nothing_ends_and_rests(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        held = []
        for _ in range(4 * (pilot.TURN_FRAMES + pilot.TURN_REST)):
            p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0, face="left"))
            held.append(p.turning > 0)
        self.assertLessEqual(p.turning, pilot.TURN_FRAMES)
        runs = "".join("1" if h else "0" for h in held).split("0")
        self.assertLessEqual(max(map(len, runs)), pilot.TURN_FRAMES)
        self.assertGreaterEqual(held.count(False), 3 * pilot.TURN_REST)

    def test_blows_that_keep_coming_do_not_hold_the_player(self):
        """One hit a second from an enemy that never comes into view: the face looks aside most of the time. Also with dropped pictures."""
        for frames in (1, 2, 3):
            p, turns, was, ended = pilot.Pilot((0.0, 0.0, 0.0)), 0, 0, None
            for i in range(1800 // frames):
                look = "left" if i * frames % 30 < 20 else None
                p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0, face=look), frames)
                if p.turning and not was:  # a turn begins: the last one ended long enough ago, however it ended
                    turns += 1
                    self.assertTrue(ended is None or p.drawn - ended >= pilot.TURN_REST)
                if was and not p.turning:
                    ended = p.drawn
                was = p.turning
            self.assertGreater(turns, 2)

    def test_a_turn_on_the_spot_is_not_taken_for_being_stuck(self):
        """Standing still for a turn that found nothing starts no random move; still standing TURN_SETTLE pictures after it does, at once."""
        hud = dict(health=80, ammo=50, armor=0)
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.goal, p.path = np.array([500.0, 0.0]), [np.array([500.0, 0.0])]
        moved = lambda i: (2.0 * min(i, 100), 0.0, 0.0)  # walks, then stands: first for the turn, then against a wall
        for i in range(100):
            p.step(moved(i), view(400.0), hud)
        self.assertEqual(p.unstick, 0)
        while p.turning or p.t == 100:
            p.step(moved(p.t), view(400.0), dict(hud, face="left"))
        ended = p.drawn
        self.assertTrue(p.unchecked)
        while p.drawn < ended + pilot.TURN_SETTLE:
            self.assertEqual(p.unstick, 0)
            p.step(moved(p.t), view(400.0), dict(hud, face="left"))
            self.assertEqual(p.turning, 0)
        p.step(moved(p.t), view(400.0), hud)  # the check comes back, and finds the player not moving
        self.assertFalse(p.unchecked)
        self.assertGreater(p.unstick, 0)

    def test_no_second_turn_before_the_stuck_check_has_run(self):
        """With two of three pictures dropped the rest is over in fewer frames than the stuck check waits for."""
        p, turns, was, began = pilot.Pilot((0.0, 0.0, 0.0)), 0, 0, 0
        for _ in range(600):
            unchecked = p.unchecked
            p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0, face="right"), 3)
            if p.turning and not was:
                turns, began = turns + 1, p.drawn
                self.assertFalse(unchecked)
            self.assertFalse(p.turning and p.drawn - began >= pilot.TURN_FRAMES)  # the turn's length is counted in the game's pictures too
            was = p.turning
        self.assertGreater(turns, 2)

    def test_no_turn_where_the_close_enemy_rule_turns(self):
        """Chex Quest: _struck turns the player round, always left. The face must neither start a second turn nor change that one."""
        def fly(faces):
            p, out = pilot.Pilot((0.0, 0.0, 0.0), close_foes=True), []
            for i, f in enumerate(faces):
                out.append(set(p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80 if i < 5 else 60, ammo=50, armor=0, face=f))))
                self.assertEqual(p.turning, 0)
            return out
        for look in ("left", "right"):
            self.assertEqual(fly([look] * 60), fly([None] * 60))
        self.assertTrue(any(env.LEFT in k for k in fly(["right"] * 60)))  # the close-enemy turn itself still runs

    def test_no_turn_while_standing_in_slime(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.world.slime[:] = 1  # the map says the player stands in slime
        calm = pilot.Pilot((0.0, 0.0, 0.0))
        calm.world.slime[:] = 1
        for _ in range(30):
            a = p.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0, face="left"))
            b = calm.step((0.0, 0.0, 0.0), view(400.0), dict(health=80, ammo=50, armor=0, face=None))
            self.assertEqual((set(a), p.turning), (set(b), 0))

    def test_the_turn_key_is_let_go_when_the_face_looks_away(self):
        keys = self.turns(self.fly(["left"] * 10 + [None] * 10))
        calm = self.turns(self.fly([None] * 20))
        self.assertEqual(keys[10:], calm[10:])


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


    def test_floor_past_a_drop_costs_extra_and_is_near_a_brink(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        edge = np.zeros(n)
        edge[: n // 2] = 200.0  # a drop 200 units off in half of the columns
        for _ in range(3):
            w.update((0.0, 0.0, 0.0), np.full(n, 400.0), np.zeros(n, int))
            w.see_slime((0.0, 0.0, 0.0), np.zeros((42, 80)), np.full(n, 400.0), edge)
        cost, _ = w.costs()
        side = 1 if w.fall[tuple(w.cell((220.0, 60.0)))] > 0.5 else -1
        past, level = (cost[tuple(w.cell((220.0, side * y)))] for y in (60.0, -60.0))
        self.assertGreaterEqual(past, FALL)
        self.assertLess(level, FALL)
        self.assertLessEqual(w.fall[tuple(w.cell((150.0, side * 60.0)))], 0.5)  # the floor before the edge is as it was
        self.assertTrue(w.brink((190.0, side * 60.0)))
        self.assertFalse(w.brink((60.0, -side * 60.0)))
        self.assertFalse(w.brink((1e9, float("nan"))))

    def test_a_drop_reported_once_by_mistake_is_forgotten_when_the_floor_there_looks_level(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        view = (0.0, 0.0, 0.0), np.zeros((42, 80)), np.full(n, 400.0)
        w.see_slime(*view, np.full(n, 200.0))
        self.assertTrue(w.brink((230.0, 0.0)))
        for _ in range(3):
            w.see_slime(*view, np.zeros(n))
        self.assertFalse(w.brink((230.0, 0.0)))
        for _ in range(50):  # however long it looked level, one clear sighting of a drop is believed
            w.see_slime(*view, np.zeros(n))
        w.see_slime(*view, np.full(n, 200.0))
        self.assertTrue(w.brink((230.0, 0.0)))

    def test_a_drop_behind_a_wall_or_with_a_bad_distance_is_not_put_on_the_map(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        for edge in (np.full(n, 200.0), np.full(n, np.nan), np.full(n, -5.0), np.full(n, np.inf)):
            w.see_slime((0.0, 0.0, 0.0), np.zeros((42, 80)), np.full(n, 100.0), edge)
        self.assertFalse((w.fall > 0).any())
        self.assertTrue(np.isfinite(w.slime).all())

    def test_slime_seen_just_below_a_close_drop_is_where_the_player_would_land(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        slime = np.zeros((42, 80))
        slime[24:40] = 1  # all the floor in view lies past the edge
        w.see_slime((0.0, 0.0, 0.0), slime, np.full(n, 400.0), np.full(n, 80.0))
        self.assertGreater(w.slime[tuple(w.cell((100.0, 0.0)))], 0.5)
        dry = World(0.0, 0.0)
        dry.see_slime((0.0, 0.0, 0.0), np.zeros((42, 80)), np.full(n, 400.0), np.full(n, 80.0))
        self.assertLessEqual(dry.slime[tuple(dry.cell((100.0, 0.0)))], 0.5)

    def test_a_pit_of_slime_is_mapped_from_its_edge_not_from_where_it_comes_into_view(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        slime = np.zeros((42, 80))
        slime[30:36] = 1  # a band with floor showing below it: the edge of a pit, its near part hidden
        for _ in range(3):
            w.see_slime((0.0, 0.0, 0.0), slime, np.full(n, 400.0))
        edge = 41.0 * 160 / (4 * 35 + 2 - 84)  # where the lowest row of the band meets the player's own floor
        self.assertGreater(w.slime[tuple(w.cell((edge + 24, 0.0)))], 0.5)
        self.assertLess(w.slime[tuple(w.cell((edge - 12, 0.0)))], 0)

    def test_a_key_not_seen_again_in_a_clear_near_view_of_its_place_is_forgotten(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        for _ in range(KEY_SIGHTINGS):
            w.see_key((200.0, 0.0))
        for _ in range(KEY_GONE - 1):
            w.miss_keys((0.0, 0.0, 0.0), np.full(n, 400.0))
        w.see_key((200.0, 0.0))  # seen again: the count starts anew
        for pose, wall in (((0.0, 0.0, 0.0), 150.0), ((0.0, 0.0, np.pi), 400.0), ((-400.0, 0.0, 0.0), 900.0)):
            for _ in range(3 * KEY_GONE):  # behind a wall, behind the player, too far off to be sure
                w.miss_keys(pose, np.full(n, wall))
        self.assertEqual(len(w.keys), 1)
        for _ in range(KEY_GONE):
            w.miss_keys((0.0, 0.0, 0.0), np.full(n, 400.0))
        self.assertEqual(w.keys, [])

    def test_slime_costs_a_little_extra_and_never_so_much_that_a_way_across_it_is_given_up(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        slime = np.zeros((42, 80))
        slime[:, :40] = 1
        for _ in range(10):
            w.update((0.0, 0.0, 0.0), np.full(n, 400.0), np.zeros(n, int))
            w.see_slime((0.0, 0.0, 0.0), slime, np.full(n, 400.0))
        wet = np.argwhere(w.slime > 0.5)
        shore = wet[wet[:, 1].argmin()] - [0, 1]  # the dry cell next to the slime's edge
        cost, _ = w.costs()
        self.assertGreaterEqual(cost[tuple(shore + [0, 1])], SLIME)
        self.assertLess(cost[tuple(shore)], SLIME)
        self.assertLess(SLIME + SHORE + DROWN, 100)  # pressing one more wall costs about 200: dearer slime sent the pilot to the walls

    def test_slime_up_to_the_feet_marks_the_place_the_player_stands(self):
        n, w = len(COLUMN_X), World(0.0, 0.0)
        for _ in range(3):
            w.see_slime((0.0, 0.0, 0.0), np.ones((42, 80)), np.full(n, 400.0))
        self.assertGreater(w.slime[tuple(w.cell((0.0, 0.0)))], 0.5)

    def test_health_lost_in_slime_steps_with_no_enemy_in_sight_marks_slime_underfoot(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        here = tuple(p.world.cell((0.0, 0.0)))
        p.step((0.0, 0.0, 0.0), view(), dict(health=100, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=97, ammo=50, armor=0))  # not a step slime takes
        p.step((0.0, 0.0, 0.0), view(), dict(health=None, ammo=50, armor=0))  # an unread number changes nothing
        self.assertLessEqual(p.world.slime[here], 0)
        foe = dict(cls=2, depth=300.0, x=40.0, width=30.0)
        p.step((0.0, 0.0, 0.0), view(objects=[foe]), dict(health=92, ammo=50, armor=0))  # an enemy is there to blame
        self.assertLessEqual(p.world.slime[here], 0)
        for _ in range(pilot.FOE_GONE + 1):
            p.step((0.0, 0.0, 0.0), view(), dict(health=92, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=87, ammo=50, armor=0))
        self.assertLessEqual(p.world.slime[here], 0)  # once, with no slime seen near: as likely a shot from out of view
        for _ in range(12):
            p.step((0.0, 0.0, 0.0), view(), dict(health=87, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=82, ammo=50, armor=0))  # again, but not at a damaging floor's beat
        self.assertLessEqual(p.world.slime[here], 0)
        for _ in range(27):
            p.step((0.0, 0.0, 0.0), view(), dict(health=82, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=77, ammo=50, armor=0))  # and again 28 pictures on: 32 tics at 35 a second
        self.assertGreater(p.world.slime[here], 0.5)

    def test_a_floor_s_blow_is_told_by_the_game_s_armour_rule(self):
        for health, armour, now, floor in [
            (5, 0, 0, True), (10, 0, 0, True), (20, 0, 0, True),  # no armour
            (4, 50, 49, True), (7, 50, 47, True), (14, 50, 44, True),  # green armour saves a third
            (3, 150, 148, True), (5, 150, 145, True), (10, 150, 140, True),  # blue armour saves half
            (18, 2, 0, True), (17, 3, 0, True), (9, 1, 0, True),  # the last of the armour
            (5, 50, 50, False), (4, 50, 50, False), (3, 0, 0, False), (14, 50, 40, False), (18, 50, 48, False), (8, 0, 0, False),
            (3, None, None, True), (4, None, 50, True), (14, 50, None, True), (18, None, None, False), (6, None, None, False),
        ]:
            self.assertEqual(pilot.floor_took(health, armour, now), floor, (health, armour, now))

    @unittest.skipUnless(os.environ.get("WAD") and _LIB.exists(), "set WAD to doom1.wad and build the engine")
    def test_the_engine_s_own_damaging_floor_is_recognised_by_its_beat(self):
        e = env.DoomEnv(os.environ["WAD"], monsters=False)
        e.teleport(3054.0, -3176.0, 0.0)  # E1M1's slime pool
        health = [e.step(labels=False).health for _ in range(150)]
        self.assertEqual(e.state().sector_special, 7)
        hits = [i for i in range(1, len(health)) if health[i] < health[i - 1]]
        self.assertGreaterEqual(len(hits), 3)
        for gap in np.diff(hits):
            self.assertTrue(pilot.SCALD_EVERY[0] <= gap <= pilot.SCALD_EVERY[1], gap)
        for keep in (1, 2, 3, 5):  # a player that handles every picture, every second one, and slower still
            p, last = pilot.Pilot((0.0, 0.0, 0.0)), -1
            for i in range(keep - 1, hits[1] + keep, keep):
                p.step((0.0, 0.0, 0.0), view(), dict(health=health[i], ammo=50, armor=0), i - last)
                last = i
            self.assertGreater(p.world.slime[tuple(p.world.cell((0.0, 0.0)))], 0.5, keep)

    def test_the_beat_is_counted_in_pictures_the_game_drew_not_in_those_the_player_handled(self):
        for frames, slime in ((1, False), (2, True), (3, False)):  # 16 pictures handled are 16, 32 or 48 drawn
            p = pilot.Pilot((0.0, 0.0, 0.0))
            for health in [100] * 5 + [95] * 16 + [90]:
                p.step((0.0, 0.0, 0.0), view(), dict(health=health, ammo=50, armor=0), frames)
            self.assertEqual(p.world.slime[tuple(p.world.cell((0.0, 0.0)))] > 0.5, slime, frames)

    def test_one_such_loss_is_enough_where_slime_has_been_seen_close_by(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.world.wet((48.0, 0.0))
        here = tuple(p.world.cell((0.0, 0.0)))
        self.assertLessEqual(p.world.slime[here], 0.5)
        p.step((0.0, 0.0, 0.0), view(), dict(health=100, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=95, ammo=50, armor=0))
        self.assertGreater(p.world.slime[here], 0.5)

    def test_slime_coming_into_view_on_the_route_is_reported_once(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.path = [np.array([16.0 * i, 0.0]) for i in range(1, 12)]
        self.assertFalse(p._slime_ahead(np.zeros(2)))
        p.world.wet((96.0, 0.0))
        self.assertTrue(p._slime_ahead(np.zeros(2)))
        self.assertFalse(p._slime_ahead(np.zeros(2)))  # already known: no new route every frame
        self.assertFalse(p._slime_ahead(np.array([96.0, 0.0])))  # standing in it: the route out is what matters

    def test_places_off_the_grid_or_not_numbers_never_index_outside_it(self):
        w, n = World(0.0, 0.0), len(COLUMN_X)
        for xy in ((1e6, -1e6), (-9000.0, 9000.0), (np.nan, 0.0), (np.inf, -np.inf)):
            c = w.cell(xy)
            self.assertTrue(((c >= 2) & (c < N - 2)).all())
            w.mark(w.shut, xy, radius=4)
            self.assertFalse(w.been(xy))
        self.assertEqual(int(w.shut.sum()), 3 * 9 * 9)  # two corners and the middle
        far = (N * CELL, N * CELL / 2 - 40, 0.0)  # beyond the edge, looking further out
        w.update(far, np.full(n, 300.0), np.zeros(n, int))
        w.see_slime(far, np.ones((42, 80)), np.full(n, 300.0))
        w.plan(far)

    def test_floor_seen_but_never_walked_is_offered_and_walking_it_withdraws_the_offer(self):
        w, n = World(0.0, 0.0), len(COLUMN_X)
        for _ in range(10):
            w.update((0.0, 0.0, 0.0), np.full(n, 400.0), np.zeros(n, int))
        _, xy, _ = w.plan((0.0, 0.0, 0.0))[2][0]
        self.assertGreater(np.hypot(*xy), UNTRODDEN)
        self.assertLess(np.hypot(*xy), UNTRODDEN + 2 * CELL)  # the nearest such floor
        for x in range(0, 400, 8):
            w.update((float(x), 0.0, 0.0), np.full(n, 400.0 - x), np.zeros(n, int))
        for _, xy, _ in w.plan((392.0, 0.0, 0.0))[2]:
            self.assertGreater(abs(xy[1]), UNTRODDEN)  # only off to the sides of the line walked

    @staticmethod
    def pool(wet):
        """A walled room 40 cells long and 9 wide around the start, unseen ground beyond its walls; slime in its far half if `wet`."""
        w, c = World(0.0, 0.0), N // 2
        w.odds[c - 21 : c + 21, c - 6 : c + 7] = 1.0
        w.odds[c - 20 : c + 20, c - 4 : c + 5] = -1.0
        w.visited[c - 20 : c + 20, c - 4 : c + 5] = True  # no floor left to walk over
        if wet:
            w.slime[c + 2 : c + 20, c - 4 : c + 5] = 3.0
        return w

    def test_unknown_ground_to_look_at_from_slime_or_right_beside_it_is_a_last_resort(self):
        w, c = self.pool(True), N // 2
        w.odds[[c - 21, c + 20], c - 4 : c + 5] = 0.0  # both ends open on to unseen ground: one dry, one in the slime
        for x in (-200.0, 200.0):  # from the dry half, and from the middle of the slime
            clusters = w.plan((x, 0.0, 0.0))[0]
            self.assertEqual(len(clusters), 2)
            for cost, _, cell in clusters:
                self.assertEqual(cost >= WADE, cell[0] > c)
        w.slime[c - 19 : c + 20, c - 4 : c + 5] = 3.0  # slime up to one cell short of the dry end
        self.assertTrue(all(cost >= WADE for cost, _, _ in w.plan((-310.0, 0.0, 0.0))[0]))
        w.odds[c - 21, c - 4 : c + 5] = 1.0  # only the end in the slime is left: it is still offered
        (cost, _, cell), = w.plan((-200.0, 0.0, 0.0))[0]
        self.assertGreaterEqual(cost, WADE)
        self.assertLess(cost, 2 * WADE)
        w = self.pool(True)
        w.visited[:, :] = False  # floor not yet walked: the cell right beside the slime is not the one to go and stand on
        (cost, _, cell), = w.plan((24.0, 0.0, 0.0))[2]
        self.assertLess(cost, WADE)
        self.assertFalse((w.slime[cell[0] - 1 : cell[0] + 2, cell[1] - 1 : cell[1] + 2] > 0.5).any())

    def test_slime_costs_more_to_cross_as_health_falls_and_no_more_from_half_health_up(self):
        w = self.pool(True)
        wet = (N // 2 + 10, N // 2)
        for health, times in ((200, 1), (100, 1), (SOUND, 1), (SOUND / 2, 4), (SOUND / 3, 9), (1, 16)):
            w.health(health)
            self.assertAlmostEqual(w.costs()[0][wet], 1.0 + SLIME * times, places=3)
            self.assertEqual(w.costs()[0][N // 2 - 10, N // 2], 1.0)

    def test_standing_in_slime_with_nothing_to_go_for_the_pilot_makes_for_the_closest_dry_floor_at_a_run(self):
        p, n = pilot.Pilot((200.0, 0.0, np.pi)), len(COLUMN_X)
        p.world = self.pool(True)
        p.world.tried[:, :] = True
        hud, keys = dict(health=80, ammo=50, armor=0), []
        with unittest.mock.patch.object(World, "update"):  # the map stays as built
            for step in range(12):
                keys.append(p.step((200.0 - 8.0 * step, 0.0, np.pi), view(400.0), hud))
        self.assertEqual(p.goal_kind, "ashore")
        self.assertLess(p.goal[0], 40.0)
        self.assertGreater(p.goal[0], 0.0)  # the shore, not the far end of the dry half
        self.assertTrue(any({env.UP, env.SHIFT} <= k for k in keys))
        p = pilot.Pilot((200.0, 0.0, np.pi))
        p.world = self.pool(True)
        p.world.tried[:, :] = True
        p.world.fall[N // 2 + 8 : N // 2 + 11, N // 2 - 4 : N // 2 - 2] = 3.0  # a drop beside the way out: no running there
        with unittest.mock.patch.object(World, "update"):
            keys = [p.step((200.0 - 8.0 * step, 0.0, np.pi), view(400.0), hud) for step in range(6)]
        self.assertEqual(p.goal_kind, "ashore")
        self.assertFalse(any(env.SHIFT in k for k in keys))
        p = pilot.Pilot((-200.0, 0.0, 0.0))
        p.world = self.pool(True)
        p.world.tried[:, :] = True
        with unittest.mock.patch.object(World, "update"):
            for _ in range(12):
                p.step((-200.0, 0.0, 0.0), view(400.0), hud)
        self.assertIsNone(p.goal)  # standing dry it has nowhere to go

    def test_the_pilot_keeps_flying_when_it_leaves_the_grid(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        for step in range(60):
            pose = (N * CELL / 2 - 200 + 10.0 * step, 0.0, 0.0)  # walks out over the edge
            self.assertLessEqual(set(p.step(pose, view(150.0), dict(health=100, ammo=50, armor=0))), SAFE)


class Keys(unittest.TestCase):
    """A key lies 200 units ahead in an open room."""

    KEY = dict(cls=pilot.KEY, depth=200.0, x=159.5, width=12.0)

    def test_one_sighting_is_not_a_key_and_close_sightings_are_one_key(self):
        w = World(0.0, 0.0)
        w.see_key((200.0, 0.0))
        self.assertFalse(w.take_key((200.0, 0.0)))
        for x in (190.0, 210.0, 200.0):
            w.see_key((x, 0.0))
        w.see_key((np.nan, 0.0))
        self.assertEqual(len(w.keys), 1)
        np.testing.assert_allclose(w.keys[0][0], (200.0, 0.0))

    def test_a_door_stood_at_before_the_key_is_offered_again_after_it(self):
        w, door = World(0.0, 0.0), (300.0, 0.0)
        w.update((290.0, 0.0, 0.0), np.full(len(COLUMN_X), 400.0), np.zeros(len(COLUMN_X), int))
        self.assertTrue(w.been(door))
        for _ in range(3):
            w.see_key((0.0, 200.0))
        self.assertTrue(w.take_key((0.0, 200.0)))
        self.assertFalse(w.been(door))
        w.update((290.0, 0.0, 0.0), np.full(len(COLUMN_X), 400.0), np.zeros(len(COLUMN_X), int))  # stood at again
        self.assertTrue(w.been(door))
        w.stood[:] = False
        w.mark(w.used, door, radius=4)  # walked through: done with
        self.assertTrue(w.been(door))

    def test_a_key_that_cannot_be_picked_up_is_given_up_and_not_believed_there_again(self):
        w = World(0.0, 0.0)
        for _ in range(KEY_SIGHTINGS):
            w.see_key((200.0, 0.0))
        w.mark(w.shut, (0.0, 300.0))
        w.forget_key((200.0, 0.0))
        self.assertEqual(w.keys, [])
        self.assertFalse(w.shut.any())
        for _ in range(KEY_SIGHTINGS):
            w.see_key((210.0, 10.0))
        self.assertEqual(w.keys, [])
        w.see_key((400.0, 0.0))
        self.assertEqual(len(w.keys), 1)
        for i in range(3 * MAX_KEYS):
            w.forget_key((1000.0 * i, 0.0))
        self.assertEqual(len(w.no_key), MAX_KEYS)

    def test_the_pilot_leaves_a_key_it_stands_beside_and_cannot_take(self):
        p, pose = pilot.Pilot((0.0, 0.0, 0.0)), (0.0, 0.0, 0.0)
        key = dict(self.KEY, depth=60.0)
        for _ in range(5 * pilot.KEY_WAIT):  # the believed position never moves: the key is out of reach, and other goals get turns too
            keys = p.step(pose, view(400.0, [key]), dict(health=100, ammo=50, armor=0))
            self.assertLessEqual(keys, SAFE)
        self.assertEqual(p.world.keys, [])
        self.assertEqual(len(p.world.no_key), 1)

    def test_a_key_lying_in_slime_is_gone_for_all_the_same(self):
        for wet in (False, True):
            p = pilot.Pilot((0.0, 0.0, 0.0))
            for _ in range(KEY_SIGHTINGS):
                p.world.see_key((200.0, 0.0))
            p.world.odds[tuple(slice(v - 30, v + 31) for v in p.world.cell((0.0, 0.0)))] = -3.0  # an open room
            if wet:
                p.world.mark(p.world.slime, (200.0, 0.0), radius=4, value=2.0)
            p._choose((0.0, 0.0, 0.0))
            self.assertEqual(p.goal_kind, "key")

    def test_the_list_of_keys_is_bounded(self):
        w = World(0.0, 0.0)
        for i in range(50):
            w.see_key((100.0 * i, 0.0))
        self.assertEqual(len(w.keys), MAX_KEYS)

    def test_goes_for_a_key_in_sight_before_anything_else(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        for _ in range(30):
            keys = p.step((0.0, 0.0, 0.0), view(400.0, [self.KEY]), dict(health=100, ammo=50, armor=0))
        self.assertEqual(p.goal_kind, "key")
        np.testing.assert_allclose(p.goal, (200.0, 0.0), atol=1.0)
        self.assertIn(env.UP, keys)

    def test_a_far_key_is_not_placed(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        for _ in range(30):
            p.step((0.0, 0.0, 0.0), view(900.0, [dict(self.KEY, depth=800.0)]), dict(health=100, ammo=50, armor=0))
        self.assertEqual(p.world.keys, [])

    def test_picking_the_key_up_reopens_doors_that_stayed_shut(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        for _ in range(30):
            p.step((0.0, 0.0, 0.0), view(400.0, [self.KEY]), dict(health=100, ammo=50, armor=0))
        p.world.mark(p.world.shut, (300.0, 100.0), radius=4)
        p.stuck_doors, p.given_up = [np.array([300.0, 100.0])], [(np.array([300.0, 100.0]), p.t)]
        p.step((150.0, 0.0, 0.0), view(400.0, [dict(self.KEY, depth=50.0)]), dict(health=100, ammo=50, armor=0))
        self.assertTrue(p.world.shut.any())  # not there yet
        p.step((195.0, 0.0, 0.0), view(400.0), dict(health=100, ammo=50, armor=0))
        self.assertFalse(p.world.shut.any())
        self.assertEqual((p.world.keys, p.stuck_doors, p.given_up), ([], [], []))
        self.assertNotEqual(p.goal_kind, "key")

    def setUp(self):
        self.p = pilot.Pilot((0.0, 0.0, 0.0))
        self.door, self.switch = np.array([300.0, 100.0]), (0.0, 300.0)
        self.p.world.mark(self.p.world.shut, self.door, radius=4)
        self.p.world.update((290.0, 100.0, 0.0), np.full(len(COLUMN_X), 400.0), np.zeros(len(COLUMN_X), int))  # stood at the door
        self.p.world.pressed(self.switch)
        self.p.stuck_doors, self.p.given_up, self.p.spent = [self.door], [(self.door, 0)], {("door", 1, 2): 200}

    def choose(self, drawn, ashore=()):
        self.p.drawn = drawn
        with unittest.mock.patch.object(World, "plan", return_value=([], [], [], lambda xy, within=0: None, lambda cell: [], ashore)):
            self.p._choose((0.0, 0.0, 0.0))

    def cleared(self):
        return not (self.p.world.shut.any() or self.p.world.been(self.door) or self.p.stuck_doors)

    def test_everything_written_off_is_tried_again_once_a_minute(self):
        self.choose(pilot.START_OVER - pilot.NO_GOAL)
        self.choose(pilot.START_OVER - 1)
        self.assertFalse(self.cleared())
        self.choose(pilot.START_OVER)
        self.assertTrue(self.cleared())
        self.assertFalse((self.p.world.retry > self.p.world.t).any())
        self.assertEqual((self.p.given_up, self.p.spent), ([], {}))
        self.p.world.mark(self.p.world.shut, self.door, radius=4)  # it stays shut again
        self.choose(pilot.START_OVER + 1)
        self.choose(2 * pilot.START_OVER - 1)
        self.assertTrue(self.p.world.shut.any())
        self.choose(2 * pilot.START_OVER)
        self.assertFalse(self.p.world.shut.any())

    def test_a_short_spell_without_a_goal_clears_nothing(self):
        """Counted in the pictures the game drew, not those handled: the pilot's own count stands still here."""
        late = 10 * pilot.START_OVER
        cell = self.p.world.cell((100.0, 0.0))
        plan = ([(100.0, 5, cell)], [], [], lambda xy, within=0: None, lambda c: [np.array([100.0, 0.0])], [])
        self.choose(late)
        self.choose(late + pilot.NO_GOAL - 1)
        self.assertFalse(self.cleared())
        self.p.drawn = late + pilot.NO_GOAL
        with unittest.mock.patch.object(World, "plan", return_value=plan):  # a goal came back by itself
            self.p._choose((0.0, 0.0, 0.0))
        self.choose(late + pilot.NO_GOAL + 1)
        self.choose(late + 2 * pilot.NO_GOAL)
        self.assertFalse(self.cleared())
        self.choose(late + 2 * pilot.NO_GOAL + 1)
        self.assertTrue(self.cleared())

    def test_walls_already_tried_are_tried_again(self):
        self.p.world.pressed((200.0, 0.0))
        self.assertTrue(self.p.world.tried.any())
        self.choose(pilot.START_OVER - pilot.NO_GOAL)
        self.choose(pilot.START_OVER)
        self.assertFalse(self.p.world.tried.any())

    def test_making_for_the_shore_still_counts_as_nothing_to_go_for(self):
        """A shore that cannot be reached, with the believed position wrong, must not hold the fresh start off for good."""
        shore = [(40.0, np.array([-40.0, 0.0]), self.p.world.cell((-40.0, 0.0)))]
        self.choose(pilot.START_OVER - pilot.NO_GOAL, shore)
        self.assertEqual(self.p.goal_kind, "ashore")
        self.choose(pilot.START_OVER - 1, shore)
        self.assertFalse(self.cleared())
        self.choose(pilot.START_OVER, shore)
        self.assertTrue(self.cleared())
        self.assertEqual(self.p.goal_kind, "ashore")  # and it still makes for the shore

    def test_nothing_is_cleared_while_there_is_still_somewhere_to_go(self):
        self.p.drawn = 10 * pilot.START_OVER
        cell = self.p.world.cell((100.0, 0.0))
        plan = ([(100.0, 5, cell)], [], [], lambda xy, within=0: None, lambda c: [np.array([100.0, 0.0])], [])
        with unittest.mock.patch.object(World, "plan", return_value=plan):
            self.p._choose((0.0, 0.0, 0.0))
        self.assertEqual(self.p.goal_kind, "explore")
        self.assertTrue(self.p.world.shut.any() and self.p.stuck_doors)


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
