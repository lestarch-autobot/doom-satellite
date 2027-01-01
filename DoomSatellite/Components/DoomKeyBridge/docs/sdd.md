# Components::DoomKeyBridge

Python (fprime-python) component on DoomCoprocessor. A daemon thread receives `DKEY` datagrams (`>4sBB`: magic,
pressed flag, `Doom.DoomKey` code) from `doom-satellite-view` or the DOOM player on `DOOM_KEY_BIND` (default
`127.0.0.1:50602`) and invokes `keyDownOut` / `keyUpOut` (`Doom.KeyEvent`). The topology connects those to
`hub.serialIn[0..1]`; DoomFlight connects `hub.serialOut[0..1]` to `doom.keyDownIn` / `doom.keyUpIn`, so a key reaches
the engine's input queue without going through the command dispatcher. Codes that are not `Doom.DoomKey` enumerators
raise `KeyRejected` (throttled). `KeysSent` counts forwarded presses and releases.

## Keys do not outlive their sender

The engine keeps a key down until it is told otherwise, so a sender that is killed while holding keys, or a release
datagram that is lost, would leave a key down for good. The bridge keeps, for every key it has pressed and not
released, the arrival time of the last press datagram for it:

- **Press of a key that is not held:** forwarded as a key-down.
- **Press of a key that is held:** confirms the key (restarts its timer) and is not forwarded as such. The engine acts on
  every key-down it is given: in the menus a second key-down is a second action, and `PAUSE` toggles.
- **Release of a held key:** forwarded as a key-up.
- **Release of a key that is not held:** forwarded once if the bridge has not released that key since the key was
  last pressed through it (the engine may hold it from a bridge that was restarted), otherwise dropped. At most one
  key-up per key code can therefore leave the bridge without a press before it.
- **Every `CHECK_SECONDS` (0.1 s):** each held key whose last press datagram is older than the time-out is released
  with a key-up; `KeysTimedOut` is raised and a line is printed.

Each key has its own timer. Datagrams for other keys, datagrams from a second sender and rejected datagrams do not
keep a key held.

A key is recorded as held only after its key-down port call returned, and no datagram or failed port call ends the
listener thread (the first five failures print a traceback). A press that arrives before F Prime has connected the
component is therefore neither forwarded nor held, and the next press datagram for that key presses it.

### What a sender has to do

A sender that holds a key must send the press of that key again, more often than the time-out. The time-out is
`KEY_TIMEOUT_SECONDS` = 1 s, or the `DOOM_KEY_TIMEOUT` environment variable in seconds. A key is released between 1.0
and 1.1 s after its last press datagram.

- `doom-satellite-view` sends the press of every held key again each 0.25 s: three repeats in a row can be late or
  lost before a held key drops.
- A sender that repeats a held key less often than once a second, or not at all, has that key released after a
  second and pressed again by its next repeat. For a player that repeats the state of one key per 0.1 s in turn over
  nine keys (each key once in 0.9 s), 1 s leaves no margin: either it sends the presses of all its held keys each
  time (recommended: every 0.3 s or faster), or the bridge is started with a longer `DOOM_KEY_TIMEOUT` (2.5 s
  tolerates one lost repeat at 0.9 s).

One second is a compromise that prefers letting go: at 30 engine tics a second it is 30 tics of a key held after its
sender died.

### Coprocessor or link lost: KeyWatchdog

The bridge cannot release anything when its own process, the coprocessor or the link to DoomFlight is lost.
`Components::KeyWatchdog` on DoomFlight covers that: it releases a key 0.40 to 0.50 s after the last key-down for it.
So, with every check (0.1 s), the bridge sends the key-down of each key still held over the hub again; the watchdog
absorbs these and the engine sees one press. They are not counted in `KeysSent`.

DoomFlight firmware without `KeyWatchdog` (4135b3f and before) would hand every one of these to the engine as a new
press. With such firmware the bridge must be started with `DOOM_KEY_REFRESH=0`.

| Name | Kind | Description |
| --- | --- | --- |
| `KeyRejected` | event, WARNING_LO | A datagram carried a code that is not a `Doom.DoomKey` enumerator |
| `KeysTimedOut` | event, WARNING_HI, at most 5 a minute | Held keys released because they were not confirmed |
| `KeysSent` | telemetry | Presses and releases forwarded |
| `KeysTimedOut` | telemetry | Keys released because they were not confirmed |

The bridge's events go to DoomFlight over the hub; DoomCoprocessor has no telemetry downlink, so the counters are
visible only on the console line above.

Verification: `test/int/key_bridge_test.py` runs the built DoomCoprocessor against a UDP socket standing in for
DoomFlight's hub and checks the port calls that real `DKEY` datagrams produce.
