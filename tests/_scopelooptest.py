# -*- coding: utf-8 -*-
"""局部变量作用域（按 .flow 隔离 + g. 全局）与循环自动变量（_i / _n / 自定义名）回归测试。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from AutoProject.core.capture import Frame  # noqa: E402
from AutoProject.core.engine import Engine, Event, _Ctx  # noqa: E402
from AutoProject.core.format_msg import format_fstring  # noqa: E402
from AutoProject.model.nodes import (  # noqa: E402
    C_COLOR,
    C_VAR,
    L_TIMES,
    L_UNTIL,
    N_BREAK,
    N_CALL,
    N_CHECK,
    N_IF,
    N_LOOP,
    N_PRINT,
    N_SET,
    CheckCase,
    CondItem,
    Condition,
    FlowFile,
    Node,
    Sample,
)
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.node_list import NodeList  # noqa: E402
from AutoProject.ui.props_panel import PropsPanel  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


def run_flow_nodes(ws: Workspace, nodes: list[Node], fake_frame: Frame | None = None) -> tuple[list[str], _Ctx]:
    prints: list[str] = []

    def hook(ev: Event) -> None:
        if ev.kind == "print":
            prints.append(ev.text)

    eng = Engine(ws, hook=hook)
    if fake_frame is not None:
        eng._grab = lambda _ctx: fake_frame  # type: ignore[method-assign]
    ctx = _Ctx(win=None, title="None")
    eng._run_nodes(nodes, ctx, depth=0)
    return prints, ctx


# ---------------- 1) format_fstring 支持 g. 全局变量 ----------------
print("== 1) format_fstring g. 全局变量与安全限制 ==")
check(
    "局部与 g. 全局同框求值",
    format_fstring("L={x} G={g.x} sum={x + g.x}", {"x": 2}, {"x": 10}) == "L=2 G=10 sum=12",
)
check(
    "未定义全局变量友好提示",
    format_fstring("{g.missing}", {}, {}) == "<未定义: g.missing>",
)
check(
    "禁止非 g 对象属性访问",
    "<错误:" in format_fstring("{x.__class__}", {"x": 1}, {}),
)

# ---------------- 2) 按 .flow 调用帧隔离 + g. 跨流共享 + _hit 隔离 ----------------
print("\n== 2) 局部变量隔离与 g. 全局共享 ==")
with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    # 准备一帧纯白图，便于 check 命中产生坐标
    img = np.full((100, 100, 3), 255, dtype=np.uint8)
    frame = Frame(image=img)

    # 子流：尝试读父流局部 x（应未定义），修改局部 x=99，累加 g.total+=1，命中 (12, 34)
    child_flow = FlowFile(
        name="child",
        nodes=[
            Node(type=N_PRINT, message="child_before_x={x} g_total={g.total:.0f}"),
            Node(type=N_SET, var="x", op="=", value=99),
            Node(type=N_SET, var="g.total", op="+=", value=1),
            Node(
                type=N_CHECK,
                timeout=0.5,
                interval=0.05,
                cases=[
                    CheckCase(
                        name="白点",
                        cond=Condition(
                            items=[CondItem(name="项1", kind=C_COLOR, samples=[Sample(12, 34, (255, 255, 255))], tol=5)]
                        ),
                        expect=True,
                    )
                ],
            ),
            Node(type=N_PRINT, message="child_after_x={x:.0f} child_hit=({int(_hit_x)},{int(_hit_y)})"),
        ],
    )
    ws.write_flow(ws.root / "child.flow", child_flow)

    parent_nodes = [
        Node(type=N_SET, var="x", op="=", value=10),
        Node(type=N_SET, var="g.total", op="=", value=5),
        # 父流先命中 (50, 60)
        Node(
            type=N_CHECK,
            timeout=0.5,
            interval=0.05,
            cases=[
                CheckCase(
                    name="父白点",
                    cond=Condition(
                        items=[CondItem(name="项1", kind=C_COLOR, samples=[Sample(50, 60, (255, 255, 255))], tol=5)]
                    ),
                    expect=True,
                )
            ],
        ),
        Node(type=N_CALL, ref="child.flow", result_var="g.call_ok"),
        Node(
            type=N_IF,
            cond=Condition(items=[CondItem(name="项1", kind=C_VAR, var="g.total", op="==", value=6)]),
            then=[Node(type=N_PRINT, message="cond_g_ok")],
        ),
        Node(
            type=N_PRINT,
            message="parent_after_x={x:.0f} g_total={g.total:.0f} g_ok={g.call_ok:.0f} parent_hit=({int(_hit_x)},{int(_hit_y)})",
        ),
    ]

    prints, ctx = run_flow_nodes(ws, parent_nodes, fake_frame=frame)
    check(
        "子流看不到父流局部变量 x",
        len(prints) >= 1 and prints[0] == "child_before_x=<未定义: x> g_total=5",
        str(prints),
    )
    check(
        "子流内局部与命中坐标正常",
        len(prints) >= 2 and prints[1] == "child_after_x=99 child_hit=(12,34)",
        str(prints),
    )
    check(
        "条件判断支持 g. 全局变量",
        "cond_g_ok" in prints,
        str(prints),
    )
    check(
        "返回父流后父流局部变量 x 与 _hit_x/_hit_y 未被子流覆盖，g. 全局已更新",
        prints[-1] == "parent_after_x=10 g_total=6 g_ok=1 parent_hit=(50,60)",
        str(prints),
    )
    check(
        "父流 last_hit_point 未被子流覆盖",
        ctx.last_hit_point == (50, 60),
        str(ctx.last_hit_point),
    )

    # ---------------- 3) 循环自动变量 _i / _n 与自定义 iter_var ----------------
    print("\n== 3) 循环自动变量（times / 嵌套 / 出口 / 循环后保留） ==")
    nested_nodes = [
        Node(
            type=N_LOOP,
            loop_mode=L_TIMES,
            times=2,
            iter_var="round",
            body=[
                Node(
                    type=N_LOOP,
                    loop_mode=L_TIMES,
                    times=3,
                    iter_var="step",
                    body=[
                        Node(type=N_PRINT, message="R{round}-S{step} ({_i}/{_n})"),
                        Node(
                            type=N_IF,
                            cond=Condition(
                                items=[
                                    CondItem(name="项1", kind=C_VAR, var="round", op="==", value=2),
                                    CondItem(name="项2", kind=C_VAR, var="_i", op="==", value=2),
                                ]
                            ),
                            then=[Node(type=N_BREAK, levels=1)],
                        ),
                    ],
                    max_body=[Node(type=N_PRINT, message="inner_max:{_i}/{_n} step={step}")],
                    break_body=[Node(type=N_PRINT, message="inner_break:{_i}/{_n} step={step}")],
                ),
                Node(type=N_PRINT, message="after_inner:{_i}/{_n} round={round} step={step}"),
            ],
            max_body=[Node(type=N_PRINT, message="outer_max:{_i}/{_n} round={round}")],
        ),
        Node(type=N_PRINT, message="after_outer:_i={_i} _n={_n} round={round}"),
    ]

    prints2, _ = run_flow_nodes(ws, nested_nodes, fake_frame=frame)
    expected = [
        "R1-S1 (1/3)",
        "R1-S2 (2/3)",
        "R1-S3 (3/3)",
        "inner_max:3/3 step=3",
        "after_inner:1/2 round=1 step=3",
        "R2-S1 (1/3)",
        "R2-S2 (2/3)",
        "inner_break:2/3 step=2",
        "after_inner:2/2 round=2 step=2",
        "outer_max:2/2 round=2",
        "after_outer:_i=<未定义: _i> _n=<未定义: _n> round=2",
    ]
    check("嵌套循环 _i/_n 恢复、出口可见、自定义变量循环后保留", prints2 == expected, f"\ngot: {prints2}\nexp: {expected}")

    # ---------------- 4) until 模式 _i / _n ----------------
    print("\n== 4) until 模式循环变量 ==")
    until_nodes = [
        Node(
            type=N_LOOP,
            loop_mode=L_UNTIL,
            max_loops=5,
            iter_var="k",
            until=Condition(items=[CondItem(name="项1", kind=C_VAR, var="_i", op=">=", value=2)]),
            body=[Node(type=N_PRINT, message="until:{_i}/{_n} k={k}")],
        ),
        Node(type=N_PRINT, message="after_until:k={k} _i={_i}"),
    ]
    prints3, _ = run_flow_nodes(ws, until_nodes, fake_frame=frame)
    check(
        "until 模式 _i/_n 计数与条件判断正确",
        prints3 == ["until:1/5 k=1", "until:2/5 k=2", "after_until:k=2 _i=<未定义: _i>"],
        str(prints3),
    )

# ---------------- 5) 序列化往返 + UI PropsPanel & NodeList ----------------
print("\n== 5) 序列化与 UI ==")
ln = Node(type=N_LOOP, loop_mode=L_TIMES, times=10, iter_var="round")
ln2 = Node.from_dict(ln.to_dict())
check("Node.iter_var 序列化往返", ln2.iter_var == "round")
check("NodeList.label 显示自定义循环变量名", "[round]" in NodeList.label(ln2), NodeList.label(ln2))

props = PropsPanel()
props.show_node(ln2)
ed = props.findChild(QLineEdit, "loop_iter_var_edit")
check("PropsPanel 渲染循环变量名输入框", ed is not None and ed.text() == "round")
if ed is not None:
    ed.setText("idx")
    ed.editingFinished.emit()
check("PropsPanel 编辑循环变量名写回模型", ln2.iter_var == "idx", ln2.iter_var)

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
