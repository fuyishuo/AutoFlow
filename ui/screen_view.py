"""画面区：显示当前窗口的实时帧，支持点选坐标、框选区域、拖入图片当模板。

两种角色要分清：
    实时帧     —— 来自 mss，坐标就是客户区相对坐标，点选直接可用
    素材图     —— 从外面拖进来的图片，只作为"看图片"判定的模板，不参与定位

缩放/平移的设计要点：
    - 坐标映射集中成一对**纯函数** img_to_view / view_to_img，不依赖 Qt 控件，
      点选、框选、十字准星全部走它们，避免各处各写一套导致漂移。
    - 取色一律读原始帧 frame.image，绝不读缩放后的显示图。
    - 缩放 >= 200% 时用最近邻，保证像素边界清晰。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..model.workspace import FLOW_EXT
from .file_tree import MIME_TYPE as MIME_FLOW_PATH

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}

ZOOM_MIN = 0.25
ZOOM_MAX = 8.0
# 超过此比例用最近邻，低于则用平滑缩放（缩小看全局时更好看）
NEAREST_ZOOM_THRESHOLD = 2.0


# ---------------- 纯函数：坐标映射（不依赖 Qt 控件） ----------------

@dataclass(frozen=True)
class ViewTransform:
    """原图 -> 控件 的仿射映射：view = origin + img * zoom。

    origin 是原图 (0,0) 在控件里的位置（可为负，表示已平移出可视区）。
    """

    zoom: float = 1.0
    ox: float = 0.0
    oy: float = 0.0

    def img_to_view(self, x: float, y: float) -> tuple[float, float]:
        return self.ox + x * self.zoom, self.oy + y * self.zoom

    def view_to_img(self, vx: float, vy: float) -> tuple[float, float]:
        if self.zoom <= 0:
            return 0.0, 0.0
        return (vx - self.ox) / self.zoom, (vy - self.oy) / self.zoom

    def view_to_img_pixel(self, vx: float, vy: float) -> tuple[int, int]:
        """控件坐标 -> 原图像素下标（向下取整，代表“点在哪个像素格内”）。"""
        import math

        fx, fy = self.view_to_img(vx, vy)
        return math.floor(fx), math.floor(fy)

    def pixel_to_view(self, x: int, y: int) -> tuple[float, float]:
        """原图像素左上角在控件里的位置。"""
        return self.img_to_view(x, y)

    def center(self, x: int, y: int) -> tuple[float, float]:
        """原图像素中心在控件里的位置，用于画准星/标记。"""
        return self.img_to_view(x + 0.5, y + 0.5)


def fit_transform(img_w: int, img_h: int, view_w: int, view_h: int,
                  allow_upscale: bool = False) -> ViewTransform:
    """适应窗口：留一点边距，居中。allow_upscale=False 时不放大超过 100%。"""
    if img_w <= 0 or img_h <= 0 or view_w <= 0 or view_h <= 0:
        return ViewTransform(1.0, 0.0, 0.0)
    z = min(view_w / img_w, view_h / img_h)
    if not allow_upscale:
        z = min(z, 1.0)
    z = max(ZOOM_MIN, min(ZOOM_MAX, z))
    ox = (view_w - img_w * z) / 2.0
    oy = (view_h - img_h * z) / 2.0
    return ViewTransform(z, ox, oy)


def zoom_at_point(t: ViewTransform, new_zoom: float,
                  anchor_vx: float, anchor_vy: float) -> ViewTransform:
    """以控件上的某点为锚点缩放：该点对应的原图坐标保持不动。"""
    new_zoom = max(ZOOM_MIN, min(ZOOM_MAX, new_zoom))
    if t.zoom <= 0:
        return ViewTransform(new_zoom, t.ox, t.oy)
    ix, iy = t.view_to_img(anchor_vx, anchor_vy)
    ox = anchor_vx - ix * new_zoom
    oy = anchor_vy - iy * new_zoom
    return ViewTransform(new_zoom, ox, oy)


def pan_by(t: ViewTransform, dvx: float, dvy: float) -> ViewTransform:
    return ViewTransform(t.zoom, t.ox + dvx, t.oy + dvy)


def clamp_pixel(x: int, y: int, w: int, h: int) -> tuple[int, int]:
    """把原图坐标钳制到 [0, w-1] x [0, h-1]。"""
    if w <= 0 or h <= 0:
        return 0, 0
    return max(0, min(w - 1, x)), max(0, min(h - 1, y))


def frame_to_qimage(frame) -> QImage:
    """core.capture.Frame(BGR) -> QImage。"""
    rgb = np.ascontiguousarray(frame.image[:, :, ::-1])
    h, w, _ = rgb.shape
    return QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()


class ScreenView(QLabel):
    """显示一帧，并处理点选 / 框选 / 缩放 / 平移。"""

    point_picked = Signal(int, int)
    rect_picked = Signal(int, int, int, int)
    hovered = Signal(int, int)        # 原图坐标
    hovered_info = Signal(int, int, object)  # x, y, (r,g,b) 或 None
    image_dropped = Signal(str)       # 拖进来的图片路径
    flow_dropped = Signal(str)        # 从左侧文件树拖进来的 .flow 路径
    zoom_changed = Signal(float)
    request_max_toggle = Signal()     # F11 / Esc：请主窗口切换放大模式
    request_escape = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.flow_path: Path | None = None
        self._flow_drag_name: str | None = None
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:#1e1e1e;")
        self.setMinimumSize(80, 60)

        self._frame = None
        self._pix: QPixmap | None = None
        self._tf = ViewTransform(1.0, 0.0, 0.0)
        self._auto_fit = True   # 下一帧/下次 resize 时自动适应窗口

        self.mode = "auto"       # auto / point / rect / pan
        # auto 模式下左键是否按框选处理（由主窗口按选中节点类型设置）
        self.auto_rect = False
        self._drag_start: QPointF | None = None
        self._drag_cur: QPointF | None = None
        self._marks: list[tuple[int, int]] = []
        self._color_samples: list[tuple[int, int, tuple[int, int, int]]] = []
        self._mark_rect = None
        self._mark_rect_dashed = False
        self._template_rect = None
        self._drag_color = QColor("#f59e0b")
        self._drag_dashed = False

        # 平移
        self._panning = False
        self._pan_last: QPointF | None = None
        self._space_down = False

        # 十字准星
        self._cursor_vpos: QPointF | None = None

    # ---------------- 帧 ----------------
    def set_frame(self, frame) -> None:
        self._frame = frame
        img = frame_to_qimage(frame)
        self._pix = QPixmap.fromImage(img)
        self.setText("")
        if self._auto_fit:
            self._apply_fit()
        self.update()

    def clear_frame(self) -> None:
        self._frame = None
        self._pix = None
        self._cursor_vpos = None
        self.setText("（还没有抓取画面）\n点「抓取当前画面」，或把图片拖进来")
        self.update()

    def set_drag_style(self, color_hex: str = "#f59e0b", dashed: bool = False) -> None:
        self._drag_color = QColor(color_hex)
        self._drag_dashed = bool(dashed)

    def set_marks(
        self,
        points: list[tuple[int, int]] = (),
        rect=None,
        *,
        color_samples: list[tuple[int, int, tuple[int, int, int]]] = (),
        rect_dashed: bool = False,
        template_rect=None,
    ) -> None:
        self._marks = list(points)
        self._color_samples = list(color_samples)
        self._mark_rect = rect
        self._mark_rect_dashed = bool(rect_dashed)
        self._template_rect = template_rect
        self.update()

    # ---------------- 缩放 / 平移 ----------------
    @property
    def transform(self) -> ViewTransform:
        return self._tf

    @property
    def zoom(self) -> float:
        return self._tf.zoom

    def _img_size(self) -> tuple[int, int]:
        if self._frame is None:
            return 0, 0
        return int(self._frame.width), int(self._frame.height)

    def _dpr(self) -> float:
        """当前屏幕的 DPI 缩放比（125% 缩放下为 1.25；离屏测试为 1.0）。"""
        try:
            d = float(self.devicePixelRatioF())
            return d if d > 0 else 1.0
        except Exception:
            return 1.0

    def physical_zoom(self) -> float:
        """相对真实物理像素的缩放倍率（1.0 = 物理 1:1 点对点）。"""
        return self._tf.zoom * self._dpr()

    def _apply_fit(self) -> None:
        iw, ih = self._img_size()
        if iw <= 0 or ih <= 0:
            return
        self._tf = fit_transform(iw, ih, max(1, self.width()), max(1, self.height()))
        self.zoom_changed.emit(self.physical_zoom())

    def fit_to_window(self) -> None:
        """适应窗口，并恢复自动适应。"""
        self._auto_fit = True
        self._apply_fit()
        self.update()

    def zoom_to_100(self) -> None:
        """回到物理像素 1:1（100%），消除 Windows 125%/150% 缩放带来的放大偏差。"""
        self._auto_fit = False
        cx, cy = self.width() / 2.0, self.height() / 2.0
        target_logical_zoom = 1.0 / self._dpr()
        self._tf = zoom_at_point(self._tf, target_logical_zoom, cx, cy)
        self.zoom_changed.emit(self.physical_zoom())
        self.update()

    def set_zoom(self, z: float, anchor: QPointF | None = None) -> None:
        self._auto_fit = False
        if anchor is None:
            anchor = QPointF(self.width() / 2.0, self.height() / 2.0)
        self._tf = zoom_at_point(self._tf, z, anchor.x(), anchor.y())
        self.zoom_changed.emit(self.physical_zoom())
        self.update()

    def zoom_in(self) -> None:
        self.set_zoom(self._tf.zoom * 1.25)

    def zoom_out(self) -> None:
        self.set_zoom(self._tf.zoom / 1.25)

    def _clamp_pan(self) -> None:
        """平移后保证图片至少有一部分留在可视区，避免“拖丢了”。"""
        iw, ih = self._img_size()
        if iw <= 0 or ih <= 0:
            return
        zw = iw * self._tf.zoom
        zh = ih * self._tf.zoom
        margin = 40.0
        ox, oy = self._tf.ox, self._tf.oy
        # 水平
        if zw <= self.width():
            ox = (self.width() - zw) / 2.0
        else:
            ox = min(max(ox, self.width() - zw - margin), margin)
        if zh <= self.height():
            oy = (self.height() - zh) / 2.0
        else:
            oy = min(max(oy, self.height() - zh - margin), margin)
        self._tf = ViewTransform(self._tf.zoom, ox, oy)

    def wheelEvent(self, ev) -> None:
        if self._frame is None:
            return
        delta = ev.angleDelta().y()
        if delta == 0:
            return
        factor = 1.15 if delta > 0 else 1 / 1.15
        pos = ev.position()
        self._auto_fit = False
        self._tf = zoom_at_point(self._tf, self._tf.zoom * factor, pos.x(), pos.y())
        self._clamp_pan()
        self.zoom_changed.emit(self._tf.zoom)
        self.update()
        ev.accept()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self._frame is not None and self._auto_fit:
            self._apply_fit()
        self.update()

    # ---------------- 坐标（全部走纯函数） ----------------
    def _pixel_at(self, vpos: QPointF) -> tuple[int, int]:
        iw, ih = self._img_size()
        if iw <= 0:
            return 0, 0
        return clamp_pixel(*self._tf.view_to_img_pixel(vpos.x(), vpos.y()), iw, ih)

    def _inside_image(self, vpos: QPointF) -> bool:
        iw, ih = self._img_size()
        if iw <= 0:
            return False
        return (self._tf.ox <= vpos.x() < self._tf.ox + iw * self._tf.zoom
                and self._tf.oy <= vpos.y() < self._tf.oy + ih * self._tf.zoom)

    def _logical_at(self, vpos: QPointF) -> tuple[int, int]:
        """控件坐标 -> 逻辑坐标（相对窗口左上角；窗口名为 None 时相对屏幕左上角）。"""
        px, py = self._pixel_at(vpos)
        if self._frame is None:
            return px, py
        return self._frame.from_pixel(px, py)

    def rgb_at(self, x: int, y: int):
        """从**原始帧**取色（x, y 为逻辑坐标），返回 (r,g,b)；越界或没帧返回 None。"""
        if self._frame is None:
            return None
        if not self._frame.contains(x, y):
            return None
        px, py = self._frame.to_pixel(x, y)
        b, g, r = (int(v) for v in self._frame.image[py, px])
        return r, g, b

    # ---------------- 鼠标 ----------------
    def _set_cursor_shape(self) -> None:
        if self._panning:
            self.setCursor(Qt.ClosedHandCursor)
        elif self._space_down or self.mode == "pan":
            self.setCursor(Qt.OpenHandCursor)
        elif self.mode == "rect" or (self.mode == "auto" and self.auto_rect):
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.PointingHandCursor if self._frame else Qt.ArrowCursor)

    def refresh_cursor(self) -> None:
        """供外部（如切换点选/框选模式）刷新鼠标样式。"""
        self._set_cursor_shape()

    def mouseMoveEvent(self, ev) -> None:
        vpos = ev.position()
        self._cursor_vpos = vpos

        if self._panning and self._pan_last is not None:
            dx = vpos.x() - self._pan_last.x()
            dy = vpos.y() - self._pan_last.y()
            self._tf = pan_by(self._tf, dx, dy)
            self._clamp_pan()
            self._pan_last = vpos
            self.update()
            return

        if self._drag_start is not None:
            self._drag_cur = vpos

        if self._frame is not None:
            x, y = self._logical_at(vpos)
            self.hovered.emit(x, y)
            self.hovered_info.emit(x, y, self.rgb_at(x, y))
        else:
            self.hovered_info.emit(-1, -1, None)

        if self._drag_start is not None:
            self.update()
        else:
            self.update()   # 准星跟随

    def mousePressEvent(self, ev) -> None:
        btn = ev.button()
        vpos = ev.position()

        # 平移：中键 / 空格+左键 / 「拖动」开关开启时的左键
        left_pan = btn == Qt.LeftButton and (self._space_down or self.mode == "pan")
        if btn == Qt.MiddleButton or left_pan:
            self._panning = True
            self._pan_last = vpos
            self._auto_fit = False
            self._set_cursor_shape()
            return

        if btn != Qt.LeftButton or self._frame is None:
            return

        # auto 模式：按当前选中的节点类型决定「框选」还是「点选」
        if self.mode == "auto":
            if self.auto_rect:
                self._drag_start = vpos
                self._drag_cur = vpos
            else:
                if not self._inside_image(vpos):
                    return   # 点在留白处：忽略
                x, y = self._logical_at(vpos)
                self.point_picked.emit(x, y)
        elif self.mode == "rect":
            self._drag_start = vpos
            self._drag_cur = vpos
        elif self.mode == "point":
            if not self._inside_image(vpos):
                return   # 点在留白处：忽略
            x, y = self._logical_at(vpos)
            self.point_picked.emit(x, y)
        self.update()

    def mouseReleaseEvent(self, ev) -> None:
        if self._panning:
            self._panning = False
            self._pan_last = None
            self._set_cursor_shape()
            return

        if self._drag_start is None:
            return

        a = self._drag_start
        b = ev.position()
        self._drag_start = None
        self._drag_cur = None

        if not self._inside_image(a) and not self._inside_image(b):
            self.update()
            return

        x0, y0 = self._logical_at(a)
        x1, y1 = self._logical_at(b)
        x, y = min(x0, x1), min(y0, y1)
        w, h = abs(x1 - x0) + 1, abs(y1 - y0) + 1
        if w >= 2 and h >= 2:
            self.rect_picked.emit(x, y, w, h)
        self.update()

    def keyPressEvent(self, ev) -> None:
        key = ev.key()
        mods = ev.modifiers()

        # F11 / Esc 交给主窗口处理（画面区可能持有焦点）
        if key == Qt.Key_F11:
            self.request_max_toggle.emit()
            ev.accept()
            return
        if key == Qt.Key_Escape:
            self.request_escape.emit()
            ev.accept()
            return

        if key == Qt.Key_Space and not ev.isAutoRepeat():
            self._space_down = True
            self._set_cursor_shape()
            ev.accept()
            return

        if mods & Qt.ControlModifier:
            if key == Qt.Key_0:
                self.fit_to_window()
                ev.accept()
                return
            if key == Qt.Key_1:
                self.zoom_to_100()
                ev.accept()
                return
            if key in (Qt.Key_Plus, Qt.Key_Equal):
                self.zoom_in()
                ev.accept()
                return
            if key == Qt.Key_Minus:
                self.zoom_out()
                ev.accept()
                return
        super().keyPressEvent(ev)

    def keyReleaseEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Space and not ev.isAutoRepeat():
            self._space_down = False
            self._set_cursor_shape()
            ev.accept()
            return
        super().keyReleaseEvent(ev)

    def leaveEvent(self, ev) -> None:
        self._cursor_vpos = None
        self.hovered_info.emit(-1, -1, None)
        self.update()
        super().leaveEvent(ev)

    def enterEvent(self, ev) -> None:
        self._set_cursor_shape()
        super().enterEvent(ev)

    # ---------------- 拖入图片 / 引用流 ----------------
    @staticmethod
    def _extract_flow_mime(ev) -> str | None:
        mime = ev.mimeData()
        if mime is None or not mime.hasFormat(MIME_FLOW_PATH):
            return None
        raw = bytes(mime.data(MIME_FLOW_PATH)).decode("utf-8", errors="ignore").strip()
        return raw or None

    def _can_accept_flow(self, path_str: str | None) -> bool:
        if not path_str or not path_str.lower().endswith(FLOW_EXT):
            return False
        if self.flow_path is not None:
            try:
                if Path(path_str).resolve() == self.flow_path.resolve():
                    return False
            except OSError:
                return False
        return True

    def dragEnterEvent(self, ev) -> None:
        flow_path = self._extract_flow_mime(ev)
        if flow_path is not None:
            if self._can_accept_flow(flow_path):
                self._flow_drag_name = Path(flow_path).stem
                self.update()
                ev.setDropAction(Qt.CopyAction)
                ev.accept()
                return
            ev.ignore()
            return
        if ev.mimeData().hasUrls():
            for url in ev.mimeData().urls():
                if url.toLocalFile().lower().endswith(tuple(IMAGE_EXTS)):
                    ev.acceptProposedAction()
                    return
        ev.ignore()

    def dragMoveEvent(self, ev) -> None:
        flow_path = self._extract_flow_mime(ev)
        if flow_path is not None:
            if self._can_accept_flow(flow_path):
                ev.setDropAction(Qt.CopyAction)
                ev.accept()
                return
            ev.ignore()
            return
        if ev.mimeData().hasUrls():
            for url in ev.mimeData().urls():
                if url.toLocalFile().lower().endswith(tuple(IMAGE_EXTS)):
                    ev.acceptProposedAction()
                    return
        ev.ignore()

    def dragLeaveEvent(self, ev) -> None:
        if self._flow_drag_name is not None:
            self._flow_drag_name = None
            self.update()
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev) -> None:
        flow_path = self._extract_flow_mime(ev)
        if flow_path is not None:
            self._flow_drag_name = None
            self.update()
            if self._can_accept_flow(flow_path):
                ev.setDropAction(Qt.CopyAction)
                ev.accept()
                self.flow_dropped.emit(flow_path)
                return
            ev.ignore()
            return
        for url in ev.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith(tuple(IMAGE_EXTS)):
                self.image_dropped.emit(path)
                ev.acceptProposedAction()
                return

    # ---------------- 绘制 ----------------
    def _draw_marks(self, p: QPainter) -> None:
        p.setPen(QPen(QColor(255, 60, 60), 2))
        for (x, y) in self._marks:
            px, py = self._frame.to_pixel(x, y) if self._frame else (x, y)
            cx, cy = self._tf.center(px, py)
            p.drawLine(QPointF(cx - 7, cy), QPointF(cx + 7, cy))
            p.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 7))

        if self._color_samples:
            p.save()
            for idx, (x, y, rgb) in enumerate(self._color_samples, 1):
                px, py = self._frame.to_pixel(x, y) if self._frame else (x, y)
                cx, cy = self._tf.center(px, py)
                r, g, b = (int(v) for v in rgb)
                # 外环白/红描边 + 内填真实采样色，浅色深色背景都能看清
                p.setPen(QPen(QColor(255, 255, 255), 3))
                p.setBrush(QColor(r, g, b))
                p.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
                p.setPen(QPen(QColor(255, 60, 60), 1.5))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(cx, cy), 6.5, 6.5)
                tag = f"#{idx}"
                p.setPen(QPen(QColor(0, 0, 0), 2))
                p.drawText(QPointF(cx + 9, cy + 5), tag)
                p.setPen(QPen(QColor(255, 255, 120), 1))
                p.drawText(QPointF(cx + 8, cy + 4), tag)
            p.restore()

        if self._mark_rect:
            x, y, w, h = self._mark_rect
            px, py = self._frame.to_pixel(x, y) if self._frame else (x, y)
            tl = self._tf.img_to_view(px, py)
            br = self._tf.img_to_view(px + w, py + h)
            r_draw = QRect(QPoint(int(tl[0]), int(tl[1])), QPoint(int(br[0]), int(br[1])))
            if self._mark_rect_dashed:
                p.save()
                p.setBrush(QColor(6, 182, 212, 28))
                p.setPen(QPen(QColor("#06b6d4"), 2, Qt.DashLine))
                p.drawRect(r_draw)
                p.restore()
            else:
                p.setPen(QPen(QColor(255, 60, 60), 2))
                p.drawRect(r_draw)

        if self._template_rect:
            x, y, w, h = self._template_rect
            px, py = self._frame.to_pixel(x, y) if self._frame else (x, y)
            tl = self._tf.img_to_view(px, py)
            br = self._tf.img_to_view(px + w, py + h)
            r_tpl = QRect(QPoint(int(tl[0]), int(tl[1])), QPoint(int(br[0]), int(br[1])))
            p.save()
            p.setBrush(QColor(245, 158, 11, 36))
            p.setPen(QPen(QColor("#f59e0b"), 2, Qt.SolidLine))
            p.drawRect(r_tpl)
            p.restore()

    def _draw_crosshair(self, p: QPainter) -> None:
        if self._cursor_vpos is None or self._frame is None:
            return
        vx, vy = self._cursor_vpos.x(), self._cursor_vpos.y()
        pen = QPen(QColor(255, 255, 0, 160), 1, Qt.DashLine)
        p.setPen(pen)
        p.drawLine(QPointF(vx - 10, vy), QPointF(vx + 10, vy))
        p.drawLine(QPointF(vx, vy - 10), QPointF(vx, vy + 10))

        # 高倍时画出当前像素格的边框，方便确认取的是哪一个像素
        if self._tf.zoom >= NEAREST_ZOOM_THRESHOLD:
            x, y = self._pixel_at(self._cursor_vpos)
            tl = self._tf.img_to_view(x, y)
            p.setPen(QPen(QColor(255, 255, 0, 220), 1))
            p.drawRect(QRect(int(round(tl[0])), int(round(tl[1])),
                             max(1, int(round(self._tf.zoom))),
                             max(1, int(round(self._tf.zoom)))))

    def _draw_flow_drop_overlay(self, p: QPainter) -> None:
        if not self._flow_drag_name:
            return
        p.save()
        rect = self.rect().adjusted(4, 4, -4, -4)
        p.fillRect(rect, QColor(46, 134, 222, 28))
        pen = QPen(QColor(46, 134, 222), 2, Qt.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(rect, 6, 6)

        msg = f"释放以在流末尾引用：{self._flow_drag_name}"
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(msg) + 28
        th = fm.height() + 16
        pill = QRect(
            max(8, (self.width() - tw) // 2),
            max(8, (self.height() - th) // 2),
            tw,
            th,
        )
        p.setPen(QPen(QColor(46, 134, 222, 200), 1))
        p.setBrush(QColor(30, 30, 30, 220))
        p.drawRoundedRect(pill, 6, 6)
        p.setPen(QColor(240, 246, 255))
        p.drawText(pill, Qt.AlignCenter, msg)
        p.restore()

    def paintEvent(self, ev) -> None:
        super().paintEvent(ev)
        if self._pix and self._frame:
            iw, ih = self._img_size()
            dpr = self._dpr()
            phys_zoom = self._tf.zoom * dpr
            if abs(phys_zoom - 1.0) < 1e-3:
                # 物理 1:1 点对点直出，不做任何插值重采样
                scaled = QPixmap(self._pix)
            else:
                phys_w = max(1, int(round(iw * phys_zoom)))
                phys_h = max(1, int(round(ih * phys_zoom)))
                mode = Qt.FastTransformation if phys_zoom >= NEAREST_ZOOM_THRESHOLD \
                    else Qt.SmoothTransformation
                scaled = self._pix.scaled(phys_w, phys_h, Qt.IgnoreAspectRatio, mode)
            scaled.setDevicePixelRatio(dpr)

            p = QPainter(self)
            p.drawPixmap(QPointF(self._tf.ox, self._tf.oy), scaled)
            self._draw_marks(p)
            self._draw_crosshair(p)

            # 拖拽框（模板=琥珀橙实线，搜索范围=青蓝虚线）
            if self._drag_start is not None and self._drag_cur is not None:
                p.save()
                fill_c = QColor(self._drag_color)
                fill_c.setAlpha(36)
                p.setBrush(fill_c)
                style = Qt.DashLine if self._drag_dashed else Qt.SolidLine
                p.setPen(QPen(self._drag_color, 2, style))
                p.drawRect(QRect(self._drag_start.toPoint(), self._drag_cur.toPoint()).normalized())
                p.restore()
            self._draw_flow_drop_overlay(p)
            p.end()
        elif self._flow_drag_name is not None:
            p = QPainter(self)
            self._draw_flow_drop_overlay(p)
            p.end()


class ScreenPanel(QWidget):
    """画面区 + 工具条。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.btn_grab = QPushButton("抓取当前画面")
        self.btn_grab.setToolTip("截取整个屏幕（原点 = 屏幕左上角）")

        # 拖动是个开关：关着时左键 = 点选/框选（按当前节点类型自动判断）
        self.btn_pan = QPushButton("拖动")
        self.btn_pan.setCheckable(True)
        self.btn_pan.setToolTip("开着：左键拖动画布；关着：左键点选/框选")

        self.btn_fit = QPushButton("适应")
        self.btn_100 = QPushButton("1:1")
        self.btn_max = QPushButton("放大画面")
        self.btn_max.setCheckable(True)
        self.btn_max.setToolTip("放大画面占满窗口，再按一次或 Esc 恢复（F11）")

        # 兼容保留：不再出现在工具栏，但代码/测试仍可能引用
        self.btn_point = QPushButton("点选坐标")
        self.btn_rect = QPushButton("框选区域")
        self.btn_zoom_in = QPushButton("放大")
        self.btn_zoom_out = QPushButton("缩小")
        for _w in (self.btn_point, self.btn_rect, self.btn_zoom_in, self.btn_zoom_out):
            _w.hide()

        self.lbl_zoom = QLabel("—")
        self.lbl_info = QLabel("—")
        for w in (self.btn_grab, self.btn_pan, self.btn_fit, self.btn_100, self.btn_max):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(self.lbl_zoom)
        bar.addWidget(self.lbl_info)
        lay.addLayout(bar)

        self.view = ScreenView()
        self.view.clear_frame()
        lay.addWidget(self.view, 1)

        self.btn_pan.toggled.connect(self._on_pan_toggled)
        self.btn_fit.clicked.connect(self.view.fit_to_window)
        self.btn_100.clicked.connect(self.view.zoom_to_100)
        # 隐藏按钮仍保留功能，供外部调用
        self.btn_point.clicked.connect(lambda: self._mode("point"))
        self.btn_rect.clicked.connect(lambda: self._mode("rect"))
        self.btn_zoom_in.clicked.connect(self.view.zoom_in)
        self.btn_zoom_out.clicked.connect(self.view.zoom_out)

        self.view.hovered_info.connect(self._on_hover_info)
        self.view.zoom_changed.connect(self._on_zoom_changed)

    def _on_pan_toggled(self, on: bool) -> None:
        self.view.mode = "pan" if on else "auto"
        self.view.setFocus()
        self.view.refresh_cursor()

    def is_panning(self) -> bool:
        return self.btn_pan.isChecked()

    def _mode(self, m: str) -> None:
        """兼容旧调用。point/rect 现在只在非拖动状态下使用。"""
        if m in ("pan", "auto"):
            self.btn_pan.setChecked(m == "pan")
            self.view.mode = m
        else:
            self.btn_pan.setChecked(False)
            self.view.mode = m
        self.view.setFocus()
        self.view.refresh_cursor()

    def set_mode_silent(self, m: str) -> None:
        """不触发按钮点按逻辑地切换模式（供主窗口放大时自动切拖动）。"""
        self.btn_pan.blockSignals(True)
        self.btn_pan.setChecked(m == "pan")
        self.btn_pan.blockSignals(False)
        self.view.mode = m
        self.view.refresh_cursor()

    def _on_hover_info(self, x: int, y: int, rgb) -> None:
        from PySide6.QtGui import QColor as _QC

        if rgb is None:
            if x < 0 and y < 0:
                self.lbl_info.setText("—")
            else:
                self.lbl_info.setText(f"({x}, {y})")
            self.lbl_info.setStyleSheet("")
            return
        r, g, b = rgb
        self.lbl_info.setText(f"({x}, {y})  RGB {r},{g},{b}")
        self.lbl_info.setStyleSheet(
            f"background:{_QC(r, g, b).name()}; color:#fff; padding:0 4px;"
        )

    def _on_zoom_changed(self, z: float) -> None:
        self.lbl_zoom.setText(f"{z * 100:.0f}%")
