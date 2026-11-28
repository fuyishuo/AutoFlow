# -*- coding: utf-8 -*-
"""插入落点自检：菜单目标 == 实际插入目标（offscreen）。

运行：.venv\\Scripts\\python.exe _inserttest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    A_WAIT,
    FlowFile,
    N_ACTION,
    N_IF,
    N_LOOP,
    Node,
)
from AutoProject.ui.node_list import ROLE_ANCHOR, ROLE_NODE, NodeList  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


def mk(kind="click", point=None):
    return Node(type=N_ACTION, action=A_CLICK if kind == "click" else A_WAIT,
                point=point or [1, 1])


def build(nl: NodeList, nodes):
    f = FlowFile(name="t", nodes=nodes)
    nl.set_flow(f)
    nl.show()
    app.processEvents()
    return f


# 复刻 _menu() 里的目标解析逻辑，用于比对
def menu_target(nl: NodeList, item):
    n = item.data(0, ROLE_NODE) if item else None
    is_anchor = bool(item is not None and item.data(0, ROLE_ANCHOR) is not None)
    if item is None:
        return nl.flow.nodes
    if is_anchor:
        return nl._anchors.get(id(item), nl.flow.nodes)
    if n is not None and n.type == N_IF:
        return n.then
    if n is not None and n.type == N_LOOP:
        return n.body
    if n is not None:
        return nl._owner(n)
    return nl.flow.nodes


nl = NodeList()
nl.resize(600, 400)

# ---------------- 1) 空白处 → 顶层末尾 ----------------
f = build(nl, [Node(type=N_IF), mk()])
top0, then0 = len(f.nodes), len(f.nodes[0].then)
# 模拟用户先点选了 if
nl.setCurrentItem(nl.topLevelItem(0))
app.processEvents()
check("currentItem is if", nl.currentItem() is nl.topLevelItem(0))

# 空白处右键：itemAt 返回 None
blank = QPoint(580, 380)
item = nl.itemAt(blank)
check("blank itemAt is None", item is None, str(item))
tgt = menu_target(nl, item)
check("blank target is top list", tgt is f.nodes)

nl._insert(mk(), tgt)
check("blank insert -> top", len(f.nodes) == top0 + 1,
      f"top {top0}->{len(f.nodes)}")
check("blank insert -> then unchanged", len(f.nodes[0].then) == then0,
      f"then {then0}->{len(f.nodes[0].then)}")

# ---------------- 2) if 行 → then ----------------
f = build(nl, [Node(type=N_IF)])
if_item = nl.topLevelItem(0)
tgt = menu_target(nl, if_item)
check("if target is its then", tgt is f.nodes[0].then)
nl._insert(mk(), tgt)
check("if insert -> then", len(f.nodes[0].then) == 1)
check("if insert -> top unchanged", len(f.nodes) == 1)

# ---------------- 3) loop 行 → body ----------------
f = build(nl, [Node(type=N_LOOP)])
loop_item = nl.topLevelItem(0)
tgt = menu_target(nl, loop_item)
check("loop target is body", tgt is f.nodes[0].body)
nl._insert(mk(), tgt)
check("loop insert -> body", len(f.nodes[0].body) == 1)

# ---------------- 4) else 锚点 → else ----------------
f = build(nl, [Node(type=N_IF)])
if_item = nl.topLevelItem(0)
else_head = None
for i in range(if_item.childCount()):
    ch = if_item.child(i)
    if "else" in ch.text(0):
        else_head = ch
check("else anchor found", else_head is not None)
tgt = menu_target(nl, else_head)
check("else target is otherwise", tgt is f.nodes[0].otherwise)
nl._insert(mk(), tgt)
check("else insert -> otherwise", len(f.nodes[0].otherwise) == 1)
check("else insert -> then unchanged", len(f.nodes[0].then) == 0)

# ---------------- 5) then 锚点 → then ----------------
f = build(nl, [Node(type=N_IF)])
if_item = nl.topLevelItem(0)
then_head = if_item.child(0)
tgt = menu_target(nl, then_head)
check("then target is then", tgt is f.nodes[0].then)
nl._insert(mk(), tgt)
check("then insert -> then", len(f.nodes[0].then) == 1)

# ---------------- 6) 普通节点 → 同级 ----------------
f = build(nl, [Node(type=N_IF), mk()])
second = nl.topLevelItem(1)
check("second is action", second.data(0, ROLE_NODE) is f.nodes[1])
tgt = menu_target(nl, second)
check("plain target is owner list", tgt is f.nodes)
before_then = len(f.nodes[0].then)
nl._insert(mk(), tgt)
check("plain insert -> same level", len(f.nodes) == 3, str(len(f.nodes)))
check("plain insert -> then unchanged", len(f.nodes[0].then) == before_then)

# ---------------- 7) 嵌套：then 里的普通节点 → 该 then 列表 ----------------
inner = Node(type=N_ACTION, action=A_CLICK, point=[5, 5])
f = build(nl, [Node(type=N_IF, then=[inner])])
if_item = nl.topLevelItem(0)
then_head = if_item.child(0)
node_item = then_head.child(0)
check("nested item found", node_item.data(0, ROLE_NODE) is inner)
tgt = menu_target(nl, node_item)
check("nested plain target is then list", tgt is f.nodes[0].then)
nl._insert(mk(), tgt)
check("nested insert -> then", len(f.nodes[0].then) == 2)
check("nested insert -> top unchanged", len(f.nodes) == 1)

# ---------------- 8) 无 target 时的回退行为 ----------------
f = build(nl, [Node(type=N_IF), mk()])
nl.setCurrentItem(nl.topLevelItem(0))   # 选中 if
before_top, before_then = len(f.nodes), len(f.nodes[0].then)
nl._insert(mk())                         # 不传 target，走 _target_list()
check("fallback uses target_list", len(f.nodes[0].then) == before_then + 1,
      f"then {before_then}->{len(f.nodes[0].then)}")
check("fallback top unchanged", len(f.nodes) == before_top)

# ---------------- 9) 菜单标题与目标一致 ----------------
f = build(nl, [Node(type=N_IF)])
if_item = nl.topLevelItem(0)
# 空白处
t_blank = menu_target(nl, None)
check("label/target agree blank", t_blank is f.nodes)
# if 行
t_if = menu_target(nl, if_item)
check("label/target agree if", t_if is f.nodes[0].then)
# 锚点
for i in range(if_item.childCount()):
    ch = if_item.child(i)
    t = menu_target(nl, ch)
    is_else = ("else" in ch.text(0))
    want = f.nodes[0].otherwise if is_else else f.nodes[0].then
    check(f"label/target agree anchor {ch.text(0)}", t is want)

# ---------------- 10) 插到该节点之后 / 之前（精确位置，不是末尾） ----------------
n1, n2, n3 = mk(point=[1, 1]), mk(point=[2, 2]), mk(point=[3, 3])
f = build(nl, [n1, n2, n3])
after_n1 = mk(point=[11, 11])
nl._insert_sibling(after_n1, n1, before=False)
check("insert after first lands at index 1",
      [x.id for x in f.nodes] == [n1.id, after_n1.id, n2.id, n3.id],
      str([x.point for x in f.nodes]))

before_n1 = mk(point=[0, 0])
nl._insert_sibling(before_n1, n1, before=True)
check("insert before first lands at index 0",
      [x.id for x in f.nodes] == [before_n1.id, n1.id, after_n1.id, n2.id, n3.id],
      str([x.point for x in f.nodes]))

before_n3 = mk(point=[29, 29])
nl._insert_sibling(before_n3, n3, before=True)
check("insert before last lands right before last",
      f.nodes[-2].id == before_n3.id and f.nodes[-1].id == n3.id,
      str([x.point for x in f.nodes]))

# 嵌套在 loop 的 max_body / break_body 里也能精确前后插
m1, m2 = mk(point=[10, 10]), mk(point=[20, 20])
b1, b2 = mk(point=[30, 30]), mk(point=[40, 40])
lp = Node(type=N_LOOP, max_body=[m1, m2], break_body=[b1, b2])
f = build(nl, [lp])
m_mid = mk(point=[15, 15])
nl._insert_sibling(m_mid, m1, before=False)
check("insert after inside max_body",
      [x.id for x in lp.max_body] == [m1.id, m_mid.id, m2.id])
b_pre = mk(point=[25, 25])
nl._insert_sibling(b_pre, b1, before=True)
check("insert before inside break_body",
      [x.id for x in lp.break_body] == [b_pre.id, b1.id, b2.id])

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
