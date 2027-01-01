"""
Components.DoomKeyBridge: viewer keyboard -> Doom.KeyEvent ports.

Receives ``DKEY`` datagrams (``>4sBB``: magic, pressed, Doom.DoomKey code) from doom-satellite-view on the host:port
named by the DOOM_KEY_BIND environment variable (default 127.0.0.1:50602) and invokes keyDownOut / keyUpOut with the
decoded Doom.DoomKey. The listener is a daemon thread; the port calls run on it and reach DoomFlight through the hub.

Keys do not stay down when their sender goes away. The bridge keeps the set of keys it has pressed and, every
REPEAT_SECONDS while any is held, either repeats their key-downs to DoomFlight (whose keyWatchdog releases a key that
stops being repeated, which covers the loss of this process, this machine or the link) or, when no valid datagram has
arrived for SENDER_TIMEOUT_SECONDS, releases them all (which covers the loss of the sender: a killed player, a closed
viewer). A sender holding a key must therefore keep sending: any valid datagram counts. See docs/sdd.md.
"""
import os
import socket
import struct
import threading
import time

from DoomKeyBridgeBaseAc import DoomKeyBridgeBase
import fprime_py

KEY_HEADER = struct.Struct(">4sBB")
KEY_MAGIC = b"DKEY"
DEFAULT_BIND = "127.0.0.1:50602"
# Period of the key-down repeats sent to DoomFlight while keys are held, and of the check for a quiet sender
REPEAT_SECONDS = 0.1
# Held keys are released when no valid datagram has arrived for this long
SENDER_TIMEOUT_SECONDS = 1.0


class DoomKeyBridge(DoomKeyBridgeBase):
    """Forward viewer key datagrams as Doom.KeyEvent port calls"""

    def __init__(self):
        super().__init__()
        self.keys_sent = 0
        self.keys_timed_out = 0
        self.held = {}  # code -> Doom.DoomKey of every key pressed and not yet released, used on the listener thread only
        self.heard = time.monotonic()  # arrival of the last valid datagram
        self.codes = {int(member.value): member for member in fprime_py.Doom.DoomKey.T.__members__.values()}
        bind = os.environ.get("DOOM_KEY_BIND", DEFAULT_BIND)
        host, _, port = bind.rpartition(":")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host or "127.0.0.1", int(port)))
        print(f"keyBridge: listening for DKEY datagrams on {bind}", flush=True)
        threading.Thread(target=self._listen, name="keyBridge", daemon=True).start()

    def _listen(self):
        next_repeat = time.monotonic() + REPEAT_SECONDS
        while True:
            # Wake for a datagram or for the next repeat, whichever is first (a zero timeout would mean non-blocking)
            self.sock.settimeout(max(0.001, next_repeat - time.monotonic()))
            try:
                data = self.sock.recv(64)
            except socket.timeout:
                data = None
            now = time.monotonic()
            if data is not None:
                self._datagram(data, now)
            if now >= next_repeat:
                next_repeat = now + REPEAT_SECONDS
                self._repeat(now)

    def _datagram(self, data, now):
        """Forward the key change a datagram carries; a datagram that changes nothing only shows the sender is alive"""
        if len(data) < KEY_HEADER.size:
            return
        magic, pressed, code = KEY_HEADER.unpack_from(data)
        if magic != KEY_MAGIC:
            return
        member = self.codes.get(code)
        if member is None:
            self.log_WARNING_LO_KeyRejected(code)
            return
        self.heard = now
        if pressed and code not in self.held:
            self.held[code] = fprime_py.Doom.DoomKey(member)
            self.keyDownOut_out(0, self.held[code])
        elif not pressed and code in self.held:
            self.keyUpOut_out(0, self.held.pop(code))
        else:
            return
        self.keys_sent += 1
        self.tlmWrite_KeysSent(self.keys_sent)

    def _repeat(self, now):
        """Repeat the key-downs of the held keys to DoomFlight, or release them all when the sender has gone quiet"""
        if not self.held:
            return
        if now - self.heard <= SENDER_TIMEOUT_SECONDS:
            for key in self.held.values():
                self.keyDownOut_out(0, key)
            return
        count = len(self.held)
        for key in self.held.values():
            self.keyUpOut_out(0, key)
        self.held.clear()
        self.keys_timed_out += count
        self.tlmWrite_KeysTimedOut(self.keys_timed_out)
        self.log_WARNING_HI_SenderQuiet(count)
        print(f"keyBridge: no key datagram for {SENDER_TIMEOUT_SECONDS} s, released {count} held key(s)", flush=True)
