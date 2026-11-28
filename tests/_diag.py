# -*- coding: utf-8 -*-
"""DPI 诊断：对比 pyautogui / mss / win32gui 三方读数。

用法：
    .venv\\Scripts\\python.exe _diag.py [窗口标题关键字]

会打印：
    - 屏幕物理分辨率（GetSystemMetrics，需 DPI 感知才准）
    - pyautogui.size() / position()
    - mss 全屏截图尺寸
    - 目标窗口的 GetClientRect 与 ClientToScreen
分三组跑：不声明 DPI / 声明后才 import / 先 import 再声明。
"""
import ctypes
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))


def banner(t):
    print("\n" + "=" * 60)
    print(t)
    print("=" * 60)


def probe(label, title_part=""):
    import pyautogui
    import mss
    import win32gui

    print(f"-- {label} --")
    try:
        ctypes_ok = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
        print(f"  GetSystemMetrics       : {ctypes_ok[0]}x{ctypes_ok[1]}")
    except Exception as e:
        print(f"  GetSystemMetrics       : ERR {e!r}")

    try:
        print(f"  pyautogui.size()       : {pyautogui.size()}")
        print(f"  pyautogui.position()   : {pyautogui.position()}")
    except Exception as e:
        print(f"  pyautogui              : ERR {e!r}")

    try:
        with mss.mss() as sct:
            mon = sct.monitors[1]
            shot = sct.grab(mon)
            print(f"  mss monitor[1]         : {mon['width']}x{mon['height']} at ({mon['left']},{mon['top']})")
            print(f"  mss grab size          : {shot.width}x{shot.height}")
            full = sct.monitors[0]
            print(f"  mss monitor[0] (virtual): {full['width']}x{full['height']}")
    except Exception as e:
        print(f"  mss                    : ERR {e!r}")

    if title_part:
        hits = []

        def cb(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                t = win32gui.GetWindowText(hwnd)
                if title_part.lower() in t.lower():
                    hits.append(hwnd)
            return True

        win32gui.EnumWindows(cb, hits)
        if not hits:
            print(f"  window '{title_part}'   : NOT FOUND")
        for hwnd in hits[:3]:
            try:
                wr = win32gui.GetWindowRect(hwnd)
                cr = win32gui.GetClientRect(hwnd)
                cl = win32gui.ClientToScreen(hwnd, (0, 0))
                print(f"  hwnd {hwnd} title={win32gui.GetWindowText(hwnd)!r}")
                print(f"     GetWindowRect   : {wr}  -> {wr[2]-wr[0]}x{wr[3]-wr[1]}")
                print(f"     GetClientRect   : {cr}  -> {cr[2]}x{cr[3]}")
                print(f"     ClientToScreen  : {cl}")
            except Exception as e:
                print(f"     hwnd {hwnd} ERR {e!r}")


def main():
    title = sys.argv[1] if len(sys.argv) > 1 else ""
    print("windows缩放获取：")
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics")
        for name in ("AppliedDPI",):
            try:
                v, _ = winreg.QueryValueEx(k, name)
                print(f"  AppliedDPI = {v}  (96=100%, 120=125%, 144=150%)")
            except FileNotFoundError:
                print(f"  {name} 未设置")
    except Exception as e:
        print("  ERR", repr(e))

    # 场景 A：什么都不声明，直接 import
    banner("A) 不声明 DPI，直接 import pyautogui/mss/win32gui")
    probe("no dpi aware", title)

    print("\n注意：同一进程内 DPI 只能声明一次，下面的场景需要新进程。")
    print("请分别运行：")
    print("  python _diag.py --aware      先声明再 import")
    print("  python _diag.py --late       先 import 再声明（模拟错误顺序）")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--aware":
        from AutoProject.core.winenv.dpi import ensure_dpi_aware

        mode = ensure_dpi_aware()
        banner(f"B) 先声明 DPI（返回 {mode}），再 import")
        probe(f"declared-first ({mode})", args[1] if len(args) > 1 else "")
    elif args and args[0] == "--late":
        banner("C) 先 import pyautogui/mss，再声明 DPI")
        import mss  # noqa
        import pyautogui  # noqa
        import win32gui  # noqa
        from AutoProject.core.winenv.dpi import ensure_dpi_aware

        mode = ensure_dpi_aware()
        print(f"  声明结果：{mode}")
        probe(f"declared-late ({mode})", args[1] if len(args) > 1 else "")
    else:
        main()
