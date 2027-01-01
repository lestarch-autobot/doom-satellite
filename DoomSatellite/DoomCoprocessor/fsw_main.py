"""fsw_main.py: DoomCoprocessor entry point

DoomCoprocessor runs under the Python interpreter because its frameReader component is implemented in Python through
fprime-python. This script replaces the former C++ main: it parses the same options, sets up the topology, drives it
until SIGINT/SIGTERM, and tears it down.

Usage (from the install tree, which holds fprime_py and the Python components):
    python3 build-artifacts/<platform>/DoomCoprocessor/python/fsw_main.py [-a address] [-p port] [-u port] [-f host:port] [-s host:port] [-k host:port]

Supplies the fsw_main() entry point required by fprime-python-runner.
"""
import signal

_early_stop = []


def _note_early_stop(signum, frame):
    """A signal during the imports below: note it and stop in order once the topology is set up.

    An exception raised here can land inside an import, where Python reports it as ignored and carries on.
    """
    _early_stop.append(signum)


signal.signal(signal.SIGINT, _note_early_stop)
signal.signal(signal.SIGTERM, _note_early_stop)

import argparse  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402

import fprime_py  # noqa: E402

# From here to the end of the process the deployment handles both signals: the first stops the topology, later ones
# are ignored, so that a second signal cannot end the process before the keys are released and the topology torn down
fprime_py.hold_signals()

DEFAULT_REMOTE_ADDRESS = "192.168.11.2"
DEFAULT_REMOTE_PORT = 50556
DEFAULT_LOCAL_PORT = 50555


def parse_args():
    """Parse the command line into the topology inputs"""
    parser = argparse.ArgumentParser(description="DoomCoprocessor F Prime deployment")
    parser.add_argument("-a", "--address", default=DEFAULT_REMOTE_ADDRESS,
                        help="Control node (DoomFlight) hub address (default %(default)s)")
    parser.add_argument("-p", "--port", type=int, default=DEFAULT_REMOTE_PORT,
                        help="Control node hub UDP port (default %(default)s)")
    parser.add_argument("-u", "--local-port", type=int, default=DEFAULT_LOCAL_PORT,
                        help="Local hub UDP port (default %(default)s)")
    parser.add_argument("-f", "--frame-sink", default=os.environ.get("DOOM_FRAME_SINK"),
                        help="host:port UDP sink the Python frameReader forwards frames and palettes to, for the "
                             "doom-satellite-view viewer (default $DOOM_FRAME_SINK, none when unset)")
    parser.add_argument("-s", "--stream-bind", default=os.environ.get("DOOM_STREAM_BIND"),
                        help="host:port the Python frameReader receives the native FrameStreamer chunks on "
                             "(default $DOOM_STREAM_BIND, else 0.0.0.0:50601; 'none' disables)")
    parser.add_argument("-k", "--key-bind", default=os.environ.get("DOOM_KEY_BIND"),
                        help="host:port the Python keyBridge receives doom-satellite-view key datagrams on "
                             "(default $DOOM_KEY_BIND, else 127.0.0.1:50602)")
    return parser.parse_args()


def fsw_main():
    """Set up, run, and tear down the DoomCoprocessor topology"""
    args = parse_args()
    fprime_py.Os.init()
    state = fprime_py.TopologyState()
    state.hubRemoteAddress = args.address
    state.hubRemotePort = args.port
    state.hubLocalPort = args.local_port
    # The Python frameReader instance is constructed inside setup_topology and reads its sink from the environment
    if args.frame_sink:
        os.environ["DOOM_FRAME_SINK"] = args.frame_sink
    if args.stream_bind:
        os.environ["DOOM_STREAM_BIND"] = args.stream_bind
    if args.key_bind:
        os.environ["DOOM_KEY_BIND"] = args.key_bind

    print("Hit Ctrl-C to quit", flush=True)
    fprime_py.setup_topology(state)
    if _early_stop:
        fprime_py.stop_topology()
    # Blocks in the timer driving the rate groups; SIGINT/SIGTERM stop it, also one that came before this call
    fprime_py.run_topology()
    # Keys held in the engine stay down once this process is gone: release them while the hub link is still up
    bridge = sys.modules["DoomKeyBridge"].DoomKeyBridge.instance if "DoomKeyBridge" in sys.modules else None
    if bridge is not None:
        bridge.stop()
    fprime_py.teardown_topology(state)
    print("Exiting...", flush=True)


if __name__ == "__main__":
    fsw_main()
