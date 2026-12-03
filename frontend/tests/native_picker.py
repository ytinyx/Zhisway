"""Select or cancel an actual Windows folder dialog owned by Electron."""

import sys
import time

import win32con
import win32gui
import win32process


def windows(enumerate_windows):
    handles = []
    enumerate_windows(lambda handle, _: handles.append(handle) or True, None)
    return handles


pid, command = map(int, sys.argv[1:])
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    for handle in windows(win32gui.EnumWindows):
        if (
            win32gui.GetClassName(handle) == "#32770"
            and win32process.GetWindowThreadProcessId(handle)[1] == pid
            and win32gui.IsWindowVisible(handle)
        ):
            children = windows(lambda callback, value: win32gui.EnumChildWindows(handle, callback, value))
            if any(win32gui.GetClassName(child) == "Button" and win32gui.GetDlgCtrlID(child) == 1 for child in children):
                win32gui.PostMessage(handle, win32con.WM_COMMAND, command, 0)
                while win32gui.IsWindow(handle) and time.monotonic() < deadline:
                    time.sleep(0.025)
                if win32gui.IsWindow(handle):
                    raise SystemExit("原生目录选择器未关闭")
                raise SystemExit(0)
    time.sleep(0.1)
raise SystemExit("未找到 Electron 原生目录选择器")
