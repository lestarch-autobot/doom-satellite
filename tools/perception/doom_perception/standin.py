"""A Linux stand-in for the Teensy: streams the engine's frames over UDP and takes key datagrams, in real time."""

import argparse
import json
import socket
import time

from .env import DoomEnv, palette
from .link import KEY, address, chunks


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wad", required=True)
    p.add_argument("--map", type=int, default=1)
    p.add_argument("--skill", type=int, default=3)
    p.add_argument("--frames-to", default="127.0.0.1:50600")
    p.add_argument("--keys-on", default="127.0.0.1:50602")
    p.add_argument("--demo", action="store_true", help="start in the demo loop, as the Teensy does, and wait for a new game")
    p.add_argument("--seconds", type=float, default=300)
    a = p.parse_args()
    env, pal, to = DoomEnv(a.wad, 0 if a.demo else 1, a.map, a.skill), palette(a.wad), address(a.frames_to)
    keys = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    keys.bind(address(a.keys_on))
    keys.setblocking(False)
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for _ in range(50):
        env.step(labels=False)
    due, result, begun = time.monotonic(), "time", not a.demo
    for seq in range(int(a.seconds * 30)):
        try:
            while True:
                d = keys.recv(64)
                if len(d) < KEY.size:
                    continue
                magic, pressed, code = KEY.unpack_from(d)
                if magic == b"DKEY" and code != ord("y"):
                    env.press(pressed, code)
        except BlockingIOError:
            pass
        s = env.step(labels=False)
        begun = begun or bool(s.playing)
        if begun and (s.dead or not s.in_level or s.map != a.map):
            result = "dead" if s.dead else "exit"
            break
        for d in chunks(seq, env.pixels, pal):
            out.sendto(d, to)
        due += 1 / 30
        time.sleep(max(0, due - time.monotonic()))
    print(json.dumps(dict(result=result, seconds=round(seq / 30, 1), kills=s.kills, health=s.health)))


if __name__ == "__main__":
    main()
