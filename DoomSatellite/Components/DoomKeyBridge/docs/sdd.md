# Components::DoomKeyBridge

Python (fprime-python) component on DoomCoprocessor. A daemon thread receives `DKEY` datagrams (`>4sBB`: magic,
pressed flag, `Doom.DoomKey` code) from `doom-satellite-view` or the DOOM player on `DOOM_KEY_BIND` (default
`127.0.0.1:50602`) and invokes `keyDownOut` / `keyUpOut` (`Doom.KeyEvent`). The topology connects those to
`hub.serialIn[0..1]`; DoomFlight connects `hub.serialOut[0..1]` through `keyWatchdog` to `doom.keyDownIn` /
`doom.keyUpIn`, so a key reaches the engine's input queue without going through the command dispatcher. Codes that
are not `Doom.DoomKey` enumerators raise `KeyRejected` (throttled). `KeysSent` counts forwarded presses and releases.

## Keys do not outlive their sender

The bridge keeps the set of keys it has pressed and not released. A press of a key already in the set, or a release
of one that is not, changes nothing and is not forwarded. Every `REPEAT_SECONDS` (0.1 s), while the set is not empty:

- **Sender heard within `SENDER_TIMEOUT_SECONDS` (1 s):** the key-down of every held key is sent again. On DoomFlight
  `Components::KeyWatchdog` absorbs these repeats and releases a key that stops being repeated within 0.5 s, which
  covers the loss of this process, of the coprocessor or of the link (see its SDD for the timing).
- **Sender quiet for longer:** every held key is released with a key-up, `SenderQuiet` is raised and a line is
  printed. This covers a sender that is killed or closed while holding keys.

"Heard" means any valid datagram, whether or not it changes a key. A sender that holds a key must therefore keep
sending: `doom-satellite-view` sends the press of every held key again each 0.25 s, and the player repeats the state
of one of its keys every third frame (0.1 s at 30 frames a second). One second allows three viewer repeats in a row
to be late. A sender that is alive but sends nothing for a second (the player while no frames reach it) has its keys
released and presses them again with its next repeat. A sender that does not repeat at all, such as a viewer or
player from before this change, cannot hold a key for longer than a second.

Worst case from the death of the sender to the key-up leaving the bridge: 1.1 s. There is one set and one timer for
all senders, so a second sender that keeps talking keeps the keys of a dead one held.

| Name | Kind | Description |
| --- | --- | --- |
| `KeyRejected` | event, WARNING_LO | A datagram carried a code that is not a `Doom.DoomKey` enumerator |
| `SenderQuiet` | event, WARNING_HI, at most 5 a minute | Held keys released because the sender went quiet |
| `KeysSent` | telemetry | Presses and releases forwarded, repeats not counted |
| `KeysTimedOut` | telemetry | Keys released because the sender went quiet |

The bridge's events go to DoomFlight over the hub; DoomCoprocessor has no telemetry downlink, so the counters are
visible only on the console line above.

Verification: `test/int/key_bridge_test.py` runs the built DoomCoprocessor against a UDP socket standing in for
DoomFlight's hub and checks the port calls that real `DKEY` datagrams produce (press, release, repeats, quiet-sender
release, rejected codes).
