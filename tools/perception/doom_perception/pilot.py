"""Rule-based pilot: explore, fight, use doors, press the exit switch. It sees only perception facts, HUD numbers and a pose estimate."""

import numpy as np

from .env import DOWN, FIRE, LEFT, RIGHT, SHIFT, STRAFE_L, STRAFE_R, UP, USE
from .labels import COLUMNS
from .world import CELL, DOOR, DROWN, EXIT, KEY_SIGHTINGS, LOCKED, OFF, SWITCH, World

FIRE_DEG = 5.0
ENGAGE_UNITS = 900.0
OFF_LIMITS = -1
KEY, KEY_SEEN_WITHIN = 11, 600.0  # object class, and how far off a key's place can be trusted
KEY_WAIT = 300  # frames beside a key that is not picked up before it is given up
START_OVER, NO_GOAL = 1800, 900  # pictures the game draws between fresh starts when nothing is left to go for: a minute; and with no goal before one: a goal often comes back by itself within seconds
BARREL, BLAST = 5, 128.0  # object class, and the damage of a barrel exploding right beside the player
DOUBT = 16.0  # map units by which a barrel may be closer than it seems
FIST = 64.0  # reach of a punch
CENTRE = slice(COLUMNS // 2 - 4, COLUMNS // 2 + 4)
KEEP_OFF, TURN_ROUND = 96.0, 75  # enemies that strike only from close by: back away inside this distance, and turn this many frames after a blow from out of sight
BEHIND = (24.0, 48.0)  # how far behind the player the floor must be known before it backs away
FLOORS, FOES, FOE_GONE = (5, 10, 20), (0, 1, 2, 3, 4, 6), 60  # what the game's damaging floors take at once (skills 2 to 5)
# Pictures the game drew between two losses to a damaging floor. It hurts every 32 tics: the stand-in engine runs one tic a picture,
# which makes 32; at 35 tics a second it would be 27 or 28.
SCALD_EVERY = (24, 36)
SLIME_CHECKED = 40  # points of the route looked at for slime each frame
PEEK_FROM, PEEK_AT, PEEK_FRAMES, CREEP = 110.0, 26.0, 20, 5  # creep from this far off a drop to this close, look this long; one step in CREEP frames
PEEKED_APART, MAX_PEEKED = 64.0, 32
TURN_FRAMES, TURN_REST = 45, 150  # pictures the game draws: the longest turn towards a blow from out of view, and the pause after one that found no enemy
TURN_SETTLE = 90  # pictures after such a turn in which standing still is no sign of being stuck: the turn was made on the spot
REACH = 48  # press Use this close; the engine reaches 64, but distances are read a little short


def wrap(a):
    return (a + np.pi) % (2 * np.pi) - np.pi


def floor_took(health, armour, armour_now):
    """Could a damaging floor have taken this much health at once? Armour, read before and after, takes a share of the blow.

    The game's rule: green armour saves a third of the damage and blue armour half, rounded down, or all the armour that is left if
    that is less. Which armour is worn does not show in the picture, so both are allowed. Unread armour is taken to have held.
    """
    if armour is None or armour_now is None:
        return any(health == took - took // share for took in FLOORS for share in (1000, 3, 2))
    return any(
        health == took - saved and armour - armour_now == saved
        for took in FLOORS
        for saved in {min(took // 3, armour), min(took // 2, armour)}
    )


class Pilot:
    def __init__(self, pose, seed=0, delay_frames=2, close_foes=False):
        self.world = World(*pose[:2])
        self.rng = np.random.default_rng(seed)
        self.delay = delay_frames
        self.t = 0
        self.goal, self.path, self.goal_kind = None, [], ""
        self.sent = []  # turn direction of the last few frames, still in flight
        self.track, self.pushed, self.keys = [], [], set()
        self.unstick = 0
        self.engaged = 0
        self.ignore_until = 0
        self.door_tries = 0
        self.spent = {}  # frames spent close to each goal without success
        self.dry = 0  # frames without a number for the ammunition: the fist is out
        self.use_until, self.use_again = -1, 0  # pressing Use on an opening door closes it, so press once and wait
        self.given_up = []
        self.start_over, self.idle = START_OVER, None  # when the next fresh start may come; since when there has been no goal
        self.lost = False  # the believed position is off the map
        self.dodging = 0  # frames spent getting a barrel out of the line of fire
        self.stuck_doors = []  # where a door did not open
        self.close_foes, self.struck_health, self.turn_round = close_foes, None, 0  # Game.close_foes; the last health it read; turning until this frame
        self.drops_seen = False  # the network reports drops in the floor
        self.struck = -SCALD_EVERY[1] - 1  # picture drawn at the last loss of health the close-enemy rule saw
        self.drawn = 0  # pictures the game has drawn, seen or not: a slow player misses some, and the game keeps its own beat
        self.health, self.armour, self.foe_seen, self.scalded = None, None, -FOE_GONE, -SCALD_EVERY[1] - 1
        self.peeked, self.looking = [], 0
        self.slime_known = False  # the route ahead is already known to cross slime
        self.turning, self.turn_rest = 0, 0  # pictures drawn while turning towards a blow, and the picture from which the next such turn may start
        self.settle, self.unchecked = (0, 0), False  # no stuck check before this picture and this frame; and none has been made since the last such turn
        self.through = None  # a door just opened: where from, which way, how far, and when to stop waiting for it

    def step(self, pose, percept, hud, frames=1):
        """One frame, the last of `frames` that the game drew since the one before. Returns the set of keys to hold."""
        self.t += 1
        self.drawn += frames
        if not (np.isfinite(pose).all() and self.world.holds(pose[:2])):
            self.lost = True
            return set()
        self.world.update(pose, percept["block"], percept["block_kind"], percept.get("block_sd"))
        if "slime" in percept:
            self.world.see_slime(pose, percept["slime"], percept["block"], percept.get("drop"))
            self.drops_seen = percept.get("drop") is not None
        for o in percept["objects"]:
            if o["cls"] == BARREL and o["depth"] < 400:
                self.world.see_barrel(self._place(pose, o))
            if o["cls"] == KEY and o["depth"] < KEY_SEEN_WITHIN:
                self.world.see_key(self._place(pose, o))
        self.world.miss_keys(pose, percept["block"])
        self.world.miss_barrels(pose, percept["block"])
        self.track = [*self.track[-60:], np.array(pose[:2])]
        if self.world.take_key(self.track[-1]):  # doors that would not open may open now
            self.stuck_doors, self.given_up, self.path = [], [], []
        self._feel(pose)
        if self.close_foes:
            self._struck(percept, hud)
        self._scalded(percept, hud)
        keys = self._fight(pose, percept, hud, frames)
        if keys is None and self.t < self.turn_round:
            keys = {LEFT}
        if keys is None:
            keys = self._travel(pose, percept)
        ahead = float(np.median(percept["block"][CENTRE]))
        if USE in keys and USE not in self.keys and ahead < 64:  # only the wall straight ahead has been tried
            self.world.pressed(self.track[-1] + (ahead + 3) * np.array([np.cos(pose[2]), np.sin(pose[2])]))
        turn = (LEFT in keys) - (RIGHT in keys)
        self.sent = (self.sent + [turn])[-self.delay :]
        self.pushed = [*self.pushed[-60:], self._push(pose[2], keys)]
        self.keys = keys
        return keys

    @staticmethod
    def _place(pose, thing):
        """Where on the map an object in the picture stands."""
        x, y, a = pose
        left = thing["depth"] * (159.5 - thing["x"]) / 160
        return np.array([x + thing["depth"] * np.cos(a) - left * np.sin(a), y + thing["depth"] * np.sin(a) + left * np.cos(a)])

    def _face(self, hud, frames):
        """Hit by an enemy out of view: the marine's face looks its way, so turn that way until it comes into view.

        The face looks aside only for an attacker, never for a floor that hurts, and for about a second a hit.
        A turn ends when an enemy comes into view, when the face looks aside no longer, or after TURN_FRAMES pictures. Without an
        enemy in view the next turn waits TURN_REST pictures, and until the stuck check in _travel has run again.
        Not in a game whose enemies only strike from close by: there _struck turns the player round, and two turns would fight.
        """
        look = hud.get("face")
        wading = self.world.slime[tuple(self.world.cell(self.track[-1]))] > 0.5  # turning on the spot there costs health: walk out first
        if self.close_foes:  # it has its own turn, in _struck
            return None
        aside = look in ("left", "right") and not wading
        if self.turning == 0 and (not aside or self.drawn < self.turn_rest or self.unchecked):
            return None
        self.turning += frames
        if not aside or self.turning > TURN_FRAMES:  # no enemy came into view: walk on, whatever the face shows, so that no run of blows holds the player
            self.turning, self.turn_rest = 0, self.drawn + TURN_REST
            self.settle, self.unchecked = (self.drawn + TURN_SETTLE, self.t + 45), True  # the check looks 45 frames back, and those must not hold the turn
            return None
        return {LEFT if look == "left" else RIGHT}

    def _barrel_in_line(self, pose, foe, health):
        """How far left of the shot at this enemy a barrel is that would hurt the player badly, or None."""
        for b in self.world.barrels:
            v = b - np.array(pose[:2])
            d = np.hypot(*v)
            damage = BLAST - max(np.abs(v).max() - 16 - DOUBT, 0)  # the engine measures along the map axes, from the edge of the player
            off = wrap(np.arctan2(v[1], v[0]) - pose[2] - np.arctan((159.5 - foe["x"]) / 160))
            if damage > max(0.4 * health, 1) and (d < 24 or abs(off) < np.arctan(30 / d)):
                return off
        return None

    @staticmethod
    def _push(heading, keys):
        ahead, left = (UP in keys) - (DOWN in keys), (STRAFE_L in keys) - (STRAFE_R in keys)
        c, s = np.cos(heading), np.sin(heading)
        return np.array([ahead * c - left * s, ahead * s + left * c])

    def _feel(self, pose):
        """Notice walls by touch: a third of a second of pushing one way without getting anywhere."""
        n = 10
        if len(self.track) <= n + self.delay or self.t % 3:
            return
        push = np.array(self.pushed[-n - self.delay : -self.delay])
        gone = self.track[-1] - self.track[-1 - n]
        for axis in (0, 1):
            p = push[:, axis]
            if np.abs(p).min() > 0.35 and (p > 0).all() | (p < 0).all() and gone[axis] * np.sign(p[0]) < 0.8 * np.abs(p).sum():
                side = np.zeros(2)
                side[axis] = np.sign(p[0])
                if self.world.touch(self.track[-1], side):
                    self.path = []
                    if self.t >= self.use_again:  # it may be a door that was not recognised
                        self.use_until, self.use_again = self.t + 3, self.t + 80

    def _turn(self, error, fine=False):
        """Hold a turn key only while the turn already on its way falls short of the target."""
        pending = sum(self.sent) * np.radians(2.05 if fine else 3.0)
        left = error - pending
        if abs(left) < np.radians(1.2 if fine else 3.5):
            return set()
        return {LEFT if left > 0 else RIGHT}

    def _fight(self, pose, percept, hud, frames=1):
        self.dry = self.dry + 1 if hud.get("ammo") is None else 0
        reach = FIST if self.dry > 10 else ENGAGE_UNITS
        foes = [o for o in percept["objects"] if o["cls"] < 5 and o["depth"] < reach]
        if not foes or self.t < self.ignore_until or hud.get("ammo") == 0:
            self.engaged = max(0, self.engaged - 2)
            return None if foes else self._face(hud, frames)
        self.turning = 0
        self.engaged += 1
        if self.engaged > 240:  # eight seconds without a result: move on, look again later
            self.engaged, self.ignore_until = 0, self.t + 150
            return None
        foe = min(foes, key=lambda o: o["depth"] * (1 + 0.02 * abs(o["x"] - 159.5)))
        error = np.arctan((159.5 - foe["x"]) / 160)
        keys = self._turn(error, fine=True)
        barrel = self._barrel_in_line(pose, foe, hud.get("health") or 100)
        self.dodging = 0 if barrel is None else self.dodging + 1
        if barrel is not None:  # step back and to the side until the shot is safe, but not for ever
            return keys | {DOWN, STRAFE_R if barrel > 0 else STRAFE_L} if self.dodging < 60 else None
        if abs(error) < max(np.radians(FIRE_DEG), 0.35 * foe["width"] / 160):
            keys |= {FIRE}
        if self.close_foes and foe["depth"] < KEEP_OFF and self.dry <= 10 and self._floor_behind(pose):  # it cannot hurt from further off; the fist has to stay close
            keys |= {DOWN}
        if foe["depth"] < 500 and self.t // 25 % 3:
            keys |= {STRAFE_L if self.t // 25 % 2 else STRAFE_R}
        return keys

    def _floor_behind(self, pose):
        """Is the floor behind the player known, so that backing away cannot take it off a ledge or into slime?"""
        back = -np.array([np.cos(pose[2]), np.sin(pose[2])])
        return all(self.world.floor(pose[:2] + back * d, self.drops_seen) for d in BEHIND)

    def _struck(self, percept, hud):
        """Health lost with no enemy in the picture: one stands beside or behind, so turn to find it.

        A damaging floor takes health too, in its own amounts and at its own beat. Turning on the spot there costs more health, so the
        second loss at that beat ends the turn the first one began, and no later one begins another.
        """
        health, before = hud.get("health"), self.struck_health
        if health is None:
            return
        self.struck_health = health
        if before is None or health >= before:
            return
        since, self.struck = self.drawn - self.struck, self.drawn
        if floor_took(before - health, self.armour, hud.get("armor")) and SCALD_EVERY[0] <= since <= SCALD_EVERY[1]:  # self.armour is still the last picture's
            self.turn_round = self.t  # the floor, not an enemy: walk on
        elif self.t >= self.turn_round and not any(o["cls"] < 5 and o["depth"] < 200 for o in percept["objects"]):
            self.turn_round = self.t + TURN_ROUND

    def _choose(self, pose):
        clusters, probes, treads, reach, route, ashore = self.world.plan(pose)
        options = []
        for kinds, name, votes, bonus in (((EXIT, SWITCH), "switch", 6, -50), ((DOOR, LOCKED), "door", 3, 10)):
            for xy in self.world.landmarks(kinds, votes, self.world.retry > self.world.t if name == "switch" else self.world.shut):
                r = reach(xy)
                if r and (name == "switch" or not self.world.been(xy)):
                    options.append((r[0] + bonus, name, xy, r[1]))
        for xy, sightings, _ in self.world.keys:
            r = reach(xy, within=2)
            if r and sightings >= KEY_SIGHTINGS:
                wet = max(self.world.slime[tuple(self.world.cell(xy))], self.world.slime[tuple(r[1])]) > 0.5
                options.append((r[0] - 200 + DROWN * wet, "key", xy, r[1]))
        for d, size, cell in clusters:
            options.append((d - min(size, 12), "explore", self.world.centre(cell), cell))
        for d, xy, cell in treads:
            options.append((d + 120, "tread", xy, cell))
        for d, xy, cell in probes:
            options.append((d + 150, "probe", xy, cell))
        self.given_up = [(g, t) for g, t in self.given_up if self.t - t < 1800]  # worth another look after a minute
        options = [
            (c + 400 * sum(np.hypot(*(xy - g)) < 48 for g, _ in self.given_up), n, xy, cell) for c, n, xy, cell in options
        ]
        if not options:
            self.idle = self.drawn if self.idle is None else self.idle
            if self.drawn >= self.start_over and self.drawn - self.idle >= NO_GOAL:  # a door may have been shut by chance, or opened since by a switch
                self.start_over, self.idle = self.drawn + START_OVER, None
                self.world.start_over()
                self.stuck_doors, self.given_up, self.spent, self.door_tries = [], [], {}, 0
            options = [(d, "ashore", xy, cell) for d, xy, cell in ashore]  # nothing to go for is no reason to stand in slime; it is still no goal
            if not options:
                self.goal, self.path = None, []
                return
        else:
            self.idle = None
        if self.goal is not None:  # stay with the current choice unless another is clearly better
            options = [(c - (25 if np.hypot(*(xy - self.goal)) < 80 else 0), n, xy, cell) for c, n, xy, cell in options]
        _, self.goal_kind, self.goal, cell = min(options, key=lambda o: o[0])
        self.path = route(cell)

    def _stay(self, limit):
        """Count one more frame at this goal. True once there have been more than `limit`; then the count starts again."""
        at = (self.goal_kind, *(int(v) for v in self.world.cell(self.goal) // 3))
        self.spent[at] = self.spent.get(at, 0) + 1
        if self.spent[at] <= limit:
            return False
        del self.spent[at]
        return True

    def _scalded(self, percept, hud):
        """Health lost in the steps a damaging floor takes, with nothing in sight to blame: the player may stand in slime it did not see.

        A shot from an enemy out of view takes the same amounts. So a second sign is asked for: slime seen close by, or the loss
        before this one coming at the beat a damaging floor keeps.
        """
        if any(o["cls"] in FOES for o in percept["objects"]):
            self.foe_seen = self.t
        health, before, armour = hud.get("health"), self.health, self.armour
        self.armour = hud.get("armor")
        if health is None:
            return
        self.health = health
        self.world.health(health)
        if before is not None and floor_took(before - health, armour, self.armour) and self.t - self.foe_seen > FOE_GONE:
            since, self.scalded = self.drawn - self.scalded, self.drawn
            if SCALD_EVERY[0] <= since <= SCALD_EVERY[1] or self.world.slime_near(self.track[-1]):
                self.world.wet(self.track[-1])

    def _peek(self, xy, percept, error):
        """Is the route about to go over a drop not yet looked down? Then creep to its edge, where the floor below comes into view.

        At the edge the player stands and looks; slime seen there goes on the map and the route changes. Seeing none, it goes on.
        """
        fall, wet = self.world.fall, self.world.slime
        if fall[tuple(self.world.cell(xy))] > 0.5:
            return ""
        ahead = self.path[:SLIME_CHECKED]
        cells = tuple(self.world.cell(np.reshape(ahead, (-1, 2))).T)
        over = next((ahead[i] for i in np.flatnonzero((fall[cells] > 0.5) & (wet[cells] <= 0.5))), None)
        if over is None or np.hypot(*(over - xy)) > PEEK_FROM or any(np.hypot(*(over - q)) < PEEKED_APART for q in self.peeked):
            self.looking = 0
            return ""
        edge = percept["drop"][CENTRE] if "drop" in percept else np.zeros(1)
        edge = float(np.median(edge[edge > 0])) if (edge > 0).any() else np.hypot(*(over - xy)) - CELL
        if edge > PEEK_AT or abs(error) > np.radians(12):
            return "creep"
        self.looking += 1
        if self.looking > PEEK_FRAMES:
            self.peeked, self.looking = (self.peeked + [over])[-MAX_PEEKED:], 0
        return "stand"

    def _slime_ahead(self, xy):
        """Has slime come into view on the next stretch of the route, while the player still stands dry? Then the route is stale."""
        wet = self.world.slime
        if wet[tuple(self.world.cell(xy))] > 0.5:
            return False
        near = [p for p in self.path[:SLIME_CHECKED] if np.hypot(*(p - xy)) < 200]
        found = bool((wet[tuple(self.world.cell(np.reshape(near, (-1, 2))).T)] > 0.5).any())
        fresh, self.slime_known = found and not self.slime_known, found
        return fresh

    def _enter(self, xy, heading, ahead):
        """Having pressed Use on a door, plan to walk straight through it."""
        square = np.round(heading / (np.pi / 2)) * np.pi / 2
        way = square if abs(wrap(heading - square)) < np.radians(25) else heading
        way = np.array([np.cos(way), np.sin(way)])
        ahead_of = np.array(self.path).reshape(-1, 2) - xy
        beyond = (ahead_of @ way > ahead + 8) & (np.hypot(*(ahead_of - np.outer(ahead_of @ way, way)).T) < 40)
        if self.goal_kind != "door" and not beyond[:12].any():
            return  # the route does not lead through it
        if self.goal_kind == "door" and self.goal is not None:  # line up with the middle of the door
            off = self.goal - xy
            off = off - (off @ way) * way
            if np.hypot(*off) < 40:
                xy = xy + off
        self.through = (xy, way, ahead + 64, self.t + 75, self.t + 240)

    def _go_through(self, pose, percept, ahead):
        """Keys for walking through a door that was just opened, or None when that is over."""
        start, way, far, opened_by, end = self.through
        xy, heading = np.array(pose[:2]), pose[2]
        gone = (xy - start) @ way
        if gone > far - 16 or self.t > end or (self.t > opened_by and ahead < 48 and gone < far - 64):
            if gone < far - 64:  # never got as far as the face of the door
                door = start + (far - 60) * way
                self.stuck_doors = [*self.stuck_doors[-30:], door]
                if sum(np.hypot(*(door - q)) < 48 for q in self.stuck_doors) > 1:  # twice is enough
                    self.world.mark(self.world.shut, door, radius=4)
            elif gone > far - 16:  # the posts of this doorway look like doors too
                self.world.mark(self.world.used, start + (far - 60) * way, radius=4)
            self.through, self.path = None, []
            return None
        error = wrap(np.arctan2(*(start + (far + 32) * way - xy)[::-1]) - heading)
        keys = self._turn(error) | ({USE} if self.t <= self.use_until else set())
        if ahead > 40 and abs(error) < np.radians(30):
            keys |= {UP}
        return keys | self._sidestep(percept)

    @staticmethod
    def _sidestep(percept):
        near = percept["block"] / np.cos(OFF)
        if near[:24].min() < 26 and near[-24:].min() > 40:
            return {STRAFE_R}
        if near[-24:].min() < 26 and near[:24].min() > 40:
            return {STRAFE_L}
        return set()

    def _use(self, kind, pose, ahead):
        if self.t < self.use_again:
            return
        if kind in (DOOR, LOCKED) or self.goal_kind == "door":
            self._enter(np.array(pose[:2]), pose[2], ahead)
        self.use_until, self.use_again = self.t + 3, self.t + (80 if kind in (DOOR, LOCKED) else 25)
        self.door_tries += 1
        if self.door_tries > 6 and self.goal is not None:
            self.given_up, self.door_tries = (self.given_up + [(self.goal, self.t)])[-12:], 0

    def _travel(self, pose, percept):
        xy, heading = np.array(pose[:2]), pose[2]
        if self.unstick > 0:
            self.unstick -= 1
            return self.unstick_keys
        ahead = float(np.median(percept["block"][CENTRE]))
        if self.through:
            keys = self._go_through(pose, percept, ahead)
            if keys is not None:
                return keys
        if self.t % 10 == 1 or not self.path and (self.goal is not None or self.t % 5 == 0) or self._slime_ahead(xy):
            self._choose(pose)
        # A turn to a blow that found nothing was made on the spot, and that is not being stuck. The check is put off, then made at once, so a wall is
        # pressed for no more than TURN_SETTLE pictures after the turn when no picture is missed.
        check = (self.t % 45 == 0 or self.unchecked) and self.drawn >= self.settle[0] and self.t >= self.settle[1]
        self.unchecked = self.unchecked and not check
        if check and len(self.track) > 50 and np.hypot(*(self.track[-1] - np.array(self.track[-45]))) < 12:
            self.unstick = int(self.rng.integers(8, 20))
            self.unstick_keys = set(
                [(DOWN, LEFT), (DOWN, RIGHT), (UP, STRAFE_L), (UP, STRAFE_R), (STRAFE_L, LEFT), (STRAFE_R, RIGHT)][self.rng.integers(6)]
            )
            c = self.world.cell(xy + 24 * np.array([np.cos(heading), np.sin(heading)]))  # never at the edge of the grid
            self.world.penalty[c[0] - 1 : c[0] + 2, c[1] - 1 : c[1] + 2] += 8
            if self.goal is not None:
                self.given_up = (self.given_up + [(self.goal, self.t)])[-12:]
        if self.goal is None or not self.path:
            return {LEFT}
        keys = set()
        kind = np.bincount(percept["block_kind"][CENTRE], minlength=6).argmax()
        # Follow the path a little way ahead of the player.
        d = np.hypot(*(np.array(self.path) - xy).T)
        i = int(d.argmin())
        wading = self.world.slime[tuple(self.world.cell(xy))] > 0.5  # no time to lose: the floor takes health
        brink = self.world.brink(xy, not wading)  # beside slime or a drop: keep to the route, and do not run. In slime only a drop counts
        while i < len(self.path) - 1 and d[i] < (24 if brink else 56):
            i += 1
        aim = self.path[i]
        remaining = np.hypot(*(self.goal - xy))
        if self.goal_kind in ("switch", "door") and remaining < 90:
            aim = self.goal
            if self.goal_kind == "door":
                if ahead < REACH:
                    self._use(kind, pose, ahead)
                if self._stay(240):  # eight seconds and still shut: only a wall, or locked
                    self.world.mark(self.world.shut, self.goal, radius=2)
                    self.path = []
        if self.goal_kind == "probe" and remaining < 72 or self.goal_kind == "key" and remaining < 90:
            aim = self.goal
        if self.goal_kind == "key" and remaining < 90 and self._stay(KEY_WAIT):
            self.world.forget_key(self.goal)
            self.stuck_doors, self.given_up, self.path = [], [], []
            return set()
        error = wrap(np.arctan2(*(aim - xy)[::-1]) - heading)
        if self.goal_kind in ("switch", "probe") and remaining < 100:
            waited = self._stay(120)
            if ahead < REACH and abs(error) < np.radians(15) and self.t >= self.use_again:
                self.use_until, self.use_again = self.t + 3, self.t + 15
                self.path = []
            elif waited and self.goal_kind == "switch":  # cannot get in front of it from here
                self.world.missed(self.goal, xy)
                self.path = []
            elif waited:
                self.world.pressed(self.goal)
                self.path = []
        spot = self.world.cell(xy + ahead * np.array([np.cos(heading), np.sin(heading)]))
        if kind in (DOOR, LOCKED) and ahead < 64 and self.world.shut[tuple(spot)]:
            kind = OFF_LIMITS
        if kind in (DOOR, LOCKED) and ahead < REACH:
            self._use(kind, pose, ahead)
        if self.t <= self.use_until:
            keys |= {USE}
        keys |= self._turn(error)
        peek = self._peek(xy, percept, error)
        if peek:
            return keys | {UP} if peek == "creep" and self.t % CREEP == 0 and abs(error) < np.radians(12) else keys
        if kind in (DOOR, LOCKED) and ahead < REACH and abs(error) < np.radians(30):
            return keys  # stand still and let the door open
        if abs(error) < np.radians(15 if brink else 35) and (ahead > 30 or abs(error) > np.radians(12)):
            keys |= {UP}
            if abs(error) < np.radians(15) and ahead > 200 and not brink:
                keys |= {SHIFT}
        return keys if brink else keys | self._sidestep(percept)


__all__ = ["Pilot", "CELL"]
