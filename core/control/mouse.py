"""鼠标 / 键盘控制。坐标为客户区相对坐标，在此换算成屏幕坐标。

前提：进程已声明 DPI 感知，pyautogui 工作在物理像素，
与 mss 抓到的帧同一坐标系。
"""

from __future__ import annotations

import time

import pyautogui

from ..capture import Frame

pyautogui.FAILSAFE = False


def click(frame: Frame, x: int, y: int, duration: float = 0.1) -> None:
    sx, sy = frame.to_screen(x, y)
    pyautogui.click(sx, sy, duration=duration)


def long_press(frame: Frame, x: int, y: int, hold: float = 1.0) -> None:
    sx, sy = frame.to_screen(x, y)
    pyautogui.moveTo(sx, sy, duration=0.1)
    pyautogui.mouseDown()
    try:
        time.sleep(hold)
    finally:
        pyautogui.mouseUp()


def swipe(frame: Frame, x0: int, y0: int, x1: int, y1: int, duration: float = 0.5) -> None:
    sx0, sy0 = frame.to_screen(x0, y0)
    sx1, sy1 = frame.to_screen(x1, y1)
    pyautogui.moveTo(sx0, sy0, duration=0.1)
    pyautogui.dragTo(sx1, sy1, duration=duration)
