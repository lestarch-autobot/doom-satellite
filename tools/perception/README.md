# perception

Plays DOOM from the Teensy's frames alone. A small network turns each 320x200 palette-index frame into wall distances,
doors, switches, enemies, items and slime. A position filter works out where the player is from those distances, the pictures and
the keys it sent. A rule-based pilot picks the keys. Neither the filter nor the pilot reads the WAD's level data or engine state.

It was built and tested for E1M1 at normal skill, and it does not finish the other levels yet. It has only run on the Linux engine and
a stand-in for the Teensy, not on the Teensy itself.

## Play on the Teensy

Runs on the Jetson (or any Linux computer) next to `DoomCoprocessor`, which needs the full-frame stream from
[#10](https://github.com/doom-satellite/doom-satellite/pull/10). Nothing has to be compiled for this part.

```bash
cd tools/perception
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt --extra-index-url https://download.pytorch.org/whl/cpu

# in another terminal, from the #10 checkout: takes frames on 50601 and keys on 50602, forwards whole frames to 50600
python3 build-artifacts/python/fsw_main.py -a <teensy address> -f 127.0.0.1:50600

python -m doom_perception.play --wad doom1.wad --watch-only          # reads frames, sends no key
python -m doom_perception.play --wad doom1.wad --new-game            # starts E1M1 through the menus and plays it
```

`play` uses the trained network in `doom_perception/net.pt`; `--weights` picks another. It reads the WAD only for the palette and
the status bar digits. Without `--new-game`, the player must be standing untouched at the start of a level. To watch, add
`--copy-to 127.0.0.1:50610` and run `doom-satellite-view --bind 127.0.0.1:50610 --keys ''`.

With `--new-game` it checks that the level really started before it plays, because DOOM's own demos look the same. It then turns to and
fro for three seconds to measure how late its keys take effect.

It releases every key when no frame arrives for half a second, and when it stops: on Ctrl-C or a normal `kill`, after `--give-up`
seconds without a frame (30), when the game restarts, when the player dies, or when the level is finished. It cannot do so if it is
killed with `kill -9` or the computer loses power, and `DoomKeyBridge` in #10 has no timeout of its own. Then the last keys stay down
until something releases them. Each key's state is repeated about once a second, so a lost datagram is put right.

It ends with one line of results; `ms_p95` above 33 means it could not keep up with every frame.

## Setup for the Linux engine

Only for training, scoring and test flights.

```bash
git submodule update --init --recursive lib/fprime-stress
cd tools/perception
python3 -m venv venv && . venv/bin/activate && pip install -r requirements.txt
bash engine/build.sh        # stock doomgeneric as a shared library; DOOMGENERIC_DIR overrides the source path
export WAD=/path/to/doom1.wad
```

## Train and score

E1M1 is the test level and is left out of the training maps by default.

```bash
export FREEDOOM=/path/to/freedoom1.wad
D="python -m doom_perception.dataset"
$D --wad $WAD --out data/train/a --frames 96000 --shards 16 --seed 101
$D --wad $WAD --out data/train/b --frames 72000 --shards 8 --seed 2 --shuffle            # random textures
$D --wad $FREEDOOM --out data/train/c --frames 60000 --shards 24 --seed 3 --foreign \
    --maps 11 12 13 14 15 16 17 18 21 22 23 24 25 26 27 28                               # other art, distances only
$D --wad $WAD --out data/train/d --frames 60000 --shards 24 --seed 77 --facing           # doors and switches
$D --wad $WAD --out data/train/e --frames 40000 --shards 16 --seed 78 --facing --swap-switches  # switches drawn with random switch art, E1M1's included
python -m doom_perception.train --data data/train --wad $WAD --out data/first.pt --batch 64 --steps 60000

# a second round, which carries on from the first with a third more pictures
$D --wad $WAD --out data/train/f --frames 48000 --shards 16 --seed 201
$D --wad $WAD --out data/train/g --frames 24000 --shards 8 --seed 202 --shuffle
$D --wad $WAD --out data/train/h --frames 36000 --shards 12 --seed 203 --facing --swap-switches
python -m doom_perception.train --data data/train --wad $WAD --out data/net.pt --resume data/first.pt --batch 64 --steps 80000 --lr 1.5e-3

# fights at Ultra-Violence and Nightmare, for the next round; not in net.pt yet
$D --wad $WAD --out data/train/i --frames 80000 --shards 32 --seed 901 --skills 4 5 --enemies
$D --wad $WAD --out data/train/j --frames 20000 --shards 8 --seed 902 --skills 4 5 --enemies --shuffle
# small, far imps, half of them on ledges; train with --far-weight 4 so a missed far enemy costs more
$D --wad $WAD --out data/train/k --frames 40000 --shards 16 --seed 903 --skills 3 4 --enemies --far-imps 300 900

$D --wad $WAD --out data/test --maps 11 --test-level --frames 6000 --shards 6 --seed 501              # E1M1
python -m doom_perception.evaluate --data data/test --wad $WAD --weights data/net.pt
```

The included network was trained in these two rounds (two shards of `c` were lost), on a GPU, with `--width 32`. The commands have not
been rerun as written.

## Fly

```bash
# repeated E1M1 runs inside one process; without --weights, perception and position are engine truth. `--delay 1 --miss 0.1` copies a slower link
python -m doom_perception.fly --wad $WAD --weights --seeds 12 --seconds 240

# the live player against a stand-in for the Teensy, starting from the demo loop
python -m doom_perception.standin --wad $WAD --demo &
python -m doom_perception.play --wad $WAD --new-game
```

Tests, which need no WAD or engine build: `python -m unittest discover -s tests -t .`
