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
| KEY-WATCHDOG-006 | After a key has timed out, the next key-down for it shall be forwarded as a new press. | Unit test |
| KEY-WATCHDOG-007 | The component shall allocate no memory and shall do a bounded amount of work per call. | Inspection |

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

The state is one countdown byte per possible `U8` key code (256 bytes), zero for a key that is not held.

- **`keyDownIn`** sets the key's countdown to `TIMEOUT_CYCLES`. If the key was not held the key-down is forwarded;
  if it was, the call is a repeat and is only counted (`KeyRepeats`). Repeats must not reach the engine: DOOM acts on
  every key-down in its menus, and the engine's key queue holds 64 entries.
- **`keyUpIn`** clears the key's countdown and always forwards the key-up. A key-up for a key that is already up does
  nothing in the engine, and dropping one in error would leave a key down.
- **`schedIn`** decrements the countdown of every held key and sends a key-up for each that reaches zero, in
  ascending code order, then one `KeysTimedOut` event with their number. With no key held the table is not scanned.

A key is therefore released more than `TIMEOUT_CYCLES - 1` and at most `TIMEOUT_CYCLES` cycle periods after its last
key-down arrived. The countdown is per key and not per sender, so a key whose key-up was lost while the sender keeps
other keys alive is released too.

The sender and this component can disagree for a moment, always towards "released":

- A key timed out here that the sender still holds is pressed again by the sender's next repeat (006). In a menu that
  is a second press of the key.
- A key held here while the engine was reset or stopped is up in the engine; the repeats are absorbed here, so it
  stays up until the sender releases and presses it again.
- A code that is not a `Doom.DoomKey` enumerator is forwarded and not tracked. It cannot arrive over the hub (the
  port's deserializer refuses it) and the engine rejects it with its own `KeyRejected` event.

Not covered: the engine drops input when its key queue is full (`KeyEventsDropped`), including a key-up sent from
here. Repeats do not add to that queue, and the component's own traffic is at most one key-up per held key.

### 3.3 Time-out

`TIMEOUT_CYCLES` is 5 and DoomFlight drives `schedIn` from `rateGroup10Hz` (every third DOOM cycle, 99 ms), so a key
is released 0.40 to 0.50 s after the last key-down for it arrived, that is 12 to 15 engine tics at 30 Hz.
`keyBridge` repeats every held key each 0.1 s.

The key path in this repository is `keyBridge` -> GenericHub -> UDP over the Teensy's Ethernet. It has no radio in
it; the Teensy's only other link is the USB CDC downlink. The numbers come from that link:

- One lost or late repeat must not drop a key. With a 0.1 s repeat and 0.40 s of guaranteed hold, two repeats in a
  row can be lost, or the bridge's Python thread can stall for 0.3 s, before a held key is released.
- Releasing early is the cheaper error: the next repeat presses the key again at most 0.1 s later, while a key that
  stays down for another second walks the player on. The time-out is the shortest that still tolerates two losses.
- The time is counted in executed `schedIn` cycles. A cycle the rate group skips (`RgCycleSlips`) lengthens it by one
  period.

Neither the loss nor the latency of the hub link has been measured for this purpose. If the hub is moved to a slower
or lossier link (a radio), both the repeat period in `DoomKeyBridge.py` and `TIMEOUT_CYCLES` have to be chosen again
from what that link delivers.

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
| `KeyRepeats` | `U32` | Key-downs received for keys already held since boot |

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
| `Timeout.PressAfterTimeoutIsForwarded` | 006 |
| `Timeout.EveryKeyIsReleased` | 003, 005 |
| `Timeout.IdleCyclesDoNothing` | 005 |

The unit tests drive the ports directly. The component has not been run on the Teensy, and the two threads of 3.4
are not exercised together by the tests.
