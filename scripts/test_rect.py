import sys
sys.path.insert(0, r"d:\Hearthstone\deck-tracker")
import ctypes
from ctypes import wintypes
from src.overlay.native_overlay import is_hearthstone_active
import src.overlay.native_overlay as no

act = is_hearthstone_active(only_when_focused=False)
hwnd = no._last_hs_hwnd
print(f"Active={act}, HWND={hwnd}")
if hwnd:
    client_rect = wintypes.RECT()
    no.user32.GetClientRect(hwnd, ctypes.byref(client_rect))
    pt = wintypes.POINT(client_rect.left, client_rect.top)
    no.user32.ClientToScreen(hwnd, ctypes.byref(pt))
    w = client_rect.right - client_rect.left
    h = client_rect.bottom - client_rect.top
    print(f"Client: x={pt.x}, y={pt.y}, w={w}, h={h}")
