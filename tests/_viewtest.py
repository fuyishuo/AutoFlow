# -*- coding: utf-8 -*-
"""画面区缩放/平移/坐标映射自检（offscreen，不依赖真实窗口）。

运行：.venv\\Scripts\\python.exe _viewtest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.core.capture import Frame  # noqa: E402
from AutoProject.ui.screen_view import (  # noqa: E402
    ZOOM_MAX,
    ZOOM_MIN,
    ScreenView,
    ViewTransform,
    clamp_pixel,
    fit_transform,
    pan_by,
    zoom_at_point,
)

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


# ---------------- 1) 坐标映射往返 ----------------
print("== 1) 坐标映射往返（误差 < 1 像素）==")
iw, ih = 443, 981
worst = 0.0
worst_case = ""
for z in (0.25, 0.5, 1.0, 2.0, 3.7, 8.0):
    for ox in (-500.0, -37.5, 0.0, 12.25, 900.0):
        for oy in (-800.0, -3.5, 0.0, 77.75, 1200.0):
            t = ViewTransform(z, ox, oy)
            for (px, py) in ((0, 0), (1, 1), (100, 200), (iw - 1, ih - 1), (221, 350)):
                vx, vy = t.img_to_view(px, py)
                bx, by = t.view_to_img(vx, vy)
                err = max(abs(bx - px), abs(by - py))
                if err > worst:
                    worst = err
                    worst_case = f"z={z} o=({ox},{oy}) px=({px},{py}) -> {bx:.4f},{by:.4f}"
check("img->view->img 往返", worst < 1e-6, f"最大误差={worst:.3e} {worst_case}")

# 像素下标版本（向下取整）
t = ViewTransform(3.0, 10.0, 20.0)
ok_pix = True
for px in range(0, 20):
    for py in range(0, 20):
        cx, cy = t.center(px, py)
        gx, gy = t.view_to_img_pixel(cx, cy)
        if (gx, gy) != (px, py):
            ok_pix = False
check("像素中心 -> 下标 一致", ok_pix)

# 视口往返（控件 -> 原图 -> 控件）
t = ViewTransform(2.4, -130.0, 55.5)
rerr = 0.0
for vx in (0.0, 10.5, 200.0, 640.25):
    for vy in (0.0, 5.25, 300.0, 480.75):
        ix, iy = t.view_to_img(vx, vy)
        rx, ry = t.img_to_view(ix, iy)
        rerr = max(rerr, abs(rx - vx), abs(ry - vy))
check("view->img->view 往返", rerr < 1e-6, f"最大误差={rerr:.3e}")

# ---------------- 2) 以鼠标为中心缩放 ----------------
print("\n== 2) 以鼠标为锚点缩放：该点原图坐标不变 ==")
worst_anchor = 0.0
for start_z in (0.3, 1.0, 2.5):
    for (ax, ay) in ((0.0, 0.0), (123.4, 567.8), (500.0, 40.25)):
        base = ViewTransform(start_z, -60.0, 30.0)
        before = base.view_to_img(ax, ay)
        for nz in (0.25, 0.9, 1.5, 4.0, 8.0, 20.0):  # 20 会被钳到 ZOOM_MAX
            after_t = zoom_at_point(base, nz, ax, ay)
            after = after_t.view_to_img(ax, ay)
            err = max(abs(after[0] - before[0]), abs(after[1] - before[1]))
            worst_anchor = max(worst_anchor, err)
check("锚点缩放保持不变", worst_anchor < 1e-6, f"最大漂移={worst_anchor:.3e}")

tz = zoom_at_point(ViewTransform(1.0, 0, 0), 50.0, 10, 10)
check("缩放上限钳制 800%", abs(tz.zoom - ZOOM_MAX) < 1e-9, f"zoom={tz.zoom}")
tz2 = zoom_at_point(ViewTransform(1.0, 0, 0), 0.001, 10, 10)
check("缩放下限钳制 25%", abs(tz2.zoom - ZOOM_MIN) < 1e-9, f"zoom={tz2.zoom}")

# 连续滚轮缩放：反复放大缩小回到原点附近
t = ViewTransform(1.0, 0.0, 0.0)
anchor = (200.0, 300.0)
orig = t.view_to_img(*anchor)
for _ in range(10):
    t = zoom_at_point(t, t.zoom * 1.15, *anchor)
for _ in range(10):
    t = zoom_at_point(t, t.zoom / 1.15, *anchor)
fin = t.view_to_img(*anchor)
check("滚轮往返锚点不漂", max(abs(fin[0] - orig[0]), abs(fin[1] - orig[1])) < 1e-5,
      f"漂移={max(abs(fin[0]-orig[0]), abs(fin[1]-orig[1])):.3e}")

# 平移
tp = pan_by(ViewTransform(2.0, 10, 20), 33, -17)
check("平移只改 origin", tp.zoom == 2.0 and tp.ox == 43 and tp.oy == 3)

# 适应窗口
ft = fit_transform(443, 981, 800, 600)
check("适应窗口不放大超过 100%", ft.zoom <= 1.0 + 1e-9, f"zoom={ft.zoom:.4f}")
check("适应窗口居中", abs((800 - 443 * ft.zoom) / 2 - ft.ox) < 1e-6
      and abs((600 - 981 * ft.zoom) / 2 - ft.oy) < 1e-6)

# ---------------- 3) 点选 / 框选参数边界 ----------------
print("\n== 3) 点选与框选的坐标范围 ==")


def make_frame(w=443, h=981):
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # 造一个可预测的渐变，便于校验取色
    for y in range(0, h, 97):
        for x in range(0, w, 71):
            img[y, x] = ((x + y) % 256, (x * 2) % 256, (y * 3) % 256)
    return Frame(image=img, left=0, top=0)


frame = make_frame()
view = ScreenView()
view.resize(600, 700)
view.set_frame(frame)

picked: list[tuple[int, int]] = []
view.point_picked.connect(lambda x, y: picked.append((x, y)))


class FakeEv:
    """伪造鼠标事件，只提供 ScreenView 用到的接口。"""

    def __init__(self, pos, button=Qt.LeftButton, mods=Qt.NoModifier):
        self._pos = QPointF(*pos)
        self._button = button
        self._mods = mods

    def position(self):
        return self._pos

    def button(self):
        return self._button

    def modifiers(self):
        return self._mods

    def accept(self):
        pass

    def isAutoRepeat(self):
        return False


# 点在图片内
view.mousePressEvent(FakeEv((300, 350)))
in_range = all(0 <= x <= frame.width - 1 and 0 <= y <= frame.height - 1 for x, y in picked)
check("点选坐标在图片范围内", len(picked) > 0 and in_range, f"picked={picked}")

# 点在图片外（让图缩到左上角的小区域，再点右下留白）：应被忽略
t0 = view.transform
img_right = t0.ox + frame.width * t0.zoom
img_bottom = t0.oy + frame.height * t0.zoom
far_x = min(599, int(img_right) + 30)
far_y = min(699, int(img_bottom) + 30)
before_n = len(picked)
if far_x > img_right or far_y > img_bottom:
    view.mousePressEvent(FakeEv((far_x, far_y)))
check("点在留白被忽略", len(picked) == before_n, f"新增 {len(picked) - before_n} 个")

# 钳制函数
check("clamp 左下", clamp_pixel(-5, -9, 443, 981) == (0, 0))
check("clamp 右上", clamp_pixel(9999, 9999, 443, 981) == (442, 980))
check("clamp 正常值不变", clamp_pixel(100, 200, 443, 981) == (100, 200))

# 框选
rects: list[tuple[int, int, int, int]] = []
view.rect_picked.connect(lambda x, y, w, h: rects.append((x, y, w, h)))
view.mode = "rect"
view.mousePressEvent(FakeEv((200, 300)))
view.mouseReleaseEvent(FakeEv((420, 560)))
ok_rect = False
if rects:
    x, y, w, h = rects[-1]
    ok_rect = (0 <= x and 0 <= y and x + w <= frame.width and y + h <= frame.height
               and w >= 2 and h >= 2)
check("框选范围在图内", bool(rects) and ok_rect, f"rect={rects[-1] if rects else None}")

# 反向拖拽（右下往左上）也应得到正宽高
rects.clear()
view.mousePressEvent(FakeEv((400, 500)))
view.mouseReleaseEvent(FakeEv((250, 320)))
ok_rev = False
if rects:
    x, y, w, h = rects[-1]
    ok_rev = w > 0 and h > 0 and x >= 0 and y >= 0
check("反向框选宽高为正", ok_rev, f"rect={rects[-1] if rects else None}")

# 极小的框（1px）应被忽略
rects.clear()
view.mousePressEvent(FakeEv((300, 300)))
view.mouseReleaseEvent(FakeEv((300, 300)))
check("1px 框被忽略", len(rects) == 0)

# 缩放/平移后再框选，坐标仍落在图内
view.fit_to_window()
view.set_zoom(4.0, QPointF(300, 350))
rects.clear()
view.mousePressEvent(FakeEv((320, 380)))
view.mouseReleaseEvent(FakeEv((480, 520)))
ok_zoomed = False
if rects:
    x, y, w, h = rects[-1]
    ok_zoomed = 0 <= x and 0 <= y and x + w <= frame.width and y + h <= frame.height
check("放大后框选仍在图内", bool(rects) and ok_zoomed,
      f"zoom={view.zoom:.2f} rect={rects[-1] if rects else None}")

# ---------------- 4) 取色一致性 ----------------
print("\n== 4) 取色与原始帧一致 ==")
t = view.transform
ok_color = True
bad_detail = ""
for i in range(400):
    px = (i * 37) % frame.width
    py = (i * 53) % frame.height
    expect_b, expect_g, expect_r = (int(v) for v in frame.image[py, px])
    got = view.rgb_at(px, py)
    if got != (expect_r, expect_g, expect_b):
        ok_color = False
        bad_detail = f"({px},{py}) got={got} expect={(expect_r, expect_g, expect_b)}"
        break
check("取色读原图 BGR->RGB", ok_color, bad_detail)

# 越界取色返回 None
check("越界取色返回 None",
      view.rgb_at(-1, 5) is None and view.rgb_at(5, -1) is None
      and view.rgb_at(frame.width, 0) is None and view.rgb_at(0, frame.height) is None)

# 取色不受缩放影响：同一像素在不同缩放下颜色一致
view.fit_to_window()
c1 = view.rgb_at(221, 350)
view.set_zoom(8.0)
c2 = view.rgb_at(221, 350)
check("缩放下取色不变", c1 == c2 and c1 is not None, f"{c1} vs {c2}")

# 无帧时取色返回 None
v2 = ScreenView()
v2.resize(200, 200)
v2.clear_frame()
check("无帧取色返回 None", v2.rgb_at(0, 0) is None)

# ---------------- 汇总 ----------------
print()
passed = sum(1 for _, ok_, _ in results if ok_)
for name, ok_, detail in results:
    mark = "PASS" if ok_ else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
