"""A grid map built only from what the pilot has seen, and routes across it."""

import numpy as np
from scipy import ndimage
from skimage.graph import MCP_Geometric

from .labels import COLUMN_X, FOCAL

CELL, N = 16.0, 1024  # reaches 8192 units each way from the start, more than any level is across
EDGE = 8  # cells along the border of the grid that the player must stay out of
OFF = np.arctan((159.5 - COLUMN_X) / FOCAL)
KEY_APART, KEY_TAKEN, KEY_SIGHTINGS, MAX_KEYS = 64.0, 24.0, 3, 8
TAN = (159.5 - COLUMN_X) / FOCAL
SEE_FREE, SEE_HIT = 900.0, 700.0
STEPS = np.arange(6.0, SEE_FREE, 8.0)
DOOR, LOCKED, SWITCH, EXIT = 1, 2, 3, 4
BLUR = 40.0  # map units
BACK, SLIME = 60.0, 12.0  # extra cost of a doorway already used, and of each cell of damaging slime
EYE, SUNK, DEEPEST = 41.0, 24.0, 96.0  # height of the player's eyes above the floor; how far slime lies below it: usually, and at most
WADE = 200.0  # extra cost of a goal that lies in slime, so that everything else is tried first
MIN_SHARE = 0.25  # share of the looks at a wall that must call it a door or switch before it counts as one


class World:
    def __init__(self, x, y):
        self.origin = np.array([x, y]) - N * CELL / 2
        self.odds = np.zeros((N, N), np.float32)  # below zero is open floor, above zero is an obstacle
        self.kinds = np.zeros((5, N, N), np.float32)
        self.looks = np.zeros((N, N), np.float32)
        self.penalty = np.zeros((N, N), np.float32)
        self.slime = np.zeros((N, N), np.float32)  # above zero is slime, below zero is ordinary floor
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
        self.keys = []  # keys seen lying about and not yet picked up: place and number of sightings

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
        np.clip(self.odds, -3, 4, self.odds)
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

    def see_slime(self, pose, slime, block):
        """Put the slime in view on the map. `slime` is the chance of it in each 4x4 cell of the picture."""
        rows = np.arange(24, 40)  # closer in, the weapon hides the floor
        x, y, a = pose
        dirs = np.stack([np.cos(a) - TAN * np.sin(a), np.sin(a) + TAN * np.cos(a)], 1)
        wading = self.slime[tuple(self.cell((x, y)))] > 0.5
        wet = slime[rows] > 0.5
        drop = 0.0 if wading else self._drop(wet, z0 := EYE * FOCAL / (4 * rows + 2 - 84), block)
        for here, drop, vote in ((wet, drop, 0.3), (~wet, 0.0, -0.15)):
            z = (EYE + drop) * FOCAL / (4 * rows + 2 - 84)
            pts = np.array([x, y]) + dirs[None] * z[:, None, None]
            seen = here & (z[:, None] < 350 * (1 + drop / EYE)) & (z[:, None] < block[None] - 8)
            self._add(self.slime, pts[seen], vote)
        np.clip(self.slime, -3, 3, self.slime)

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
        whole[area] = np.where(cost > 0, cost + self.penalty[area] + SLIME * (self.slime[area] > 0.5), -1)
        doors[area] = door
        return whole, doors

    def plan(self, pose):
        """Distances to everywhere reachable, the frontier cells, and a function that traces a route."""
        cost, _ = self.costs()
        start = self.cell(pose[:2])
        near = tuple(slice(max(c - 2, 0), c + 3) for c in start)
        cost[near] = np.where(cost[near] < 0, 8.0, cost[near])
        # Only the used part of the grid is searched.
        used = np.argwhere(cost > 0)
        lo, hi = np.maximum(used.min(0) - 2, 0), np.minimum(used.max(0) + 3, N)
        sub = cost[lo[0] : hi[0], lo[1] : hi[1]]
        search = MCP_Geometric(np.where(sub > 0, sub, -1))
        dist, _ = search.find_costs([tuple(start - lo)])
        unknown = np.abs(self.odds[lo[0] : hi[0], lo[1] : hi[1]]) < 0.2
        slime = SLIME * (self.slime[lo[0] : hi[0], lo[1] : hi[1]] > 0.5)
        frontier = np.isfinite(dist) & (sub - slime < 5) & ndimage.binary_dilation(unknown)
        labels, n = ndimage.label(frontier, np.ones((3, 3)))
        clusters = []
        for i, box in enumerate(ndimage.find_objects(labels), 1):
            cells = np.argwhere(labels[box] == i) + [box[0].start, box[1].start]
            if len(cells) >= 3:
                best = cells[np.argmin(dist[cells[:, 0], cells[:, 1]])]
                clusters.append((float(dist[tuple(best)]) + WADE * (slime[tuple(best)] > 0), len(cells), best + lo))

        # Places to try for a door that was not recognised: beside a wall with unseen ground behind it, dead ends first.
        area = tuple(slice(a, b) for a, b in zip(lo, hi))
        wall = self.odds[area] > 0.5
        behind = ndimage.uniform_filter(unknown.astype(np.float32), 19) > 0.2
        beside = np.isfinite(dist) & (sub > 0) & ndimage.binary_dilation(wall & behind & ~self.tried[area], iterations=2)
        probes = []
        if beside.any():
            lonely = np.minimum(ndimage.distance_transform_edt(~self.visited[area]), 20)
            c = np.unravel_index(np.argmin(np.where(beside, dist - 6 * lonely, np.inf)), dist.shape)
            walls = np.argwhere(wall & behind & ~self.tried[area])
            w = walls[np.argmin(np.hypot(*(walls - c).T))]
            probes.append((float(dist[c]) + WADE * (slime[c] > 0), self.centre(w + lo), np.array(c) + lo))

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

        return clusters, probes, reach, route

    def mark(self, grid, xy, radius=1, value=True):
        c = self.cell(xy)
        grid[max(c[0] - radius, 0) : c[0] + radius + 1, max(c[1] - radius, 0) : c[1] + radius + 1] = value

    def see_key(self, xy):
        """Remember a key seen lying at this place. Sightings close together are one key, placed at their average."""
        xy = np.asarray(xy, float)
        if not np.isfinite(xy).all():
            return
        for key in self.keys:
            if np.hypot(*(key[0] - xy)) < KEY_APART:
                key[1] = min(key[1] + 1, 30)
                key[0] += (xy - key[0]) / key[1]
                return
        self.keys = (self.keys + [[xy.copy(), 1]])[-MAX_KEYS:]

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

    def pressed(self, xy):
        """Use was pressed on this wall. If it is a switch, try again later, waiting longer each time."""
        c = tuple(self.cell(xy))
        area = tuple(slice(v - 1, v + 2) for v in c)
        self.tried[area] = True
        self.retry[area] = self.t + 450 * 4 ** min(int(self.presses[c]), 3)
        self.presses[area] = np.minimum(self.presses[area] + 1, 200)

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
