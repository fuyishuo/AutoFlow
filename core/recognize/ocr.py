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


def normalize_rotate(rotate: int | float | str) -> float:
    """把旋转参数规范为 [-180, 180] 的角度值（正=顺时针，负=逆时针）。

    兼容旧字符串：none / ccw90 / cw90 / 180。
    """
    if isinstance(rotate, str):
        s = rotate.strip().lower()
        if s in ("", "none", "0"):
            return 0.0
        if s == "ccw90":
            return -90.0
        if s == "cw90":
            return 90.0
        if s == "180":
            return 180.0
        try:
            deg = float(s)
        except ValueError:
            return 0.0
    else:
        try:
            deg = float(rotate)
        except (TypeError, ValueError):
            return 0.0
    deg = ((deg + 180.0) % 360.0) - 180.0
    if abs(deg + 180.0) < 1e-6:
        return 180.0
    if abs(deg) < 1e-6:
        return 0.0
    return deg


def rotate_image(img: np.ndarray, rotate: int | float | str) -> np.ndarray:
    """按角度旋转图像（正=顺时针，负=逆时针）。90° 倍数无损旋转，任意角度自动扩画布并用背景中值色补边。"""
    deg = normalize_rotate(rotate)
    if abs(deg) < 1e-6:
        return img
    if abs(deg + 90.0) < 1e-6:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if abs(deg - 90.0) < 1e-6:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if abs(deg - 180.0) < 1e-6:
        return cv2.rotate(img, cv2.ROTATE_180)

    h, w = img.shape[:2]
    if h == 0 or w == 0:
        return img
    # OpenCV getRotationMatrix2D 正角度为逆时针，故取 -deg
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), -deg, 1.0)
    cos_a = abs(M[0, 0])
    sin_a = abs(M[0, 1])
    new_w = max(1, int(np.ceil(h * sin_a + w * cos_a)))
    new_h = max(1, int(np.ceil(h * cos_a + w * sin_a)))
    M[0, 2] += (new_w / 2.0) - (w / 2.0)
    M[1, 2] += (new_h / 2.0) - (h / 2.0)

    if img.ndim == 2:
        border_val: int | tuple[int, ...] = int(np.median(img))
    else:
        border_val = tuple(int(v) for v in np.median(img.reshape(-1, img.shape[2]), axis=0))

    return cv2.warpAffine(
        img,
        M,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )


def crop_region(frame: Frame, region: tuple[int, int, int, int]) -> Optional[np.ndarray]:
    """从 frame 中裁出逻辑区域 [x, y, w, h]，区域无效返回 None。"""
    x, y, w, h = region
    px, py = frame.to_pixel(x, y)
    x0 = max(0, px)
    y0 = max(0, py)
    x1 = min(frame.width, px + w)
    y1 = min(frame.height, py + h)
    if x1 <= x0 or y1 <= y0:
        return None
    return frame.image[y0:y1, x0:x1]


def format_rotate_label(rotate: int | float | str) -> str:
    """把旋转角度格式化为简短标签（0° 返回空串）。"""
    deg = normalize_rotate(rotate)
    if abs(deg) < 1e-6:
        return ""
    val = int(round(deg)) if abs(deg - round(deg)) < 1e-3 else round(deg, 1)
    if val == 180:
        return "180°"
    if val < 0:
        return f"↺{abs(val)}°"
    return f"↻{val}°"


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
                    rotate: int | float | str = 0) -> Optional[int]:
        """在 region 内读数字。rotate: 角度(-180~180，正=顺时针，负=逆时针) 或 none/ccw90/cw90/180。"""
        crop = crop_region(frame, region)
        if crop is None:
            raise OcrError(f"OCR 区域无效：{region}")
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
    def _rotate(gray: np.ndarray, mode: int | float | str) -> np.ndarray:
        return rotate_image(gray, mode)
