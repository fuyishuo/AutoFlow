# -*- coding: utf-8 -*-
"""编辑区多选、全选、退选、底部留白与批量操作离屏自检。"""

from __future__ import annotations

import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoFlow.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoFlow.model.nodes import A_WAIT, FlowFile, N_ACTION, N_IF, N_LOOP, Node  # noqa: E402
from AutoFlow.ui.node_list import BOTTOM_SPACER_ROWS, NodeList  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


n1 = Node(type=N_ACTION, action=A_WAIT, seconds=1.0, note="n1")
n2 = Node(type=N_ACTION, action=A_WAIT, seconds=2.0, note="n2")
n3 = Node(type=N_ACTION, action=A_WAIT, seconds=3.0, note="n3")
n4 = Node(type=N_ACTION, action=A_WAIT, seconds=4.0, note="n4")
flow = FlowFile(nodes=[n1, n2, n3, n4])

nl = NodeList()
nl.resize(500, 420)
nl.set_flow(flow)
nl.show()
app.processEvents()

# 1) 底部留白存在且 itemAt 返回 None
check("底部添加留白占位行", nl.topLevelItemCount() == 4 + BOTTOM_SPACER_ROWS)
sp_rect = nl.visualItemRect(nl.topLevelItem(4))
check("留白行 itemAt 返回 None", nl.itemAt(sp_rect.center()) is None)

# 2) Ctrl+A 全选 & Esc 退选
nl.select_all_nodes()
check("全选命中全部 4 个节点", [x.note for x in nl.selected_nodes()] == ["n1", "n2", "n3", "n4"])
nl.clear_selection()
check("退选后选中列表为空", nl.selected_nodes() == [] and nl.selected_node() is None)

# 3) 拉框多选（覆盖前 2 行）
r0 = nl.visualItemRect(nl.topLevelItem(0))
r1 = nl.visualItemRect(nl.topLevelItem(1))
box = r0.united(r1).adjusted(2, 2, -2, -2)
nl._apply_rubber_selection(box, additive=False)
check("拉框多选前两项", [x.note for x in nl.selected_nodes()] == ["n1", "n2"])

# 4) 批量禁用 / 启用
nl.set_nodes_enabled(nl.selected_nodes(), False)
check("批量禁用生效", (not n1.enabled) and (not n2.enabled) and n3.enabled)
nl.set_nodes_enabled(nl.selected_nodes(), True)
check("批量启用生效", n1.enabled and n2.enabled)

# 5) 批量复制 & 粘贴
check("批量复制成功", nl.copy_selected())
nl.select_node(n4.id)
pasted = nl.paste_node()
check("批量粘贴追加 2 项", pasted is not None and len(flow.nodes) == 6)
check("粘贴后新节点 id 独立", flow.nodes[4].id != n1.id and flow.nodes[5].id != n2.id)

# 6) 批量删除刚粘贴的 2 项
nl.delete_nodes(nl.selected_nodes())
check("批量删除后恢复 4 项", [x.note for x in flow.nodes] == ["n1", "n2", "n3", "n4"])

# 7) 批量拖拽移动：把 n1, n2 整体移到末尾
check("批量移动 n1,n2 到末尾", nl.move_nodes([n1, n2], flow.nodes, 4))
check("批量移动后顺序正确", [x.note for x in flow.nodes] == ["n3", "n4", "n1", "n2"])

# 8) 批量包进「如果」
nl._wrap_nodes([n1, n2], Node(type=N_IF))
check("批量包进如果后顶层共 3 项", len(flow.nodes) == 3 and flow.nodes[2].type == N_IF)
check("如果 then 含 n1, n2", [x.note for x in flow.nodes[2].then] == ["n1", "n2"])

# 9) 批量剪切（同时选中容器和内部子节点时自动去重）
nl.select_all_nodes()
check("全选自动排除已选容器的后代", len(nl.selected_nodes()) == 3)

ok_all = True
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" ({detail})" if detail else ""))
    if not ok:
        ok_all = False

sys.exit(0 if ok_all else 1)
