"""
Components.DoomKeyBridge: viewer keyboard -> Doom.KeyEvent ports.

Receives ``DKEY`` datagrams (``>4sBB``: magic, pressed, Doom.DoomKey code) from doom-satellite-view on the host:port
named by the DOOM_KEY_BIND environment variable (default 127.0.0.1:50602) and invokes keyDownOut / keyUpOut with the
decoded Doom.DoomKey. The listener is a daemon thread; the port calls run on it and reach DoomFlight through the hub.

Keys do not stay down when their sender goes away or a release is lost. The bridge forwards a press once and then
expects it to be confirmed: every further press datagram for a held key restarts that key's timer and is not
forwarded, and a key that has not been confirmed for KEY_TIMEOUT_SECONDS (DOOM_KEY_TIMEOUT overrides it) is released.
Each key has its own timer, so datagrams for other keys, or from another sender, do not keep it down.

While a key is held the bridge sends its key-down over the hub again every CHECK_SECONDS, for Components.KeyWatchdog
on DoomFlight, which absorbs these and releases a key whose key-downs stop (coprocessor or link lost). DoomFlight
firmware without KeyWatchdog would act on each of them: for it, start the bridge with DOOM_KEY_REFRESH=0. See
docs/sdd.md.
"""
import os
import socket
import struct
import sys
import threading
import time
import traceback

from DoomKeyBridgeBaseAc import DoomKeyBridgeBase
import fprime_py

KEY_HEADER = struct.Struct(">4sBB")
KEY_MAGIC = b"DKEY"
DEFAULT_BIND = "127.0.0.1:50602"
# A held key is released when no press datagram has confirmed it for this long
KEY_TIMEOUT_SECONDS = 1.0
# Period of the check for keys that timed out: a key is released at most this long after its time-out. Also the
# period at which the key-downs of held keys are sent again for KeyWatchdog (TIMEOUT_CYCLES there depends on it)
CHECK_SECONDS = 0.1
# Tracebacks printed for failures on the listener thread before it goes on silently
REPORTED_ERRORS = 5


class DoomKeyBridge(DoomKeyBridgeBase):
    """Forward viewer key datagrams as Doom.KeyEvent port calls"""

    def __init__(self):
        super().__init__()
        self.keys_sent = 0
        self.keys_timed_out = 0
        self.errors = 0
        # Used on the listener thread only
        self.held = {}  # code -> [Doom.DoomKey, arrival of its last press datagram] for every key pressed and not released
        self.released = set()  # codes whose key-up has been forwarded since their last press
        self.timeout = float(os.environ.get("DOOM_KEY_TIMEOUT", KEY_TIMEOUT_SECONDS))
        self.refresh = os.environ.get("DOOM_KEY_REFRESH", "1") != "0"
        if not self.timeout > 0:
            raise ValueError(f"DOOM_KEY_TIMEOUT must be a positive number of seconds, not {self.timeout}")
        self.codes = {int(member.value): member for member in fprime_py.Doom.DoomKey.T.__members__.values()}
        bind = os.environ.get("DOOM_KEY_BIND", DEFAULT_BIND)
        host, _, port = bind.rpartition(":")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host or "127.0.0.1", int(port)))
        print(f"keyBridge: listening for DKEY datagrams on {bind}, key time-out {self.timeout} s, "
              f"key-downs of held keys {'sent again' if self.refresh else 'not sent again'}", flush=True)
        threading.Thread(target=self._listen, name="keyBridge", daemon=True).start()

    def _listen(self):
        next_check = time.monotonic() + CHECK_SECONDS
        while True:
            # Wake for a datagram or for the next check, whichever is first (a zero timeout would mean non-blocking)
            self.sock.settimeout(max(0.001, next_check - time.monotonic()))
            try:
                data = self.sock.recv(64)
            except socket.timeout:
                data = None
            now = time.monotonic()
            # Nothing a datagram holds, and no failed port call (one made before F Prime has bound the component
            # raises), may end this thread: with it would go every later key and every time-out release
            try:
                if data is not None:
                    self._datagram(data, now)
                if now >= next_check:
                    next_check = now + CHECK_SECONDS
                    self._check(now)
            except Exception:
                self.errors += 1
                if self.errors <= REPORTED_ERRORS:
                    traceback.print_exc()
                    sys.stderr.flush()

    def _datagram(self, data, now):
        """Forward the key change a datagram carries, if it is one"""
        if len(data) < KEY_HEADER.size:
            return
        magic, pressed, code = KEY_HEADER.unpack_from(data)
        if magic != KEY_MAGIC:
            return
        member = self.codes.get(code)
        if member is None:
            self.log_WARNING_LO_KeyRejected(code)
            return
        if pressed:
            if code in self.held:
                self.held[code][1] = now  # confirmed; forwarding it would press the key again in the engine
                return
            key = fprime_py.Doom.DoomKey(member)
            self.keyDownOut_out(0, key)  # a key is held only once its press has been passed on
            self.held[code] = [key, now]
            self.released.discard(code)
        elif code in self.held:
            self.keyUpOut_out(0, self.held[code][0])
            del self.held[code]
            self.released.add(code)
        elif code not in self.released:
            # Not pressed through this bridge since it started: the engine may still hold the key from a bridge that
            # was restarted, so its first release is passed on, once
            self.keyUpOut_out(0, fprime_py.Doom.DoomKey(member))
            self.released.add(code)
        else:
            return
        self.keys_sent += 1
        self.tlmWrite_KeysSent(self.keys_sent)

    def _check(self, now):
        """Release every held key whose last press datagram is older than the time-out; refresh the others"""
        late = [code for code, (_, confirmed) in self.held.items() if now - confirmed > self.timeout]
        for code in late:
            self.keyUpOut_out(0, self.held[code][0])
            del self.held[code]
            self.released.add(code)
        if self.refresh:
            for key, _ in self.held.values():
                self.keyDownOut_out(0, key)  # not counted in KeysSent: no key changed
        if not late:
            return
        self.keys_timed_out += len(late)
        self.tlmWrite_KeysTimedOut(self.keys_timed_out)
        self.log_WARNING_HI_KeysTimedOut(len(late))
        print(f"keyBridge: {len(late)} held key(s) not confirmed for {self.timeout} s, released", flush=True)
