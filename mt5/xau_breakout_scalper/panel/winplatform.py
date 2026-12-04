"""Windows-only helpers: DPAPI encryption and MT5 terminal process control.

DPAPI (CryptProtectData) encrypts with a key derived from the logged-in Windows
user's credentials, so the saved blob is useless if copied to another machine or
read by another Windows user. Nothing here works on Linux/macOS; the panel's
simulation mode substitutes its own stand-ins.
"""
from __future__ import annotations

import csv
import io
import os
import subprocess
import time
from pathlib import Path

IS_WINDOWS = os.name == "nt"
_ENTROPY = b"XauBotPanel/credentials/v1"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_BLOB),
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB),
                                            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                     ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _NO_WINDOW = 0x08000000

    def _in_blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def dpapi_protect(data: bytes) -> bytes:
        src, _keep1 = _in_blob(data)
        ent, _keep2 = _in_blob(_ENTROPY)
        out = _BLOB()
        if not _crypt32.CryptProtectData(ctypes.byref(src), "XauBotPanel", ctypes.byref(ent), None, None,
                                         _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def dpapi_unprotect(data: bytes) -> bytes:
        src, _keep1 = _in_blob(data)
        ent, _keep2 = _in_blob(_ENTROPY)
        out = _BLOB()
        if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None,
                                           _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def process_image(pid: int) -> str | None:
        """Full exe path of a running process, or None if it is not running."""
        h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
                return None
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return None
            return buf.value
        finally:
            _kernel32.CloseHandle(h)


class WindowsTerminal:
    """Starts and stops one portable MT5 terminal installed in `terminal_dir`."""

    def __init__(self, terminal_dir: Path):
        self.dir = Path(terminal_dir)
        self.exe = self.dir / "terminal64.exe"

    def _same_exe(self, path: str | None) -> bool:
        return bool(path) and os.path.normcase(os.path.abspath(path)) == os.path.normcase(str(self.exe.resolve()))

    def running_pids(self) -> list[int]:
        """PIDs of terminal64.exe processes started from our folder (also ones started by hand)."""
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq terminal64.exe"],
                             capture_output=True, text=True, creationflags=_NO_WINDOW).stdout
        pids = []
        for row in csv.reader(io.StringIO(out)):
            if len(row) >= 2 and row[1].strip().isdigit():
                pid = int(row[1])
                if self._same_exe(process_image(pid)):
                    pids.append(pid)
        return pids

    def is_alive(self) -> bool:
        return bool(self.running_pids())

    def start(self, ini_path: Path) -> int:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        p = subprocess.Popen([str(self.exe), "/portable", f"/config:{ini_path}"], cwd=str(self.dir),
                             creationflags=flags, close_fds=True)
        return p.pid

    def stop(self, timeout: float = 25.0) -> None:
        """Ask every terminal from our folder to close (lets the EA save state), then force it."""
        pids = self.running_pids()
        for pid in pids:
            subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=_NO_WINDOW)
        deadline = time.time() + timeout
        while time.time() < deadline and self.running_pids():
            time.sleep(1)
        for pid in self.running_pids():
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=_NO_WINDOW)
