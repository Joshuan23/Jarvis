"""Stand-in for the `wine` command in tests: no Windows program runs.

  fakewine <...>/terminal64.exe /portable /config:Z:\\...\\start.ini
      runs the panel's simulated terminal + EA (simulator.SimTerminal) in this process,
      as MT5 would, until it gets SIGTERM (graceful close) or is killed
  fakewine taskkill /IM terminal64.exe
      sends SIGTERM to the fake terminals of the same WINEPREFIX (Wine posts WM_CLOSE)
  wineserver -k (same script, via a symlink)
      kills them

Test switches, read from files in $WINEPREFIX: `crash_next` (count) makes the next starts
abort like Wine did now and then; `ignore_close` makes the terminal ignore SIGTERM.
"""
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, globals().get("FAKEWINE_PANEL") or os.environ["FAKEWINE_PANEL"])   # set by the test
PREFIX = Path(os.environ["WINEPREFIX"])


def ours():
    me = os.getpid()
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == me:
            continue
        try:
            cmd = (d / "cmdline").read_bytes()
            env = (d / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"terminal64.exe" in cmd and b"taskkill" not in cmd and f"WINEPREFIX={PREFIX}".encode() in env:
            yield int(d.name)


def log(text):
    with open(PREFIX / "calls.log", "a") as fh:
        fh.write(text + "\n")


def main():
    name = Path(sys.argv[0]).name
    args = sys.argv[1:]
    log(" ".join([name] + args))
    if name == "wineserver":
        for pid in ours():
            os.kill(pid, signal.SIGKILL)
        return 0
    if args[:1] == ["taskkill"]:
        for pid in ours():
            os.kill(pid, signal.SIGTERM)
        return 0
    exe, opts = args[0], args[1:]
    assert exe.lower().endswith("terminal64.exe") and "/portable" in opts, args
    crash = PREFIX / "crash_next"
    if crash.exists() and int(crash.read_text() or 0) > 0:
        crash.write_text(str(int(crash.read_text()) - 1))
        sys.stderr.write("free(): invalid pointer\n")
        return 134
    cfg = [o for o in opts if o.startswith("/config:")][0][len("/config:"):]
    assert cfg.startswith("Z:\\"), cfg
    ini = Path(cfg[2:].replace("\\", "/"))
    from simulator import SimTerminal
    term = SimTerminal(Path(os.getcwd()))
    stop = []
    if not (PREFIX / "ignore_close").exists():
        signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    else:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    term.start(ini)
    while not stop:
        time.sleep(0.2)
    term.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
