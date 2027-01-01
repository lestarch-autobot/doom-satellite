"""Collect labelled frames by dropping the player at random spots and letting the game run for a moment."""

import argparse
import multiprocessing as mp
import pathlib
from multiprocessing import connection

import numpy as np

from . import env as E
from .labels import CLASSES, ENEMIES, RECORD, record, sprite_class

IMP, HORIZON = CLASSES.index("imp"), 84  # the picture row at eye level
MOVES = [(), (), (E.UP,), (E.UP, E.SHIFT), (E.DOWN,), (E.LEFT,), (E.RIGHT,), (E.UP, E.LEFT), (E.UP, E.RIGHT), (E.STRAFE_L,), (E.STRAFE_R,)]


def collect(job):
    wad, out, maps, frames, seed, shuffle, foreign, facing, swap, skills, enemies, far = job
    rng = np.random.default_rng(seed)
    env = E.DoomEnv(wad, maps[0] // 10, maps[0] % 10, 4)
    data = np.lib.format.open_memmap(out, "w+", RECORD, (frames,))
    n = 0
    while n < frames:
        env.hold(())
        level = int(rng.choice(maps))
        env.new_game(level % 10, int(rng.choice(skills)) - 1, level // 10)  # the engine counts skills from 0
        env.shuffle_textures(0)
        for _ in range(45):  # past the screen wipe and weapon raise
            state = env.step(labels=False)
        if (state.episode, state.map) != (level // 10, level % 10):  # the shareware engine turns any other episode into the first
            raise SystemExit(f"this WAD has no E{level // 10}M{level % 10}")
        if shuffle:  # once the level is loaded, because its see-through walls must keep their own texture
            env.shuffle_textures(int(rng.integers(1, 2**31)))
        if swap:
            env.swap_switches(int(rng.integers(1, 2**31)))
        box, corners, fixtures = env.bounds(), env.vertices(), env.fixtures()
        kinds = np.unique(fixtures[:, 0])
        for _ in range(200):
            angle = rng.uniform(0, 2 * np.pi)
            if facing and len(fixtures):  # each kind equally often, from touching distance to across a room
                same = fixtures[fixtures[:, 0] == rng.choice(kinds)]
                _, fx, fy, nx, ny = same[rng.integers(len(same))]
                out_, along = np.exp(rng.uniform(np.log(24), np.log(600))), rng.normal(0, 0.4)
                x, y = fx + out_ * (nx - along * ny), fy + out_ * (ny + along * nx)
                angle = np.arctan2(fy - y, fx - x) + rng.normal(0, 0.35)
            elif rng.random() < 0.75:  # favour detailed areas over large empty yards
                x, y = corners[rng.integers(len(corners))] + rng.normal(0, 120, 2)
            else:
                x, y = rng.uniform(box[0], box[2]), rng.uniform(box[1], box[3])
            if not env.teleport(x, y, angle % (2 * np.pi)):
                continue
            if enemies:  # turn to an enemy in view and stay while it wakes, walks, shoots and is shot
                env.step()
                foes = [s for s in env.sprites(12) if 0 <= sprite_class(s) < len(ENEMIES)]
                if far:  # small, far imps, half of them with their feet above eye level: on a ledge
                    high = rng.random() < 0.5
                    foes = [s for s in foes if sprite_class(s) == IMP and far[0] <= s.depth < far[1] and (s.y2 < HORIZON or not high)]
                if not foes:
                    continue
                foe = foes[rng.integers(len(foes))]
                env.teleport(x, y, (np.arctan2(foe.gy - y, foe.gx - x) + rng.normal(0, 0.3)) % (2 * np.pi))
            env.set_player(int(rng.integers(20, 200)), int(rng.integers(0, 200)), int(rng.choice([1, 1, 1, 2, 2, 3])))
            for _ in range(8 if enemies else 2):
                keys = set(MOVES[rng.integers(len(MOVES))])
                keys |= {E.FIRE} if rng.random() < (0.5 if enemies else 0.25) else set()
                keys |= {E.USE} if rng.random() < 0.3 else set()
                env.hold(keys)
                for _ in range(int(rng.integers(2, 14))):
                    env.step(labels=False)
                state = env.step()
                if state.dead or not state.in_level or state.menu:
                    break
                data[n] = record(env, state)
                data[n]["real_look"], data[n]["real_things"] = not (shuffle or foreign), not foreign
                n += 1
                if n == frames:
                    return out
            if state.dead or not state.in_level:
                break
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wad", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True, help="output directory")
    p.add_argument("--maps", type=int, nargs="+", default=[12, 13, 14, 15, 16, 17, 18, 19], help="episode and map, such as 12 for E1M2")
    p.add_argument("--frames", type=int, default=120000)
    p.add_argument("--shards", type=int, default=8)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument("--shuffle", action="store_true", help="random wall and floor textures")
    p.add_argument("--foreign", action="store_true", help="not DOOM's own art: keep only the distances")
    p.add_argument("--facing", action="store_true", help="only spots looking at a door or switch, which random spots rarely do")
    p.add_argument("--swap-switches", action="store_true", help="draw each switch with the art of a random other one")
    p.add_argument("--test-level", action="store_true", help="allow E1M1 of DOOM's own WAD, which is kept for testing")
    p.add_argument("--skills", type=int, nargs="+", default=[2, 3, 4, 5], choices=range(1, 6), help="each new game picks one; 4 is Ultra-Violence, 5 Nightmare")
    p.add_argument("--enemies", action="store_true", help="only spots with an enemy in view, watched for about two seconds of fighting")
    p.add_argument("--far-imps", type=float, nargs=2, metavar=("FROM", "TO"), help="with --enemies: only imps this many units away, half of them on ledges")
    a = p.parse_args()
    if 11 in a.maps and not (a.test_level or a.foreign):
        raise SystemExit("E1M1 is the test level; --test-level makes pictures of it, which must not be trained on")
    a.out.mkdir(parents=True, exist_ok=True)
    jobs = [(a.wad, a.out / f"shard{i:02d}.npy", a.maps, a.frames // a.shards, a.seed * 1000 + i, a.shuffle, a.foreign, a.facing, a.swap_switches, a.skills, a.enemies, a.far_imps) for i in range(a.shards)]
    ctx, running, dropped = mp.get_context("spawn"), {}, 0
    while jobs or running:
        while jobs and len(running) < a.jobs:
            job = jobs.pop(0)
            running[job[1]] = ctx.Process(target=collect, args=(job,))
            running[job[1]].start()
        connection.wait([worker.sentinel for worker in running.values()])
        for f in [f for f, worker in running.items() if not worker.is_alive()]:
            if running.pop(f).exitcode:  # the stock engine ends its whole process when a view is too complex for it
                f.unlink(missing_ok=True)
                dropped += 1
            else:
                print("wrote", f, flush=True)
    if dropped:
        print(f"dropped {dropped} unfinished shards: the engine quit while making them")


if __name__ == "__main__":
    main()
