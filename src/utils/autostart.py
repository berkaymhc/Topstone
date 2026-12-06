import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time
from typing import Optional

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "Topstone"
WAITER_MUTEX_NAME = "Global\\Topstone_HSWaiter_Mutex"
MAIN_MUTEX_NAME = "Global\\TopstoneDeckTracker_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183
TH32CS_SNAPPROCESS = 0x00000002

_main_mutex_handle = None


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _resolve_target_command(exe_path: Optional[str] = None) -> str:
    if exe_path:
        return f'"{os.path.abspath(exe_path)}" --wait-for-hearthstone'
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}" --wait-for-hearthstone'
    py_exe = sys.executable
    pyw_exe = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
    runner = pyw_exe if os.path.exists(pyw_exe) else py_exe
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    main_py = os.path.join(root_dir, "main.py")
    return f'"{runner}" "{main_py}" --wait-for-hearthstone'


def spawn_hearthstone_waiter(exe_path: Optional[str] = None, wait_next: bool = False) -> bool:
    """Spawns a detached lightweight --wait-for-hearthstone background watcher for the current session."""
    extra_args = ["--wait-for-hearthstone"] + (["--wait-next"] if wait_next else [])
    try:
        if exe_path:
            cmd = [os.path.abspath(exe_path)] + extra_args
            cwd = os.path.dirname(os.path.abspath(exe_path))
        elif getattr(sys, "frozen", False):
            cmd = [os.path.abspath(sys.executable)] + extra_args
            cwd = os.path.dirname(os.path.abspath(sys.executable))
        else:
            py_exe = sys.executable
            pyw_exe = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
            runner = pyw_exe if os.path.exists(pyw_exe) else py_exe
            root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            cmd = [runner, os.path.join(root_dir, "main.py")] + extra_args
            cwd = root_dir
        creationflags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
        subprocess.Popen(cmd, cwd=cwd, creationflags=creationflags, close_fds=True)
        return True
    except Exception:
        return False


def is_auto_launch_with_hs_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, RUN_VALUE_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_auto_launch_with_hs(enabled: bool, exe_path: Optional[str] = None) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as k:
            if enabled:
                cmd = _resolve_target_command(exe_path)
                winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def acquire_main_instance_mutex() -> bool:
    """Ensures only one main Topstone instance runs at a time."""
    global _main_mutex_handle
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        h = kernel32.CreateMutexW(None, False, MAIN_MUTEX_NAME)
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            if h:
                kernel32.CloseHandle(h)
            return False
        _main_mutex_handle = h
        return True
    except Exception:
        return True


def _is_hearthstone_process_running() -> bool:
    """Fast pure-Win32 process check for Hearthstone.exe (zero subprocesses, 0% CPU)."""
    try:
        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value or not snap:
            return False
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    if str(pe.szExeFile).lower() == "hearthstone.exe":
                        return True
                    if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                        break
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        pass
    return False


def _is_hearthstone_running() -> bool:
    if os.name != "nt":
        return True
    if _is_hearthstone_process_running():
        return True
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, "Hearthstone")
        return bool(hwnd)
    except Exception:
        return False


def _is_main_topstone_running() -> bool:
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        h = kernel32.OpenMutexW(SYNCHRONIZE, False, MAIN_MUTEX_NAME)
        if h:
            kernel32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def wait_until_hearthstone_runs(poll_interval: float = 2.0, wait_next: bool = False) -> bool:
    """
    Ultra-lightweight background waiter (runs BEFORE importing PySide6/CardDB).
    Waits at ~0% CPU until Hearthstone.exe appears, then returns True so main.py boots.
    If wait_next=True and Hearthstone is already running, waits for Hearthstone to close first
    before triggering on the next launch.
    Returns False if another waiter or main Topstone instance is already active.
    """
    if os.name != "nt":
        return True

    waiter_handle = None
    try:
        kernel32 = ctypes.windll.kernel32
        waiter_handle = kernel32.CreateMutexW(None, False, WAITER_MUTEX_NAME)
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            if waiter_handle:
                kernel32.CloseHandle(waiter_handle)
            return False

        # Brief grace period so a just-exiting main Topstone instance finishes releasing its mutex
        time.sleep(1.5)

        if wait_next and _is_hearthstone_running():
            while _is_hearthstone_running():
                if _is_main_topstone_running():
                    return False
                time.sleep(max(1.0, float(poll_interval)))

        while True:
            if _is_main_topstone_running():
                return False
            if _is_hearthstone_running():
                return True
            time.sleep(max(1.0, float(poll_interval)))
    finally:
        if waiter_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(waiter_handle)
            except Exception:
                pass
