"""Play the streamed game: frames in over UDP, keys out over UDP. Works the same against the stand-in and the Teensy."""

import argparse
import json
import signal
import socket
import time
from collections import deque

import numpy as np
import torch

from .env import DOWN, ENTER, ESCAPE, FIRE, LEFT, RIGHT, SHIFT, STRAFE_L, STRAFE_R, UP, USE, VIEW_H, WEIGHTS, key_events, palette
from .hud import Hud
from .link import KEY, FrameInput, address, ahead
from .localize import Localizer, wiggle
from .net import Perceiver
from .pilot import Pilot

START = (0.0, 0.0, np.pi / 2)  # the map's own origin; levels start the player facing along an axis
PLAY_KEYS = (UP, DOWN, LEFT, RIGHT, STRAFE_L, STRAFE_R, USE, FIRE, SHIFT)
ALLOWED = {*PLAY_KEYS, ESCAPE, ENTER}  # never y, which confirms Quit
REPEAT = 3  # frames between repeats; the engine reads one release per tic, so repeating faster would hold up real ones
MAX_GAP = 90  # frames of movement worth working out after a dropout; the keys were let go long before


class Keys:
    """Sends key changes, and between them repeats the state of one key at a time, so that a lost datagram is put right within a second."""

    def __init__(self, to, armed):
        self.sock, self.to, self.armed, self.down = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), address(to), armed, set()
        self.quiet = 0  # calls without a change
        self.again = []  # presses to send once more, because a press of Use is over before the next repeat

    def hold(self, keys):
        changes = key_events(self.down, set(keys) & ALLOWED)
        for pressed, k in changes:
            if self._send(pressed, k):
                (self.down.add if pressed else self.down.discard)(k)
        for k in self.again:
            if k in self.down:
                self._send(1, k)
        self.again = [k for pressed, k in changes if pressed and k in PLAY_KEYS]
        self.quiet = 0 if changes else self.quiet + 1
        if self.quiet and self.quiet % REPEAT == 0:
            k = PLAY_KEYS[self.quiet // REPEAT % len(PLAY_KEYS)]
            self._send(k in self.down, k)

    def release(self, times=5):
        """Let go of every key there is, several times over in case some of it is lost."""
        for _ in range(times):
            for k in sorted(ALLOWED):
                self._send(0, k)
            time.sleep(0.05)
        self.down = set()

    def _send(self, pressed, k):
        if self.armed:
            try:
                self.sock.sendto(KEY.pack(b"DKEY", pressed, k), self.to)
            except OSError:
                return False  # still to do on the next call
        return True


def new_game(keys, frames, hud):
    """New Game, first episode, normal skill: the choices each menu starts on. True once the level has appeared."""
    for key in (ESCAPE, ENTER, ENTER, ENTER):
        tap(keys, frames, key)
    for _ in range(3):
        if level_started(keys, frames, hud):
            return True
        tap(keys, frames, ENTER)  # a menu was open already, so the first key closed it and the rest fell one short
    return level_started(keys, frames, hud)


def tap(keys, frames, key):
    for held, seconds in (((key,), 0.15), ((), 0.5)):
        keys.hold(held)
        wait(frames, seconds)


def level_started(keys, frames, hud):
    """Full health, the first 50 bullets, a view that stands still until a key is pressed, and moves then. A demo does not wait for keys."""
    wait(frames, 2.5)
    views = [wait(frames, 0.5) for _ in range(4)]
    tap(keys, frames, STRAFE_L)
    views.append(wait(frames, 0.5))
    if any(v is None for v in views):
        return False
    numbers = hud.read(views[-1])
    moved = [(a[:VIEW_H] != b[:VIEW_H]).mean() for a, b in zip(views, views[1:])]
    return (numbers["health"], numbers["ammo"]) == (100, 50) and max(moved[:-1]) < 0.1 and moved[-1] > 0.2


def wait(frames, seconds):
    """Let time pass while taking frames in. Returns the last one."""
    end, frame = time.monotonic() + seconds, None
    while time.monotonic() < end:
        got = frames.newest(0.05)
        frame = got[1] if got else frame
    return frame


def warm_up(see, hud, pal):
    """Run everything once on noise: the first use compiles the position filter, which takes seconds."""
    where, pilot = Localizer(START, pal), Pilot(START)
    for seed in range(4):
        frame = np.random.default_rng(seed).integers(0, 256, (200, 320), np.uint8)
        facts = see(frame)
        where.sent(pilot.step(where.update(frame, facts), facts, {**hud.read(frame), "health": 100}))


def stop(signum, _):
    raise KeyboardInterrupt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wad", required=True)
    p.add_argument("--weights", default=WEIGHTS, help="trained network (default: the included one)")
    p.add_argument("--device", default="cpu")
    p.add_argument("--threads", type=int, default=4, help="CPU threads for the network; one per core makes some frames take 0.4 s")
    p.add_argument("--frames-on", default="127.0.0.1:50600", help="where DoomFrameReader forwards frames; 0.0.0.0:50601 takes them straight from the Teensy")
    p.add_argument("--keys-to", default="127.0.0.1:50602")
    p.add_argument("--copy-to", help="also forward every frame to this host:port, for doom-satellite-view")
    p.add_argument("--new-game", action="store_true", help="first start E1M1 at normal skill through the menus")
    p.add_argument("--watch-only", action="store_true", help="never send a key")
    p.add_argument("--give-up", type=float, default=30, help="stop after this many seconds without a frame")
    p.add_argument("--log", help="write one JSON line per frame: what was seen, and the ms spent on seeing, positioning and piloting")
    a = p.parse_args()
    torch.set_num_threads(a.threads)
    see, hud, pal = Perceiver(a.weights, palette(a.wad), a.device), Hud(a.wad), palette(a.wad)
    warm_up(see, hud, pal)
    frames, keys = FrameInput(a.frames_on, a.copy_to), Keys(a.keys_to, not a.watch_only)
    where = pilot = None
    log = open(a.log, "w", buffering=1) if a.log else None
    spent, last, skipped, over, result = deque(maxlen=100_000), None, 0, 0, "stopped"
    begun = heard = time.monotonic()
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
    try:
        for s in signals:
            signal.signal(s, stop)
        if a.new_game:
            if frames.newest(a.give_up) is None:
                raise SystemExit(f"no frames on {a.frames_on}")
            if not new_game(keys, frames, hud):
                raise SystemExit("the level did not start")
            begun = heard = time.monotonic()
        while True:
            got = frames.newest(0.5)
            t = time.monotonic()
            if got is None:  # no picture for half a second: let go of everything
                keys.release(1)
                if where is not None:
                    where.released(15)
                if t - heard > a.give_up:
                    result = "no frames"
                    break
                continue
            seq, frame = got
            heard = t
            gap = 1 if last is None else ahead(seq, last)
            if gap < 1:
                result = "game restarted"
                break
            skipped += gap - 1
            facts, numbers = see(frame), hud.read(frame)
            seen = time.monotonic()
            if where is None:
                where, pilot = Localizer(START, pal), Pilot(START)
            pose = where.update(frame, facts, frames=min(gap, MAX_GAP))
            placed = time.monotonic()
            pilot.delay = where.delay
            want = wiggle(where.frame - 1)
            if want is None:
                want = pilot.step(pose, facts, numbers) if numbers["health"] else set()
            where.sent(want)
            keys.hold(want)
            if pilot.lost:
                result = "lost"
                break
            over = 0 if numbers["health"] else over + 1
            last = seq
            done = time.monotonic()
            spent.append(done - t)
            if over > 60:  # dead, or the status bar is gone because the level is finished
                result = "died" if numbers["health"] == 0 else "level finished" if a.new_game else "status bar gone"
                break
            if log:
                log.write(json.dumps(dict(seq=seq, pose=[round(float(v), 2) for v in pose], hud=numbers, goal=pilot.goal_kind,
                                          ms=[round(1000 * v, 1) for v in (seen - t, placed - seen, done - placed)],
                                          objects=[{k: round(float(v), 2) for k, v in o.items()} for o in facts["objects"]])) + "\n")  # fmt: skip
    except KeyboardInterrupt:
        pass
    finally:
        for s in signals:
            signal.signal(s, signal.SIG_IGN)
        keys.release()
    if not spent:
        raise SystemExit(f"no frames on {a.frames_on}")
    ms = np.array(spent) * 1000
    print(json.dumps(dict(result=result, seconds=round(heard - begun, 1), frames=len(ms), skipped=skipped, ms_median=round(float(np.median(ms)), 1), ms_p95=round(float(np.percentile(ms, 95)), 1))))


if __name__ == "__main__":
    main()
