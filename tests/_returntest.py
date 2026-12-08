# -*- coding: utf-8 -*-
"""子流返回 成功/失败 + on_fail=return_false 自检（offscreen）。

运行：.venv\\Scripts\\python.exe _returntest.py
"""
import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoFlow.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoFlow.core.engine import Engine, FlowReturn, RunError, StepFailed, _Ctx  # noqa: E402
from AutoFlow.model.nodes import (  # noqa: E402
    FlowFile,
    N_ACTION,
    N_CALL,
    N_LOOP,
    N_PYTHON,
    N_RETURN,
    N_SET,
    Node,
)
from AutoFlow.model.workspace import Workspace  # noqa: E402
from AutoFlow.ui.node_list import ROLE_ANCHOR, NodeList  # noqa: E402
from AutoFlow.ui.props_panel import PropsPanel  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    # 子流 1：显式返回成功，后面的 set 不应执行（用 g.step 供父流观测执行轨迹）
    ws.write_flow(ws.root / "sub_ok.flow", FlowFile(name="sub_ok", nodes=[
        Node(type=N_SET, var="g.step", op="=", value=1),
        Node(type=N_RETURN, return_ok=True),
        Node(type=N_SET, var="g.step", op="=", value=999),
    ]))

    # 子流 2：显式返回失败，后面的 set 不应执行
    ws.write_flow(ws.root / "sub_fail.flow", FlowFile(name="sub_fail", nodes=[
        Node(type=N_SET, var="g.step", op="=", value=2),
        Node(type=N_RETURN, return_ok=False),
        Node(type=N_SET, var="g.step", op="=", value=999),
    ]))

    # 子流 3：无 return 节点，默认返回成功
    ws.write_flow(ws.root / "sub_default.flow", FlowFile(name="sub_default", nodes=[
        Node(type=N_SET, var="g.step", op="=", value=3),
    ]))

    # 子流 4：业务失败（Python 主动 fail）+ on_fail="return_false" -> 转为返回失败
    ws.write_flow(ws.root / "sub_err_to_fail.flow", FlowFile(name="sub_err_to_fail", nodes=[
        Node(type=N_PYTHON, code="fail('界面未就绪')", note="检查状态", on_fail="return_false"),
        Node(type=N_SET, var="g.step", op="=", value=999),
    ]))

    eng = Engine(ws)

    # 1) 调用 sub_ok：走 then，写入 result_var=1.0，未执行 return 后的节点
    ctx = _Ctx(win=None)
    eng._run_nodes([
        Node(
            type=N_CALL,
            ref="sub_ok.flow",
            result_var="r1",
            then=[Node(type=N_SET, var="branch", op="=", value=10)],
            otherwise=[Node(type=N_SET, var="branch", op="=", value=20)],
        )
    ], ctx, 0)
    check("sub_ok stops at return", ctx.globals.get("step") == 1.0)
    check("sub_ok result_var=1", ctx.variables.get("r1") == 1.0)
    check("sub_ok runs then branch", ctx.variables.get("branch") == 10.0)

    # 2) 调用 sub_fail：走 otherwise，写入 result_var=0.0
    ctx = _Ctx(win=None)
    eng._run_nodes([
        Node(
            type=N_CALL,
            ref="sub_fail.flow",
            result_var="r2",
            then=[Node(type=N_SET, var="branch", op="=", value=10)],
            otherwise=[Node(type=N_SET, var="branch", op="=", value=20)],
        )
    ], ctx, 0)
    check("sub_fail stops at return", ctx.globals.get("step") == 2.0)
    check("sub_fail result_var=0", ctx.variables.get("r2") == 0.0)
    check("sub_fail runs otherwise branch", ctx.variables.get("branch") == 20.0)

    # 3) 调用 sub_default：默认成功
    ctx = _Ctx(win=None)
    eng._run_nodes([
        Node(
            type=N_CALL,
            ref="sub_default.flow",
            result_var="r3",
            then=[Node(type=N_SET, var="branch", op="=", value=11)],
        )
    ], ctx, 0)
    check("sub_default returns True", ctx.variables.get("r3") == 1.0)
    check("sub_default runs then", ctx.variables.get("branch") == 11.0)

    # 4) on_fail="return_false" 把节点报错转成子流返回失败
    ctx = _Ctx(win=None)
    eng._run_nodes([
        Node(
            type=N_CALL,
            ref="sub_err_to_fail.flow",
            result_var="r4",
            otherwise=[Node(type=N_SET, var="caught", op="=", value=1)],
        )
    ], ctx, 0)
    check("on_fail=return_false returns False", ctx.variables.get("r4") == 0.0)
    check("on_fail=return_false runs otherwise", ctx.variables.get("caught") == 1.0)
    check("on_fail=return_false skips rest of subflow", "step" not in ctx.globals)

    # 5) fail_on_false=True + on_fail="stop" -> 抛 StepFailed
    ctx = _Ctx(win=None)
    raised = False
    try:
        eng._run_nodes([
            Node(type=N_CALL, ref="sub_fail.flow", fail_on_false=True, on_fail="stop")
        ], ctx, 0)
    except StepFailed:
        raised = True
    check("fail_on_false + stop raises StepFailed", raised)

    # 6) fail_on_false=True + on_fail="return_false" -> 向上级联返回失败
    ctx = _Ctx(win=None)
    cascaded = None
    try:
        eng._run_nodes([
            Node(type=N_CALL, ref="sub_fail.flow", fail_on_false=True, on_fail="return_false")
        ], ctx, 0)
    except FlowReturn as r:
        cascaded = r.ok
    check("fail_on_false + return_false cascades False", cascaded is False)

    # 7) 序列化往返
    orig = FlowFile(name="ser", nodes=[
        Node(
            type=N_CALL,
            ref="sub_fail.flow",
            result_var="ok",
            fail_on_false=True,
            on_fail="return_false",
            then=[Node(type=N_RETURN, return_ok=True)],
            otherwise=[Node(type=N_RETURN, return_ok=False)],
        )
    ])
    p = ws.root / "ser.flow"
    ws.write_flow(p, orig)
    reloaded = ws.read_flow(p)
    c = reloaded.nodes[0]
    check("roundtrip call fields",
          c.ref == "sub_fail.flow" and c.result_var == "ok"
          and c.fail_on_false is True and c.on_fail == "return_false")
    check("roundtrip call branches & return_ok",
          len(c.then) == 1 and c.then[0].type == N_RETURN and c.then[0].return_ok is True
          and len(c.otherwise) == 1 and c.otherwise[0].type == N_RETURN and c.otherwise[0].return_ok is False)

    # 8) UI: NodeList 显示 call 的 成功/失败 锚点 & return 标签
    nl = NodeList()
    nl.set_flow(reloaded)
    nl.show()
    app.processEvents()
    call_item = nl.topLevelItem(0)
    check("call has 2 branch anchors", call_item.childCount() == 2)
    ok_head, fail_head = call_item.child(0), call_item.child(1)
    check("call ok anchor", ok_head.data(0, ROLE_ANCHOR) is not None and nl._anchors[id(ok_head)] is c.then)
    check("call fail anchor", fail_head.data(0, ROLE_ANCHOR) is not None and nl._anchors[id(fail_head)] is c.otherwise)
    check("return_ok label", "返回成功" in NodeList.label(c.then[0]))
    check("return_fail label", "返回失败" in NodeList.label(c.otherwise[0]))

    # 9) UI: PropsPanel 渲染 N_RETURN 与 N_CALL 不报错
    pp = PropsPanel()
    pp.show_node(c)
    pp.show_node(c.otherwise[0])
    app.processEvents()
    check("PropsPanel renders call & return", True)

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
