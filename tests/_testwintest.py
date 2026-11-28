# -*- coding: utf-8 -*-
"""测试窗口自检：匹配=通过；不匹配=按数据框修改窗口。

用一个自己创建的临时窗口来测，不动用户的真实窗口。

运行：.venv\\Scripts\\python.exe _testwintest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware

ensure_dpi_aware()

import win32con  # noqa: E402
import win32gui  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.settings import WindowProfile  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


popups = []
_inf, _warn, _ques = QMessageBox.information, QMessageBox.warning, QMessageBox.question


def _mk(kind):
    def f(*a, **k):
        popups.append((kind, str(a[1]) if len(a) > 1 else ""))
        return QMessageBox.Ok
    return staticmethod(f)


QMessageBox.information = _mk("info")
QMessageBox.warning = _mk("warn")
QMessageBox.question = _mk("question")

TITLE = "AP2TestWindow_ZYX"

# ---------------- 1) 源码 ----------------
print("== 1) 源码 ==")
src = pathlib.Path(__file__).resolve().parent.parent / "ui" / "main_window.py".read_text(encoding="utf-8")
body = src[src.index("def _test_window"):src.index("def _detect_client_size")]
check("测试窗口会用 fit_client_size", "fit_client_size" in body)
check("测试窗口不再询问", "question(" not in body)
check("没有「是否改用实际尺寸」", "是否改用实际尺寸" not in src)
check("有「保存窗口」", "保存窗口" in src)

# ---------------- 2) 造一个受控测试窗口 ----------------
print("\n== 2) 受控窗口 ==")
probe = QWidget()
probe.setWindowTitle(TITLE)
probe.resize(300, 400)
probe.show()
app.processEvents()
hwnd = win32gui.FindWindow(None, TITLE)
check("测试窗口已创建", bool(hwnd), f"hwnd={hwnd}")

from AutoProject.core.winenv.window import snapshot  # noqa: E402

s0 = snapshot(hwnd)
cw0, ch0 = s0.client_size
print(f"  初始客户区 {cw0}x{ch0} @{s0.frame_pos}")

win = MainWindow(dpi_mode="test")

# ---- A) 匹配 → 通过，窗口不变 ----
popups.clear()
win.profile_bar.load_profile(WindowProfile(title=TITLE, width=cw0, height=ch0))
win._test_window()
a = snapshot(hwnd)
check("匹配时通过", any("通过" in str(p) for p in popups)
      and not any("失败" in str(p) for p in popups), str(popups))
check("匹配时窗口不变", a.client_size == (cw0, ch0), str(a.client_size))

# ---- B) 不匹配 → 按数据框改窗口 ----
target = (cw0 + 60, ch0 + 80)
popups.clear()
win.profile_bar.load_profile(WindowProfile(title=TITLE, width=target[0], height=target[1]))
win._test_window()
b = snapshot(hwnd)
check("不匹配时窗口被改成数据框值", b.client_size == target,
      f"{b.client_size} vs {target}")
check("改完报通过", any("通过" in str(p) for p in popups), str(popups))
check("没有弹询问框", not any(p[0] == "question" for p in popups), str(popups))

# ---- C) 再测一次应直接通过 ----
popups.clear()
win._test_window()
c = snapshot(hwnd)
check("改完再测直接通过", any("通过" in str(p) for p in popups), str(popups))
check("再测窗口不再变", c.client_size == target, str(c.client_size))

# ---- D) 保存窗口 → 数据框变成实际值 ----
popups.clear()
win.profile_bar.load_profile(WindowProfile(title=TITLE, width=1, height=1))
win._save_window()
saved = win.profile_bar.current()
cur = snapshot(hwnd)
check("保存窗口写入实际尺寸", saved.size == cur.client_size,
      f"{saved.size} vs {cur.client_size}")
check("保存窗口写入外框位置", saved.frame_pos == cur.frame_pos,
      f"{saved.frame_pos} vs {cur.frame_pos}")
check("保存窗口标记 has_frame", saved.has_frame)

popups.clear()
win._test_window()
check("保存后测必通过", any("通过" in str(p) for p in popups), str(popups))

# ---- E) 找不到窗口 ----
popups.clear()
win.profile_bar.load_profile(WindowProfile(title="绝对不存在的窗口ZZZ", width=1, height=1))
win._test_window()
check("找不到窗口报失败", any("失败" in str(p) for p in popups), str(popups))

win.close()
probe.close()
QMessageBox.information, QMessageBox.warning, QMessageBox.question = _inf, _warn, _ques

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
