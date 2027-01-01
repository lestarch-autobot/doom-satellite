"""Fly the pilot in the Linux engine. Pose and perception can each come from engine truth or from the frame alone."""

import argparse
import ctypes
import json
import multiprocessing as mp
import os
import pathlib
import sys
import time
from multiprocessing.pool import ThreadPool

import numpy as np

from .env import WEIGHTS, DoomEnv, palette
from .hud import Hud
from .labels import record
from .pilot import Pilot


def true_percept(env, state):
    r = record(env, state)
    objects = [dict(score=1.0, cls=int(o["cls"]), x=float(o["cx"]), y=float(o["cy"]), width=float(o["w"]), depth=float(o["depth"]))
               for o in r["objects"] if o["cls"] >= 0 and not o["faint"]]  # fmt: skip
    return dict(wall=np.where(r["wall"] > 0, r["wall"], 2000), wall_kind=r["wall_kind"], block=np.where(r["block"] > 0, r["block"], 2000),
                block_kind=r["block_kind"], objects=objects, slime=r["slime"] / 16, drop=r["drop"])


class KeyLink:
    """Delivers key changes one or two frames late, or `delay` more, in order, like the UDP path to the Teensy."""

    def __init__(self, env, rng, delay=0, late=0.3):
        self.env, self.rng, self.delay, self.late, self.queue = env, rng, delay, late, []

    def send(self, frame, keys):
        due = frame + 1 + self.delay + int(self.rng.random() < self.late)
        self.queue.append((max(due, self.queue[-1][0] if self.queue else 0), keys))

    def deliver(self, frame):
        while self.queue and self.queue[0][0] <= frame:
            self.env.hold(self.queue.pop(0)[1])


KINDS = ["", "explore", "probe", "door", "switch", "key", "tread"]


def fly(job):
    a, map_, seed = job
    rng = np.random.default_rng(seed)
    env = DoomEnv(a.wad, 1, map_, a.skill, monsters=not a.no_monsters)
    link, hud = KeyLink(env, rng, a.delay), Hud(a.wad)
    for _ in range(45 + int(rng.integers(0, 40))):
        s = env.step()
    start = np.array([s.x, s.y, s.angle])
    pilot, pose = Pilot(start, seed), start
    see = locate = None
    if a.weights:
        import torch

        from .net import Perceiver

        torch.set_num_threads(1)
        see = Perceiver(a.weights, palette(a.wad))
    if a.pose == "filter":
        from .localize import Localizer, wiggle

        locate = Localizer(start, palette(a.wad))
    log, frames, result, gap, missed = [], [], "time", 1, np.random.default_rng(seed + 10**6)
    for f in range(int(a.seconds * 30)):
        if missed.random() < a.miss:  # still busy with the last picture
            link.deliver(f + 1)
            s, gap = env.step(), gap + 1
            continue
        percept = see(env.pixels) if see else true_percept(env, s)
        pose = locate.update(env.pixels, percept, gap) if locate else np.array([s.x, s.y, s.angle])
        numbers = hud.read(env.pixels)
        if locate:
            pilot.delay = locate.delay
        keys, gap = wiggle(len(log)) if locate else None, 1
        if keys is None:
            keys = pilot.step(pose, percept, numbers)
        log.append((s.x, s.y, s.angle, *pose, s.health, s.ammo, s.kills, s.leveltime, sum(1 << (k & 15) for k in keys), s.keys, s.z, s.sector_special,
                    pilot.world.slime[tuple(pilot.world.cell(pose[:2]))], KINDS.index(pilot.goal_kind), *(pilot.goal if pilot.goal is not None else (0, 0))))  # fmt: skip
        if a.record:
            frames.append((env.pixels.copy(), sorted(keys), percept))
        if locate:
            locate.sent(keys)
        link.send(f, keys)
        link.deliver(f + 1)
        s = env.step()
        if s.dead:
            result = "dead"
            break
        if not s.in_level or s.map != map_:
            result = "exit"
            break
        if pilot.lost:
            result = "lost"
            break
    log = np.array(log, np.float64)
    if a.out:
        out = pathlib.Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        np.save(out / f"log_{map_}_{seed}.npy", log)
        np.save(out / f"map_{map_}_{seed}.npy", pilot.world.odds)
        if a.record:
            np.savez(out / f"run_{map_}_{seed}.npz", pixels=np.array([q[0] for q in frames]), wall=np.array([q[2]["wall"] for q in frames]),
                     block=np.array([q[2]["block"] for q in frames]), log=log,
                     objects=np.array([json.dumps([[o["cls"], o["x"], o["depth"]] for o in q[2]["objects"]]) for q in frames]))  # fmt: skip
    err = np.hypot(log[:, 0] - log[:, 3], log[:, 1] - log[:, 4])
    return dict(map=map_, seed=seed, sees=pathlib.Path(a.weights).name if a.weights else "truth", pose=a.pose, delay=a.delay, miss=a.miss,
                result=result, seconds=round((f + 1) / 30, 1), kills=int(log[-1, 8]), health=int(log[-1, 6]),
                path=round(float(np.hypot(*np.diff(log[:, :2], axis=0).T).sum())), err_median=round(float(np.median(err)), 1),
                err_p95=round(float(np.percentile(err, 95)), 1), err_max=round(float(err.max()), 1))  # fmt: skip


def tell(job, pipe):
    pipe.send(fly(job))


def alone(job):
    """Fly in a process of its own. The stock engine ends its whole process on an error, which must count as a failed flight."""
    ctx = mp.get_context("spawn")
    ours, theirs = ctx.Pipe(duplex=False)
    worker = ctx.Process(target=tell, args=(job, theirs))
    worker.start()
    theirs.close()
    try:
        return ours.recv()
    except EOFError:
        return dict(map=job[1], seed=job[2], result="crashed")
    finally:
        worker.join()


def fix_addresses():
    """Restart without address randomisation. The stock renderer now and then draws a pixel from outside a texture, so what it
    draws depends on where memory was mapped, and one pixel can change how a flight ends."""
    libc, no_randomise = ctypes.CDLL(None), 0x0040000
    now = libc.personality(ctypes.c_ulong(0xFFFFFFFF))
    if now != -1 and not now & no_randomise and libc.personality(now | no_randomise) != -1:
        os.execv(sys.executable, sys.orig_argv)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wad", required=True)
    p.add_argument("--maps", type=int, nargs="+", default=[1])
    p.add_argument("--seeds", type=int, default=5)
    p.add_argument("--first-seed", type=int, default=0)
    p.add_argument("--skill", type=int, default=3)
    p.add_argument("--seconds", type=float, default=180)
    p.add_argument("--weights", nargs="?", const=WEIGHTS, help="use the network, by default the included one; without this perception is engine truth")
    p.add_argument("--pose", choices=("truth", "filter"), help="default: the filter with --weights, otherwise engine truth")
    p.add_argument("--delay", type=int, default=0, help="extra frames before a key takes effect")
    p.add_argument("--miss", type=float, default=0, help="share of pictures that arrive while the last one is still being worked on")
    p.add_argument("--out")
    p.add_argument("--record", action="store_true")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--no-monsters", action="store_true", help="diagnosis only: an empty level, to look at the route alone")
    a = p.parse_args()
    a.pose = a.pose or ("filter" if a.weights else "truth")
    fix_addresses()
    jobs, t = [(a, m, s) for m in a.maps for s in range(a.first_seed, a.first_seed + a.seeds)], time.time()
    with ThreadPool(a.jobs) as pool:
        for r in pool.imap(alone, jobs):
            print(json.dumps(r), flush=True)
    print(f"# {time.time() - t:.0f}s")


if __name__ == "__main__":
    main()
