# -*- coding: utf-8 -*-
"""内置可选变量 + Python 类型（列表/元组/存取元素/foreach/坐标表达式）自检（offscreen）。

运行：.venv\\Scripts\\python.exe tests\\_vartypetest.py
"""
import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.core import control  # noqa: E402
from AutoProject.core.capture import Frame  # noqa: E402
from AutoProject.core.engine import Engine, RunError, _Ctx  # noqa: E402
from AutoProject.core.format_msg import format_fstring  # noqa: E402
from AutoProject.core.recognize.evaluator import Evaluator  # noqa: E402
from AutoProject.core.vars import (  # noqa: E402
    BUILTIN_NAMES,
    build_builtin_env,
    eval_expr,
    exec_set_op,
    merge_eval_env,
)
from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    C_VAR,
    CondItem,
    Condition,
    FlowFile,
    L_FOREACH,
    N_ACTION,
    N_IF,
    N_LOOP,
    N_PRINT,
    N_READ,
    N_SET,
    Node,
)
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.props_panel import _VarPickerRow  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


# ---------------- 1) 内置变量环境构建（窗口相对鼠标坐标 / 命中 / 尺寸 / 时间） ----------------
fake_img = np.zeros((600, 400, 3), dtype=np.uint8)
fake_frame = Frame(image=fake_img, left=0, top=0, origin_x=100, origin_y=50)
b_env = build_builtin_env(
    frame=fake_frame,
    last_hit_point=(120, 230),
    mouse_screen_pos=(250, 180),
)
check("builtin _mouse relative to window origin", b_env["_mouse"] == (150, 130), str(b_env["_mouse"]))
check("builtin _mouse_x / _mouse_y", b_env["_mouse_x"] == 150 and b_env["_mouse_y"] == 130)
check("builtin _screen_mouse absolute", b_env["_screen_mouse"] == (250, 180))
check("builtin _hit tuple & x/y", b_env["_hit"] == (120, 230) and b_env["_hit_x"] == 120 and b_env["_hit_y"] == 230)
check("builtin _win_size", b_env["_win_size"] == (400, 600) and b_env["_win_w"] == 400 and b_env["_win_h"] == 600)
check("builtin now & _ts present", isinstance(b_env["now"], str) and isinstance(b_env["_ts"], float))

# ---------------- 2) Python 类型、列表、元组、下标切片求值 ----------------
loc = {"pts": [(10, 20), (30, 40), (50, 60)], "tags": ["a", "vip"], "idx": 1}
glob = {"cfg": (100, 200)}
env = merge_eval_env(loc, b_env)
check("eval list index", eval_expr("pts[0]", env, glob) == (10, 20))
check("eval negative index", eval_expr("pts[-1][1]", env, glob) == 60)
check("eval dynamic index", eval_expr("pts[idx]", env, glob) == (30, 40))
check("eval slice", eval_expr("pts[0:2]", env, glob) == [(10, 20), (30, 40)])
check("eval builtin mouse index", eval_expr("_mouse[0] + 10", env, glob) == 160)
check("eval global tuple", eval_expr("g.cfg[1]", env, glob) == 200)
check("eval len & tuple/list conv", eval_expr("len(pts)", env, glob) == 3 and eval_expr("tuple(tags)", env, glob) == ("a", "vip"))

# ---------------- 3) 存元素、解包赋值、append / pop / remove、只读保护 ----------------
lv: dict = {}
gv: dict = {}
exec_set_op("pts", "append", (10, 20), lv, gv, b_env)
exec_set_op("pts", "append", (30, 40), lv, gv, b_env)
check("append auto-inits list and appends tuples", lv["pts"] == [(10, 20), (30, 40)], str(lv.get("pts")))

exec_set_op("pts[0]", "=", (99, 88), lv, gv, b_env)
check("subscript write modifies list element", lv["pts"][0] == (99, 88))

exec_set_op("x, y", "=", lv["pts"][0], lv, gv, b_env)
check("tuple unpacking assignment", lv["x"] == 99 and lv["y"] == 88)

exec_set_op("nums", "=", [1, 2, 3], lv, gv, b_env)
exec_set_op("nums[1]", "+=", 10, lv, gv, b_env)
check("subscript += modifies element", lv["nums"] == [1, 12, 3])

exec_set_op("nums", "pop", None, lv, gv, b_env)
check("pop default removes last", lv["nums"] == [1, 12])

exec_set_op("nums", "remove", 1, lv, gv, b_env)
check("remove deletes matching value", lv["nums"] == [12])

# 元组不可修改元素报错
exec_set_op("tup", "=", (1, 2), lv, gv, b_env)
tup_err = False
try:
    exec_set_op("tup[0]", "=", 9, lv, gv, b_env)
except ValueError:
    tup_err = True
check("tuple element mutation raises clear ValueError", tup_err)

# 内置变量只读保护
ro_err = False
try:
    exec_set_op("_mouse", "=", (0, 0), lv, gv, b_env)
except ValueError:
    ro_err = True
check("builtin _mouse write blocked", ro_err)

# ---------------- 4) Evaluator 比较变量（元组/列表/字符串/in/not in） ----------------
with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()
    ev = Evaluator(ws.assets_dir)

    c_tuple = CondItem(name="项1", kind=C_VAR, var="_mouse", op="==", value_expr="(150, 130)")
    check("evaluator tuple ==", ev.evaluate_item(c_tuple, fake_frame, loc, glob, builtin_env=b_env).ok)

    c_in = CondItem(name="项2", kind=C_VAR, var="'vip'", op="in", value_expr="tags")
    check("evaluator in list", ev.evaluate_item(c_in, fake_frame, loc, glob, builtin_env=b_env).ok)

    c_not_in = CondItem(name="项3", kind=C_VAR, var="999", op="not in", value_expr="[1, 2, 3]")
    check("evaluator not in list", ev.evaluate_item(c_not_in, fake_frame, loc, glob, builtin_env=b_env).ok)

    c_sub = CondItem(name="项4", kind=C_VAR, var="pts[1][0]", op=">=", value_expr="30")
    check("evaluator subscript >= expr", ev.evaluate_item(c_sub, fake_frame, loc, glob, builtin_env=b_env).ok)

    # ---------------- 5) Engine 端到端：foreach 遍历元组坐标列表 + point_expr 点击 + 打印 ----------------
    clicked_coords: list[tuple[int, int]] = []
    orig_click = control.click
    orig_grab = Engine._grab
    try:
        control.click = lambda frm, x, y, duration=0.1: clicked_coords.append((x, y))
        Engine._grab = lambda self_eng, ctx_arg: fake_frame

        printed: list[str] = []
        eng = Engine(ws, hook=lambda e: printed.append(e.text) if e.kind == "print" else None)
        ctx = _Ctx(win=None)

        flow_nodes = [
            Node(type=N_SET, var="pts", op="=", value_expr="[(10, 20), (30, 40)]"),
            Node(type=N_SET, var="pts", op="append", value_expr="(50, 60)"),
            Node(
                type=N_LOOP,
                loop_mode=L_FOREACH,
                iterable_expr="pts",
                iter_var="pt",
                body=[
                    Node(type=N_ACTION, action=A_CLICK, point_expr="pt", offset=[1, -1]),
                    Node(type=N_PRINT, message="{_i}/{_n}:{pt}"),
                ],
            ),
        ]
        eng._run_nodes(flow_nodes, ctx, depth=0)
    finally:
        control.click = orig_click
        Engine._grab = orig_grab

    check(
        "foreach + point_expr + offset clicks all tuple coords",
        clicked_coords == [(11, 19), (31, 39), (51, 59)],
        str(clicked_coords),
    )
    check(
        "foreach print formats tuple & _i/_n",
        printed == ["1/3:(10, 20)", "2/3:(30, 40)", "3/3:(50, 60)"],
        str(printed),
    )

    # 序列化往返验证
    rt_flow = FlowFile(name="rt", nodes=flow_nodes, vars_init={"init_pts": [(1, 2)]})
    rt_loaded = FlowFile.from_dict(rt_flow.to_dict())
    check("roundtrip vars_init list", rt_loaded.vars_init == {"init_pts": [(1, 2)]})
    check("roundtrip set value_expr", rt_loaded.nodes[0].value_expr == "[(10, 20), (30, 40)]")
    check(
        "roundtrip foreach & point_expr",
        rt_loaded.nodes[2].loop_mode == L_FOREACH
        and rt_loaded.nodes[2].iterable_expr == "pts"
        and rt_loaded.nodes[2].body[0].point_expr == "pt"
        and rt_loaded.nodes[2].body[0].offset == [1, -1],
    )

    # ---------------- 6) UI 候选变量菜单验证（局部 + 全局 + 内置变量如 _mouse + 只读保护） ----------------
    f_other = ws.root / "other.flow"
    ws.write_flow(f_other, FlowFile(name="other", nodes=[Node(type=N_SET, var="g.global_flag", op="=", value_expr="True")]))
    f_cur = ws.root / "cur.flow"
    if_nd = Node(
        type=N_IF,
        cond=Condition(items=[CondItem(name="项1", kind=C_VAR, var="", op="==", value_expr="0")]),
    )
    read_nd = Node(type=N_READ, var="")
    ws.write_flow(
        f_cur,
        FlowFile(
            name="cur",
            nodes=[
                Node(type=N_SET, var="my_list", op="=", value_expr="[10, 20]"),
                if_nd,
                read_nd,
            ],
        ),
    )

    mw = MainWindow()
    mw.set_workspace(ws.root)
    mw.open_flow(f_cur)
    tab = mw.current_tab
    assert tab is not None

    # 选中判断节点，检查比较变量里的 _VarPickerRow 菜单
    TargetIf = tab.nodes.flow.nodes[1]
    tab.nodes.select_node(TargetIf.id)
    app.processEvents()

    pickers = mw.props.findChildren(_VarPickerRow)
    check("C_VAR shows two _VarPickerRow widgets (lhs & rhs)", len(pickers) >= 2, str(len(pickers)))

    lhs_picker = pickers[0]
    menu = lhs_picker.build_menu()
    act_datas = {a.data() for a in menu.actions() if a.data()}
    check("picker menu shows current flow local var my_list", "my_list" in act_datas, str(act_datas))
    check("picker menu shows workspace global var g.global_flag", "g.global_flag" in act_datas, str(act_datas))
    check("picker menu shows all builtin vars including _mouse", BUILTIN_NAMES.issubset(act_datas), str(act_datas))

    # 模拟点击菜单中的 _mouse
    mouse_act = next(a for a in menu.actions() if a.data() == "_mouse")
    mouse_act.trigger()
    check("triggering _mouse updates CondItem.var", TargetIf.cond.items[0].var == "_mouse", TargetIf.cond.items[0].var)

    # 选中读取节点（write 模式），验证内置变量不直接可写（置于只读子菜单且禁用）
    TargetRead = tab.nodes.flow.nodes[2]
    tab.nodes.select_node(TargetRead.id)
    app.processEvents()
    w_pickers = mw.props.findChildren(_VarPickerRow)
    check("N_READ shows write _VarPickerRow", len(w_pickers) == 1)
    w_menu = w_pickers[0].build_menu()
    top_enabled_datas = {a.data() for a in w_menu.actions() if a.isEnabled() and a.data()}
    check("write picker allows local & global vars", "my_list" in top_enabled_datas and "g.global_flag" in top_enabled_datas)
    check("write picker does not allow writing _mouse", "_mouse" not in top_enabled_datas)

    mw.close()

# 额外测试 format_fstring 支持列表下标与内置 _mouse
fstr_out = format_fstring("鼠标={_mouse}, 第2项={pts[1]}", loc, glob, builtin_env=b_env)
check("format_fstring supports _mouse & subscript", fstr_out == "鼠标=(150, 130), 第2项=(30, 40)", fstr_out)

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
