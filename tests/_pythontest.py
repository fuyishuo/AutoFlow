# -*- coding: utf-8 -*-
"""Python 代码块节点（模型 / 引擎执行 / 变量互通 / 流程控制 / AST 扫描 / UI）离屏自检。"""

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
from PySide6.QtWidgets import QApplication, QPlainTextEdit  # noqa: E402

from AutoFlow.core.capture import Frame  # noqa: E402
from AutoFlow.core.engine import Engine, FlowReturn, _Ctx  # noqa: E402
from AutoFlow.core.vars import collect_flow_vars  # noqa: E402
from AutoFlow.model.nodes import (  # noqa: E402
    A_RANDOM_CLICK,
    FlowFile,
    L_TIMES,
    N_ACTION,
    N_LOOP,
    N_PYTHON,
    N_SET,
    Node,
)
from AutoFlow.model.workspace import Workspace  # noqa: E402
from AutoFlow.ui.node_list import NodeList  # noqa: E402
from AutoFlow.ui.props_panel import PropsPanel, _check_python_syntax  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


# ---- 1) 模型序列化 & AST 变量静态扫描 ----
py_node = Node(
    type=N_PYTHON,
    code="import math\nt0 = math.floor(3.7)\ng.total = t0 + 1\n_tmp = 999\n",
)
py_rt = Node.from_dict(py_node.to_dict())
check("N_PYTHON 往返序列化", py_rt.type == N_PYTHON and "math.floor" in py_rt.code)

loc_vars, glob_vars = collect_flow_vars(FlowFile(nodes=[py_rt]))
check("AST 扫描局部变量（跳过 _tmp）", "t0" in loc_vars and "_tmp" not in loc_vars, f"locals={loc_vars}")
check("AST 扫描 g.全局变量", "g.total" in glob_vars, f"globals={glob_vars}")

# ---- 2) 引擎执行：局部变量 / g.全局 / print / 跳过模块与私有变量 ----
with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td) / "ws")
    ws.ensure()
    prints: list[str] = []

    eng = Engine(ws, hook=lambda ev: prints.append(ev.text) if ev.kind == "print" else None)
    eng._grab = lambda _ctx: Frame(image=np.zeros((20, 20, 3), dtype=np.uint8))

    ctx = _Ctx(win=None)
    flow = FlowFile(
        nodes=[
            Node(type=N_SET, var="k", op="=", value=5),
            Node(
                type=N_PYTHON,
                code=(
                    "import math\n"
                    "def helper(v): return v * 2\n"
                    "k = helper(k) + 1\n"
                    "g.score = k * 10\n"
                    "_secret = 123\n"
                    "print('k=', k, 'score=', g.score)\n"
                ),
            ),
        ]
    )
    eng._run_nodes(flow.nodes, ctx, 0)
    check("局部变量直接读写并写回", ctx.variables.get("k") == 11, f"k={ctx.variables.get('k')}")
    check("全局变量 g.score 写入成功", ctx.globals.get("score") == 110)
    check("模块/函数/私有变量不污染 ctx.variables",
          "math" not in ctx.variables and "helper" not in ctx.variables and "_secret" not in ctx.variables)
    check("print() 重定向到运行输出", any("k= 11 score= 110" in s for s in prints), f"prints={prints}")

    # ---- 3) 流程控制：break_loop / return_flow / fail + on_fail=skip ----
    ctx2 = _Ctx(win=None)
    loop_flow = FlowFile(
        nodes=[
            Node(
                type=N_LOOP,
                loop_mode=L_TIMES,
                times=10,
                body=[
                    Node(
                        type=N_PYTHON,
                        code="stopped_at = _i\nif _i == 3:\n    break_loop(1)\n",
                    )
                ],
            )
        ]
    )
    eng._run_nodes(loop_flow.nodes, ctx2, 0)
    check("break_loop(1) 提前跳出循环", ctx2.variables.get("stopped_at") == 3)

    ctx3 = _Ctx(win=None)
    ret_flow = FlowFile(nodes=[Node(type=N_PYTHON, code="return_flow(False)")])
    got_ret = None
    try:
        eng._run_nodes(ret_flow.nodes, ctx3, 0)
    except FlowReturn as fr:
        got_ret = fr.ok
    check("return_flow(False) 抛出 FlowReturn(False)", got_ret is False)

    ctx4 = _Ctx(win=None)
    skip_flow = FlowFile(
        nodes=[
            Node(type=N_PYTHON, code="fail('故意失败')", on_fail="skip"),
            Node(type=N_SET, var="after_skip", op="=", value=1),
        ]
    )
    eng._run_nodes(skip_flow.nodes, ctx4, 0)
    check("fail() 走 on_fail=skip 继续执行后续节点", ctx4.variables.get("after_skip") == 1.0)

# ---- 4) UI：NodeList 标签 & PropsPanel 代码框与实时语法检查 ----
nl = NodeList()
nl.set_flow(FlowFile(nodes=[py_rt]))
check("NodeList 显示 Python 首行摘要", NodeList.label(py_rt).startswith("🐍 Python：import math"))

pp = PropsPanel()
pp.show_node(py_rt)
edits = pp.findChildren(QPlainTextEdit)
check("PropsPanel 渲染多行 Python 代码框", len(edits) == 1)
edits[0].setPlainText("x = 42\n")
check("修改代码框同步写回 Node.code", py_rt.code == "x = 42\n")

ok_syn, _ = _check_python_syntax("x = 1 + 2")
bad_syn, bad_msg = _check_python_syntax("if True\n    pass")
check("语法检查通过合法代码", ok_syn)
check("语法检查捕获语法错误", (not bad_syn) and ("第 1 行" in bad_msg), bad_msg)

# ---- 5) 随机点击节点（固定点列表 + 表达式列表 + 序列化） ----
rc = Node(type=N_ACTION, action=A_RANDOM_CLICK, points=[[10, 20], [30, 40]], jitter=2)
rc2 = Node.from_dict(rc.to_dict())
check("A_RANDOM_CLICK 往返序列化", rc2.action == A_RANDOM_CLICK and rc2.points == [[10, 20], [30, 40]] and rc2.jitter == 2)
check("NodeList 显示随机点击摘要", NodeList.label(rc2) == "🎲 随机点击（2 个位置）")

with tempfile.TemporaryDirectory() as td2:
    ws2 = Workspace(root=pathlib.Path(td2) / "ws")
    ws2.ensure()
    eng2 = Engine(ws2)
    eng2._grab = lambda _ctx: Frame(image=np.zeros((100, 100, 3), dtype=np.uint8))
    clicked: list[tuple[int, int]] = []
    import AutoFlow.core.engine as eng_mod
    orig_click = eng_mod.control.click
    eng_mod.control.click = lambda _f, x, y, duration=0.1: clicked.append((x, y))
    try:
        ctx_r = _Ctx(win=None)
        eng2._run_nodes([rc2], ctx_r, 0)
        check("随机点击命中固定候选点（含抖动范围）",
              len(clicked) == 1 and any(abs(clicked[0][0] - px) <= 2 and abs(clicked[0][1] - py) <= 2 for px, py in rc2.points),
              f"clicked={clicked}")

        clicked.clear()
        rc_expr = Node(type=N_ACTION, action=A_RANDOM_CLICK, point_expr="pts")
        ctx_r2 = _Ctx(win=None, variables={"pts": [(50, 60), (70, 80)]})
        eng2._run_nodes([rc_expr], ctx_r2, 0)
        check("随机点击命中变量列表候选点", clicked in ([(50, 60)], [(70, 80)]), f"clicked={clicked}")
    finally:
        eng_mod.control.click = orig_click

ok_all = True
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" ({detail})" if detail else ""))
    if not ok:
        ok_all = False

sys.exit(0 if ok_all else 1)
