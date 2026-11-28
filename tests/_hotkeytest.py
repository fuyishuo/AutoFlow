# -*- coding: utf-8 -*-
"""热键管理、撤销/重做快捷键、输入框焦点让渡、自定义弹窗自检（offscreen）。

覆盖：
  1. HotkeyStore（独立 INI QSettings）读写与清空
  2. MainWindow 默认 6 项热键 + 顶栏 ↩ / ↪ / ⌨ 按钮与禁用态同步
  3. Ctrl+Z 撤销、Ctrl+Y 与 Ctrl+Shift+Z 重做、F11 放大画面
  4. 输入框优先策略：QLineEdit 有可撤销文字时 Ctrl+Z 先撤销文字，不误撤节点树
  5. 重绑热键后旧键失效、新键生效、tooltip 同步更新
  6. HotkeyDialog 冲突检测与恢复默认
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QKeySequence  # noqa: E402
from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from AutoProject.model.nodes import A_WAIT, N_ACTION, Node  # noqa: E402
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.hotkeys import HotkeyDialog, HotkeyManager, HotkeySpec, HotkeyStore  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


def send_key(target, key: Qt.Key, mods: Qt.KeyboardModifier = Qt.NoModifier) -> None:
    ev = QKeyEvent(QKeyEvent.KeyPress, key, mods)
    app.sendEvent(target, ev)


with tempfile.TemporaryDirectory() as td:
    td_path = pathlib.Path(td)

    # ---------------- 1) HotkeyStore 持久化 ----------------
    print("== 1) HotkeyStore 持久化 ==")
    ini = QSettings(str(td_path / "hotkeys.ini"), QSettings.IniFormat)
    store = HotkeyStore(settings=ini)
    check("初始为空", store.load() == {})
    store.save({"undo": ["Alt+Z"], "run": ["F8"]})
    reloaded = HotkeyStore(settings=QSettings(str(td_path / "hotkeys.ini"), QSettings.IniFormat))
    check("持久化往返一致", reloaded.load() == {"undo": ["Alt+Z"], "run": ["F8"]})

    # ---------------- 2) MainWindow 默认热键 + 按钮状态 ----------------
    print("\n== 2) MainWindow 热键与按钮 ==")
    ws = Workspace(root=td_path / "ws")
    ws.ensure()
    fp = ws.new_flow(ws.root, "demo")

    w = MainWindow(dpi_mode="offscreen")
    # 替换为隔离 store，避免污染本机注册表
    w.hotkeys.dispose()
    w.hotkeys = HotkeyManager(w, store=HotkeyStore(settings=QSettings(str(td_path / "mw.ini"), QSettings.IniFormat)))
    w.hotkeys.register(HotkeySpec("undo", "撤销", ("Ctrl+Z",), input_aware=True), w.undo_current)
    w.hotkeys.register(HotkeySpec("redo", "重做", ("Ctrl+Y", "Ctrl+Shift+Z"), input_aware=True), w.redo_current)
    w.hotkeys.register(HotkeySpec("run", "运行", ("F5",)), w._run)
    w.hotkeys.register(HotkeySpec("stop", "停止", ("Shift+F5",)), w._stop)
    w.hotkeys.register(HotkeySpec("grab_frame", "抓取当前画面", ("F6",)), w._grab_current_frame)
    w.hotkeys.register(HotkeySpec("toggle_max", "放大画面", ("F11",)), w.toggle_screen_max)
    w.hotkeys.bindings_changed.connect(w._sync_hotkey_tooltips)
    w._sync_hotkey_tooltips()

    w.set_workspace(ws.root)
    w.open_flow(fp)
    tab = w.current_tab

    check("顶栏有 ↩ / ↪ / ⌨ 按钮", w.b_undo.text() == "↩" and w.b_redo.text() == "↪" and w.b_hotkeys.text() == "⌨")
    check("初始 ↩ ↪ 均为禁用", not w.b_undo.isEnabled() and not w.b_redo.isEnabled())
    check("tooltip 含默认快捷键", "Ctrl+Z" in w.b_undo.toolTip() and "Ctrl+Y" in w.b_redo.toolTip())

    # 插入节点并修改属性，构造 2 步历史
    nd = Node(type=N_ACTION, action=A_WAIT, seconds=1.0)
    tab.nodes.flow.nodes.append(nd)
    tab.nodes.reload()
    tab.nodes.select_node(nd.id)
    tab.nodes.changed.emit()

    w.props.show_node(nd)
    w.props._set("seconds", 5.0)

    check("编辑后 ↩ 启用、↪ 禁用", w.b_undo.isEnabled() and not w.b_redo.isEnabled())

    # ---------------- 3) Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z / F11 ----------------
    print("\n== 3) 快捷键触发 ==")
    send_key(tab.nodes, Qt.Key_Z, Qt.ControlModifier)
    check("Ctrl+Z 撤销到 1.0", tab.nodes.flow.nodes[0].seconds == 1.0)
    check("撤销后 ↪ 启用", w.b_redo.isEnabled())

    send_key(tab.nodes, Qt.Key_Y, Qt.ControlModifier)
    check("Ctrl+Y 重做到 5.0", tab.nodes.flow.nodes[0].seconds == 5.0)

    send_key(tab.nodes, Qt.Key_Z, Qt.ControlModifier)
    send_key(tab.nodes, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
    check("Ctrl+Shift+Z 也能重做到 5.0", tab.nodes.flow.nodes[0].seconds == 5.0)

    check("初始非放大模式", not w._screen_max_mode)
    send_key(tab.nodes, Qt.Key_F11)
    check("F11 进入放大模式", w._screen_max_mode)
    send_key(tab.nodes, Qt.Key_F11)
    check("F11 退出放大模式", not w._screen_max_mode)

    # ---------------- 4) 输入框焦点让渡 ----------------
    print("\n== 4) 输入框焦点优先策略 ==")
    le = QLineEdit(w)
    le.show()
    le.setFocus()
    le.setText("init")
    # 模拟用户输入（使 isUndoAvailable() 为 True）
    le.insert("abc")
    app.processEvents()
    check("QLineEdit 有可撤销文字", le.isUndoAvailable())

    # 在输入框有可撤销文字时按 Ctrl+Z -> 应只撤文字，不撤节点树
    send_key(le, Qt.Key_Z, Qt.ControlModifier)
    check("输入框优先撤销文字", le.text() == "init", f"text={le.text()!r}")
    check("节点树未被误撤销", tab.nodes.flow.nodes[0].seconds == 5.0)

    # 输入框已无文字可撤时再按 Ctrl+Z -> 回落到撤销节点树
    check("输入框已无文字可撤", not le.isUndoAvailable())
    send_key(le, Qt.Key_Z, Qt.ControlModifier)
    check("回落撤销节点树到 1.0", tab.nodes.flow.nodes[0].seconds == 1.0)

    # ---------------- 5) 重绑热键 + 冲突检测弹窗 ----------------
    print("\n== 5) 重绑与 HotkeyDialog 冲突检测 ==")
    w.hotkeys.set_keys("undo", ["Alt+Left"])
    check("tooltip 随重绑更新", "Alt+Left" in w.b_undo.toolTip(), w.b_undo.toolTip())

    # 先重做到 5.0，验证旧键 Ctrl+Z 不再撤销，新键 Alt+Left 生效
    w.redo_current()
    send_key(tab.nodes, Qt.Key_Z, Qt.ControlModifier)
    check("旧键 Ctrl+Z 已失效", tab.nodes.flow.nodes[0].seconds == 5.0)
    send_key(tab.nodes, Qt.Key_Left, Qt.AltModifier)
    check("新键 Alt+Left 撤销生效", tab.nodes.flow.nodes[0].seconds == 1.0)

    dlg = HotkeyDialog(w.hotkeys, w)
    dlg._edits["undo"].setKeySequence(QKeySequence("F5"))
    check("冲突时禁用确定按钮", not dlg._b_ok.isEnabled() and "冲突" in dlg._warn.text())
    dlg._reset_all_ui()
    check("恢复全部默认后解除冲突", dlg._b_ok.isEnabled() and dlg._warn.text() == "")
    dlg._on_accept()
    check("确认后恢复默认 Ctrl+Z", w.hotkeys.primary_key("undo") == "Ctrl+Z")

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
