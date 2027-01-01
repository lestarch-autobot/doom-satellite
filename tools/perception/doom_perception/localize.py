"""Where the player is, from the keys we sent and the pictures we got back.

The engine moves the player by exact rules, one tic per picture, so the only things unknown each frame are small: whether
the newest key change had arrived, and whether the player bumped into something. A small bank of Kalman filters carries the likely
answers. Each new picture is lined up against the previous one to weigh and correct them.
Turns come in whole steps of 1.76 degrees, so the heading of the right filter is exact.
"""

from collections import deque
from dataclasses import dataclass, field, replace

import numpy as np
from scipy import ndimage

from .align import fit
from .env import DOWN, LEFT, RIGHT, SHIFT, STRAFE_L, STRAFE_R, UP, key_events
from .labels import COLUMN_X

TURN = 2 * np.pi * 320 / 65536
STEPS = 65536 / 320  # turn steps in a full circle
FRICTION = 0xE800 / 65536
THRUST = 2048 / 65536
FOCAL = 160.0
SLOW_TURN_TICS = 6
COLS = np.arange(4, 317, 4)
TAN = (159.5 - COLS) / FOCAL
ROWS = np.array([44, 52, 60, 66, 72, 78, 84, 90, 96, 102, 108])
UP_ROW = (84.0 - ROWS)[:, None]
LOG_WRONG_STEP = -12.0
LOG_SURE = 2.0  # how far ahead the best heading must be before its picture goes on the map
LATEST = 6  # most frames between sending a key change and the picture that shows it
LATE_KEPT = 0.97  # share of the record of such delays kept with each new one, so that it follows the link
LATE_RARE, LATE_EDGE = 0.05, 0.85  # delays rarer than this are not followed, unless nearly all are as long, or as short, as any followed
WIGGLE = 100  # pictures spent on turning to and fro at the start, to measure the delay
MAX_PLACES = 800  # remembered pictures, 0.65 MB each
LOG_BUMP_NEAR, LOG_BUMP_FAR = -6.0, -12.0
LOG_THROUGH_WALL = -8.0
MAP_SHARE = 100.0
LOOK_BACK = 3  # frames between comparisons with remembered pictures
LOG_STRANGE = 30.0  # a remembered picture that fits worse than this says nothing: something in the scene changed
LOG_FREED = -3.0  # undoing an earlier bump that never happened
LOG_SLIDE_HIT, LOG_SLIDE_CLEAR, LOG_SLIDE_FAR = -0.7, -6.0, -5.0
SHARE = 4.0
COMPASS_FLOOR = np.radians(0.5)
COMPASS_SHARE = 2.0  # successive readings share errors
FINE = 0.2  # motions closer than this share a score
LOG_LEAVE_WALL = -4.0  # still pushing into the wall we were rubbing, yet passing through
PLAYER_HALF_WIDTH = 16.0
RISE = 2.0  # eye height change per frame: walking bob and stairs
NOISE_FREE, NOISE_BUMP = 0.15, 5.0  # map units per frame
PUSHED = 1.0  # map units per frame a blow may add to the speed the keys give
TIMING = 0.45  # tics of doubt about when a key press or release took effect
NOISE_SPEED = 1e-6  # the keys fix the speed exactly unless something was hit
LOG_FALL, LOG_FALLING, LOG_LAND = -4.0, -0.3, -1.4  # stepping off a ledge, still in the air, back on the ground
FALL_SPEED = 4.0  # slower than this, falls are not worth considering


def rotation(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s], [s, c]])


def wiggle(n):
    """Keys for the first pictures of a level, and None after them. Standing still, the delay between keys and pictures is plain to see."""
    if n >= WIGGLE:
        return None
    return {LEFT if n // 10 % 2 else RIGHT} if n % 10 < 4 and n < WIGGLE - 10 else set()


class WallMap:
    """Signed distance to the nearest seen wall, on an 8-unit grid built from obstacle scans."""

    CELL, N, REACH = 8.0, 1400, 40.0
    TANGENT = (159.5 - COLUMN_X) / FOCAL

    def __init__(self, centre):
        self.origin = np.asarray(centre) - self.N * self.CELL / 2
        self.dist = np.zeros((self.N, self.N), np.float32)
        self.weight = np.zeros((self.N, self.N), np.float32)

    def look(self, pts):
        """Distance, its gradient, and whether the map knows anything, at each point."""
        g = (pts - self.origin) / self.CELL - 0.5
        i = np.floor(g).astype(int)
        ok = np.all((i > 0) & (i < self.N - 2), axis=1)
        x, y = np.where(ok[:, None], i, 1).T
        u, v = (g - i).T
        d, w = self.dist, self.weight
        a, b, c, e = d[x, y], d[x + 1, y], d[x, y + 1], d[x + 1, y + 1]
        ok &= np.minimum.reduce([w[x, y], w[x + 1, y], w[x, y + 1], w[x + 1, y + 1]]) > 0.5
        value = (a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + e * u) * v
        grad = np.stack([(b - a) * (1 - v) + (e - c) * v, (c - a) * (1 - u) + (e - b) * u], 1) / self.CELL
        return value, grad, ok

    def add(self, p, heading, z, sd):
        """Blend one scan in. Far and uncertain walls count for little, so a close look later replaces them."""
        local = np.stack([z, z * self.TANGENT], 1)
        r = np.linalg.norm(local, axis=1)
        u = local @ rotation(heading).T / r[:, None]
        t = np.arange(-self.REACH, self.REACH + 1, self.CELL / 2)
        n = np.arange(len(z))
        q = local[np.minimum(n + 2, len(z) - 1)] - local[np.maximum(n - 2, 0)]
        facing = np.clip(np.abs(q[:, 0] * local[:, 1] - q[:, 1] * local[:, 0]) / (np.linalg.norm(q, axis=1) * r + 1e-6), 0.15, 1)
        pts = p + u[:, None] * (r[:, None] + t)[..., None]
        value = np.broadcast_to(-t * facing[:, None], pts.shape[:2])
        w = np.broadcast_to((1 / (1 + (z * sd / 6) ** 2))[:, None], value.shape)
        g = np.floor((pts - self.origin) / self.CELL).astype(int)
        ok = np.all((g >= 0) & (g < self.N), axis=2) & (r[:, None] < 900)
        cells, inv = np.unique(g[..., 0][ok] * self.N + g[..., 1][ok], return_inverse=True)
        sw, sv = np.bincount(inv, w[ok]), np.bincount(inv, (w * value)[ok])
        d, W = self.dist.reshape(-1), self.weight.reshape(-1)
        d[cells] = (d[cells] * W[cells] + sv) / (W[cells] + sw + 1e-9)
        W[cells] = np.minimum(W[cells] + sw, 40)


@dataclass
class Guess:
    p: np.ndarray
    v: np.ndarray
    h: int
    P: np.ndarray
    used: int = -1  # index of the newest key state that has reached the engine
    down: frozenset = frozenset()  # keys the engine considers down
    queue: tuple = ()  # key events it has received but not read
    turning: int = 0  # tics the turn key has been down
    free: np.ndarray = field(default_factory=lambda: np.zeros(2))  # speed from the keys alone, as if nothing had ever been hit
    walls: tuple = ()  # walls being rubbed, as (map axis, direction)
    push: np.ndarray = field(default_factory=lambda: np.zeros(2))  # thrust on the last tic
    air: bool = False  # off the ground: the engine applies neither thrust nor friction
    score: float = 0.0
    lag: tuple = (0, 0)  # how late the newest key change was, and the frame it took effect on
    held: bool = False  # the picture's motion was cut back to what a player can do


class Localizer:
    def __init__(self, pose, pal, beam=8, use_map=True):
        self.lum = (np.asarray(pal, np.float32) @ np.array([0.3, 0.59, 0.11], np.float32)).astype(np.float32)
        self.a0 = float(pose[2])
        self.bank = [Guess(np.array(pose[:2], float), np.zeros(2), 0, np.eye(4) * 1e-2)]
        self.keys = deque(maxlen=24)  # number, frame it was sent on, keys
        self.late, self.counted = np.full(LATEST, 1 / LATEST), None
        self.count = 0  # key states sent so far
        self.prev = None
        self.beam = beam
        self.map = WallMap(pose[:2]) if use_map else None
        self.frame = self.tic = 0  # pictures used, and pictures drawn
        self.places = []  # remembered pictures: position, heading step, picture, frame number
        self.solid = deque(maxlen=45)  # obstacle points seen in the last few seconds, in map coordinates

    @property
    def pose(self):
        g = self.bank[0]
        return np.array([*g.p, self.a0 + g.h * TURN])

    @property
    def delay(self):
        """Frames from sending a key to the first picture that shows it, as a rule."""
        return round(float(self.late @ np.arange(1, LATEST + 1) / self.late.sum()) + 0.5)

    def sent(self, keys, after=0):
        if self.keys and self.keys[-1][1] > self.tic:  # the game stood still while no pictures came
            self.keys[-1] = (self.keys[-1][0], self.tic, self.keys[-1][2])
        self.keys.append((self.count, self.tic + after, frozenset(keys)))
        self.count += 1

    def released(self, after):
        """Every key was let go this many frames after the last picture, because no more arrived."""
        if self.keys and self.keys[-1][2]:
            self.sent((), after)

    # The engine's movement rules --------------------------------------------------------------------------------------
    def _tics(self, g, arrivals, n, air=False):
        """Run n tics of the engine's player movement, ending in the air or on the ground, with key events arriving as (tic, event)."""
        moved, v, free, h, age, down, queue = np.zeros(2), g.v, g.free, g.h, g.turning, set(g.down), list(g.queue)
        for tic in range(n):
            queue += [event for at, event in arrivals if at == tic]
            while queue:  # each tic reads key events up to and including one release
                pressed, k = queue.pop(0)
                (down.add if pressed else down.discard)(k)
                if not pressed:
                    break
            run = SHIFT in down
            forward = ((UP in down) - (DOWN in down)) * (50 if run else 25) * THRUST
            left = ((STRAFE_L in down) - (STRAFE_R in down)) * (40 if run else 24) * THRUST
            age = age + 1 if (LEFT in down or RIGHT in down) else 0
            h += ((LEFT in down) - (RIGHT in down)) * (1 if age < SLOW_TURN_TICS else 4 if run else 2)
            a = self.a0 + h * TURN
            c, s = np.cos(a), np.sin(a)
            push = np.array([forward * c - left * s, forward * s + left * c]) * (not g.air)
            f = 1.0 if air else FRICTION
            v, free = v + push, (free + push) * f
            moved = moved + v
            v = v * f
        return moved, dict(push=push, air=air, v=v, free=free, h=h, turning=age, down=frozenset(down), queue=tuple(queue))

    def _delays(self):
        """How likely each delay is, zero for those not worth following."""
        share = self.late / self.late.sum()
        if self.frame < WIGGLE:
            return np.maximum(share, 0.01)
        kept = np.flatnonzero(share >= LATE_RARE)
        out = np.where(share >= LATE_RARE, share, 0)
        for end, beyond in ((kept[0], kept[0] - 1), (kept[-1], kept[-1] + 1)):
            if share[end] > LATE_EDGE and 0 <= beyond < LATEST:
                out[beyond] = LATE_RARE
        return out

    def _expand(self, g, frames=1):
        """Everything the engine might have done since the last picture, with how likely each is."""
        began, seen = self.tic - frames, {}
        share = self._delays()
        for late in np.flatnonzero(share) + 1:
            arrivals, i, before, lag = [], g.used, frozenset(), g.lag
            for j, sent, keys in self.keys:
                if j > g.used:
                    if sent + late > self.tic:
                        break
                    at = max(sent + late - began - 1, 0)
                    events = key_events(before, keys)
                    arrivals += [(at, e) for e in events]
                    if events:
                        lag = (began + 1 + at - sent, began + 1 + at)
                    i = j
                before = keys
            lp, arrivals = np.log(share[late - 1]), tuple(arrivals)
            if arrivals in seen:
                seen[arrivals][1] = np.logaddexp(seen[arrivals][1], lp)
            else:
                seen[arrivals] = [i, lp, lag]
        total = np.logaddexp.reduce([lp for _, lp, _ in seen.values()])
        for arrivals, (i, lp, lag) in seen.items():
            lp -= total
            for air, prior in ((False, LOG_LAND), (True, LOG_FALLING)) if g.air else ((False, 0.0), (True, LOG_FALL)):
                moved, fields = self._tics(g, arrivals, frames, air)
                if air and not g.air and np.hypot(*moved) < FALL_SPEED:
                    continue
                yield moved, frames, dict(fields, used=i, lag=lag), lp + prior

    # Picture against previous picture -----------------------------------------------------------------------------------
    def _align(self, img, depth, ref, turn, move, hold=False, slack=6.0):
        """Fit the motion (forward, left) and the change in eye height for a given turn. Returns motion, information and mismatch. With `hold` only the height is fitted."""
        z = depth
        lat = z * TAN
        c, s = np.cos(turn), np.sin(turn)
        fz, fl = c * z - s * lat, s * z + c * lat
        up = UP_ROW * z[None] / FOCAL
        here = img[ROWS][:, COLS]
        prior = np.diag([1e6, 1e6, 1 / RISE**2] if hold else [1 / slack**2, 1 / slack**2, 1 / RISE**2])
        m, H, cost, enough = fit(here, fz, fl, up, *ref, FOCAL, SHARE, prior, np.array([*move, 0.0]), 3 if hold else 4)
        if not enough:
            return move, np.zeros((2, 2)), 40.0
        flat = H[:2, :2] - np.outer(H[:2, 2], H[2, :2]) / (H[2, 2] + prior[2, 2])  # what is known about the motion, whatever the height did
        return m[:2], flat, float(cost)

    def update(self, frame, percept, frames=1):
        """Use the newest picture, `frames` after the last one. Returns the pose estimate for the moment it was drawn."""
        img = self._contrast(frame)
        depth = np.interp(COLS, COLUMN_X, np.clip(percept["wall"], 8, 4000)).astype(np.float32)
        # Obstacles, not whatever is at eye height, go on the map: eye height changes on every stair.
        z = np.clip(percept["block"], 8, 4000)
        sd = np.clip(percept.get("block_sd", np.full(len(z), 0.03)), 0.02, 0.5)
        self.frame += 1
        self.tic += frames
        if self.prev is None:
            self._remember(img)
            if self.map:
                self.map.add(self.bank[0].p, self.a0, z, sd)
            return self.pose
        near = min([float(z.min()), *(o["depth"] for o in percept.get("objects", ()))]) < 70  # monsters and barrels block the way too
        walls = np.clip(percept["wall"], 8, 4000)
        walls = np.stack([walls, walls * WallMap.TANGENT], 1)  # where the picture shows walls, from the player
        fits, new = {}, []
        solid = np.concatenate(self.solid) if self.solid else np.zeros((0, 2))
        solid = self._still_there(solid[np.abs(solid - self.bank[0].p).max(1) < 60], z)
        top = self.bank[0]
        freed = [replace(top, v=top.free, score=top.score + LOG_FREED)] if np.abs(top.free - top.v).max() > 0.7 else []
        for g in self.bank + freed:
            R = rotation(self.a0 + g.h * TURN)
            for moved, n, fields, lp in self._expand(g, frames):
                held = tuple((a, d) for a, d in g.walls if moved[a] * d > 0)
                if held:  # rubbing is exact too: nothing into the wall, everything along it
                    keep = np.ones(2)
                    keep[[a for a, _ in held]] = 0
                    self._slide(new, fits, g, R, img, depth, moved, keep, fields, g.score + lp, held)
                    lp += LOG_LEAVE_WALL
                h, local = fields["h"], R.T @ moved
                key = (h - g.h, *np.round(local / 3).astype(int))
                if key not in fits:
                    fits[key] = self._align(img, depth, self.prev, (h - g.h) * TURN, local)
                m, H, cost = fits[key]
                first = self._exact(fits, img, depth, h - g.h, local)
                score = g.score + lp
                hit = self._touches(solid, g.p, moved)
                bumped = self._fuse(g, R, moved, n, fields, score + (LOG_THROUGH_WALL if hit else 0), score, m, H, cost, first, near or hit, walls)
                if bumped[-1].held:  # the picture asked for more than that: score the motion kept, not the one it asked for
                    kept = self._exact(fits, img, depth, h - g.h, R.T @ (bumped[-1].p - g.p))
                    bumped[-1] = replace(bumped[-1], score=bumped[-1].score + cost - kept, held=False)
                new += bumped
                if fields["air"] or np.abs(moved).max() < 0.5:
                    continue
                for keep in (np.array([1.0, 0.0]), np.array([0.0, 1.0])):  # most walls run along the map axes: one direction stops
                    axis = int(keep[0])
                    wall = (axis, float(np.sign(moved[axis])))
                    if wall in held or abs(moved[axis]) < 0.1:
                        continue
                    prior = LOG_SLIDE_HIT if hit and not self._touches(solid, g.p, moved * keep) else LOG_SLIDE_CLEAR if near or hit else LOG_SLIDE_FAR
                    self._slide(new, fits, g, R, img, depth, moved, keep, fields, score + prior, (wall,))
                    if held:  # into a corner
                        self._slide(new, fits, g, R, img, depth, moved, np.zeros(2), fields, score + prior - LOG_LEAVE_WALL, (*held, wall))
        self.bank = self._prune(new)
        top = self.bank[0]  # a wrong turn step shows up as a view that sits askew, so keep both neighbours in play
        askew = [replace(top, h=top.h + k, score=top.score + LOG_WRONG_STEP) for k in (-1, 1)]
        if self.frame % LOOK_BACK == 0:
            for place in self._familiar(top):
                self.bank = self._prune([self._revisit(g, place, img, depth) for g in self.bank + askew])
                askew = []
        if self.map:
            if "square" in percept:
                self.bank = [self._compass(g, percept["square"], percept["square_sd"]) for g in self.bank]
                askew = [self._compass(g, percept["square"], percept["square_sd"]) for g in askew]
            self.bank = self._prune([self._match_walls(g, z, sd) for g in self.bank + askew])
            g = self.bank[0]
            if self.frame % 2 == 0 and all(o.h == g.h or o.score < -LOG_SURE for o in self.bank):
                self.map.add(g.p, self.a0 + g.h * TURN, z, sd)
        g = self.bank[0]
        if self.frame % LOOK_BACK == 0 and all(o.h == g.h or o.score < -LOG_SURE for o in self.bank) and not any(
            np.hypot(*(p - g.p)) < 40 and abs((h - g.h + STEPS / 2) % STEPS - STEPS / 2) < 10 for p, h, _, _ in self.places
        ):
            gy, gx = np.gradient(img)
            if len(self.places) == MAX_PLACES:
                del self.places[int(np.argmax([np.hypot(*(p - g.p)) for p, *_ in self.places]))]
            self.places.append((g.p, g.h, (img, gx, gy), self.frame))
        close = z < 90
        g = self.bank[0]
        if g.lag[0] and g.lag[1] <= self.tic - 4 and g.lag != self.counted:  # the pictures since then have settled how late that change was
            self.late *= LATE_KEPT
            self.late[min(g.lag[0], LATEST) - 1] += 1
            self.counted = g.lag
        self.solid.append(g.p + np.stack([z, z * WallMap.TANGENT], 1)[close] @ rotation(self.a0 + g.h * TURN).T)
        self._remember(img)
        return self.pose

    def _exact(self, fits, img, depth, turn, local):
        """Mismatch of one exact motion. Guesses often differ by only a tic of thrust, so they must not share a score."""
        key = (turn, "exact", *np.round(local / FINE).astype(int))
        if key not in fits:
            fits[key] = self._align(img, depth, self.prev, turn * TURN, local, hold=True)[2]
        return fits[key]

    @staticmethod
    def _timing(g, fields):
        """Starting or stopping one tic early or late moves the player for good, by one tic at full speed."""
        slip = TIMING * (fields["push"] - g.push) / (1 - FRICTION)
        return np.outer(slip, slip)

    def _slide(self, new, fits, g, R, img, depth, moved, keep, fields, score, walls):
        """Add the outcome where walls along the map axes stopped part of the move."""
        slid = moved * keep
        cost = self._exact(fits, img, depth, fields["h"] - g.h, R.T @ slid)
        fresh = 1.0 if set(walls) - set(g.walls) else 0.0  # the move that meets the wall may cover part of the gap first
        lost = fresh * (moved * (1 - keep)) ** 2
        P = g.P + np.diag([*(0.05**2 + 0.1 * lost), 1e-3, 1e-3])
        P[:2, :2] += self._timing(g, fields) * np.outer(keep, keep)
        new.append(replace(g, p=g.p + slid, P=P, score=score - cost, **dict(fields, v=fields["v"] * keep, walls=walls)))

    def _familiar(self, g):
        """Remembered pictures taken near here, looking the same way: the oldest, which has drifted least, and the nearest."""
        near = []
        for place in self.places:
            away, turn = np.hypot(*(place[0] - g.p)), abs((place[1] - g.h + STEPS / 2) % STEPS - STEPS / 2)
            if away < 120 and turn < 17 and self.frame - place[3] > 5:
                near.append((away + 4 * turn, place))
        if not near:
            return []
        near.sort(key=lambda q: q[0])
        oldest = min((q for q in near if q[0] < 100), key=lambda q: q[1][3], default=near[0])[1]
        return [oldest] if oldest is near[0][1] else [oldest, near[0][1]]

    def _revisit(self, g, place, img, depth):
        """Correct a guess by lining the picture up with one remembered from nearby."""
        p, h, ref, _ = place
        R = rotation(self.a0 + h * TURN)
        m, H, cost = self._align(img, depth, ref, (g.h - h) * TURN, R.T @ (g.p - p), slack=15.0)
        if cost >= LOG_STRANGE:
            return replace(g, score=g.score - LOG_STRANGE)
        noise = (1.0 + 0.08 * np.hypot(*m)) ** 2  # wall distance errors scale with how far apart the two views are
        cov = R @ np.linalg.inv(H + 1e-3 * np.eye(2)) @ R.T + noise * np.eye(2)
        gap = p + R @ m - g.p
        S = g.P[:2, :2] + cov
        K = g.P[:, :2] @ np.linalg.inv(S)
        d = K @ gap
        return replace(g, p=g.p + d[:2], v=g.v + d[2:], P=g.P - K @ g.P[:2], score=g.score - cost - 0.5 * gap @ np.linalg.solve(S, gap))

    def _contrast(self, frame):
        """Local contrast rather than brightness, so muzzle flashes and flickering lights change little."""
        q = 70 * np.log(ndimage.uniform_filter(self.lum[frame[:168]], 3) + 8)
        return q - ndimage.uniform_filter(q, 31)

    def _still_there(self, solid, z):
        """Drop remembered obstacles that the current picture looks straight through, such as a door that has opened."""
        g = self.bank[0]
        rel = (solid - g.p) @ rotation(self.a0 + g.h * TURN)
        ahead = np.maximum(rel[:, 0], 1.0)
        column = (159.5 - FOCAL * rel[:, 1] / ahead - COLUMN_X[0]) / 4
        inside = (rel[:, 0] > 8) & (column > 1) & (column < len(z) - 2)
        i = np.clip(np.round(column).astype(int), 1, len(z) - 2)
        beyond = np.minimum(np.minimum(z[i - 1], z[i]), z[i + 1])
        return solid[~(inside & (beyond > ahead * 1.1 + 16))]

    @staticmethod
    def _touches(solid, p, moved):
        """Would the player's box, after this move, cover an obstacle it was clear of before?"""
        if len(solid) == 0:
            return False
        after = np.abs(solid - p - moved).max(1)
        before = np.abs(solid - p).max(1)
        return int(((after < PLAYER_HALF_WIDTH - 3.0) & (after < before - 0.3)).sum()) >= 2

    def _remember(self, img):
        gy, gx = np.gradient(img)
        self.prev = (img, gx, gy)

    @staticmethod
    def _fuse(g, R, moved, n, fields, free_score, score, m, H, cost, first, near, walls):
        """Two outcomes: the player moved exactly as the rules say, or something got in the way and the picture has to tell."""
        f = 1.0 if fields["air"] else FRICTION**n
        F = np.block([[np.eye(2), n * np.eye(2)], [np.zeros((2, 2)), f * np.eye(2)]])
        P = F @ g.P @ F.T + np.diag([NOISE_FREE**2] * 2 + [NOISE_SPEED] * 2)
        P[:2, :2] += Localizer._timing(g, fields)
        out = [Guess(p=g.p + moved, P=P, score=free_score - first, **fields)]
        if fields["air"]:
            return out
        # Prior for a bump: anywhere between standing still and the full step.
        S = np.outer(moved, moved) * 0.35 + NOISE_BUMP**2 * np.eye(2)
        info = R @ H @ R.T
        cov = np.linalg.inv(info + np.linalg.inv(S))
        d = cov @ (info @ (R @ m) + np.linalg.solve(S, 0.7 * moved))
        # A door that opens in the player's face looks like a run forward. Faster than its keys make it, a player goes only
        # where the picture shows room: down stairs it is in the air and keeps its speed, which the rules above do not know.
        far, reach = np.hypot(*d), (np.hypot(*fields["free"]) / f + PUSHED) * n  # on the keys' speed, so that no push builds on the last
        if far > reach:
            ahead = walls @ (R.T @ d / far)
            in_the_way = (ahead > 0) & (np.abs(walls @ (R.T @ np.array([-d[1], d[0]]) / far)) < PLAYER_HALF_WIDTH)
            reach = max(reach, ahead[in_the_way].min(initial=np.inf) - PLAYER_HALF_WIDTH)
        held = far > reach
        if held:
            d = d * reach / far
        P = g.P.copy()
        P[:2, 2:] = P[2:, :2] = 0
        P[:2, :2] += cov + Localizer._timing(g, fields)
        P[2:, 2:] = cov * (f / n) ** 2 + 0.5 * np.eye(2)
        gap = d - 0.7 * moved
        penalty = (LOG_BUMP_NEAR if near else LOG_BUMP_FAR) - 0.5 * gap @ np.linalg.solve(S, gap)
        out.append(Guess(p=g.p + d, P=P, score=score - cost + penalty, held=held, **dict(fields, v=d / n * FRICTION)))
        return out

    def _compass(self, g, square, sd):
        """Weigh a guess by the heading the network reads off the picture, which is known only up to a right angle."""
        off = (g.h * TURN + self.a0 - square + np.pi / 4) % (np.pi / 2) - np.pi / 4
        return replace(g, score=g.score - min(abs(off) / max(sd, COMPASS_FLOOR), 4.0) / COMPASS_SHARE)

    def _match_walls(self, g, z, sd):
        """Slide the guess so the visible walls lie on the walls already mapped."""
        use = z < 1200
        if use.sum() < 10:
            return g
        rel = np.stack([z, z * self.map.TANGENT], 1)[use] @ rotation(self.a0 + g.h * TURN).T
        prior = np.linalg.inv(g.P[:2, :2])
        d, A = np.zeros(2), prior
        for i in range(5):
            r, G, ok = self.map.look(g.p + d + rel)
            size = np.linalg.norm(G, axis=1)
            ok &= (size > 0.3) & (np.abs(r) < self.map.REACH * 0.9)
            if ok.sum() < 10:
                return g
            G, r = G[ok] / size[ok][:, None], r[ok] / size[ok]
            s = np.sqrt(3.0**2 + (sd[use][ok] * np.abs((rel[ok] * G).sum(1))) ** 2)
            loose = np.sqrt((2 * s) ** 2 + (24 * 0.4**i) ** 2)
            w = 1 / (1 + (r / loose) ** 2) ** 2 / s**2 / MAP_SHARE  # neighbouring columns, and successive pictures, share errors
            A = (G * w[:, None]).T @ G + prior
            step = -np.linalg.solve(A, G.T @ (w * r) + prior @ d)
            d = d + step
            if i > 2 and np.abs(step).max() < 0.05:
                break
        cov = np.linalg.inv(A)
        miss = np.minimum((r / s) ** 2, 9).mean() * len(z) / 2 / MAP_SHARE
        gain = g.P[2:, :2] @ prior
        P = g.P.copy()
        P[:2, :2] = cov
        P[2:, 2:] += gain @ (cov - g.P[:2, :2]) @ gain.T
        P[2:, :2] = gain @ cov
        P[:2, 2:] = P[2:, :2].T
        return replace(g, p=g.p + d, v=g.v + gain @ d, P=P, score=g.score - miss - 0.5 * d @ prior @ d)

    def _prune(self, new):
        new.sort(key=lambda g: -g.score)
        kept = []
        for g in new:
            if g.score < new[0].score - 12 or len(kept) == self.beam:
                break
            if all((g.h, g.turning, g.down, g.queue, g.air, g.walls) != (k.h, k.turning, k.down, k.queue, k.air, k.walls) or np.hypot(*(g.p - k.p)) > 1.5 or np.hypot(*(g.v - k.v)) > 1.0 for k in kept):
                kept.append(g)
        top = kept[0].score
        return [replace(g, score=g.score - top) for g in kept]
