module Components {

  @ fprime-python
  @
  @ Python bridge from the viewer's keyboard to the engine's key ports (the "fprime-python" annotation line above
  @ marks the component as Python-implemented, DoomKeyBridge.py). Listens for key datagrams from doom-satellite-view
  @ on a UDP port and invokes keyDownOut / keyUpOut, which DoomCoprocessor wires into the GenericHub so they arrive at
  @ DoomFlight's keyWatchdog and from there at doom.keyDownIn / keyUpIn.
  @
  @ While keys are held the bridge repeats their key-downs on keyDownOut (DoomFlight's keyWatchdog releases a key that
  @ stops being repeated) and releases them all when the sender has been quiet for a second (docs/sdd.md).
  passive component DoomKeyBridge {

    @ Key pressed, and the repeats that keep it held
    output port keyDownOut: Doom.KeyEvent

    @ Key released
    output port keyUpOut: Doom.KeyEvent

    @ A datagram carried a code that is not a Doom.DoomKey enumerator
    event KeyRejected(
                       code: U8 @< Rejected key code
                     ) severity warning low \
      format "Key code {} rejected" \
      throttle 5

    @ The sender of the key datagrams went quiet with keys held, and they were released
    event SenderQuiet(
                       count: U8 @< Keys released
                     ) severity warning high \
      format "Key sender quiet: {} held key(s) released" \
      throttle 5 every {seconds = 60}

    @ Key presses and releases forwarded (repeats not counted)
    telemetry KeysSent: U32

    @ Keys released because the sender went quiet
    telemetry KeysTimedOut: U32

    event port eventOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller
  }
}
