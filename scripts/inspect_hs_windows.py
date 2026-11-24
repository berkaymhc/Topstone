import sys
sys.path.insert(0, r"d:\Hearthstone\deck-tracker")
import ctypes
from ctypes import wintypes
from src.overlay.native_overlay import get_hearthstone_pid

hs_pid = get_hearthstone_pid()
print("hs_pid:", hs_pid)
user32 = ctypes.windll.user32

windows = []
def enum_cb(hwnd, extra):
    wpid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
    vis = user32.IsWindowVisible(hwnd)
    length = user32.GetWindowTextLengthW(hwnd)
    buff = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buff, length + 1)
    title = buff.value
    
    cls_buff = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls_buff, 256)
    cls_name = cls_buff.value
    
    if wpid.value == hs_pid:
        windows.append((hwnd, vis, title, cls_name))
    return True

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

print(f"Total windows found for hs_pid ({hs_pid}): {len(windows)}")
for h, v, t, c in windows:
    print(f"  HWND={h}, Visible={v}, Title='{t}', Class='{c}'")
