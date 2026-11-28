# -*- coding: utf-8 -*-
"""保存窗口 / 还原窗口 自检。

运行：.venv\\Scripts\\python.exe _savewintest.py [窗口标题关键字]
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware

ensure_dpi_aware()

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from AutoProject.core.winenv.window import (
    find_window,
    fit_client_size,
    move_frame_to,
    snapshot,
)
from AutoProject.ui.main_window import MainWindow
from AutoProject.ui.settings import WindowProfile, WindowProfileStore

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


# 屏蔽弹窗
popups = []
_QMB_info = QMessageBox.information
_QMB_warn = QMessageBox.warning
_QMB_ques = QMessageBox.question
QMessageBox.information = staticmethod(lambda *a, **k: (popups.append(("info", str(a[1] if len(a) > 1 else ""))), QMessageBox.Ok)[1])
QMessageBox.warning = staticmethod(lambda *a, **k: (popups.append(("warn", str(a[1] if len(a) > 1 else ""))), QMessageBox.Ok)[1])
QMessageBox.question = staticmethod(lambda *a, **k: (popups.append(("question", str(a[1] if len(a) > 1 else ""))), QMessageBox.Yes)[1])

# ---------------- 1) WindowProfile 完整字段 ----------------
print("== 1) WindowProfile ==")
p = WindowProfile(
    title="T", width=443, height=981,
    client_x=9, client_y=38,
    frame_x=0, frame_y=0, frame_w=461, frame_h=1028, has_frame=True,
)
d = p.to_dict()
p2 = WindowProfile.from_dict(d)
check("往返 title", p2.title == "T")
check("往返客户区", p2.size == (443, 981))
check("往返客户区位置", p2.client_pos == (9, 38))
check("往返外框位置", p2.frame_pos == (0, 0))
check("往返外框尺寸", p2.frame_size == (461, 1028))
check("往返 has_frame", p2.has_frame)
check("same_geometry 自身", p.same_geometry(p2))
p3 = WindowProfile.from_dict({**d, "frame_x": 100})
check("same_geometry 不同", not p.same_geometry(p3))
# 旧记录（无外框）兼容
old = WindowProfile.from_dict({"title": "O", "width": 100, "height": 200})
check("旧记录兼容", old.size == (100, 200) and old.has_frame is False)

# ---------------- 2) set_last_profile 往返 ----------------
print("\n== 2) Store ==")
st = WindowProfileStore()
st.set_last_profile(p)
check("last_profile 往返", st.last_profile() == p, str(st.last_profile()))

# ---------------- 3) 真实窗口：保存 ----------------
title = sys.argv[1] if len(sys.argv) > 1 else ""
hwnd = find_window(title) if title else None

if hwnd is None:
    print("\n（没有目标窗口，跳过真实保存/还原）")
else:
    print(f"\n== 3) 真实窗口：{title} ==")
    orig = snapshot(hwnd)
    print(f"  原始：客户区 {orig.client_size} @{orig.client_pos}，外框 {orig.frame_size} @{orig.frame_pos}")

    win = MainWindow(dpi_mode="test")
    win.profile_bar.load_profile(
        WindowProfile(title=title, width=1, height=1)
    )
    win._save_window()
    saved = win.profile_bar.current()

    check("保存的客户区宽 == 实际", saved.width == orig.client_size[0],
          f"{saved.width} vs {orig.client_size[0]}")
    check("保存的客户区高 == 实际", saved.height == orig.client_size[1],
          f"{saved.height} vs {orig.client_size[1]}")
    check("保存了客户区位置", saved.client_pos == orig.client_pos,
          f"{saved.client_pos} vs {orig.client_pos}")
    check("保存了外框位置", saved.frame_pos == orig.frame_pos,
          f"{saved.frame_pos} vs {orig.frame_pos}")
    check("保存了外框尺寸", saved.frame_size == orig.frame_size,
          f"{saved.frame_size} vs {orig.frame_size}")
    check("标记 has_frame", saved.has_frame)

    # ---- 移动+改尺寸，然后还原 ----
    move_frame_to(hwnd, orig.frame_pos[0] + 80, orig.frame_pos[1] + 50)
    fit_client_size(hwnd, 300, 400)
    moved = snapshot(hwnd)
    check("确实被移动了", moved.frame_pos != orig.frame_pos,
          f"{moved.frame_pos} vs {orig.frame_pos}")

    # 还原
    move_frame_to(hwnd, saved.frame_x, saved.frame_y)
    fit_client_size(hwnd, saved.width, saved.height)
    back = snapshot(hwnd)

    check("还原外框位置", back.frame_pos == saved.frame_pos,
          f"{back.frame_pos} vs {saved.frame_pos}")
    check("还原客户区尺寸", back.client_size == (saved.width, saved.height),
          f"{back.client_size} vs {(saved.width, saved.height)}")

    win.close()

# ---------------- 4) 源码检查 ----------------
print("\n== 4) 源码检查 ==")
src = pathlib.Path(__file__).resolve().parent.parent / "ui" / "main_window.py".read_text(encoding="utf-8")
check("有 _save_window", "def _save_window" in src)
check("有 _restore_saved_window", "def _restore_saved_window" in src)
check("启动时调用还原", "self._restore_saved_window(p)" in src)
check("测试窗口直接按数据框改窗口", "fit_client_size" in src)
check("没有「是否改用实际尺寸」", "是否改用实际尺寸" not in src)

# 恢复弹窗
QMessageBox.information = _QMB_info
QMessageBox.warning = _QMB_warn
QMessageBox.question = _QMB_ques

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
