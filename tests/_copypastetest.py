# -*- coding: utf-8 -*-
"""节点复制 / 剪切 / 粘贴自检（offscreen）。

运行：.venv\\Scripts\\python.exe tests\\_copypastetest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    CheckCase,
    FlowFile,
    N_ACTION,
    N_CHECK,
    N_IF,
    Node,
)
from AutoProject.ui.node_list import NodeList  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


def mk(x, note=""):
    return Node(type=N_ACTION, action=A_CLICK, point=[x, x], note=note)


# 1) 同流内复制粘贴普通节点（插入到选中节点下方并选中新节点）
n1 = mk(10, "first")
n2 = mk(20, "second")
f1 = FlowFile(name="f1", nodes=[n1, n2])

nl1 = NodeList()
nl1.resize(500, 400)
nl1.set_flow(f1)
nl1.show()
app.processEvents()

changed_cnt = 0


def on_changed():
    global changed_cnt
    changed_cnt += 1


nl1.changed.connect(on_changed)

nl1.select_node(n1.id)
check("copy_selected succeeds", nl1.copy_selected())
check("can_paste is True after copy", nl1.can_paste())

pasted = nl1.paste_node()
check("paste inserts after selected node", pasted is not None and len(f1.nodes) == 3 and f1.nodes[1] is pasted)
check("pasted node has new id", pasted is not None and pasted.id != n1.id)
check("pasted node keeps data", pasted is not None and pasted.point == [10, 10] and pasted.note == "first")
check("pasted node is auto-selected", nl1.selected_node() is pasted)
check("paste emits changed", changed_cnt == 1)

# 2) 深层嵌套节点（含 N_CHECK 的 CheckCase.body）复制后所有后代 id 全部刷新
chk_child = mk(99, "in_case")
chk = Node(type=N_CHECK, cases=[CheckCase(name="情况1", body=[chk_child])])
if_node = Node(type=N_IF, then=[chk])
f1.nodes.append(if_node)
nl1.reload()
nl1.select_node(if_node.id)
check("copy nested if+check succeeds", nl1.copy_selected())

# 3) 跨标签页粘贴（另一个 NodeList 实例）
f2 = FlowFile(name="f2", nodes=[mk(1)])
nl2 = NodeList()
nl2.resize(500, 400)
nl2.set_flow(f2)
nl2.show()
app.processEvents()

# 未选中任何项时，粘贴到根目录末尾
nl2.setCurrentItem(None)
pasted_cross = nl2.paste_node()
check("cross-tab paste to root end", pasted_cross is not None and len(f2.nodes) == 2 and f2.nodes[-1] is pasted_cross)
check("cross-tab pasted if has new id", pasted_cross is not None and pasted_cross.id != if_node.id)
pasted_chk = pasted_cross.then[0]
check("cross-tab pasted check has new id", pasted_chk.id != chk.id)
check("cross-tab pasted check.case body child has new id", pasted_chk.cases[0].body[0].id != chk_child.id)

# 4) 选中分支锚点时粘贴到该分支末尾
if_item2 = nl2.topLevelItem(1)
otherwise_anchor = if_item2.child(1)  # ▸ 否则
nl2.setCurrentItem(otherwise_anchor)
nl1.select_node(n2.id)
nl1.copy_selected()
pasted_branch = nl2.paste_node()
check(
    "paste on branch anchor appends to branch",
    pasted_branch is not None and len(pasted_cross.otherwise) == 1 and pasted_cross.otherwise[0] is pasted_branch,
)

# 5) 剪切与粘贴
nl1.select_node(n2.id)
before_len = len(f1.nodes)
check("cut_selected succeeds", nl1.cut_selected())
check("cut removes original node", len(f1.nodes) == before_len - 1 and all(x.id != n2.id for x in f1.nodes))
nl1.select_node(n1.id)
pasted_after_cut = nl1.paste_node()
check(
    "paste after cut restores node with new id",
    pasted_after_cut is not None and pasted_after_cut.id != n2.id and pasted_after_cut.point == [20, 20],
)

# 6) 非法剪贴板内容拦截
QApplication.clipboard().setText("not a node json")
check("invalid text cannot paste", not nl1.can_paste() and nl1.paste_node() is None)
QApplication.clipboard().setText('{"_magic": "other", "node": {}}')
check("wrong magic cannot paste", not nl1.can_paste() and nl1.paste_node() is None)

# 7) 键盘 Ctrl+C / Ctrl+X / Ctrl+V 事件
nl1.select_node(n1.id)
ev_copy = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_C, Qt.ControlModifier)
nl1.keyPressEvent(ev_copy)
check("Ctrl+C copies selected node", nl1.can_paste())

ev_paste = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_V, Qt.ControlModifier)
nl1.keyPressEvent(ev_paste)
check("Ctrl+V pastes node", len(f1.nodes) == before_len + 1)

ev_cut = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_X, Qt.ControlModifier)
nl1.keyPressEvent(ev_cut)
check("Ctrl+X cuts selected node", len(f1.nodes) == before_len)

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
