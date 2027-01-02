"""A grid map built only from what the pilot has seen, and routes across it."""

import numpy as np
from scipy import ndimage
from skimage.graph import MCP_Geometric

from .labels import COLUMN_X, FOCAL

CELL, N = 16.0, 1024  # reaches 8192 units each way from the start, more than any level is across
EDGE = 8  # cells along the border of the grid that the player must stay out of
OFF = np.arctan((159.5 - COLUMN_X) / FOCAL)
KEY_APART, KEY_TAKEN, KEY_SIGHTINGS, MAX_KEYS = 64.0, 24.0, 3, 8
KEY_GONE = 15  # pictures in a row with a clear near view of a key's place and no key in it, after which it is forgotten
TAN = (159.5 - COLUMN_X) / FOCAL
SEE_FREE, SEE_HIT = 900.0, 700.0
STEPS = np.arange(6.0, SEE_FREE, 8.0)
DOOR, LOCKED, SWITCH, EXIT = 1, 2, 3, 4
BLUR = 40.0  # map units
BACK, SLIME, SHORE = 60.0, 12.0, 0.0  # extra cost of a doorway already used, of each cell of slime, and of each cell beside it. Dearer slime kept the pilot from E1M1's exit: one dry cell of the walkway there taken for slime, and pressing walls was cheaper for good
MISSED, ELSEWHERE = 150, 40.0  # frames before a switch that could not be got at is tried again; cost added where the player stood
EYE, SUNK, DEEPEST = 41.0, 24.0, 96.0  # height of the player's eyes above the floor; how far slime lies below it: usually, and at most
FALL, PAST, LOOK_DOWN = 150.0, np.arange(0.0, 60.0, 12.0), 120.0  # extra cost of each cell just past a drop too tall to climb back, how far past it they lie, and from how close the floor below shows where the player would land
AWASH = 0.7  # share of the lowest floor in view that is slime when the player stands in it
DROWN = 0.0  # extra cost of a goal that lies in slime
WADE = 600.0  # extra cost of a wall to try, an unknown edge or unwalked floor where the player would stand in slime: each next one is only a few cells on, and the floor takes health all the while
SOUND = 50.0  # health from which slime costs no more than SLIME; below it the cost grows as the square of what is missing
LEVEL = np.arange(160.0, SEE_HIT, 12.0)  # distances at which floor in view with no drop before it is taken to be level; an edge closer than 90 is below the picture, and the floor past it looks level
HIDDEN = 12  # points voted on along the hidden part of a pit
UNTRODDEN = 160.0  # floor further than this from everywhere the player has stood is worth walking over
MIN_SHARE = 0.25  # share of the looks at a wall that must call it a door or switch before it counts as one


class World:
    def __init__(self, x, y):
        self.origin = np.array([x, y]) - N * CELL / 2
        self.odds = np.zeros((N, N), np.float32)  # below zero is open floor, above zero is an obstacle
        self.kinds = np.zeros((5, N, N), np.float32)
        self.looks = np.zeros((N, N), np.float32)
        self.penalty = np.zeros((N, N), np.float32)
        self.fall = np.zeros((N, N), np.float32)  # above zero is floor just past a drop too tall to climb back up
        self.slime = np.zeros((N, N), np.float32)  # above zero is slime, below zero is ordinary floor
        self.dread = 1.0  # how many times dearer slime is for a player short of health
        self.felt = {}  # cells the player has bumped into: times touched, and when to stop believing it
        self.t = 0
        self.visited = np.zeros((N, N), bool)
        self.tried = np.zeros((N, N), bool)  # walls where Use has been pressed
        self.retry = np.zeros((N, N), np.int32)  # when a switch there is worth another press, in case the first was lost
        self.presses = np.zeros((N, N), np.uint8)
        self.shut = np.zeros((N, N), bool)  # supposed doors that never opened
        self.barrels = []
        self.unseen = []  # for each barrel, frames in a row it should have been in view but was not
        self.used = np.zeros((N, N), bool)  # doorways the player has walked through
        self.stood = np.zeros((N, N), bool)  # where the player has stood since it last picked up a key
        self.added = {}  # rows of each grid that have been added to and not yet clipped
        self.keys = []  # keys seen lying about and not yet picked up: place, number of sightings, and pictures since without it
        self.no_key = []  # places where a key was seen and standing there did not take one

    def cell(self, xy):
        """The cell holding a point, or the nearest one that leaves room around it."""
        c = np.nan_to_num((np.asarray(xy, float) - self.origin) / CELL, nan=N / 2, posinf=N, neginf=0)
        return np.clip(np.floor(c), EDGE // 2, N - 1 - EDGE // 2).astype(int)

    def holds(self, xy):
        """Is the player's believed position on the map? Off it, nothing here can be trusted."""
        c = (np.asarray(xy) - self.origin) / CELL
        return bool(np.all((c > EDGE) & (c < N - EDGE)))

    def centre(self, c):
        return self.origin + (np.asarray(c) + 0.5) * CELL

    def update(self, pose, block, kind, sd=None):
        self.t += 1
        x, y, a = pose
        z = np.clip(block, 1, None)
        dirs = np.stack([np.cos(a) - TAN * np.sin(a), np.sin(a) + TAN * np.cos(a)], 1)  # per unit of forward depth
        sd = np.full(len(z), 0.05) if sd is None else np.clip(sd, 0.02, 1)
        trust = np.clip(0.12 / sd, 0.1, 1)
        margin = np.maximum(10, z * sd)
        depth = STEPS[None]
        open_ = depth < (z - margin)[:, None]
        pts = np.array([x, y]) + dirs[:, None] * depth[..., None]
        self._add(self.odds, pts[open_], np.broadcast_to(-0.35 * trust[:, None], open_.shape)[open_])
        hit = (z < SEE_HIT) & (block > 0) & (z * sd < BLUR)  # a wall drawn in the wrong place hides what is really there
        ends = np.array([x, y]) + dirs[hit] * (z[hit] + 3)[:, None]
        self._add(self.odds, ends, 0.9 * trust[hit])
        self._clip(self.odds, -3, 4)
        m = hit & (z < 500)
        self._add(self.looks, np.array([x, y]) + dirs[m] * (z[m] + 3)[:, None], trust[m])
        for k in range(1, 5):
            m = hit & (kind == k) & (z < 500)
            if m.any():
                self._add(self.kinds[k], np.array([x, y]) + dirs[m] * (z[m] + 3)[:, None], trust[m])
        here = self.cell((x, y))
        self.odds[here[0] - 1 : here[0] + 2, here[1] - 1 : here[1] + 2] = np.minimum(
            self.odds[here[0] - 1 : here[0] + 2, here[1] - 1 : here[1] + 2], 0.0
        )
        self.odds[tuple(here)] = -3
        self.felt.pop(tuple(here), None)
        self.visited[tuple(here)] = self.stood[tuple(here)] = True
        for c, (_, until) in self.felt.items():
            if self.t < until:
                self.odds[c] = 4

    def see_slime(self, pose, slime, block, edge=None):
        """Put the slime in view on the map. `slime` is the chance of it in each 4x4 cell of the picture."""
        rows = np.arange(24, 40)  # closer in, the weapon hides the floor
        x, y, a = pose
        dirs = np.stack([np.cos(a) - TAN * np.sin(a), np.sin(a) + TAN * np.cos(a)], 1)
        wet = slime[rows] > 0.5
        if wet[-2:].mean() > AWASH:  # slime right up to the player's feet: standing in it, or on the very edge of it
            self._add(self.slime, np.array([[x, y]]), 0.5)
        wading = self.slime[tuple(self.cell((x, y)))] > 0.5
        z0 = EYE * FOCAL / (4 * rows + 2 - 84)  # how far off each row of the picture shows the floor the player stands on
        drop = 0.0 if wading else self._drop(wet, z0, block)
        # Past the nearest slime in a column, what is not slime may be the far side of a pit, which says nothing about the floor.
        nearest = np.where(wet.any(0), len(rows) - 1 - wet[::-1].argmax(0), -1)
        dry = ~wet & (np.arange(len(rows))[:, None] > nearest[None])
        for here, below, vote in ((wet, drop, 0.3), (dry, 0.0, -0.15)):
            z = (EYE + below) * FOCAL / (4 * rows + 2 - 84)
            pts = np.array([x, y]) + dirs[None] * z[:, None, None]
            seen = here & (z[:, None] < 350 * (1 + below / EYE)) & (z[:, None] < block[None] - 8)
            if edge is not None:  # how far down the floor past a drop lies is not known, so neither is where this is
                seen &= (edge[None] <= 0) | (z0[:, None] < edge[None])
            self._add(self.slime, pts[seen], vote)
        if drop > 8:  # the near part of a pit is hidden below its edge: the slime reaches from the edge to where it comes into view
            columns = np.flatnonzero((nearest >= 0) & ((edge <= 0) if edge is not None else True))
            lip = z0[nearest[columns]]
            z = lip[None] * (1 + drop / EYE * np.linspace(0, 1, HIDDEN)[:, None])
            pts = np.array([x, y]) + dirs[None, columns] * z[:, :, None]
            self._add(self.slime, pts[z < block[None, columns] - 8], 4.0)
        if edge is not None:
            limit = np.minimum(block - 8, SEE_HIT)
            there = (edge > 0) & (edge < limit)
            # Floor in view this side of any drop is level: a drop reported there before was a mistake, or is seen from below now.
            z = LEVEL[:, None]
            level, _ = self._index((np.array([x, y]) + dirs[None] * z[:, :, None])[z < np.where(there, edge - CELL, limit)[None]])
            self.fall.reshape(-1)[np.unique(level)] -= 0.25
            columns = np.flatnonzero(there)
            z = edge[None, columns] + PAST[:, None]
            pts = np.array([x, y]) + dirs[None, columns] * z[:, :, None]
            inside = z < block[None, columns] - 8
            past, _ = self._index(pts[inside])
            self.fall.reshape(-1)[np.unique(past)] += 1.0
            # Just above the edge in the picture is the first floor in view below it. From close by, that is where the player would land.
            first = np.clip((z0[:, None] > edge[None, columns]).sum(0) - 1, 0, len(rows) - 1)
            lands = wet[first, columns] & (edge[columns] < LOOK_DOWN)
            self._add(self.slime, pts[inside & lands[None]], 4.0)
            np.clip(self.fall, 0, 3, self.fall)
        self._clip(self.slime, -3, 3)

    def slime_near(self, xy):
        """Has slime been seen within four cells of this place?"""
        c = self.cell(xy)
        return bool((self.slime[max(c[0] - 4, 0) : c[0] + 5, max(c[1] - 4, 0) : c[1] + 5] > 0.5).any())

    def brink(self, xy, slime=True):
        """Is there slime or a drop within three cells of this place? Or a drop alone, if not `slime`."""
        c = self.cell(xy)
        near = (slice(c[0] - 3, c[0] + 4), slice(c[1] - 3, c[1] + 4))
        return bool(((self.fall[near] > 0.5) | ((self.slime[near] > 0.5) & slime)).any())

    def floor(self, xy, drops_seen):
        """Is this place floor the player can step back onto: walked over, or seen with no drop before it, and not slime? Floor below a
        ledge is seen as open too, so seeing counts only with a network that reports drops."""
        if not self.holds(xy):
            return False
        c = tuple(self.cell(xy))
        walked = self.visited[c[0] - 1 : c[0] + 2, c[1] - 1 : c[1] + 2].any()
        return bool((walked or (drops_seen and self.odds[c] < -0.4 and self.fall[c] <= 0.5)) and self.slime[c] <= 0.5)

    def wet(self, xy):
        """The floor at this place is known to be slime, whatever the picture showed."""
        self.mark(self.slime, xy, 1, 3.0)

    @staticmethod
    def _drop(wet, z0, block):
        """How far below the player's floor the slime in view lies.

        Slime in a pit looks the same as slime nearby on the level. Where it runs up to a wall, the wall's distance tells the two
        apart; columns where it ends at a far bank instead would say deeper, so the shallow end of the answers is taken.
        """
        columns = np.flatnonzero(wet.any(0) & (block < 700))
        if len(columns) < 3:
            return SUNK
        far = z0[wet[:, columns].argmax(0)]  # rows run from far to near
        return float(np.clip(np.percentile(EYE * (block[columns] / far - 1), 20), 0, DEEPEST))

    def see_barrel(self, xy):
        for i, b in enumerate(self.barrels):
            if np.hypot(*(b - xy)) < 48:
                self.barrels[i], self.unseen[i] = 0.8 * b + 0.2 * xy, 0
                return
        self.barrels, self.unseen = (self.barrels + [xy])[-20:], (self.unseen + [0])[-20:]

    def miss_barrels(self, pose, block):
        """Forget a barrel that has exploded: two thirds of a second of a clear view of where it stood, without it."""
        x, y, a = pose
        for i, b in enumerate(self.barrels):
            ahead = (b - (x, y)) @ (np.cos(a), np.sin(a))
            left = (b - (x, y)) @ (-np.sin(a), np.cos(a))
            if 40 < ahead < 250 and abs(left) < 0.6 * ahead and block[np.argmin(np.abs(TAN - left / ahead))] > ahead - 24:
                self.unseen[i] += 1
        keep = [i for i, n in enumerate(self.unseen) if n < 20]
        self.barrels, self.unseen = [self.barrels[i] for i in keep], [self.unseen[i] for i in keep]

    def touch(self, xy, side):
        """The player pushed towards `side` (a unit vector along one map axis) and did not move: something solid is there.

        A window with a low sill looks like open floor from close by, so touch overrules sight. Belief fades, because it may
        have been a door or a monster, but lasts longer each time.
        """
        fresh = False
        for across in (-12, 0, 12):
            c = tuple(int(v) for v in self.cell(xy + 22 * side + across * side[::-1]))
            times, until = self.felt.get(c, (0, 0))
            if self.t >= until - 30:
                fresh = fresh or self.t >= until
                times += self.t >= until
                self.felt[c] = (times, self.t + 150 * 4**times)
        return fresh

    def _index(self, pts):
        c = np.floor((pts - self.origin) / CELL).astype(int)
        ok = np.all((c >= 0) & (c < N), axis=1)
        return c[ok, 0] * N + c[ok, 1], ok

    def _add(self, grid, pts, w):
        i, ok = self._index(pts)
        if len(i) == 0:
            return
        first, last = i.min() // N, i.max() // N + 1
        size = (last - first) * N
        grid[first:last] += np.bincount(i - first * N, np.broadcast_to(w, len(ok))[ok], size).reshape(-1, N).astype(np.float32)
        a, b = self.added.get(id(grid), (first, last))
        self.added[id(grid)] = (min(a, first), max(b, last))

    def _clip(self, grid, low, high):
        """Keep a grid within bounds. Only the rows added to since the last time can have left them."""
        a, b = self.added.pop(id(grid), (0, 0))
        np.clip(grid[a:b], low, high, grid[a:b])

    def _seen(self):
        """The part of the grid that holds anything, with a margin. Working on the rest only takes time."""
        some = self.odds != 0
        box = []
        for axis in (1, 0):
            i = np.flatnonzero(some.any(axis))
            box.append(slice(max(i[0] - 4, 0), i[-1] + 5) if len(i) else slice(0, N))
        return tuple(box)

    def _is(self, kinds, votes, area=(slice(None), slice(None))):
        n = sum(self.kinds[k][area] for k in kinds)
        return (n > votes) & (n > MIN_SHARE * self.looks[area])

    def costs(self):
        """Cost of standing in each cell; -1 where the player does not fit or nothing is known."""
        area = self._seen()
        odds, visited, known_door = self.odds[area], self.visited[area], self._is((DOOR, LOCKED), 1.0, area)
        wall = odds > 0.5
        door = wall & known_door & (~self.shut[area] | ndimage.binary_dilation(visited, iterations=2))
        room = ndimage.distance_transform_edt(~(wall & ~door))
        cost = np.where(odds < -0.4, 1.0, -1.0)
        cost[(cost > 0) & (room < 3.0)] = 4.0
        cost[(cost > 0) & (room < 1.5)] = -1
        near_door = ndimage.binary_dilation(door, iterations=2)
        cost[near_door & (room >= 1.0) & (door | (odds < 0.5))] = 6.0
        passed = known_door & (self.used[area] | ndimage.binary_dilation(visited))
        cost[(cost > 0) & passed] += BACK  # search this room before going back through its door
        whole, doors = np.full((N, N), -1.0), np.zeros((N, N), bool)
        whole[area] = np.where(cost > 0, cost + self.penalty[area] + self._wet(area), -1)
        doors[area] = door
        return whole, doors

    def _wet(self, area):
        """Extra cost of each cell for slime and for floor just past a drop, and SHORE on the two cells beside either."""
        wet, fall = self.slime[area] > 0.5, self.fall[area] > 0.5
        shore = SHORE * ndimage.binary_dilation(wet | fall, iterations=2) if SHORE else 0.0
        return np.where(wet, SLIME * self.dread, np.where(fall, FALL, shore))

    def health(self, health):
        """The less health is left, the dearer slime is to cross."""
        self.dread = float(np.clip((SOUND / max(health, 1.0)) ** 2, 1.0, 16.0))

    @staticmethod
    def _wade(slime):
        """Extra cost of standing about on each cell, given their slime costs. The cell next to slime counts as slime: along a wall
        the map often leaves a strip unmarked."""
        return np.where(ndimage.grey_dilation(slime, size=(3, 3)) >= SLIME, WADE, 0.0)

    def plan(self, pose):
        """Frontier cells, walls to try, floor not yet walked, functions giving the cost of reaching a place and the route to it, and the
        closest dry floor if the player stands in slime."""
        start = self.cell(pose[:2])
        cost, _ = self.costs()
        near = tuple(slice(max(c - 2, 0), c + 3) for c in start)
        cost[near] = np.where(cost[near] < 0, 8.0, cost[near])
        # Only the used part of the grid is searched.
        used = np.argwhere(cost > 0)
        lo, hi = np.maximum(used.min(0) - 2, 0), np.minimum(used.max(0) + 3, N)
        sub = cost[lo[0] : hi[0], lo[1] : hi[1]]
        search = MCP_Geometric(np.where(sub > 0, sub, -1))
        dist, _ = search.find_costs([tuple(start - lo)])
        unknown = np.abs(self.odds[lo[0] : hi[0], lo[1] : hi[1]]) < 0.2
        slime = self._wet((slice(lo[0], hi[0]), slice(lo[1], hi[1])))
        wade = self._wade(slime)
        frontier = np.isfinite(dist) & (sub - slime < 5) & ndimage.binary_dilation(unknown)
        labels, n = ndimage.label(frontier, np.ones((3, 3)))
        clusters = []
        for i, box in enumerate(ndimage.find_objects(labels), 1):
            cells = np.argwhere(labels[box] == i) + [box[0].start, box[1].start]
            if len(cells) >= 3:
                far = dist[cells[:, 0], cells[:, 1]] + wade[cells[:, 0], cells[:, 1]]
                clusters.append((float(far.min()), len(cells), cells[np.argmin(far)] + lo))

        # Places to try for a door that was not recognised: beside a wall with unseen ground behind it, dead ends first.
        area = tuple(slice(a, b) for a, b in zip(lo, hi))
        wall = self.odds[area] > 0.5
        behind = ndimage.uniform_filter(unknown.astype(np.float32), 19) > 0.2
        beside = np.isfinite(dist) & (sub > 0) & ndimage.binary_dilation(wall & behind & ~self.tried[area], iterations=2)
        probes = []
        if beside.any():
            lonely = np.minimum(ndimage.distance_transform_edt(~self.visited[area]), 20)
            c = np.unravel_index(np.argmin(np.where(beside, dist + wade - 6 * lonely, np.inf)), dist.shape)
            walls = np.argwhere(wall & behind & ~self.tried[area])
            w = walls[np.argmin(np.hypot(*(walls - c).T))]
            probes.append((float(dist[c] + wade[c]), self.centre(w + lo), np.array(c) + lo))

        # Floor that has been seen but never walked: a lift or a teleporter looks like any other floor until it is stepped on.
        far = ndimage.distance_transform_edt(~self.visited[area]) * CELL
        untrodden = np.isfinite(dist) & (sub > 0) & (slime == 0) & (far > UNTRODDEN)
        treads = []
        if untrodden.any():
            c = np.unravel_index(np.argmin(np.where(untrodden, dist + wade, np.inf)), dist.shape)
            treads.append((float(dist[c] + wade[c]), self.centre(np.array(c) + lo), np.array(c) + lo))

        # The closest dry floor, for a player standing in slime with nothing better to go to.
        dry = np.isfinite(dist) & (sub > 0) & (slime == 0) & (self.odds[area] < -0.4)
        ashore = []
        if slime[tuple(start - lo)] > 0 and dry.any():
            c = np.unravel_index(np.argmin(np.where(dry, dist, np.inf)), dist.shape)
            ashore.append((float(dist[c]), self.centre(np.array(c) + lo), np.array(c) + lo))

        def reach(xy, within=4):
            """Cheapest reachable cell close to a point, with its cost."""
            c = self.cell(xy) - lo
            box = tuple(slice(max(v - within, 0), max(v + within + 1, 0)) for v in c)
            d = dist[box]
            if d.size == 0 or not np.isfinite(d).any():
                return None
            j = np.unravel_index(np.argmin(np.where(np.isfinite(d), d, np.inf)), d.shape)
            return float(d[j]), np.array([box[0].start + j[0], box[1].start + j[1]]) + lo

        def route(cell):
            return [self.centre(np.array(c) + lo) for c in search.traceback(tuple(np.asarray(cell) - lo))]

        return clusters, probes, treads, reach, route, ashore

    def mark(self, grid, xy, radius=1, value=True):
        c = self.cell(xy)
        grid[max(c[0] - radius, 0) : c[0] + radius + 1, max(c[1] - radius, 0) : c[1] + radius + 1] = value

    def wall_along(self, xy, radius=6):
        """Unit vector along the wall at this place: along the door there, else along whatever blocks. None if that is no line."""
        c = self.cell(xy)
        area = tuple(slice(max(i - radius, 0), i + radius + 1) for i in c)
        solid = self.odds[area] > 0.3
        for cells in (solid & self._is((DOOR, LOCKED), 3, area), solid):
            at = np.argwhere(cells) + [a.start for a in area] - c
            at = at[np.hypot(*at.T) <= radius]
            if len(at) >= 3:
                spread, axes = np.linalg.eigh(np.cov(at.T))
                if spread[1] > 4 * spread[0] + 0.1:
                    return axes[:, 1]
        return None

    def see_key(self, xy):
        """Remember a key seen lying at this place. Sightings close together are one key, placed at their average."""
        xy = np.asarray(xy, float)
        if not np.isfinite(xy).all() or any(np.hypot(*(place - xy)) < KEY_APART for place in self.no_key):
            return
        for key in self.keys:
            if np.hypot(*(key[0] - xy)) < KEY_APART:
                key[1], key[2] = min(key[1] + 1, 30), 0
                key[0] += (xy - key[0]) / key[1]
                return
        self.keys = (self.keys + [[xy.copy(), 1, 0]])[-MAX_KEYS:]

    def miss_keys(self, pose, block):
        """Forget a key that is not there: half a second of a clear view of its place from nearby, without it. The network
        reports a key now and then where there is none, and a real one is reported in nearly every picture from this close."""
        x, y, a = pose
        for key in self.keys:
            ahead = (key[0] - (x, y)) @ (np.cos(a), np.sin(a))
            left = (key[0] - (x, y)) @ (-np.sin(a), np.cos(a))
            if 60 < ahead < 300 and abs(left) < 0.6 * ahead and block[np.argmin(np.abs(TAN - left / ahead))] > ahead + 24:
                key[2] += 1
        self.keys = [k for k in self.keys if k[2] < KEY_GONE]

    def take_key(self, xy):
        """The player is standing at this place: any key here is now carried. True if there was one.

        The picture does not say which door a key fits, so every door that stayed shut is worth another try,
        and so is every door the player stood at without going through.
        """
        left = [k for k in self.keys if np.hypot(*(k[0] - xy)) >= KEY_TAKEN or k[1] < KEY_SIGHTINGS]
        if len(left) == len(self.keys):
            return False
        self.keys = left
        self.shut[:] = False
        self.stood[:] = False
        return True

    def forget_key(self, xy):
        """The player has stood by the key seen at this place for a while and it is still seen there: it cannot be picked up, or
        was never a key. It is not believed there again. The doors get another try, in case it was picked up from a little way off."""
        xy = np.asarray(xy, float)
        self.keys = [k for k in self.keys if np.hypot(*(k[0] - xy)) >= KEY_APART]
        self.no_key = (self.no_key + [xy.copy()])[-MAX_KEYS:]
        self.shut[:] = False
        self.stood[:] = False

    def start_over(self):
        """Nothing is left to go for: every door that stayed shut or was stood at, every switch pressed and every wall tried is worth
        another try."""
        self.shut[:] = False
        self.stood[:] = False
        self.retry[:] = 0
        self.tried[:] = False

    def pressed(self, xy):
        """Use was pressed on this wall. If it is a switch, try again later, waiting longer each time."""
        c = tuple(self.cell(xy))
        area = tuple(slice(v - 1, v + 2) for v in c)
        self.tried[area] = True
        self.retry[area] = self.t + 450 * 4 ** min(int(self.presses[c]), 3)
        self.presses[area] = np.minimum(self.presses[area] + 1, 200)

    def missed(self, xy, stood):
        """The player, standing at `stood`, could not get in front of the switch believed at `xy`, so Use was never pressed on it.

        It is tried again soon, and as often as it takes: a press that never happened says nothing about the switch. The place
        stood at costs more from now on, so that the next try comes at the switch from another side.
        """
        area = tuple(slice(v - 1, v + 2) for v in self.cell(xy))
        self.retry[area] = self.t + MISSED
        c = self.cell(stood)
        self.penalty[c[0] - 2 : c[0] + 3, c[1] - 2 : c[1] + 3] += ELSEWHERE

    def been(self, xy):
        """Has the player stood here, such as in this doorway, or gone through the door it belongs to?"""
        c = self.cell(xy)
        return bool(self.used[tuple(c)] or self.stood[c[0] - 1 : c[0] + 2, c[1] - 1 : c[1] + 2].any())

    def landmarks(self, kinds, votes, dropped):
        """Centres of map features that have been seen often enough. The network mixes up similar kinds, so they are counted together."""
        area = self._seen()
        spots = self._is(kinds, votes, area) & (self.odds[area] > 0.3) & ~dropped[area]
        labels, n = ndimage.label(spots, np.ones((3, 3)))
        if not n:
            return []
        weight, corner = sum(self.kinds[k][area] for k in kinds), [a.start for a in area]
        return [self.centre(np.array(c) + corner) for c in ndimage.center_of_mass(weight, labels, range(1, n + 1))]
