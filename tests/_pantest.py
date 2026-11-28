# -*- coding: utf-8 -*-
"""拖动（pan）模式与放大模式自检（offscreen）。

运行：.venv\\Scripts\\python.exe _pantest.py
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
from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    FlowFile,
    N_ACTION,
    Node,
)
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import FlowTab, MainWindow  # noqa: E402
from AutoProject.ui.screen_view import ScreenView  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


class FakeEv:
    def __init__(self, pos, button=Qt.LeftButton, mods=Qt.NoModifier, key=None):
        self._pos = QPointF(*pos)
        self._button = button
        self._mods = mods
        self._key = key
        self.accepted = False

    def position(self):
        return self._pos

    def button(self):
        return self._button

    def buttons(self):
        return self._mods

    def modifiers(self):
        return self._mods

    def key(self):
        return self._key

    def accept(self):
        self.accepted = True

    def ignore(self):
        pass

    def isAutoRepeat(self):
        return False


def make_frame(w=443, h=981):
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[10, 20] = (10, 20, 30)
    return Frame(image=img, left=0, top=0)


def make_view():
    v = ScreenView()
    v.resize(600, 700)
    v.set_frame(make_frame())
    v.fit_to_window()
    return v


# ---------------- 1) pan 模式：左键拖动平移 ----------------
v = make_view()
v.mode = "pan"
v.set_zoom(3.0)
ox0, oy0 = v.transform.ox, v.transform.oy
v.mousePressEvent(FakeEv((300, 350)))
v.mouseMoveEvent(FakeEv((360, 410)))
v.mouseReleaseEvent(FakeEv((360, 410)))
tf = v.transform
check("pan: 左键拖动改变 origin", abs(tf.ox - ox0) > 10 or abs(tf.oy - oy0) > 10,
      f"dox={tf.ox - ox0:.1f} doy={tf.oy - oy0:.1f}")
check("pan: 缩放比例不变", abs(tf.zoom - 3.0) < 1e-9, f"zoom={tf.zoom}")

# 平移方向正确（向右下拖，图跟着往右下走）
check("pan: 拖动方向一致", tf.ox > ox0 and tf.oy > oy0,
      f"dox={tf.ox - ox0:.1f} doy={tf.oy - oy0:.1f}")

# 光标：pan 模式是张手，按下是握拳
v._set_cursor_shape()
c_open = v.cursor().shape()
v.mousePressEvent(FakeEv((300, 350)))
c_closed = v.cursor().shape()
v.mouseReleaseEvent(FakeEv((300, 350)))
check("pan: 张手/握拳光标",
      c_open == Qt.OpenHandCursor and c_closed == Qt.ClosedHandCursor,
      f"open={c_open} closed={c_closed}")

# ---------------- 2) pan 模式不触发点选 ----------------
v2 = make_view()
v2.mode = "pan"
picked = []
v2.point_picked.connect(lambda x, y: picked.append((x, y)))
v2.mousePressEvent(FakeEv((300, 350)))
v2.mouseMoveEvent(FakeEv((340, 380)))
v2.mouseReleaseEvent(FakeEv((340, 380)))
check("pan: 不触发点选", len(picked) == 0, f"picked={picked}")

# ---------------- 3) 中键 / 空格 仍可平移 ----------------
v3 = make_view()
v3.mode = "point"
v3.set_zoom(2.5)
o0 = (v3.transform.ox, v3.transform.oy)
v3.mousePressEvent(FakeEv((300, 300), button=Qt.MiddleButton))
v3.mouseMoveEvent(FakeEv((330, 340)))
v3.mouseReleaseEvent(FakeEv((330, 340), button=Qt.MiddleButton))
t3 = v3.transform
check("中键平移仍可用", abs(t3.ox - o0[0]) > 5 or abs(t3.oy - o0[1]) > 5,
      f"d=({t3.ox - o0[0]:.1f},{t3.oy - o0[1]:.1f})")

v4 = make_view()
v4.mode = "point"
v4.set_zoom(2.5)
o0 = (v4.transform.ox, v4.transform.oy)
v4.keyPressEvent(FakeEv((0, 0), key=Qt.Key_Space))
v4.mousePressEvent(FakeEv((300, 300)))
v4.mouseMoveEvent(FakeEv((330, 340)))
v4.mouseReleaseEvent(FakeEv((330, 340)))
v4.keyReleaseEvent(FakeEv((0, 0), key=Qt.Key_Space))
t4 = v4.transform
check("空格+左键平移仍可用", abs(t4.ox - o0[0]) > 5 or abs(t4.oy - o0[1]) > 5,
      f"d=({t4.ox - o0[0]:.1f},{t4.oy - o0[1]:.1f})")

# ---------------- 4) 点选模式不受影响 ----------------
v5 = make_view()
v5.mode = "point"
picked5 = []
v5.point_picked.connect(lambda x, y: picked5.append((x, y)))
v5.mousePressEvent(FakeEv((300, 350)))
check("点选模式仍生效", len(picked5) == 1 and 0 <= picked5[0][0] < 443
      and 0 <= picked5[0][1] < 981, f"picked={picked5}")

# ---------------- 5) 主窗口：放大模式切换画面区模式 ----------------
import tempfile

tmp = pathlib.Path(tempfile.mkdtemp(prefix="ap2pan_"))
ws = Workspace(tmp)
ws.ensure()
ws.write_flow(
    tmp / "d.flow",
    FlowFile(name="d", nodes=[Node(type=N_ACTION, action=A_CLICK, point=[1, 1])]),
)

win = MainWindow()
win.ws = ws
win.cb_ws.setCurrentText(str(tmp))
win.tree.set_workspace(ws)
win.open_flow(tmp / "d.flow")
win.show()
app.processEvents()

tab = win.tabs.currentWidget()
check("打开标签页", isinstance(tab, FlowTab))

# 前置：点选模式
tab.screen.set_mode_silent("point")
app.processEvents()

win.set_screen_max_mode(True)
app.processEvents()
check("放大后自动切到拖动", tab.screen.view.mode == "pan", f"mode={tab.screen.view.mode}")
check("放大后拖动按钮勾选", tab.screen.btn_pan.isChecked())
check("放大后拖动开关打开", tab.screen.btn_pan.isChecked())
check("放大后隐藏文件树", not win.tree.isVisible())
check("放大后隐藏属性面板", not win.props.isVisible())
check("放大后隐藏节点列表", not tab.nodes.isVisible())
check("放大后隐藏日志", not win.log_view.isVisible())

win.set_screen_max_mode(False)
app.processEvents()
check("退出后恢复原模式", tab.screen.view.mode == "point", f"mode={tab.screen.view.mode}")
check("退出后拖动按钮取消", not tab.screen.btn_pan.isChecked())
check("退出后拖动开关关闭", not tab.screen.btn_pan.isChecked())
check("退出后文件树可见", win.tree.isVisible())
check("退出后属性面板可见", win.props.isVisible())
check("退出后节点列表可见", tab.nodes.isVisible())

# 框选模式进出放大
tab.screen.set_mode_silent("rect")
win.set_screen_max_mode(True)
check("放大时记录原模式", win._saved_screen_mode == "rect", f"saved={win._saved_screen_mode}")
win.set_screen_max_mode(False)
check("退出后恢复框选模式", tab.screen.view.mode == "rect", f"mode={tab.screen.view.mode}")

# 重复调用安全
win.set_screen_max_mode(False)
win.set_screen_max_mode(False)
check("重复退出安全", not win._screen_max_mode)

# ---------------- 6) 放大模式下切回点选仍可写入 ----------------
win.set_screen_max_mode(True)
app.processEvents()
tab.screen.set_mode_silent("point")   # 放大中手动切点选
app.processEvents()
tab.screen.view.set_frame(make_frame())   # 确保有帧且尺寸已知
tab.screen.view.fit_to_window()
app.processEvents()
picked6 = []
tab.screen.view.point_picked.connect(lambda x, y: picked6.append((x, y)))
vw, vh = tab.screen.view.width(), tab.screen.view.height()
tab.screen.view.mousePressEvent(FakeEv((vw // 2, vh // 2)))
check("放大模式下切点选可触发", len(picked6) == 1,
      f"size={vw}x{vh} picked={picked6}")
win.set_screen_max_mode(False)

win.close()

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
