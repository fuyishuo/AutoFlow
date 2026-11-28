"""判定：颜色判定与模板判定，统一返回 Result。

语义（与旧代码的差别）：
    旧 pixel_match: sum((r0-r)^2 + ...) >= threshold
        阈值是"三通道平方和"，且用 >=，方向是反的。
    新 ColorCheck: 每个采样点的单通道最大差 <= tol 才算命中，
        一个 Check 里的所有采样点必须全部命中（AND），
        tol 范围 0~255，越大越宽松。
    新 TemplateCheck: 0~1 的相关度 >= threshold，与旧 pic_match 一致。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..capture import Frame


@dataclass(frozen=True)
class SamplePoint:
    x: int
    y: int
    rgb: tuple[int, int, int]


@dataclass
class Result:
    ok: bool
    score: float = 0.0                      # 0~1
    point: Optional[tuple[int, int]] = None  # 命中点（模板=中心，颜色=最差点）
    rect: Optional[tuple[int, int, int, int]] = None  # 命中矩形，用于画框
    detail: str = ""


@dataclass
class ColorCheck:
    """一组采样点全部命中才算命中。"""

    samples: list[SamplePoint] = field(default_factory=list)
    tol: int = 40

    def evaluate(self, frame: Frame) -> Result:
        if not self.samples:
            return Result(False, detail="没有采样点")

        worst_sim = 1.0
        worst_pt: Optional[tuple[int, int]] = None

        for s in self.samples:
            if not frame.contains(s.x, s.y):
                return Result(False, detail=f"采样点 ({s.x},{s.y}) 超出画面范围")

            px, py = frame.to_pixel(s.x, s.y)
            actual = frame.image[py, px]  # BGR
            expect = np.array([s.rgb[2], s.rgb[1], s.rgb[0]], dtype=np.int16)
            diff = int(np.max(np.abs(actual.astype(np.int16) - expect)))

            if diff > self.tol:
                sim = max(0.0, 1.0 - diff / 255.0)
                return Result(
                    False,
                    score=round(sim, 3),
                    point=(s.x, s.y),
                    detail=f"({s.x},{s.y}) 差 {diff} > 容差 {self.tol}",
                )

            sim = max(0.0, 1.0 - diff / 255.0)
            if sim < worst_sim:
                worst_sim = sim
                worst_pt = (s.x, s.y)

        xs = [s.x for s in self.samples]
        ys = [s.y for s in self.samples]
        rect = (min(xs), min(ys), max(1, max(xs) - min(xs) + 1), max(1, max(ys) - min(ys) + 1))
        return Result(True, score=round(worst_sim, 3), point=worst_pt, rect=rect)


@dataclass
class TemplateCheck:
    """在搜索区域内做模板匹配。"""

    image: Optional[np.ndarray] = None   # 模板，BGR
    search: Optional[tuple[int, int, int, int]] = None  # 搜索区域，None=全窗口
    threshold: float = 0.8

    def evaluate(self, frame: Frame) -> Result:
        if self.image is None or self.image.size == 0:
            return Result(False, detail="模板图为空")

        th, tw = self.image.shape[:2]
        if th > frame.height or tw > frame.width:
            return Result(False, detail="模板比客户区还大")

        if self.search:
            x, y, w, h = self.search
            px, py = frame.to_pixel(x, y)
            sx, sy, sw, sh = self._clip((px, py, w, h), frame)
        else:
            sx, sy, sw, sh = 0, 0, frame.width, frame.height

        if sw < tw or sh < th:
            return Result(False, detail="搜索区域比模板小")

        roi = frame.image[sy:sy + sh, sx:sx + sw]
        res = cv2.matchTemplate(roi, self.image, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = round(float(max_val), 3)

        if max_val >= self.threshold:
            gx_px, gy_px = sx + max_loc[0], sy + max_loc[1]
            gx, gy = frame.from_pixel(gx_px, gy_px)
            return Result(
                True,
                score=score,
                point=(gx + tw // 2, gy + th // 2),
                rect=(gx, gy, tw, th),
            )
        return Result(False, score=score)

    @staticmethod
    def _clip(rect, frame: Frame):
        x, y, w, h = rect
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(frame.width, x + w)
        y1 = min(frame.height, y + h)
        return x0, y0, max(0, x1 - x0), max(0, y1 - y0)
