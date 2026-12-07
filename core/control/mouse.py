"""鼠标 / 键盘控制。坐标为客户区相对坐标，在此换算成屏幕坐标。

前提：进程已声明 DPI 感知，pyautogui 工作在物理像素，
与 mss 抓到的帧同一坐标系。
"""

from __future__ import annotations

import time

import pyautogui

from ..capture import Frame

pyautogui.FAILSAFE = True
pyautogui.FAILSAFE_POINTS = [(0, 0)]

FailSafeException = pyautogui.FailSafeException


def check_failsafe() -> None:
    """检查鼠标是否位于 (0, 0) 紧急保护角；命中则抛出 FailSafeException。"""
    if not pyautogui.FAILSAFE:
        return
    try:
        pos = tuple(pyautogui.position())
    except Exception:
        return
    if pos in pyautogui.FAILSAFE_POINTS:
        raise FailSafeException("触发 (0, 0) 紧急保护")


def click(frame: Frame, x: int, y: int, duration: float = 0.1) -> None:
    check_failsafe()
    sx, sy = frame.to_screen(x, y)
    pyautogui.click(sx, sy, duration=duration)


def long_press(frame: Frame, x: int, y: int, hold: float = 1.0) -> None:
    check_failsafe()
    sx, sy = frame.to_screen(x, y)
    pyautogui.moveTo(sx, sy, duration=0.1)
    pyautogui.mouseDown()
    try:
        end = time.time() + max(0.0, hold)
        while time.time() < end:
            check_failsafe()
            time.sleep(min(0.05, max(0.0, end - time.time())))
    finally:
        # 无论是否触发保护，都要松开鼠标左键避免卡住按键
        old_fs = pyautogui.FAILSAFE
        pyautogui.FAILSAFE = False
        try:
            pyautogui.mouseUp()
        finally:
            pyautogui.FAILSAFE = old_fs


def swipe(frame: Frame, x0: int, y0: int, x1: int, y1: int, duration: float = 0.5) -> None:
    check_failsafe()
    sx0, sy0 = frame.to_screen(x0, y0)
    sx1, sy1 = frame.to_screen(x1, y1)
    pyautogui.moveTo(sx0, sy0, duration=0.1)
    pyautogui.dragTo(sx1, sy1, duration=duration)
