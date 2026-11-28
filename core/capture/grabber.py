"""截图：抓整个主屏。

坐标系统一：**原点 = 主屏左上角，范围 = 整块主屏**。
这样目标窗口、scrcpy 侧边栏、任务栏、其他窗口全都能识别与点击。

窗口对象不再定义坐标系，只用于「置前」与「尺寸校验」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import mss
import numpy as np


@dataclass(frozen=True)
class Frame:
    """一帧全屏截图。image 为 BGR，shape=(h, w, 3)。

    left/top 是截图左上角在屏幕上的坐标（主屏一般为 (0, 0)）。
    origin_x/origin_y 是逻辑坐标原点在屏幕上的坐标：
      - 窗口名非 None：原点 = 窗口外框左上角（拖动窗口后所有相对坐标自动跟随）
      - 窗口名为 None：原点 = 屏幕左上角 (left, top)
    """

    image: np.ndarray
    left: int = 0
    top: int = 0
    origin_x: Optional[int] = None
    origin_y: Optional[int] = None

    def __post_init__(self) -> None:
        if self.origin_x is None:
            object.__setattr__(self, "origin_x", self.left)
        if self.origin_y is None:
            object.__setattr__(self, "origin_y", self.top)

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def origin(self) -> tuple[int, int]:
        return int(self.origin_x), int(self.origin_y)

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        """逻辑坐标 -> 屏幕绝对坐标。"""
        return int(self.origin_x) + x, int(self.origin_y) + y

    def to_pixel(self, x: int, y: int) -> tuple[int, int]:
        """逻辑坐标 -> image 数组像素下标 (px, py)。"""
        return int(self.origin_x) - self.left + x, int(self.origin_y) - self.top + y

    def from_pixel(self, px: int, py: int) -> tuple[int, int]:
        """image 数组像素下标 (px, py) -> 逻辑坐标。"""
        return px + self.left - int(self.origin_x), py + self.top - int(self.origin_y)

    def contains(self, x: int, y: int) -> bool:
        px, py = self.to_pixel(x, y)
        return 0 <= px < self.width and 0 <= py < self.height


class Grabber:
    """复用 mss 实例。用完调 close()。"""

    def __init__(self, monitor: int = 1) -> None:
        self._sct = mss.mss()
        self._monitor = monitor

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass

    def __enter__(self) -> "Grabber":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def grab(self, origin: Optional[tuple[int, int]] = None) -> Frame:
        """抓主屏整屏。origin 为逻辑坐标原点（屏幕坐标），None 时默认为屏幕左上角。"""
        mon = self._sct.monitors[self._monitor]
        raw = self._sct.grab(mon)
        # mss 给的是 BGRA，取前三个通道；raw.rgb 实际是 RGB 顺序
        rgb = np.frombuffer(raw.rgb, dtype=np.uint8).reshape(raw.height, raw.width, 3)
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        left, top = int(mon["left"]), int(mon["top"])
        ox, oy = (int(origin[0]), int(origin[1])) if origin is not None else (left, top)
        return Frame(image=bgr, left=left, top=top, origin_x=ox, origin_y=oy)

    def screen_size(self) -> tuple[int, int]:
        mon = self._sct.monitors[self._monitor]
        return int(mon["width"]), int(mon["height"])
