"""数字识别（OCR），用于把屏幕上的数字读进变量。

沿用旧 recognition.py 的思路：
    放大 → 旋转订正 → 多阈值投票 → 只取数字
但把"左旋 90°"这种写死的预处理变成参数，且区域由调用方给出。
"""

from __future__ import annotations

import os
import shutil
from collections import Counter
from typing import Optional

import cv2
import numpy as np

from ..capture import Frame


class OcrError(RuntimeError):
    pass


def _locate_tesseract() -> Optional[str]:
    cmd = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if cmd:
        return cmd
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


class DigitReader:
    """读数字。构造时定位 tesseract，失败抛 OcrError。"""

    SCALE = 3
    PADDING = 30
    PSM = 7
    THR_OFFSETS = (-20, -40, 0)
    MIN_INK_RATIO = 0.02

    def __init__(self) -> None:
        import pytesseract

        self._tess = pytesseract
        path = _locate_tesseract()
        if not path:
            raise OcrError(
                "找不到 tesseract.exe。请安装 Tesseract-OCR，"
                "或设置环境变量 TESSERACT_CMD 指向它。"
            )
        self._tess.pytesseract.tesseract_cmd = path

    def read_digits(self, frame: Frame, region: tuple[int, int, int, int],
                    rotate: str = "none") -> Optional[int]:
        """在 region 内读数字。rotate: none / ccw90 / cw90 / 180。"""
        x, y, w, h = region
        px, py = frame.to_pixel(x, y)
        x0 = max(0, px)
        y0 = max(0, py)
        x1 = min(frame.width, px + w)
        y1 = min(frame.height, py + h)
        if x1 <= x0 or y1 <= y0:
            raise OcrError(f"OCR 区域无效：{region}")

        crop = frame.image[y0:y1, x0:x1]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)

        # 统一成"浅底深字"
        if np.median(gray) < 127:
            gray = cv2.bitwise_not(gray)

        # 空白判定
        _, ink0 = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        if ink0.size == 0 or np.count_nonzero(ink0) / ink0.size < self.MIN_INK_RATIO:
            return None

        gray = self._rotate(gray, rotate)
        big = cv2.resize(gray, None, fx=self.SCALE, fy=self.SCALE,
                         interpolation=cv2.INTER_CUBIC)
        otsu_t, _ = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        votes: list[str] = []
        for off in self.THR_OFFSETS:
            ink = big < (otsu_t + off)
            ys, xs = np.where(ink)
            if len(ys) == 0:
                continue
            sub = ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            img = np.where(sub, 0, 255).astype(np.uint8)
            img = cv2.copyMakeBorder(img, self.PADDING, self.PADDING,
                                     self.PADDING, self.PADDING,
                                     cv2.BORDER_CONSTANT, value=255)
            text = self._ocr(img)
            if text:
                votes.append(text)

        if not votes:
            return None
        return int(Counter(votes).most_common(1)[0][0])

    def _ocr(self, img: np.ndarray) -> str:
        cfg = f"--psm {self.PSM} -c tessedit_char_whitelist=0123456789"
        text = self._tess.image_to_string(img, config=cfg).strip()
        return "".join(ch for ch in text if ch.isdigit())

    @staticmethod
    def _rotate(gray: np.ndarray, mode: str) -> np.ndarray:
        if mode == "ccw90":
            return cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if mode == "cw90":
            return cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
        if mode == "180":
            return cv2.rotate(gray, cv2.ROTATE_180)
        return gray
