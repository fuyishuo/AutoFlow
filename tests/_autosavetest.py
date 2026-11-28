# -*- coding: utf-8 -*-
"""实时自动保存 + FlowHistory 撤销/重做基础架构自检（offscreen）。

覆盖：
  1. FlowHistory 纯模型单测（去重、撤销/重做、分支截断、短窗口合并、上限、深拷贝隔离）
  2. Workspace.write_flow 原子写盘（无残留 .tmp）
  3. MainWindow：无「保存」按钮、无 `*` 脏标、防抖自动保存、切标签/关标签/失焦立即落盘
  4. MainWindow：统一编辑管道 commit_edit + undo_current / redo_current + 标签页历史隔离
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

from PySide6.QtCore import QEvent, QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from AutoProject.model.history import FlowHistory  # noqa: E402
from AutoProject.model.nodes import A_CLICK, A_WAIT, FlowFile, N_ACTION, Node  # noqa: E402
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


# ---------------- 1) FlowHistory 纯模型单测 ----------------
print("== 1) FlowHistory 单测 ==")
n1 = Node(type=N_ACTION, action=A_WAIT, seconds=1.0)
f = FlowFile(name="demo", nodes=[n1])
h = FlowHistory(max_steps=5, coalesce_window=0.6)
h.reset(f, selected_id=n1.id, now=10.0)

check("初始不可撤销", not h.can_undo and not h.can_redo)
check("无变化不压栈", h.record(f, selected_id=n1.id, now=10.1) is False and h.depth == 1)

# 连续微调同一属性（在 0.6s 内）应合并为一步，且不覆盖索引 0
n1.seconds = 2.0
check("第 1 次微调压栈", h.record(f, selected_id=n1.id, coalesce_key="prop:s", now=10.2) is True)
n1.seconds = 3.0
check("第 2 次微调合并", h.record(f, selected_id=n1.id, coalesce_key="prop:s", now=10.4) is True)
check("合并后深度仍为 2", h.depth == 2, f"depth={h.depth}")

# 超出窗口应新开一步
n1.seconds = 4.0
check("超窗口新开一步", h.record(f, selected_id=n1.id, coalesce_key="prop:s", now=12.0) is True)
check("深度为 3", h.depth == 3, f"depth={h.depth}")

# 撤销回退
s1 = h.undo()
check("undo 1 -> 3.0", s1 is not None and s1.flow.nodes[0].seconds == 3.0 and s1.selected_id == n1.id)
# 篡改返回对象不应污染历史
s1.flow.nodes[0].seconds = 999.0
s0 = h.undo()
check("undo 2 -> 1.0（保留初始基线）", s0 is not None and s0.flow.nodes[0].seconds == 1.0)
check("到头不能再 undo", h.undo() is None and not h.can_undo)

# 重做
r1 = h.redo()
check("redo -> 3.0（未受外部篡改污染）", r1 is not None and r1.flow.nodes[0].seconds == 3.0)

# 撤销后新编辑会清空 redo 分支
r1.flow.nodes[0].seconds = 5.0
h.record(r1.flow, selected_id=n1.id, now=15.0)
check("新编辑后不可 redo", not h.can_redo and h.depth == 3)

# max_steps 上限裁剪
for i in range(10):
    r1.flow.nodes[0].seconds = float(20 + i)
    h.record(r1.flow, selected_id=n1.id, now=20.0 + i * 2.0)
check("max_steps 上限生效", h.depth == 5, f"depth={h.depth}")

# ---------------- 2) 原子写盘 ----------------
print("\n== 2) Workspace 原子写盘 ==")
with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()
    fp = ws.new_flow(ws.root, "atomic")
    f2 = ws.read_flow(fp)
    f2.nodes.append(Node(type=N_ACTION, action=A_CLICK, point=[12, 34]))
    ws.write_flow(fp, f2)
    tmps = list(ws.root.glob("*.tmp"))
    check("原子写盘无残留 .tmp", len(tmps) == 0, str(tmps))
    reread = ws.read_flow(fp)
    check("原子写盘内容一致", len(reread.nodes) == 1 and reread.nodes[0].point == [12, 34])

    # ---------------- 3) MainWindow 实时保存 + 无保存按钮 + 撤销重做接口 ----------------
    print("\n== 3) MainWindow 自动保存与撤销重做 ==")
    fa = ws.new_flow(ws.root, "flow_a")
    fb = ws.new_flow(ws.root, "flow_b")

    w = MainWindow(dpi_mode="offscreen")
    w.AUTO_SAVE_DELAY_MS = 40
    w.set_workspace(ws.root)

    btns = [b.text() for b in w.findChildren(QPushButton)]
    check("已去掉独立「保存」按钮", "保存" not in btns, str(btns))
    check("保留「保存窗口」按钮", "保存窗口" in btns, str(btns))

    hist_signals = []
    w.history_changed.connect(lambda: hist_signals.append(True))

    w.open_flow(fa)
    tab_a = w.current_tab
    check("打开 flow_a", tab_a is not None and w.tabs.tabText(w.tabs.currentIndex()) == "flow_a")

    # 通过节点列表插入一个节点 -> 触发自动保存，且标签页无 *
    log_before = w.log_view.toPlainText()
    a_node = Node(type=N_ACTION, action=A_WAIT, seconds=1.5)
    tab_a.nodes.flow.nodes.append(a_node)
    tab_a.nodes.reload()
    tab_a.nodes.select_node(a_node.id)
    tab_a.nodes.changed.emit()

    check("编辑后标签页无 * 标记", "*" not in w.tabs.tabText(w.tabs.currentIndex()))
    check("进入待保存防抖状态", tab_a._pending_save is True)
    check("已记入历史栈（可撤销）", w.can_undo() and not w.can_redo())

    # 等防抖结束 -> 静默落盘
    wait_ms(120)
    check("防抖到期后已落盘", tab_a._pending_save is False)
    disk_a = ws.read_flow(fa)
    check("磁盘内容已更新", len(disk_a.nodes) == 1 and disk_a.nodes[0].seconds == 1.5)
    check("自动保存静默不刷日志", w.log_view.toPlainText() == log_before)

    # 通过属性面板修改 -> 切标签立即刷盘（不等防抖）
    w.props.show_node(a_node)
    w.props._set("seconds", 9.0)
    check("属性修改标记待保存", tab_a._pending_save is True)

    w.open_flow(fb)  # 切到 flow_b 应立即 flush flow_a
    check("切标签立即刷盘 flow_a", tab_a._pending_save is False)
    check("切标签后磁盘为 9.0", ws.read_flow(fa).nodes[0].seconds == 9.0)

    # 标签页历史隔离：flow_b 刚打开不可撤销，切回 flow_a 可撤销
    check("flow_b 独立历史栈初始不可撤销", not w.can_undo())
    w.tabs.setCurrentWidget(tab_a)
    check("切回 flow_a 仍可撤销", w.can_undo())

    # undo_current / redo_current 接口 + 自动落盘
    check("undo_current 成功", w.undo_current() is True)
    check("undo 后模型回到 1.5", tab_a.nodes.flow.nodes[0].seconds == 1.5)
    check("undo 后可 redo", w.can_redo())
    # 模拟窗口失焦 -> 立即刷盘
    w.changeEvent(QEvent(QEvent.WindowDeactivate))
    check("失焦立即刷盘 undo 结果", tab_a._pending_save is False and ws.read_flow(fa).nodes[0].seconds == 1.5)

    check("redo_current 成功", w.redo_current() is True)
    check("redo 后模型回到 9.0", tab_a.nodes.flow.nodes[0].seconds == 9.0)

    # 关闭标签页立即刷盘
    idx_a = w.tabs.indexOf(tab_a)
    w._close_tab(idx_a)
    check("关闭标签页立即刷盘 redo 结果", ws.read_flow(fa).nodes[0].seconds == 9.0)
    check("history_changed 信号正常触发", len(hist_signals) >= 4, f"count={len(hist_signals)}")

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
