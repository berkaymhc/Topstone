import win32gui
import win32process

def callback(hwnd, extra):
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if pid == 2120:
        title = win32gui.GetWindowText(hwnd)
        cls = win32gui.GetClassName(hwnd)
        vis = win32gui.IsWindowVisible(hwnd)
        rect = win32gui.GetWindowRect(hwnd)
        print(f"HWND={hwnd}, Visible={vis}, Rect={rect}, Title='{title}', Class='{cls}'")

win32gui.EnumWindows(callback, None)
