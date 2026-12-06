import ctypes
import os
import sys
import time
from typing import Optional

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "Topstone"
WAITER_MUTEX_NAME = "Global\\Topstone_HSWaiter_Mutex"
MAIN_MUTEX_NAME = "Global\\TopstoneDeckTracker_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183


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


def _is_hearthstone_running() -> bool:
    if os.name != "nt":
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


def wait_until_hearthstone_runs(poll_interval: float = 3.0) -> bool:
    """
    Ultra-lightweight background waiter (runs BEFORE importing PySide6/CardDB).
    Waits at ~0% CPU until the Hearthstone window appears, then returns True so main.py boots.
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
