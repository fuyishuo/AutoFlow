"""DPI 感知：必须在本进程任何截图 / 鼠标 / GUI 库被 import 之前调用。

Windows 在 125% / 150% 缩放下有两套坐标系：
    - 物理像素：屏幕真实像素
    - 逻辑像素：被缩放后的坐标

一个进程如果不声明 DPI 感知，系统会替它做虚拟化缩放：
    - pyautogui.position() / screen 拿到的是逻辑坐标
    - ImageGrab / mss 截出来的图也是逻辑尺寸，而且会变糊
    - 与 win32gui 的窗口几何可能对不上

声明 Per-Monitor V2 之后，全进程统一工作在物理像素：
    - mss 截出物理像素，图清晰
    - pyautogui 的 click / moveTo 也按物理像素执行
    - win32gui.GetClientRect 返回物理尺寸
三者一致，坐标才不会偏。
"""

import ctypes
import sys

_done = False


def ensure_dpi_aware() -> str:
    """声明 DPI 感知，返回实际采用的方式，便于日志。多次调用只生效一次。"""
    global _done
    if _done:
        return "already"
    _done = True

    if sys.platform != "win32":
        return "non-windows"

    user32 = ctypes.windll.user32

    # Per-Monitor V2（Windows 10 1703+），最精确
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except Exception:
        pass

    # Windows 8.1+ 的 shcore
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return "per-monitor"
    except Exception:
        pass

    # 老系统兜底
    try:
        if user32.SetProcessDPIAware():
            return "system-aware"
    except Exception:
        pass

    return "failed"
