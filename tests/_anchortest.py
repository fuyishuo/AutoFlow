# -*- coding: utf-8 -*-
"""分支锚点自检：验证插入 then / else / body 的落点正确。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware

ensure_dpi_aware()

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
ok, bad = [], []


def check(name, cond):
    (ok if cond else bad).append(name)


flow = FlowFile(name="t", nodes=[
    Node(type=N_IF, then=[Node(type=N_ACTION, action=A_WAIT, seconds=1)],
         otherwise=[]),
])
nl = NodeList()
nl.set_flow(flow)
nl.show()
app.processEvents()

if_node = flow.nodes[0]
top = nl.topLevelItem(0)
check("if row", top.data(0, ROLE_NODE) is if_node)
check("two anchors", top.childCount() == 2)
then_head = top.child(0)
else_head = top.child(1)
check("then anchor", then_head.data(0, ROLE_ANCHOR) is not None
      and nl._anchors[id(then_head)] is if_node.then)
check("else anchor", else_head.data(0, ROLE_ANCHOR) is not None
      and nl._anchors[id(else_head)] is if_node.otherwise)

# 选中 else 锚点 → 插入应进 otherwise
nl.setCurrentItem(else_head)
before_then = len(if_node.then)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[1, 1]))
check("insert into else", len(if_node.otherwise) == 1)
check("then untouched", len(if_node.then) == before_then)

# 再选 then → 插入进 then
top = nl.topLevelItem(0)
nl.setCurrentItem(top.child(0))
n_before = len(if_node.then)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[2, 2]))
check("insert into then", len(if_node.then) == n_before + 1)

# 选中普通子节点 → 插进它所在的列表（同级）
top = nl.topLevelItem(0)
then_head = top.child(0)
first_child = then_head.child(0)
nl.setCurrentItem(first_child)
n_before = len(if_node.then)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[3, 3]))
check("insert same level", len(if_node.then) == n_before + 1)

# 选中 if 本身 → 进 then
top = nl.topLevelItem(0)
nl.setCurrentItem(top)
n_before = len(if_node.then)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[4, 4]))
check("insert into if -> then", len(if_node.then) == n_before + 1)

# 空 else 锚点也能插
flow2 = FlowFile(name="t2", nodes=[Node(type=N_IF)])
nl.set_flow(flow2)
nl.show()
app.processEvents()
top = nl.topLevelItem(0)
else_head = top.child(1)
check("empty else exists", else_head.data(0, ROLE_ANCHOR) is not None
      and nl._anchors[id(else_head)] is flow2.nodes[0].otherwise)
nl.setCurrentItem(else_head)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[5, 5]))
check("insert into empty else", len(flow2.nodes[0].otherwise) == 1)

# 循环 body 锚点
flow3 = FlowFile(name="t3", nodes=[Node(type=N_LOOP)])
nl.set_flow(flow3)
nl.show()
app.processEvents()
top = nl.topLevelItem(0)
body_head = top.child(0)
check("body anchor", body_head.data(0, ROLE_ANCHOR) is not None
      and nl._anchors[id(body_head)] is flow3.nodes[0].body)
nl.setCurrentItem(body_head)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[6, 6]))
check("insert into loop body", len(flow3.nodes[0].body) == 1)

# 三层嵌套
flow4 = FlowFile(name="t4", nodes=[
    Node(type=N_IF, otherwise=[Node(type=N_LOOP, body=[])]),
])
nl.set_flow(flow4)
nl.show()
app.processEvents()
outer_if = flow4.nodes[0]
inner_loop = outer_if.otherwise[0]
inner_head = nl.topLevelItem(0).child(1).child(0).child(0)
check("nested body anchor", inner_head.data(0, ROLE_ANCHOR) is not None
      and nl._anchors[id(inner_head)] is inner_loop.body)
nl.setCurrentItem(inner_head)
nl._insert(Node(type=N_ACTION, action=A_CLICK, point=[7, 7]))
check("nested insert ok", len(inner_loop.body) == 1)

print("PASS:", ok)
print("FAIL:", bad)
raise SystemExit(1 if bad else 0)
