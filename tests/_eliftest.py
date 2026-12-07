# -*- coding: utf-8 -*-
"""if/elif/else 分支 + 编辑区字号缩放（Ctrl+滚轮 / 全局同步 / 持久化）离屏自检。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoFlow.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoFlow.core.capture import Frame  # noqa: E402
from AutoFlow.core.engine import Engine  # noqa: E402
from AutoFlow.model.nodes import (  # noqa: E402
    C_VAR,
    CondItem,
    Condition,
    FlowFile,
    IfBranch,
    N_IF,
    N_SET,
    Node,
)
from AutoFlow.model.workspace import Workspace  # noqa: E402
from AutoFlow.ui.main_window import MainWindow  # noqa: E402
from AutoFlow.ui.settings import WindowProfileStore  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


def var_cond(var: str, op: str, val: float) -> Condition:
    return Condition(items=[CondItem(name="项1", kind=C_VAR, var=var, op=op, value=val)], expr="")


# ---- 1) 模型序列化/反序列化 & 旧格式兼容 ----
n_if = Node(
    type=N_IF,
    cond=var_cond("x", "==", 1),
    then=[Node(type=N_SET, var="out", op="=", value=10)],
    elifs=[
        IfBranch(cond=var_cond("x", "==", 2), body=[Node(type=N_SET, var="out", op="=", value=20)], note="分支2"),
        IfBranch(cond=var_cond("x", "==", 3), body=[Node(type=N_SET, var="out", op="=", value=30)], note="分支3"),
    ],
    otherwise=[Node(type=N_SET, var="out", op="=", value=99)],
)
d = n_if.to_dict()
n_if2 = Node.from_dict(d)
check("elifs 往返序列化长度正确", len(n_if2.elifs) == 2)
check("elifs 备注保留", n_if2.elifs[0].note == "分支2" and n_if2.elifs[1].note == "分支3")

old_d = dict(d)
old_d.pop("elifs", None)
n_old = Node.from_dict(old_d)
check("旧格式无 elifs 兼容为空列表", n_old.elifs == [])

# ---- 2) 引擎 _do_if 按顺序求值 then / elif 1 / elif 2 / else ----
with tempfile.TemporaryDirectory() as td:
    td_path = pathlib.Path(td)
    ws = Workspace(root=td_path / "ws")
    ws.ensure()

    class _DummyGrabber:
        def grab(self, origin=None):
            return Frame(image=np.zeros((20, 20, 3), dtype=np.uint8))

        def close(self):
            pass

    def run_for_x(x_val: float) -> float:
        flow = FlowFile(
            nodes=[
                Node(type=N_SET, var="x", op="=", value=x_val),
                Node.from_dict(n_if.to_dict()),
            ]
        )
        eng = Engine(ws, window_title="", grabber_factory=_DummyGrabber)
        captured: dict = {}
        eng.run_sync(flow, on_event=lambda ev: None, out_vars=captured)
        return float(captured.get("out", -1))

    # 直接验证 engine._do_if 逻辑
    def eval_branch(x_val: float) -> float:
        flow = FlowFile(
            nodes=[
                Node(type=N_SET, var="x", op="=", value=x_val),
                Node.from_dict(n_if.to_dict()),
            ]
        )
        fp = ws.new_flow(ws.root, f"case_{int(x_val)}")
        ws.write_flow(fp, flow)
        eng = Engine(ws)
        eng._grab = lambda _ctx: Frame(image=np.zeros((20, 20, 3), dtype=np.uint8))
        from AutoFlow.core.engine import _Ctx
        ctx = _Ctx(win=None)
        eng._run_nodes(flow.nodes, ctx, 0)
        return float(ctx.variables.get("out", -1))

    check("x=1 命中 then", eval_branch(1) == 10.0)
    check("x=2 命中 elif 1", eval_branch(2) == 20.0)
    check("x=3 命中 elif 2", eval_branch(3) == 30.0)
    check("x=9 命中 else", eval_branch(9) == 99.0)

    # ---- 3) UI：NodeList elif 选择/重排 + 字号缩放全局同步与持久化 ----
    ini_path = td_path / "ui.ini"

    def make_store() -> WindowProfileStore:
        return WindowProfileStore(settings=QSettings(str(ini_path), QSettings.IniFormat))

    f1 = ws.new_flow(ws.root, "f1")
    f2 = ws.new_flow(ws.root, "f2")
    ws.write_flow(f1, FlowFile(nodes=[Node.from_dict(n_if.to_dict())]))
    ws.write_flow(f2, FlowFile(nodes=[Node(type=N_SET, var="a", op="=", value=1)]))

    w1 = MainWindow(dpi_mode="offscreen", store=make_store())
    w1.set_workspace(ws.root)
    w1.open_flow(f1)
    w1.open_flow(f2)
    app.processEvents()

    tab1 = w1.tabs.widget(0)
    tab2 = w1.tabs.widget(1)
    if_nd = tab1.nodes.flow.nodes[0]
    check("UI 渲染 elif 节点并可精确选中", tab1.nodes.select_if_elif(if_nd.id, 1))
    check("选中 elif 1 同步 _ap2_cur_elif", getattr(if_nd, "_ap2_cur_elif", -1) == 1)
    check("move_if_elif 交换顺序成功", tab1.nodes.move_if_elif(if_nd, 0, 2))
    check("交换后原分支3排到第0位", if_nd.elifs[0].note == "分支3")

    tab1.nodes.set_font_size(18, emit=True)
    app.processEvents()
    check("字号变化同步到其他标签页", tab2.nodes.font_size() == 18)
    check("字号持久化到 QSettings", make_store().editor_font_size() == 18)

    # 全局界面缩放（Alt+Shift++ / -），不能影响编辑区字号
    w1.zoom_ui(2)
    w1.zoom_ui(-1)
    app.processEvents()
    check("全局界面字号缩放生效", w1.ui_font_size() == 13)
    check("全局界面缩放不影响编辑区字号", tab1.nodes.font_size() == 18 and tab2.nodes.font_size() == 18)
    check("全局界面字号持久化", make_store().ui_font_size() == 13)
    w1.close()

    w2 = MainWindow(dpi_mode="offscreen", store=make_store())
    w2.set_workspace(ws.root)
    w2.open_flow(f1)
    app.processEvents()
    check("重启后恢复保存的编辑区字号", w2.tabs.widget(0).nodes.font_size() == 18)
    check("重启后恢复保存的全局界面字号", w2.ui_font_size() == 13)
    w2.close()

ok_all = True
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" ({detail})" if detail else ""))
    if not ok:
        ok_all = False

sys.exit(0 if ok_all else 1)
