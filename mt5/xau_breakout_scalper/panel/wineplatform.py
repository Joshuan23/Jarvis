"""Linux helpers: run the MT5 terminal under Wine, and encrypt the remembered login.

Used on a Linux server (for example Oracle Cloud's free tier, see ../linux/FREE_SETUP.md).
MetaQuotes supports MT5 on Linux through Wine; the terminal draws its window on a
virtual screen (Xvfb), so the server needs no monitor.

Credentials: Linux has no DPAPI. The remembered login is encrypted with AES-GCM using a
random key kept in a separate file that only the bot's Linux user can read. This keeps
the password out of the panel's data folder (and out of any copy of it), but anyone who
can log in to the server as that user can decrypt it, just as with DPAPI on Windows.
"""
from __future__ import annotations

import os
import secrets
import signal
import subprocess
import threading
import time
from pathlib import Path

_AAD = b"XauBotPanel/credentials/v1"


# --------------------------------------------------------------------------- credentials
class FileKeyCipher:
    """AES-256-GCM with a random key stored in `key_path` (mode 0600)."""

    def __init__(self, key_path: Path):
        self.key_path = Path(key_path)

    def _key(self) -> bytes:
        try:
            key = self.key_path.read_bytes()
            if len(key) == 32:
                return key
        except FileNotFoundError:
            pass
        self.key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = secrets.token_bytes(32)
        fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key)
        return key

    def protect(self, data: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        return b"XB1" + nonce + AESGCM(self._key()).encrypt(nonce, data, _AAD)

    def unprotect(self, blob: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not blob.startswith(b"XB1"):
            raise ValueError("unknown credential format")
        return AESGCM(self._key()).decrypt(blob[3:15], blob[15:], _AAD)


# --------------------------------------------------------------------------- terminal
def windows_path(path: Path) -> str:
    """Unix path -> the path Wine shows to Windows programs (drive Z: is the Linux root)."""
    return "Z:" + str(Path(path).resolve()).replace("/", "\\")


class WineTerminal:
    """Starts and stops one portable MT5 terminal installed in `terminal_dir` inside a Wine prefix.

    Same interface as winplatform.WindowsTerminal: is_alive(), start(ini_path), stop().
    """

    START_ATTEMPTS = 3
    SETTLE_SECONDS = 5.0      # a start that survives this long counts as started

    def __init__(self, terminal_dir: Path, prefix: Path, display: str = ":99", wine: str = "wine",
                 wineserver: str = "wineserver", log_path: Path | None = None):
        self.dir = Path(terminal_dir)
        self.exe = self.dir / "terminal64.exe"
        self.prefix = Path(prefix)
        self.display = display
        self.wine, self.wineserver = wine, wineserver
        self.log_path = Path(log_path) if log_path else None

    def _env(self) -> dict:
        # A clean environment: some variables of a service manager (TMPDIR among them) have
        # made Wine abort at start-up in testing.
        env = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "LANG", "PATH") if k in os.environ}
        env.update(WINEPREFIX=str(self.prefix), DISPLAY=self.display, WINEDEBUG="-all",
                   WINEDLLOVERRIDES="mscoree,mshtml=")
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        return env

    # -- processes -------------------------------------------------------------------------
    def _ours(self, pid: str) -> bool:
        """True if /proc/<pid> is a terminal64.exe started from our Wine prefix."""
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").lower()
            comm = Path(f"/proc/{pid}/comm").read_bytes().strip().lower()
            if b"terminal64.exe" not in cmd and comm != b"terminal64.exe":
                return False
            if b"taskkill" in cmd:
                return False
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return False
        return f"WINEPREFIX={self.prefix}".encode() in env

    def running_pids(self) -> list[int]:
        pids = []
        for entry in os.scandir("/proc"):
            if entry.name.isdigit() and int(entry.name) != os.getpid() and self._ours(entry.name):
                pids.append(int(entry.name))
        return pids

    def is_alive(self) -> bool:
        return bool(self.running_pids())

    def start(self, ini_path: Path) -> int:
        cmd = [self.wine, str(self.exe), "/portable", f"/config:{windows_path(ini_path)}"]
        last = None
        for _attempt in range(self.START_ATTEMPTS):
            out = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL
            try:
                p = subprocess.Popen(cmd, cwd=str(self.dir), env=self._env(), stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                                     close_fds=True)
            finally:
                if out is not subprocess.DEVNULL:
                    out.close()
            try:
                p.wait(timeout=self.SETTLE_SECONDS)
            except subprocess.TimeoutExpired:   # still running after a few seconds: it started
                threading.Thread(target=p.wait, daemon=True).start()    # reap it when it ends
                return p.pid
            if p.returncode == 0 and self.is_alive():
                return p.pid
            last = p.returncode                  # Wine has aborted at start-up now and then: retry
            time.sleep(2)
        raise RuntimeError(f"Wine could not start MT5 (exit code {last}). See {self.log_path or 'the log'}.")

    def stop(self, timeout: float = 25.0) -> None:
        """Ask the terminal to close (lets the EA save its state), then force it."""
        if not self.running_pids():
            return
        subprocess.run([self.wine, "taskkill", "/IM", "terminal64.exe"], env=self._env(),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
        deadline = time.time() + timeout
        while time.time() < deadline and self.running_pids():
            time.sleep(1)
        leftover = self.running_pids()
        for pid in leftover:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if leftover:
            subprocess.run([self.wineserver, "-k"], env=self._env(), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60, check=False)
