"""Integration test for Components.DoomKeyBridge: real DKEY datagrams in, GenericHub port calls out.

Starts the built DoomCoprocessor (fsw_main.py) with a UDP socket of this test standing in for DoomFlight's hub, sends
DKEY datagrams to the key bridge as doom-satellite-view and the player do, and checks the keyDownOut / keyUpOut calls
that leave over the hub. No Teensy is involved.

Run after building the deployment and its Python module (`fprime-util generate native`, `fprime-util build native`
in DoomSatellite/DoomCoprocessor, `cmake --build build-fprime-automatic-native --target fprime_py`):
    pytest DoomSatellite/Components/DoomKeyBridge/test/int/key_bridge_test.py
DOOM_COPROCESSOR_MAIN names fsw_main.py when it is not under build-artifacts/python.

The refresh for KeyWatchdog is off unless a test asks for it, as it is in the bridge, so each hub call is a key change.
"""
import os
import pathlib
import signal
import socket
import struct
import subprocess
import sys
import time

import pytest

REPOSITORY = pathlib.Path(__file__).resolve().parents[5]
FSW_MAIN = pathlib.Path(os.environ.get("DOOM_COPROCESSOR_MAIN", REPOSITORY / "build-artifacts/python/fsw_main.py"))
KEY = struct.Struct(">4sBB")
# Svc.GenericHub port transmission: U32 HubType (0 = port), U32 port, FwBuffSizeType size, then the port arguments
HUB_PORT_CALL = struct.Struct(">IIQ")
HUB_TYPE_PORT, HUB_TYPE_EVENT = 0, 2
DOWN, UP = 0, 1  # hub.serialIn index of keyBridge.keyDownOut / keyUpOut (DoomCoprocessor topology.fpp)
FORWARD, FIRE, LEFT = 0xAD, 0xA3, 0xAC
PROBE = 0x09  # TAB
PLAY_KEYS = (0xAD, 0xAF, 0xAC, 0xAE, 0xA0, 0xA1, 0xA2, 0xA3, 0xB6, 0x1B, 0x0D)
KEY_TIMEOUT_SECONDS = 1.0
CHECK_SECONDS = 0.1
# A time-out release leaves the bridge this long after the last press datagram, with 0.1 s of slack for a loaded machine
RELEASE_WINDOW = (KEY_TIMEOUT_SECONDS, KEY_TIMEOUT_SECONDS + CHECK_SECONDS + 0.1)


class Bridge:
    """A running DoomCoprocessor, its key port and the hub datagrams it sends"""

    def __init__(self, timeout=None, refresh=None):
        self.hub = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.hub.bind(("127.0.0.1", 0))
        self.keys = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.keys.bind(("127.0.0.1", 0))  # now, so that it cannot be given a port found free below
        ports = []
        for _ in range(2):  # free ports for the coprocessor's own hub socket and for the key bridge
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.bind(("127.0.0.1", 0))
            ports.append(probe.getsockname()[1])
            probe.close()
        self.key_address = ("127.0.0.1", ports[1])
        self.process = subprocess.Popen(
            [sys.executable, str(FSW_MAIN), "-a", "127.0.0.1", "-p", str(self.hub.getsockname()[1]),
             "-u", str(ports[0]), "-k", f"127.0.0.1:{ports[1]}", "-s", "none"],
            cwd=FSW_MAIN.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=dict({name: value for name, value in os.environ.items() if name != "DOOM_KEY_REFRESH"},
                     **({} if refresh is None else {"DOOM_KEY_REFRESH": refresh}),
                     **({"DOOM_KEY_TIMEOUT": str(timeout)} if timeout is not None else {})))
        for line in self.process.stdout:  # the bridge's socket is bound once this line is printed
            if "keyBridge: listening" in line:
                break
        else:
            raise RuntimeError("DoomCoprocessor exited before the key bridge started")
        # F Prime binds the component and sets up the hub's UDP link after that; a press that arrives before then is
        # not forwarded and not held, so press and release a key no test uses until the press comes out
        deadline = time.monotonic() + 20
        while ("down", PROBE) not in calls(self.press_and_release(PROBE)):
            if time.monotonic() > deadline:
                self.process.kill()
                raise RuntimeError(f"DoomCoprocessor forwarded no key over its hub link (exit {self.process.poll()}):\n"
                                   + self.process.stdout.read())

    def press_and_release(self, code):
        self.send(1, code)
        seen = self.collect(0.1)
        self.send(0, code)
        return seen + self.collect(0.1)

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.hub.close()
        self.keys.close()

    def send(self, pressed, code, magic=b"DKEY", sender=None):
        (sender or self.keys).sendto(KEY.pack(magic, pressed, code), self.key_address)

    def collect(self, seconds):
        """Hub transmissions of the next `seconds`: (monotonic time, 'down' / 'up' / 'event', key code or None)"""
        seen = []
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return seen
            self.hub.settimeout(left)
            try:
                data = self.hub.recv(4096)
            except socket.timeout:
                return seen
            kind, port, size = HUB_PORT_CALL.unpack_from(data)
            if kind == HUB_TYPE_PORT:
                assert size == 1 and len(data) == HUB_PORT_CALL.size + 1 and port in (DOWN, UP)
                seen.append((time.monotonic(), "down" if port == DOWN else "up", data[-1]))
            elif kind == HUB_TYPE_EVENT:
                seen.append((time.monotonic(), "event", None))


def calls(seen, what=None):
    return [(kind, code) for _, kind, code in seen if kind != "event" and what in (None, kind)]


@pytest.fixture
def bridge():
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    running = Bridge()
    yield running
    running.close()


def hold(bridge, seconds, confirm=(), also=None):
    """Collect for `seconds` while a sender confirms the keys in `confirm` every 0.25 s, as doom-satellite-view does"""
    seen = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for code in confirm:
            bridge.send(1, code)
        if also is not None:
            also()
        seen += bridge.collect(0.25)
    return seen


def test_confirmed_key_is_pressed_once_and_stays_held(bridge):
    """A key whose press keeps arriving is forwarded once, is not released by the time-out, and is released once"""
    bridge.send(1, FORWARD)
    assert calls(hold(bridge, 3 * KEY_TIMEOUT_SECONDS, confirm=[FORWARD])) == [("down", FORWARD)]
    bridge.send(0, FORWARD)
    assert calls(bridge.collect(0.3)) == [("up", FORWARD)]
    assert bridge.collect(RELEASE_WINDOW[1]) == []  # released once: no time-out release, no event, follows


def test_unconfirmed_keys_are_released(bridge):
    """A sender that stops (kill -9) has every held key released one time-out after its last press, with one event"""
    bridge.send(1, FORWARD)
    bridge.send(1, FIRE)
    quiet_from = time.monotonic()
    seen = bridge.collect(RELEASE_WINDOW[1] + 0.3)
    assert sorted(calls(seen)) == sorted([("down", FORWARD), ("down", FIRE), ("up", FORWARD), ("up", FIRE)])
    for when, kind, _ in seen:
        if kind == "up":
            assert RELEASE_WINDOW[0] <= when - quiet_from <= RELEASE_WINDOW[1]
    assert [kind for _, kind, _ in seen].count("event") == 1  # KeysTimedOut
    assert bridge.collect(0.5) == []

    # A sender that comes back presses its key again with its next repeat
    bridge.send(1, FIRE)
    assert calls(bridge.collect(0.3)) == [("down", FIRE)]


def test_lost_release_while_another_key_is_held(bridge):
    """FORWARD and FIRE held, the release of FORWARD is lost, FIRE goes on being confirmed: FORWARD times out alone"""
    bridge.send(1, FORWARD)
    bridge.send(1, FIRE)
    lost_at = time.monotonic()
    seen = hold(bridge, 3 * KEY_TIMEOUT_SECONDS, confirm=[FIRE])
    assert calls(seen) == [("down", FORWARD), ("down", FIRE), ("up", FORWARD)]
    released = [when for when, kind, _ in seen if kind == "up"][0]
    assert RELEASE_WINDOW[0] <= released - lost_at <= RELEASE_WINDOW[1]


def test_second_sender_does_not_hold_the_keys_of_a_dead_one(bridge):
    """The player dies holding FORWARD while the viewer keeps holding FIRE and talking"""
    viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        bridge.send(1, FORWARD)  # the player, then killed
        bridge.send(1, FIRE, sender=viewer)
        seen = hold(bridge, 2 * KEY_TIMEOUT_SECONDS, also=lambda: bridge.send(1, FIRE, sender=viewer))
        assert calls(seen) == [("down", FORWARD), ("down", FIRE), ("up", FORWARD)]
    finally:
        viewer.close()


def test_other_datagrams_do_not_confirm_a_key(bridge):
    """Releases of other keys, a wrong magic, a code outside Doom.DoomKey and a short datagram confirm nothing"""
    def noise():
        bridge.send(0, LEFT)
        bridge.send(1, FORWARD, magic=b"XKEY")
        bridge.send(1, 0x79)  # 'y': confirms Quit, deliberately not a DoomKey
        bridge.keys.sendto(b"DKEY\x01", bridge.key_address)

    bridge.send(1, FORWARD)
    seen = calls(hold(bridge, 2 * KEY_TIMEOUT_SECONDS, also=noise))
    # LEFT was never pressed through this bridge: its first release is passed on once (see the next test)
    assert sorted(seen) == sorted([("down", FORWARD), ("up", LEFT), ("up", FORWARD)])
    assert 0x79 not in [code for _, code in seen]


def test_duplicates_are_not_forwarded(bridge):
    """A second press of a held key changes nothing; a release without a press is forwarded once per key at most"""
    bridge.send(1, FIRE)
    bridge.send(1, FIRE)
    bridge.send(0, FIRE)
    bridge.send(0, FIRE)
    assert calls(bridge.collect(0.3)) == [("down", FIRE), ("up", FIRE)]

    # The player's exit: five releases of each of its eleven keys, none of them held. The first of each key goes
    # through once, in case the engine holds it from before this bridge started; FIRE was released above.
    for _ in range(5):
        for code in PLAY_KEYS:
            bridge.send(0, code)
    seen = calls(bridge.collect(0.5))
    assert sorted(seen) == sorted(("up", code) for code in PLAY_KEYS if code != FIRE)
    for code in PLAY_KEYS:
        bridge.send(0, code)
    assert bridge.collect(0.5) == []


def test_time_out_can_be_set():
    """DOOM_KEY_TIMEOUT replaces the one-second time-out"""
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    running = Bridge(timeout=0.3)
    try:
        running.send(1, FORWARD)
        pressed = time.monotonic()
        seen = running.collect(1.0)
        assert calls(seen) == [("down", FORWARD), ("up", FORWARD)]
        assert 0.3 <= [when for when, kind, _ in seen if kind == "up"][0] - pressed <= 0.3 + CHECK_SECONDS + 0.1
    finally:
        running.close()


def test_held_keys_are_sent_again_for_the_watchdog():
    """With the refresh asked for, the key-down of a held key goes over the hub every 0.1 s until it is let go"""
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    running = Bridge(refresh="1")
    try:
        running.collect(0.3)  # what is left of the probe
        running.send(1, FORWARD)
        seen = [(when, kind) for when, kind, code in hold(running, 2.0, confirm=[FORWARD]) if code == FORWARD]
        assert {kind for _, kind in seen} == {"down"}
        gaps = [after[0] - before[0] for before, after in zip(seen[1:], seen[2:])]
        assert len(seen) >= 15 and max(gaps) < 0.3  # KeyWatchdog lets go 0.9 s after the last one
        running.send(0, FORWARD)
        assert calls(running.collect(0.5))[-1] == ("up", FORWARD)
        assert running.collect(0.5) == []  # no key-down after the release

        running.send(1, FIRE)  # a sender that dies: the key-downs stop with the time-out release
        seen = calls(running.collect(RELEASE_WINDOW[1] + 0.3))
        assert seen[-1] == ("up", FIRE) and set(seen[:-1]) == {("down", FIRE)}
        assert calls(running.collect(0.5)) == []
    finally:
        running.close()


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_orderly_stop_releases_the_held_keys(bridge, stop):
    """The coprocessor is stopped while two keys are held: both key-ups leave over the hub before it is torn down"""
    bridge.send(1, FORWARD)
    bridge.send(1, FIRE)
    assert sorted(calls(bridge.collect(0.3))) == sorted([("down", FORWARD), ("down", FIRE)])
    bridge.process.send_signal(stop)
    stopped_at = time.monotonic()
    seen = bridge.collect(0.9)  # less than the key time-out: these are not time-out releases
    assert sorted(calls(seen)) == sorted([("up", FORWARD), ("up", FIRE)])
    assert bridge.process.wait(timeout=10) == 0
    assert time.monotonic() - stopped_at < 5
    assert "2 held key(s) released" in bridge.process.stdout.read()


@pytest.mark.parametrize("gap", [0.0, 0.001, 0.005, 0.01, 0.02, 0.05, 0.1, 0.3])
@pytest.mark.parametrize("second", [signal.SIGTERM, signal.SIGINT])
def test_second_signal_does_not_cut_the_stop_short(bridge, gap, second):
    """SIGTERM and a second signal `gap` seconds later, all play keys held: every key-up leaves, exit status 0"""
    for code in PLAY_KEYS:
        bridge.send(1, code)
    assert sorted(calls(bridge.collect(0.3))) == sorted(("down", code) for code in PLAY_KEYS)
    bridge.process.send_signal(signal.SIGTERM)
    time.sleep(gap)
    bridge.process.send_signal(second)
    assert sorted(calls(bridge.collect(0.9))) == sorted(("up", code) for code in PLAY_KEYS)
    assert bridge.process.wait(timeout=10) == 0
    output = bridge.process.stdout.read()
    assert f"{len(PLAY_KEYS)} held key(s) released" in output and "Exiting..." in output
    assert "KeyboardInterrupt" not in output


def test_kill_ends_a_stop_in_progress(bridge):
    """The signals are held during the stop, so SIGKILL must still end it"""
    bridge.send(1, FORWARD)
    assert calls(bridge.collect(0.3)) == [("down", FORWARD)]
    bridge.process.send_signal(signal.SIGTERM)
    bridge.process.send_signal(signal.SIGKILL)
    assert bridge.process.wait(timeout=2) == -signal.SIGKILL


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_signal_during_start_up_stops_in_order(stop):
    """A signal at any time in the first 0.4 s ends the process by itself; once fsw_main.py runs, in order"""
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    results = []
    for run in range(20):
        process = subprocess.Popen([sys.executable, str(FSW_MAIN), "-a", "127.0.0.1", "-p", "9", "-u", "0",
                                    "-k", "127.0.0.1:0", "-s", "none"], cwd=FSW_MAIN.parent,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(run * 0.02)
        process.send_signal(stop)
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            output = "still running\n" + process.communicate()[0]
        # Until Python has run the first lines of fsw_main.py the signal has the action Python gives it (exit status
        # -stop or 1); from "Hit Ctrl-C to quit" on the stop must be in order
        bad = ("still running" in output or "KeyboardInterrupt" in output and process.returncode == 0
               or "Hit Ctrl-C to quit" in output and process.returncode != 0)
        results.append((run, process.returncode, bad))
    assert [result for result in results if result[2]] == []
    assert [result[1] for result in results[10:]] == [0] * 10


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_exit_is_clean(stop):
    """Ten stops with each signal, half of them with a key held: exit status 0 every time, no crash in a destructor"""
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    statuses = []
    for run in range(10):
        running = Bridge()
        try:
            if run % 2:
                running.send(1, FORWARD)
            time.sleep(0.5)
            running.process.send_signal(stop)
            statuses.append(running.process.wait(timeout=10))
        finally:
            running.close()
    assert statuses == [0] * 10


@pytest.mark.parametrize("refresh", [None, "", "0", "yes", "true", "on", "2"])
def test_no_refresh_unless_asked_for(refresh):
    """Only DOOM_KEY_REFRESH=1 turns the refresh on: firmware without KeyWatchdog would take each one as a press"""
    if not FSW_MAIN.exists():
        pytest.skip(f"{FSW_MAIN} not built")
    running = Bridge(refresh=refresh)
    try:
        running.collect(0.3)  # what is left of the probe
        running.send(1, FORWARD)
        seen = calls(hold(running, 1.5, confirm=[FORWARD]))
        assert seen == [("down", FORWARD)]
    finally:
        running.close()
