import unittest
import unittest.mock
from dataclasses import replace

import numpy as np

from doom_perception import env, localize, pilot
from doom_perception.labels import COLUMN_X
from doom_perception.localize import LATEST, Localizer, wiggle
from doom_perception.world import (
    CELL, DROWN, FALL, KEY_GONE, KEY_SIGHTINGS, MAX_KEYS, PIT, PIT_VIEWS, SHORE, SLIME, UNTRODDEN, N, World
)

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

    def _band(self, w, wall, times):
        """Show the world a band of slime some way off, with floor below it in the picture and a wall behind it."""
        n, slime = len(COLUMN_X), np.zeros((42, 80))
        slime[30:36] = 1
        for _ in range(times):
            w.update((0.0, 0.0, 0.0), np.full(n, wall), np.zeros(n, int))
            w.see_slime((0.0, 0.0, 0.0), slime, np.full(n, wall))
        return w.cell((41.0 * 160 / (4 * 35 + 2 - 84) + 40, 0.0))  # a cell of it

    def test_slime_far_below_the_floor_is_a_pit_only_once_several_pictures_say_so(self):
        w = World(0.0, 0.0)
        cell = tuple(self._band(w, 400.0, PIT_VIEWS - 1))  # the wall behind it is far: the slime lies some 54 units down
        self.assertLess(w.costs()[0][cell], 100)
        self._band(w, 400.0, 1)
        self.assertGreater(w.costs()[0][cell], PIT)

    def test_pictures_that_put_the_slime_within_a_step_of_the_floor_take_a_pit_back(self):
        w = World(0.0, 0.0)
        cell = tuple(self._band(w, 400.0, 3 * PIT_VIEWS))
        self.assertGreater(w.costs()[0][cell], PIT)
        for _ in range(2 * PIT_VIEWS):  # the same slime with a wall close behind it: some 21 units down
            self._band(w, 260.0, 1)
        where = np.argwhere(w.slime > 0.5)
        self.assertTrue(len(where))
        self.assertLess(w.costs()[0][w.slime > 0.5].max(), 100)

    def test_slime_a_step_down_is_no_pit_however_often_it_is_seen(self):
        w = World(0.0, 0.0)
        self._band(w, 260.0, 50)
        self.assertTrue((w.slime > 0.5).any())
        self.assertLess(w.costs()[0][w.slime > 0.5].max(), 100)

    def test_a_player_standing_in_a_pit_leaves_it_by_the_shortest_way(self):
        w = World(0.0, 0.0)
        cell = self._band(w, 400.0, 3 * PIT_VIEWS)
        pit = np.argwhere((w.slime > 0.5) & (w.pit >= PIT_VIEWS))
        inside = pit[np.abs(pit - cell).sum(1).argmin()]
        self.assertLess(w.costs(inside)[0][tuple(inside)], 100)  # no dearer than any slime: nothing is left to keep out of
        clusters, _, _, reach, route = w.plan((*w.centre(inside), 0.0))
        cost, out = reach((60.0, 0.0))  # the floor it came from
        self.assertLess(cost, 100 + SLIME * len(pit))
        self.assertGreater(len(route(out)), 1)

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
        p.step((0.0, 0.0, 0.0), view(), dict(health=77, ammo=50, armor=0))  # and again 28 pictures on: 32 tics
        self.assertGreater(p.world.slime[here], 0.5)

    def test_one_such_loss_is_enough_where_slime_has_been_seen_close_by(self):
        p = pilot.Pilot((0.0, 0.0, 0.0))
        p.world.wet((48.0, 0.0))
        here = tuple(p.world.cell((0.0, 0.0)))
        self.assertLessEqual(p.world.slime[here], 0.5)
        p.step((0.0, 0.0, 0.0), view(), dict(health=100, ammo=50, armor=0))
        p.step((0.0, 0.0, 0.0), view(), dict(health=95, ammo=50, armor=0))
        self.assertGreater(p.world.slime[here], 0.5)

    def _cornered(self, options):
        """A pilot whose map offers these explore goals: cost and place."""
        p = pilot.Pilot((0.0, 0.0, 0.0))
        plan = ([(c, 5, p.world.cell(xy)) for c, xy in options], [], [], lambda xy, within=4: None, lambda cell: [np.zeros(2)])
        p.world.plan = lambda pose: plan
        return p

    def test_a_goal_across_a_pit_of_slime_is_left_alone_while_there_is_another(self):
        p = self._cornered([(PIT + 40.0, (300.0, 0.0)), (900.0, (0.0, 300.0))])
        p._choose((0.0, 0.0, 0.0))
        self.assertLess(abs(p.goal[1] - 300.0), CELL)
        self.assertIsNone(p.cornered)

    def test_with_only_a_pit_left_the_other_goals_get_one_more_try_and_then_it_is_crossed(self):
        p = self._cornered([(PIT + 40.0, (300.0, 0.0))])
        p.world.tried[5, 5] = p.world.shut[6, 6] = True
        p.given_up = [(np.array([300.0, 0.0]), 0)]
        p._choose((0.0, 0.0, 0.0))
        self.assertIsNone(p.goal)
        self.assertFalse(p.world.tried.any() or p.world.shut.any() or p.given_up)
        p.world.tried[5, 5] = True
        p.t = pilot.PIT_WAIT - 1
        p._choose((0.0, 0.0, 0.0))
        self.assertIsNone(p.goal)
        self.assertTrue(p.world.tried[5, 5])  # only once
        p.t = pilot.PIT_WAIT
        p._choose((0.0, 0.0, 0.0))  # nothing else turned up: it does not stand there for good
        self.assertLess(abs(p.goal[0] - 300.0), CELL)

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
