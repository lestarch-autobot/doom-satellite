# First flash and soak of the KeyWatchdog firmware

Bench procedure for the first run of this branch on the Teensy 4.1. It adds `Components::KeyWatchdog` and the
engine-tick frame numbering of `FrameStreamer` to the firmware; neither has run on the board. Do the steps in order
and stop at the first check that fails; section 7 puts the measured firmware back.

Written without the board. Two things in it are taken on trust and are marked **[unverified]**:

- that programming a firmware-only hex leaves the WAD partition as it is (stated in the repository README, section 3);
- that holding the Teensy's program button for about 15 s erases the whole flash (PJRC's documented behavior of the
  Teensy 4.x; not tried here).

## 0. What must not be lost

The WAD is in a LittleFS partition of the program flash, 0x100000 to 0x7C0000 (`boards/teensy41.overlay`), together
with any file uploaded from the ground under `/lfs`. The firmware occupies 0x000000 to 0x100000.

- Flash **`build-artifacts/zephyr.hex`** only. It has no record in the partition.
- Do **not** flash a hex made by `doom-satellite-merge-wad` unless section 7.2 says so: it rewrites the whole
  partition, which keeps `doom1.wad` and deletes every uploaded file.
- Do **not** hold the program button: press it for less than a second. A long press erases everything **[unverified]**.
- Do not power the board off while `teensy_loader_cli` runs.

## 1. Before touching the board

On the build machine, with the repository's `fprime-venv` active:

```bash
git status --short                      # empty
git rev-parse HEAD                      # write it down
fprime-util generate && fprime-util build -j"$(nproc)"
python3 - <<'PY'
from intelhex import IntelHex
hex_file = IntelHex("build-artifacts/zephyr.hex")
low, high = hex_file.minaddr() - 0x60000000, hex_file.maxaddr() - 0x60000000
print(f"firmware 0x{low:06X}..0x{high:06X}")
assert low == 0 and high < 0x100000, "the firmware reaches into the WAD partition: do not flash"
PY
```

Expected: the build's memory table shows FLASH below 100 %, DTCM at or below 125 KB of 128 KB, and the script prints
a range that ends below `0x100000` (0x0C9D17 in the build this was written against).

Build the firmware to go back to, now, in a second clone, and keep both files:

```bash
git clone --recurse-submodules https://github.com/doom-satellite/doom-satellite.git ../doom-satellite-main
# in that clone, at 77f92cf (main): the firmware measured on the hardware, same build commands
cp ../doom-satellite-main/build-artifacts/zephyr.hex ~/DoomFlight-rollback.hex
cp build-artifacts/zephyr.hex ~/DoomFlight-keywatchdog.hex
fprime-get-doom -o ~/doom1.wad         # only needed for 7.2
```

Build the coprocessor of this branch on the Jetson (README section 6) and run its tests there:

```bash
pytest DoomSatellite/Components/DoomKeyBridge/test/int/key_bridge_test.py \
       DoomSatellite/Components/DoomFrameReader/test/int/frame_stream_test.py
```

## 2. Record the state of the board before the flash

With the firmware that is on the board (main), `fprime-yamcs` running and DOOM playing:

1. `DoomSubtopology.doom.State` is `RUNNING`. This shows the WAD is readable now.
2. `FileHandling.fileManager.ListDirectory` of `/lfs`: note every file and size from its events. This is the
   list to compare with after the flash.
3. Run the soak logger for 10 minutes as the baseline and keep the CSV:
   `doom-satellite-soak --windows 10 ~/soak-before.csv`.
4. Stop `fprime-yamcs` and every other program that has `/dev/ttyACM0` open.

## 3. Flash

```bash
teensy_loader_cli --mcu=TEENSY41 -w -v ~/DoomFlight-keywatchdog.hex
```

Then press the program button briefly (or use `Zephyr.ZephyrTouchReset` before stopping the ground system). The
loader reports the number of bytes it programmed; it must be the firmware size from step 1, not several megabytes.

## 4. First boot

Start `fprime-yamcs`. Within a minute of the board enumerating:

| Check | Expected | If not |
| --- | --- | --- |
| `DoomSubtopology.doom.State` | `RUNNING`, with `EngineStarted` | `WadUnavailable` / `WadInvalid`: the partition was lost, go to 7.2 |
| `/lfs` listing | the same files and sizes as in step 2 | go to 7.2, then upload the missing files again |
| `DoomFlight.keyWatchdog.KeysHeld` | 0 | stop, go to 7.1 |
| `DoomFlight.keyWatchdog.KeyTimeouts`, `KeyRepeats` | 0 | stop, go to 7.1 |
| `DoomFlight.rateGroupDoom.RgCycleSlips`, `rateGroup10Hz.RgCycleSlips` over 5 minutes | no worse than `soak-before.csv` | note it; continue only if the engine plays |
| Events | no `FATAL`, no assert, no `EngineFault` | stop, go to 7.1 |

Leave it idle for 5 minutes. DTCM is at 97.66 % in the build, so a stack overflow or an assert here is the first
thing to look for on the Zephyr console.

## 5. Key path

Start the coprocessor on the Jetson **with refresh on**; without it every key is released after about 1 s:

```bash
DOOM_KEY_REFRESH=1 python3 build-artifacts/python/fsw_main.py -a <teensy address> -f 127.0.0.1:50600
doom-satellite-view --source udp --bind 127.0.0.1:50600 --keys 127.0.0.1:50602
```

In each case watch the picture and the `KeyWatchdog` telemetry packet.

| # | Do | Expected |
| --- | --- | --- |
| 5.1 | Tap a movement key | one step; `KeysHeld` 1 then 0; `KeyTimeouts` unchanged |
| 5.2 | Hold forward for 30 s | moves the whole time; `KeysHeld` 1; `KeyRepeats` rises by about 10 a second; `KeyTimeouts` unchanged |
| 5.3 | Open the menu (Escape), press Down once and hold it 5 s | the cursor moves one entry, not more |
| 5.4 | Press and hold Tab 5 s | the automap opens once and stays open |
| 5.5 | Hold forward and fire; `kill -9` the viewer | the player stops within about 1.1 s (released by the bridge); `KeyTimeouts` unchanged |
| 5.6 | Hold forward; `kill -9` the coprocessor (`fsw_main.py`) | stops within 1.0 s; one `KeysTimedOut` event with count 1; `KeyTimeouts` +1; `KeysHeld` 0 |
| 5.7 | Restart the coprocessor and the viewer, press forward | moves again |
| 5.8 | Hold forward and fire; pull the Ethernet cable | stops within 1.0 s; `KeysTimedOut` count 2; `KeyTimeouts` +2 |
| 5.9 | Keep holding, plug the cable in again | the player stays still until the keys are let go and pressed again |
| 5.10 | Hold forward; stop the coprocessor with Ctrl-C, and once more with two Ctrl-C in a row | stops at once; `KeyTimeouts` unchanged; the coprocessor prints `1 held key(s) released` and `Exiting...` |
| 5.11 | Start the coprocessor **without** `DOOM_KEY_REFRESH`, hold forward 5 s | moves for 0.9 to 1.0 s and stops; `KeyTimeouts` +1. This is the safe default, not a fault |

Any key that stays down after its sender is gone fails the run: release it with `Doom.KeyUp` from the ground and
go to 7.1.

## 6. Frame numbers and soak

Frame numbers, with the coprocessor and the viewer running:

1. Play for 2 minutes. The coprocessor prints `frameStream: frames=... incomplete=... behind=...`. `incomplete`
   counts frames lost on the link and should stay near zero on the bench cable; `behind` counts engine frames that
   were drawn and not sent.
2. Start a new game from the menu, so that a screen wipe runs. The sequence must not jump by the length of the wipe:
   `behind` rises by no more than a few frames across it.
3. Send `frameStreamer.SET_RATE 2`: `frames` now rises at about 15 a second and `behind` by about one for each
   frame received. Send `SET_RATE 1` to put it back.

Soak, at least 2 hours, with a player (a person at the viewer or the DOOM player) that holds keys through level
loads:

```bash
doom-satellite-soak --notes ~/soak-notes.txt ~/soak-keywatchdog.csv
```

The logger does not record the `KeyWatchdog` channels. Note `KeysHeld`, `KeyTimeouts` and `KeyRepeats` from YAMCS at
the start, at every level change and at the end, and append a line to `~/soak-notes.txt` each time.

| Pass when | Meaning if not |
| --- | --- |
| `KeyTimeouts` does not rise while the sender is alive and `KeyRepeats` is rising | `TIMEOUT_CYCLES` (10, 0.9 to 1.0 s) is too short for the stalls of this link or of a level load: record the longest gap and choose it again (KeyWatchdog SDD 3.3) |
| no key is seen stuck down or dropped while held, also across level loads | as above, or a fault in the component |
| no `KeyQueueOverflow` event from the engine | a key-up can have been dropped (KeyWatchdog SDD 3.2.1) |
| `RgCycleSlips` of `rateGroupDoom` and `rateGroup10Hz` per minute and `RgMaxTime` no worse than `soak-before.csv` | the component or the numbering costs engine time |
| no `FATAL`, assert, reset or `EngineFault` in 2 hours | stop, go to 7.1 |

At the end repeat 5.6 and 5.8 once, then the `/lfs` listing of step 2.

Report: the commit, both CSV files, the notes file, the result of every row of sections 4 to 6, and the longest
stall seen.

## 7. Going back

### 7.1 Firmware only

```bash
teensy_loader_cli --mcu=TEENSY41 -w -v ~/DoomFlight-rollback.hex
```

Run the coprocessor without `DOOM_KEY_REFRESH` against it (the default): that firmware presses a key again on every
repeated key-down. Check `State` `RUNNING` and the `/lfs` listing as in section 4.

### 7.2 The WAD partition was lost

Only when `WadUnavailable` or `WadInvalid` is raised, or the listing of `/lfs` fails. This rewrites the partition
and deletes the uploaded files:

```bash
doom-satellite-merge-wad ~/DoomFlight-rollback.hex ~/doom1.wad ~/DoomFlight-rollback-wad.hex
teensy_loader_cli --mcu=TEENSY41 -w -v ~/DoomFlight-rollback-wad.hex
```

Then upload the files noted in step 2 again, and record that the firmware-only flash did not keep the partition:
the README says it does.
