# -*- coding: utf-8 -*-
"""窗口相对坐标 / None 全屏原点 / 移动窗口 / 保存窗口 自检（offscreen）。

运行：.venv\\Scripts\\python.exe _coordtest.py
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
from AutoProject.core.recognize.checks import (  # noqa: E402
    ColorCheck,
    SamplePoint,
    TemplateCheck,
)
from AutoProject.core.winenv.window import is_screen_mode  # noqa: E402
from AutoProject.ui.history_field import WindowProfileBar  # noqa: E402
from AutoProject.ui.screen_view import ScreenView  # noqa: E402
from AutoProject.ui.settings import WindowProfile  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


# 1) 窗口名 = None 判定
check("None is screen mode", is_screen_mode("None"))
check("none is screen mode", is_screen_mode("  none "))
check("empty is screen mode", is_screen_mode(""))
check("Phone is window mode", not is_screen_mode("Phone-3802c8f6"))

# 2) Frame 相对窗口左上角坐标：窗口拖动后，同一相对坐标自动命中新位置
img1 = np.zeros((1080, 1920, 3), dtype=np.uint8)
# 窗口 1 在 (100, 200)，窗口内相对 (50, 60) 处画一个 20x20 特殊色块（BGR = 10, 200, 240 -> RGB = 240, 200, 10）
img1[260:280, 150:170] = (10, 200, 240)
f1 = Frame(image=img1, left=0, top=0, origin_x=100, origin_y=200)

check("f1 to_screen", f1.to_screen(50, 60) == (150, 260))
check("f1 to_pixel", f1.to_pixel(50, 60) == (150, 260))
check("f1 from_pixel", f1.from_pixel(150, 260) == (50, 60))
check("f1 negative coord works", f1.to_screen(-20, 10) == (80, 210) and f1.contains(-20, 10))

# 拖动窗口到 (600, 400)，尺寸不变，内容跟着移到 (650, 460)
img2 = np.zeros((1080, 1920, 3), dtype=np.uint8)
img2[460:480, 650:670] = (10, 200, 240)
f2 = Frame(image=img2, left=0, top=0, origin_x=600, origin_y=400)

check("f2 to_screen follows moved window", f2.to_screen(50, 60) == (650, 460))

# 同一份 ColorCheck（存的是相对窗口左上角的 (55, 65)）在两个位置都命中
cc = ColorCheck(samples=[SamplePoint(55, 65, (240, 200, 10))], tol=5)
check("ColorCheck hits before move", cc.evaluate(f1).ok)
check("ColorCheck hits after move", cc.evaluate(f2).ok)

# 同一份 TemplateCheck（search 是相对窗口左上角 [40, 50, 40, 40]）在两个位置都命中，且返回相对坐标
tmpl = np.zeros((10, 10, 3), dtype=np.uint8)
tmpl[:, :] = (10, 200, 240)
tmpl[3:7, 3:7] = (255, 50, 20)
img1[265:275, 155:165] = tmpl
img2[465:475, 655:665] = tmpl
tc = TemplateCheck(image=tmpl, search=(40, 50, 40, 40), threshold=0.95)
r1 = tc.evaluate(f1)
r2 = tc.evaluate(f2)
check("TemplateCheck hits before move", r1.ok and r1.rect == (55, 65, 10, 10), str(r1))
check("TemplateCheck hits after move", r2.ok and r2.rect == (55, 65, 10, 10), str(r2))

# 3) ScreenView 点选 / 框选 / 取色全部使用逻辑坐标（相对窗口左上角）
view = ScreenView()
view.resize(1920, 1080)
view.set_frame(f1)
view.zoom_to_100()
# 让 zoom=1, ox=0, oy=0 方便精确校验
view._tf = view._tf.__class__(1.0, 0.0, 0.0)

picked = []
view.point_picked.connect(lambda x, y: picked.append((x, y)))
rects = []
view.rect_picked.connect(lambda x, y, w, h: rects.append((x, y, w, h)))


class FakeEv:
    def __init__(self, pos, button=Qt.LeftButton):
        self._pos = QPointF(*pos)
        self._button = button

    def position(self):
        return self._pos

    def button(self):
        return self._button


# 点在屏幕像素 (155, 265) -> 应输出相对窗口左上角 (55, 65)
view.mode = "point"
view.mousePressEvent(FakeEv((155, 265)))
check("ScreenView point_picked is window-relative", picked == [(55, 65)], str(picked))
check("ScreenView rgb_at uses logical coord", view.rgb_at(52, 62) == (240, 200, 10), str(view.rgb_at(52, 62)))

# 框选屏幕像素 (150, 260) 到 (169, 279) -> 相对窗口 (50, 60, 20, 20)
view.mode = "rect"
view.mousePressEvent(FakeEv((150, 260)))
view.mouseReleaseEvent(FakeEv((169, 279)))
check("ScreenView rect_picked is window-relative", rects == [(50, 60, 20, 20)], str(rects))

# 4) WindowProfile 不显示位置，但后台保留位置（修改尺寸后仍保留 frame_x/frame_y）
p = WindowProfile(title="Phone", width=444, height=981, frame_x=120, frame_y=80, has_frame=True)
check("label hides position", "@(" not in p.label() and "444×981" in p.label(), p.label())

bar = WindowProfileBar()
bar.load_profile(p)
bar.apply_size(500, 900)
cur = bar.current()
check("bar keeps hidden frame pos after size edit",
      cur.size == (500, 900) and cur.has_frame and cur.frame_pos == (120, 80),
      str(cur))

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
