"""Integration test for Components.DoomKeyBridge: real DKEY datagrams in, GenericHub port calls out.

Starts the built DoomCoprocessor (fsw_main.py) with a UDP socket of this test standing in for DoomFlight's hub, sends
DKEY datagrams to the key bridge as doom-satellite-view and the player do, and checks the keyDownOut / keyUpOut calls
that leave over the hub. No Teensy is involved: what DoomFlight's keyWatchdog does with the calls is covered by its
unit tests.

Run after building the deployment and its Python module (`fprime-util generate native`, `fprime-util build native`
in DoomSatellite/DoomCoprocessor, `cmake --build build-fprime-automatic-native --target fprime_py`):
    pytest DoomSatellite/Components/DoomKeyBridge/test/int/key_bridge_test.py
DOOM_COPROCESSOR_MAIN names fsw_main.py when it is not under build-artifacts/python.
"""
import os
import pathlib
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
REPEAT_SECONDS = 0.1
SENDER_TIMEOUT_SECONDS = 1.0


class Bridge:
    """A running DoomCoprocessor, its key port and the hub datagrams it sends"""

    def __init__(self):
        self.hub = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.hub.bind(("127.0.0.1", 0))
        self.keys = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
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
            cwd=FSW_MAIN.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in self.process.stdout:  # the bridge's socket is bound once this line is printed
            if "keyBridge: listening" in line:
                break
        else:
            raise RuntimeError("DoomCoprocessor exited before the key bridge started")

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.hub.close()
        self.keys.close()

    def send(self, pressed, code, magic=b"DKEY"):
        self.keys.sendto(KEY.pack(magic, pressed, code), self.key_address)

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


def test_press_repeats_until_release(bridge):
    """A held key is pressed once, repeated each REPEAT_SECONDS while its sender keeps sending, and released once"""
    bridge.send(1, FORWARD)
    start = time.monotonic()
    seen = []
    while time.monotonic() - start < 2 * SENDER_TIMEOUT_SECONDS:  # twice the time-out: only the repeats keep it held
        seen += bridge.collect(0.25)
        bridge.send(1, FORWARD)  # what doom-satellite-view sends for a held key
    assert set(calls(seen)) == {("down", FORWARD)}
    downs = [when for when, kind, _ in seen if kind == "down"]
    assert 15 <= len(downs) <= 22
    assert max(b - a for a, b in zip(downs, downs[1:])) < 3 * REPEAT_SECONDS

    bridge.send(0, FORWARD)
    seen = bridge.collect(5 * REPEAT_SECONDS)
    assert calls(seen, "up") == [("up", FORWARD)]
    assert calls(seen)[-1] == ("up", FORWARD)  # nothing is repeated after the release
    assert bridge.collect(SENDER_TIMEOUT_SECONDS + 3 * REPEAT_SECONDS) == []


def test_quiet_sender_releases_all_keys(bridge):
    """A sender that stops (kill -9) has every held key released after SENDER_TIMEOUT_SECONDS, with an event"""
    bridge.send(1, FORWARD)
    bridge.send(1, FIRE)
    quiet_from = time.monotonic()
    seen = bridge.collect(SENDER_TIMEOUT_SECONDS + 5 * REPEAT_SECONDS)
    ups = [(when, code) for when, kind, code in seen if kind == "up"]
    assert sorted(code for _, code in ups) == sorted([FORWARD, FIRE])
    for when, _ in ups:
        assert SENDER_TIMEOUT_SECONDS <= when - quiet_from <= SENDER_TIMEOUT_SECONDS + 3 * REPEAT_SECONDS
    assert [kind for _, kind, _ in seen].count("event") == 1  # SenderQuiet
    last_up = max(when for when, _ in ups)
    assert not [1 for when, kind, _ in seen if kind == "down" and when > last_up]
    assert bridge.collect(5 * REPEAT_SECONDS) == []

    # A sender that comes back presses its keys again with its next repeat (FORWARD stays released)
    bridge.send(1, FIRE)
    assert set(calls(bridge.collect(3 * REPEAT_SECONDS))) == {("down", FIRE)}


def test_any_valid_datagram_keeps_keys_held(bridge):
    """The player repeats the state of one key at a time: a release of a key that is up still shows it is alive"""
    bridge.send(1, FORWARD)
    seen = []
    for _ in range(8):
        seen += bridge.collect(0.25)
        bridge.send(0, LEFT)
    assert set(calls(seen)) == {("down", FORWARD)}


def test_invalid_datagrams_do_not_keep_keys_held(bridge):
    """Datagrams with a wrong magic, a code outside Doom.DoomKey or a short length are not a sign of life"""
    bridge.send(1, FORWARD)
    quiet_from = time.monotonic()
    seen = []
    while time.monotonic() - quiet_from < SENDER_TIMEOUT_SECONDS + 5 * REPEAT_SECONDS:
        seen += bridge.collect(0.1)
        bridge.send(1, FORWARD, magic=b"XKEY")
        bridge.send(1, 0x79)  # 'y': confirms Quit, deliberately not a DoomKey
        bridge.keys.sendto(b"DKEY\x01", bridge.key_address)
    assert calls(seen, "up") == [("up", FORWARD)]
    assert 0x79 not in [code for _, code in calls(seen)]


def test_duplicates_are_not_forwarded(bridge):
    """A second press of a held key and a release of a key that is up change nothing"""
    bridge.send(0, FIRE)
    assert calls(bridge.collect(3 * REPEAT_SECONDS)) == []
    bridge.send(1, FIRE)
    bridge.send(1, FIRE)
    bridge.send(0, FIRE)
    bridge.send(0, FIRE)
    seen = calls(bridge.collect(3 * REPEAT_SECONDS))
    # The four datagrams arrive within a millisecond; a repeat of the held key can fall between them, so at most one
    # more key-down than the one press, and exactly one key-up, last
    assert seen in ([("down", FIRE), ("up", FIRE)], [("down", FIRE), ("down", FIRE), ("up", FIRE)])
