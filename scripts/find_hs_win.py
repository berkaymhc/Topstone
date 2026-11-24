import ctypes
from ctypes import wintypes
import win32process
import win32gui

def enum_windows_callback(hwnd, extra):
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if pid == 18776:
        print("Found hwnd:", hwnd, "title:", win32gui.GetWindowText(hwnd), "class:", win32gui.GetClassName(hwnd), "rect:", win32gui.GetWindowRect(hwnd))
    return True

win32gui.EnumWindows(enum_windows_callback, None)
