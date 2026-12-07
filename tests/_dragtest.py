# -*- coding: utf-8 -*-
"""节点树鼠标拖动换位 / 换层级自检（offscreen）。

运行：.venv\\Scripts\\python.exe _dragtest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QAbstractItemView, QApplication  # noqa: E402

from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    FlowFile,
    N_ACTION,
    N_CALL,
    N_IF,
    N_LOOP,
    Node,
)
from AutoProject.ui.node_list import NodeList  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


def mk(x):
    return Node(type=N_ACTION, action=A_CLICK, point=[x, x])


nl = NodeList()
nl.resize(500, 400)

# 1) 同级换位（向下 & 向上）
n1, n2, n3 = mk(1), mk(2), mk(3)
f = FlowFile(name="t", nodes=[n1, n2, n3])
nl.set_flow(f)
nl.show()
app.processEvents()

# 把 n1 拖到 n3 之后（index=3）-> [n2, n3, n1]
check("drag down to end", nl.move_node(n1, f.nodes, 3))
check("order after drag down", [x.id for x in f.nodes] == [n2.id, n3.id, n1.id])
check("moved node stays selected", nl.selected_node() is n1)

# 把 n1 拖到 n2 之前（index=0）-> [n1, n2, n3]
check("drag up to start", nl.move_node(n1, f.nodes, 0))
check("order after drag up", [x.id for x in f.nodes] == [n1.id, n2.id, n3.id])

# 原地不动返回 False
check("noop returns False", not nl.move_node(n2, f.nodes, 1))
check("noop after self returns False", not nl.move_node(n2, f.nodes, 2))

# 2) 跨层级：顶层 -> call 的 失败 分支，再拖回顶层
call_node = Node(type=N_CALL, ref="a.flow")
a1, a2 = mk(10), mk(20)
f2 = FlowFile(name="t2", nodes=[call_node, a1, a2])
nl.set_flow(f2)
app.processEvents()

call_item = nl.topLevelItem(0)
ok_head, fail_head = call_item.child(0), call_item.child(1)
check("anchor not draggable", not bool(fail_head.flags() & Qt.ItemIsDragEnabled))
check("anchor accepts drops", bool(fail_head.flags() & Qt.ItemIsDropEnabled))

# _resolve_drop: 拖到 ▸ 失败 上
res = nl._resolve_drop(fail_head, QAbstractItemView.OnItem)
check("resolve drop on fail anchor", res is not None and res[0] is call_node.otherwise)
check("move top node into call fail", nl.move_node(a1, res[0], res[1]))
check("a1 moved into call.otherwise", [x.id for x in call_node.otherwise] == [a1.id])
check("top list shrunk", [x.id for x in f2.nodes] == [call_node.id, a2.id])

# 再把 a1 从 call.otherwise 拖回顶层（放到 a2 之后）
res_top = nl._resolve_drop(None, QAbstractItemView.OnViewport)
check("move nested node back to top", nl.move_node(a1, res_top[0], res_top[1]))
check("call.otherwise empty again", len(call_node.otherwise) == 0)
check("a1 back at top end", [x.id for x in f2.nodes] == [call_node.id, a2.id, a1.id])

# 3) 跨分支：if.then -> loop.break_body
inner = mk(99)
if_node = Node(type=N_IF, then=[inner])
lp_node = Node(type=N_LOOP)
f3 = FlowFile(name="t3", nodes=[if_node, lp_node])
nl.set_flow(f3)
app.processEvents()

check("move if.then -> loop.break_body", nl.move_node(inner, lp_node.break_body, 0))
check("if.then now empty", len(if_node.then) == 0)
check("loop.break_body has inner", [x.id for x in lp_node.break_body] == [inner.id])

# 4) 防循环嵌套：禁止把父节点拖进自己或后代分支
child_loop = Node(type=N_LOOP)
outer_if = Node(type=N_IF, then=[child_loop])
f4 = FlowFile(name="t4", nodes=[outer_if])
nl.set_flow(f4)
app.processEvents()

check("block drop into own then", not nl.move_node(outer_if, outer_if.then, 0))
check("block drop into descendant loop body", not nl.move_node(outer_if, child_loop.body, 0))
check("block drop into descendant break_body", not nl.move_node(outer_if, child_loop.break_body, 0))
check("outer_if still intact", [x.id for x in f4.nodes] == [outer_if.id])

# 5) _resolve_drop 在容器节点 OnItem 上落入默认分支
res_if = nl._resolve_drop(nl.topLevelItem(0), QAbstractItemView.OnItem)
check("drop OnItem of if -> then", res_if is not None and res_if[0] is outer_if.then)

# 6) FileTree + Workspace.move：拖文件/文件夹换目录 + 自动重写引用
import tempfile
from AutoProject.model.workspace import Workspace, WorkspaceError
from AutoProject.ui.file_tree import FileTree

with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()
    d_comp = ws.new_folder(ws.root, "components")
    d_sub = ws.new_folder(d_comp, "sub")
    d_flows = ws.new_folder(ws.root, "flows")

    f_a = ws.new_flow(d_comp, "A")
    f_main = ws.root / "flows" / "main.flow"
    ws.write_flow(f_main, FlowFile(name="main", nodes=[
        Node(type=N_CALL, ref="components/A.flow")
    ]))

    ft = FileTree()
    ft.set_workspace(ws)
    app.processEvents()
    root_item = ft.topLevelItem(0)
    check("file_tree root not draggable", not bool(root_item.flags() & Qt.ItemIsDragEnabled))
    check("file_tree root accepts drops", bool(root_item.flags() & Qt.ItemIsDropEnabled))
    check("file_tree blocks moving dir into itself", not ft._can_drop(d_comp, d_sub))
    check("file_tree allows moving file to sub", ft._can_drop(f_a, d_sub))
    check("file_tree allows same-dir reorder", ft._can_drop(f_a, d_comp))

    # 同级目录内调换顺序并持久化
    f_b = ws.new_flow(d_comp, "B")
    f_c = ws.new_flow(d_comp, "C")
    # 默认顺序：sub, A.flow, B.flow, C.flow
    check("default order before reorder",
          [e.name for e in ws.tree(d_comp)] == ["sub", "A.flow", "B.flow", "C.flow"])
    check("reorder C before A", ws.reorder(d_comp, "C.flow", 1))
    check("order after reorder C before A",
          [e.name for e in ws.tree(d_comp)] == ["sub", "C.flow", "A.flow", "B.flow"],
          str([e.name for e in ws.tree(d_comp)]))
    # 拖文件夹到末尾（同级文件夹和文件也可自由换序）
    check("reorder sub to end", ws.reorder(d_comp, "sub", 4))
    check("order after reorder sub to end",
          [e.name for e in ws.tree(d_comp)] == ["C.flow", "A.flow", "B.flow", "sub"],
          str([e.name for e in ws.tree(d_comp)]))
    # 重载新 Workspace 实例，顺序仍持久保留
    ws2 = Workspace(root=ws.root)
    check("custom order persisted across reload",
          [e.name for e in ws2.tree(d_comp)] == ["C.flow", "A.flow", "B.flow", "sub"])
    # .order.json 不显示在文件树里
    check(".order.json hidden from tree",
          all(e.name != ".order.json" for e in ws.tree(ws.root)))

    # 移动单个 .flow 文件并重写引用
    moved_a = ws.move(f_a, d_sub)
    check("moved file exists at new path", moved_a.exists() and not f_a.exists())
    main_after = ws.read_flow(f_main)
    check("file move rewrites call ref",
          main_after.nodes[0].ref == "components/sub/A.flow",
          main_after.nodes[0].ref)

    # 移动整个文件夹并重写引用
    moved_sub = ws.move(d_sub, d_flows)
    check("moved folder exists", moved_sub.is_dir() and not d_sub.exists())
    main_after2 = ws.read_flow(f_main)
    check("folder move rewrites call ref",
          main_after2.nodes[0].ref == "flows/sub/A.flow",
          main_after2.nodes[0].ref)

    # 防把文件夹移入自己内部
    blocked = False
    try:
        ws.move(d_flows, moved_sub)
    except WorkspaceError:
        blocked = True
    check("workspace blocks folder into descendant", blocked)

# 7) 从 FileTree 拖出 .flow 到 NodeList / ScreenView 创建引用流节点
from PySide6.QtCore import QPoint, QPointF  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent  # noqa: E402
from AutoProject.ui.file_tree import FileTree, MIME_TYPE as MIME_FLOW_PATH  # noqa: E402
from AutoProject.ui.screen_view import ScreenView  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402

with tempfile.TemporaryDirectory() as td7:
    ws7 = Workspace(root=pathlib.Path(td7))
    ws7.ensure()
    ws7.new_folder(ws7.root, "components")
    ws7.new_folder(ws7.root, "flows")
    f_comp = ws7.root / "components" / "打开游戏.flow"
    ws7.write_flow(f_comp, FlowFile(name="打开游戏"))
    f_host = ws7.root / "flows" / "主流程.flow"
    ws7.write_flow(
        f_host,
        FlowFile(name="主流程", nodes=[Node(type=N_IF, then=[]), mk(5)]),
    )

    ft = FileTree()
    ft.set_workspace(ws7)
    root_it = ft.topLevelItem(0)
    comp_dir_it = root_it.child(0)
    comp_file_it = comp_dir_it.child(0)

    mime_dir = ft.mimeData([comp_dir_it])
    check("folder mime has no flow path", not mime_dir.hasFormat(MIME_FLOW_PATH))

    mime_flow = ft.mimeData([comp_file_it])
    check("flow mime has flow path", mime_flow.hasFormat(MIME_FLOW_PATH))
    check(
        "flow mime encodes file path",
        bytes(mime_flow.data(MIME_FLOW_PATH)).decode("utf-8") == str(f_comp),
    )

    # NodeList 接收外部拖入（插入到 if.then 分支）
    nl7 = NodeList()
    nl7.resize(400, 300)
    host_flow = ws7.read_flow(f_host)
    nl7.flow_path = f_host
    nl7.set_flow(host_flow)
    nl7.show()
    app.processEvents()

    dropped_nl = []
    nl7.flow_dropped.connect(lambda p, lst, idx: dropped_nl.append((p, lst, idx)))
    if_item = nl7.topLevelItem(0)
    then_anchor = if_item.child(0)
    anchor_pos = nl7.visualItemRect(then_anchor).center()

    ev_enter = QDragEnterEvent(QPointF(anchor_pos), Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    nl7.dragEnterEvent(ev_enter)
    check("nodelist accepts flow dragEnter", ev_enter.isAccepted() and ev_enter.dropAction() == Qt.CopyAction)

    ev_move = QDragMoveEvent(QPointF(anchor_pos), Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    nl7.dragMoveEvent(ev_move)
    check("nodelist accepts flow dragMove", ev_move.isAccepted())

    ev_drop = QDropEvent(QPointF(anchor_pos), Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    nl7.dropEvent(ev_drop)
    check("nodelist drop emits flow_dropped", len(dropped_nl) == 1)
    res_then = nl7._resolve_drop(then_anchor, QAbstractItemView.OnItem)
    check(
        "nodelist resolve on then anchor targets if.then",
        res_then is not None and res_then[0] is host_flow.nodes[0].then,
    )

    # NodeList 拦截自引用
    self_item = root_it.child(1).child(0)
    mime_self = ft.mimeData([self_item])
    ev_self = QDragEnterEvent(QPointF(anchor_pos), Qt.CopyAction | Qt.MoveAction, mime_self, Qt.LeftButton, Qt.NoModifier)
    nl7.dragEnterEvent(ev_self)
    check("nodelist blocks self-reference drop", not ev_self.isAccepted())

    # ScreenView 接收拖入与提示状态
    sv = ScreenView()
    sv.resize(300, 200)
    sv.flow_path = f_host
    sv.show()
    app.processEvents()

    dropped_sv = []
    sv.flow_dropped.connect(lambda p: dropped_sv.append(p))
    center_pt = QPointF(150, 100)

    sv_enter = QDragEnterEvent(center_pt, Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    sv.dragEnterEvent(sv_enter)
    check("screenview accepts flow dragEnter", sv_enter.isAccepted() and sv._flow_drag_name == "打开游戏")

    sv_leave = QDragLeaveEvent()
    sv.dragLeaveEvent(sv_leave)
    check("screenview clears overlay on dragLeave", sv._flow_drag_name is None)

    sv_enter2 = QDragEnterEvent(center_pt, Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    sv.dragEnterEvent(sv_enter2)
    sv_drop = QDropEvent(center_pt, Qt.CopyAction | Qt.MoveAction, mime_flow, Qt.LeftButton, Qt.NoModifier)
    sv.dropEvent(sv_drop)
    check("screenview drop emits flow_dropped", dropped_sv == [str(f_comp)] and sv._flow_drag_name is None)

    sv_self = QDragEnterEvent(center_pt, Qt.CopyAction | Qt.MoveAction, mime_self, Qt.LeftButton, Qt.NoModifier)
    sv.dragEnterEvent(sv_self)
    check("screenview blocks self-reference drop", not sv_self.isAccepted())

    # MainWindow 端到端插入验证
    mw = MainWindow()
    mw.set_workspace(ws7.root)
    mw.open_flow(f_host)
    tab = mw.current_tab
    assert tab is not None
    mw._on_drop_flow_at(tab, str(f_comp), tab.nodes.flow.nodes[0].then, 0)
    check(
        "mainwindow drop_at inserts call node in branch",
        len(tab.nodes.flow.nodes[0].then) == 1
        and tab.nodes.flow.nodes[0].then[0].type == N_CALL
        and tab.nodes.flow.nodes[0].then[0].ref == "components/打开游戏.flow"
        and tab.nodes.flow.nodes[0].then[0].fail_on_false is True,
    )
    check(
        "mainwindow drop_at selects inserted node",
        tab.nodes.selected_node() is tab.nodes.flow.nodes[0].then[0],
    )
    mw._on_drop_flow_end(tab, str(f_comp))
    check(
        "mainwindow drop_end appends call node to flow end",
        len(tab.nodes.flow.nodes) == 3
        and tab.nodes.flow.nodes[-1].type == N_CALL
        and tab.nodes.flow.nodes[-1].ref == "components/打开游戏.flow",
    )
    mw.close()

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
