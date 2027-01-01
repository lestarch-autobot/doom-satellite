module Components {

  @ Releases held DOOM keys whose sender has gone quiet.
  @
  @ Sits between a key source that can disappear (the GenericHub link to DoomCoprocessor) and the engine's keyDownIn /
  @ keyUpIn ports. A key-down is forwarded once and then has to be repeated by the sender: every repeat restarts that
  @ key's countdown and is not forwarded, and a key whose countdown runs out on schedIn is released with a key-up
  @ and stays up, whatever key-downs follow, until its key-up arrives.
  @ Key-ups are always forwarded. State is one countdown byte per key code; nothing is allocated.
  passive component KeyWatchdog {

    # ----------------------------------------------------------------------
    # Ports
    # ----------------------------------------------------------------------

    @ Key pressed, or the repeat that keeps a pressed key held
    sync input port keyDownIn: Doom.KeyEvent

    @ Key released
    sync input port keyUpIn: Doom.KeyEvent

    @ Countdown cycle: releases every held key not repeated within KeyWatchdog::TIMEOUT_CYCLES cycles
    sync input port schedIn: Svc.Sched

    @ Key pressed (first key-down of a held key only)
    output port keyDownOut: Doom.KeyEvent

    @ Key released, by the sender or by the countdown
    output port keyUpOut: Doom.KeyEvent

    # ----------------------------------------------------------------------
    # Events
    # ----------------------------------------------------------------------

    @ Held keys were released because their key-downs stopped being repeated
    event KeysTimedOut(
                        count: U8 @< Keys released in this cycle
                      ) \
      severity warning high \
      format "Key sender quiet: {} held key(s) released" \
      throttle 5 every {seconds = 60}

    # ----------------------------------------------------------------------
    # Telemetry
    # ----------------------------------------------------------------------

    @ Keys currently held
    telemetry KeysHeld: U8 update on change

    @ Keys released by the countdown since boot
    telemetry KeyTimeouts: U32 update on change

    @ Key-downs received and not forwarded since boot: repeats for keys already held (evidence that the repeats of
    @ the sender arrive) or timed out
    telemetry KeyRepeats: U32 update on change

    # ----------------------------------------------------------------------
    # Standard ports
    # ----------------------------------------------------------------------

    @ Event port
    event port eventOut

    @ Text event port
    text event port textEventOut

    @ Telemetry port
    telemetry port tlmOut

    @ Time get port
    time get port timeCaller

  }

}
