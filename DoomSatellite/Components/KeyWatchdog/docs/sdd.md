# Components::KeyWatchdog

## 1. Introduction

`Components::KeyWatchdog` is a passive component that sits between a key source that can disappear and the DOOM
engine's `keyDownIn` / `keyUpIn` ports, and releases a held key when its source stops saying that it is held.

In DoomFlight the source is DoomCoprocessor's `keyBridge`, reached over the GenericHub (`hub.serialOut[0..1]`). The
engine keeps a key down until it is told otherwise, so without this component the keys held at the moment the
coprocessor loses power, its process dies or the link drops stay down for good. `Doom::DoomEngine` lives in
fprime-stress and is not changed; the ground's `Doom.KeyDown` / `Doom.KeyUp` commands go to the engine directly and
are not watched.

## 2. Requirements

| Requirement | Description | Verification |
| --- | --- | --- |
| KEY-WATCHDOG-001 | The component shall forward the first key-down of a key on `keyDownOut` and shall not forward further key-downs of a key it holds. | Unit test |
| KEY-WATCHDOG-002 | The component shall forward every key-up on `keyUpOut`, whether or not it holds the key. | Unit test |
| KEY-WATCHDOG-003 | The component shall release a held key, with one key-up on `keyUpOut`, on the `TIMEOUT_CYCLES`-th `schedIn` cycle after the last key-down received for that key, and not earlier. | Unit test |
| KEY-WATCHDOG-004 | Each key shall time out on its own: a key-down for one key shall not keep another key held. | Unit test |
| KEY-WATCHDOG-005 | The component shall emit `KeysTimedOut` with the number of keys released in a cycle, and report the keys held, the keys timed out and the repeats received as telemetry. | Unit test |
| KEY-WATCHDOG-006 | After a key has timed out, key-downs for it shall not be forwarded until a key-up for it has arrived; the key-down after that key-up shall be forwarded as a new press. | Unit test |
| KEY-WATCHDOG-007 | The component shall allocate no memory and shall do a bounded amount of work per call. | Inspection |
| KEY-WATCHDOG-008 | With key events and `schedIn` arriving on different threads, the component shall never forward a key-down for a key whose last forwarded event was a key-down. | Unit test |

## 3. Design

### 3.1 Ports

| Kind | Name | Type | Description |
| --- | --- | --- | --- |
| `sync input` | `keyDownIn` | `Doom.KeyEvent` | Key pressed, or the repeat that keeps it held |
| `sync input` | `keyUpIn` | `Doom.KeyEvent` | Key released |
| `sync input` | `schedIn` | `Svc.Sched` | Countdown cycle |
| `output` | `keyDownOut` | `Doom.KeyEvent` | First key-down of a held key |
| `output` | `keyUpOut` | `Doom.KeyEvent` | Key released by the sender or by the countdown |

### 3.2 Behavior

The state is one byte per possible `U8` key code (256 bytes): zero for a key that is up, the cycles left for a key
that is held, and the mark `LAPSED` (255) for a key that timed out and has not been let go since.

- **`keyDownIn`** for a key that is up sets its countdown to `TIMEOUT_CYCLES` and forwards the key-down. For a held
  key it restarts the countdown, and for a lapsed key it does nothing; both are only counted (`KeyRepeats`). Repeats must not reach the engine: DOOM acts on
  every key-down in its menus, and the engine's key queue holds 64 entries.
- **`keyUpIn`** makes the key up, held or lapsed, and always forwards the key-up. A key-up for a key that is already up does
  nothing in the engine, and dropping one in error would leave a key down.
- **`schedIn`** decrements the countdown of every held key and sends a key-up for each that reaches zero, in
  ascending code order, marking it lapsed, then one `KeysTimedOut` event with their number. With no key held the table is not scanned.

A key is therefore released more than `TIMEOUT_CYCLES - 1` and at most `TIMEOUT_CYCLES` cycle periods after its last
key-down arrived. The countdown is per key and not per sender, so a key whose key-up was lost while the sender keeps
other keys alive is released too.

A key that timed out stays up until its sender lets it go (006). The sender's repeats cannot be told from a press,
so forwarding the first repeat after a time-out would press the key a second time when the repeats were only late:
`PAUSE` would toggle back, `ENTER` and `USE` would act again. The price is that a key held through a gap longer than
the time-out stays up until it is let go and pressed again. That holds across a restart of the bridge too: the new
bridge forwards the key-up of a key it has not seen pressed.

### 3.2.1 What the component cannot know

The engine's key ports return nothing, so the component tracks what it forwarded, not what the engine holds. The
two differ in these cases, which cannot be closed without a change in `Doom::DoomEngine` (fprime-stress):

| Case | Engine | Here | Effect | Direction |
| --- | --- | --- | --- | --- |
| Engine drops a forwarded key-down: its 64-entry queue was full (`KeyQueueOverflow`), or it cleared the queue on a reset | up | held | Repeats are absorbed; the key stays up until it is let go and pressed again | released, safe |
| Engine is reset with a key-up still in its queue (the reset clears the queue) | down, if the reset keeps its key state; not checked | up or lapsed | as the dropped key-up below | held, unsafe |
| Engine drops a forwarded key-up: queue full | down | up or lapsed | **The key stays down** until the next key-up for it is forwarded | held, unsafe |
| Ground commands `Doom.KeyDown` / `Doom.KeyUp` go to the engine directly | as commanded | not seen | A key pressed by command is not watched | outside this component |

The unsafe case needs 64 key events queued within one engine tic. Repeats never reach the queue and the component's
own traffic is at most one key-up per held key, so it takes a flood from the sender; the engine reports it with
`KeyQueueOverflow` and `KeyEventsDropped`. Forwarding the repeats to make up for a dropped key-down was rejected: it
would press held keys again.

A code that is not a `Doom.DoomKey` enumerator is forwarded and not tracked. It cannot arrive over the hub (the
port's deserializer refuses it) and the engine rejects it with its own `KeyRejected` event.

### 3.3 Time-out

`TIMEOUT_CYCLES` is 10 and DoomFlight drives `schedIn` from `rateGroup10Hz` (every third DOOM cycle, 99 ms), so a
key is released 0.9 to 1.0 s after the last key-down for it arrived, that is 27 to 30 engine tics at 30 Hz.
`keyBridge`, started with `DOOM_KEY_REFRESH=1`, repeats every held key each 0.1 s.

The key path in this repository is `keyBridge` -> GenericHub -> UDP over the Teensy's Ethernet. It has no radio in
it; the Teensy's only other link is the USB CDC downlink. The reasons for the number:

- A time-out costs more here than a late release does. A key that timed out stays up until it is let go (3.2), so a
  time-out that fires on a live sender takes a held key away from the player. The repeats come from a Python thread
  over UDP and are taken by the hub's task on a Teensy that is busy while the engine loads a level, so gaps of some
  tenths of a second have to be expected. 0.9 s of guaranteed hold tolerates eight repeats lost in a row, or a stall
  of 0.8 s anywhere on the path. The earlier value of 5 cycles tolerated a stall of 0.3 s.
- It is the same second the bridge allows a key whose sender died (`KEY_TIMEOUT_SECONDS`), so losing the coprocessor
  or the link costs no more than losing the player does: at most 30 engine tics of a key held.
- The time is counted in executed `schedIn` cycles. A cycle the rate group skips (`RgCycleSlips`) lengthens it by one
  period.

Neither the loss nor the latency of the hub link has been measured for this purpose, and no gap on the Teensy during
a level load has been measured: the number is reasoned, not tuned. `KeyTimeouts` counting while a sender is alive and
`KeyRepeats` is rising means it is too short. If the hub is moved to a slower or lossier link (a radio), both the
repeat period in `DoomKeyBridge.py` and `TIMEOUT_CYCLES` have to be chosen again from what that link delivers.

A bridge that does not refresh (the default, for firmware without this component) still works against this
component, in the safe direction: every key is released after the time-out and stays up until pressed again.

### 3.4 Concurrency

`keyDownIn` / `keyUpIn` run on the hub receive thread and `schedIn` on the rate group thread. One mutex guards the
table and the counters and is held across the key output calls, so the engine receives a press and a time-out
release of the same key in the order in which the table changed. The engine's handlers only append to its own
mutex-guarded queue. The event and the telemetry are written after the mutex is released.

### 3.5 Events

| Name | Severity | Arguments | Description |
| --- | --- | --- | --- |
| `KeysTimedOut` | WARNING_HI, at most 5 a minute | `count` | Held keys released in one cycle because they were not repeated |

### 3.6 Telemetry

All three are written every cycle and emitted on change (`KeyWatchdog` packet in DoomFlight).

| Name | Type | Description |
| --- | --- | --- |
| `KeysHeld` | `U8` | Keys currently held |
| `KeyTimeouts` | `U32` | Keys released by the countdown since boot; counts every release, also those whose event was throttled |
| `KeyRepeats` | `U32` | Key-downs received and not forwarded since boot: for keys already held or lapsed |

## 4. Unit tests

| Test | Requirements |
| --- | --- |
| `Forward.PressAndReleasePassThrough` | 001, 002, 005 |
| `Forward.RepeatsAreAbsorbed` | 001, 005 |
| `Forward.UnheldKeyUpIsForwarded` | 002 |
| `Forward.InvalidCodeIsNotTracked` | 002 (untracked codes pass through) |
| `Timeout.ReleasesOnTheLastCycle` | 003, 005 |
| `Timeout.RepeatsKeepAKeyHeld` | 001, 003 |
| `Timeout.KeysTimeOutIndependently` | 003, 004, 005 |
| `Timeout.TimedOutKeyStaysUpUntilReleased` | 005, 006 |
| `Timeout.LateRepeatIsNotASecondPress` | 004, 006 |
| `Threads.SenderAndRateGroupTogether` | 003, 008 |
| `Timeout.EveryKeyIsReleased` | 003, 005 |
| `Timeout.IdleCyclesDoNothing` | 005 |

The unit tests drive the ports directly. `Threads.SenderAndRateGroupTogether` runs 20,000 rounds of key events on
one thread against `schedIn` on another, on Linux, and checks 008 and that every key is up once the sender stops.

Not verified, and to be done on the board before this firmware is merged, by the steps of
[first-flash-and-soak.md](../../../DoomFlight/docs/first-flash-and-soak.md):

- The component has never run on the Teensy. The two-thread test uses Linux threads and `Os::Mutex` for POSIX, not
  the Zephyr tasks and mutex of DoomFlight.
- DoomFlight's DTCM is at 125 of 128 KB in the build with this component (its state is 256 bytes plus counters).
  The headroom has not been measured running.
- A soak with a player holding keys through level loads, watching `KeyTimeouts`, `KeyRepeats` and `RgCycleSlips`, to
  confirm `TIMEOUT_CYCLES`.
- Pulling the Ethernet cable and killing the coprocessor with keys held, on the hardware.
