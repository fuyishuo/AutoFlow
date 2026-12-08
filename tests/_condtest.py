# -*- coding: utf-8 -*-
"""判断节点「项列表 + 表达式」自检（offscreen）。

运行：.venv\\Scripts\\python.exe _condtest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoFlow.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoFlow.core.capture import Frame  # noqa: E402
from AutoFlow.core.recognize.evaluator import CondConfigError, Evaluator  # noqa: E402
from AutoFlow.core.recognize.logic import (  # noqa: E402
    ExprError,
    collect_items,
    parse,
    validate,
)
from AutoFlow.model.nodes import (  # noqa: E402
    A_CLICK,
    C_COLOR,
    C_TEMPLATE,
    C_VAR,
    CondItem,
    Condition,
    FlowFile,
    N_ACTION,
    N_IF,
    Node,
    Sample,
)

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


# ---------------- 1) 表达式解析 ----------------
print("== 1) 表达式解析与求值 ==")


def ev(expr, truth):
    """truth: {项名: bool}"""
    tree = parse(expr)
    return tree.eval(lambda n: truth.get(n, False))[0]


truth = {"项1": True, "项2": False, "项3": True}
cases = [
    ("项1", True),
    ("not 项1", False),
    ("not not 项1", True),
    ("项1 and 项2", False),
    ("项1 or 项2", True),
    ("项1 and 项3", True),
    ("not 项2", True),
    ("(项1 or 项2) and not 项3", False),
    ("(项1 or 项2) and 项3", True),
    ("项1 and (项2 or 项3)", True),
    ("not (项1 and 项2)", True),
    ("项1 or 项2 and 项3", True),      # and 优先于 or
    ("(项1 or 项2) and 项3", True),
    ("NOT 项1", False),                 # 大小写不敏感
    ("项1 AND not 项2", True),
]
for expr, want in cases:
    got = ev(expr, truth)
    check(f"expr {expr}", got == want, f"got={got} want={want}")

# 优先级：or 优先级低于 and
check("优先级 and>or", ev("项2 and 项1 or 项1", truth) is True)

# 语法错误
for bad in ("项1 and", "(项1", "项1) ", "and 项1", "项1 项2"):
    try:
        parse(bad)
        ok = False
    except ExprError:
        ok = True
    check(f"syntax error {bad!r}", ok)

# 校验：引用不存在的项
check("validate unknown", validate("项1 and 项9", ["项1", "项2"]) is not None)
check("validate ok", validate("项1 and 项2", ["项1", "项2"]) is None)
check("validate empty ok", validate("", ["项1"]) is None)
check("collect_items", collect_items(parse("(项1 or 项2) and 项1")) == ["项1", "项2"])

# ---------------- 2) 项名固定、移动不改名 ----------------
print("\n== 2) 项名固定 ==")
c = Condition()
c.add_item(C_COLOR)
c.add_item(C_TEMPLATE)
c.add_item(C_VAR)
check("auto names", [i.name for i in c.items] == ["项1", "项2", "项3"])
c.items[0].template = "a.png"     # 给项1 一个标记
c.expr = "项1 and 项3"
before_names = {i.name for i in c.items}
c.move_item("项3", -1)
check("move keeps names", [i.name for i in c.items] == ["项1", "项3", "项2"],
      str([i.name for i in c.items]))
check("move keeps set", {i.name for i in c.items} == before_names)
check("move keeps data", c.item("项1").template == "a.png")
check("move keeps expr", c.expr == "项1 and 项3")

# 删除后新增不重名
c.remove_item("项2")
n4 = c.add_item(C_COLOR)
check("new name avoids reuse", n4.name in ("项2", "项4"), n4.name)

# 默认表达式
c2 = Condition()
c2.add_item(C_COLOR)
c2.add_item(C_COLOR)
check("default expr is and", c2.effective_expr() == "项1 and 项2", c2.effective_expr())

# ---------------- 3) 序列化 ----------------
print("\n== 3) 序列化 ==")
c3 = Condition()
i1 = c3.add_item(C_COLOR)
i1.samples = [Sample(1, 2, (3, 4, 5))]
i1.tol = 55
i2 = c3.add_item(C_TEMPLATE)
i2.template = "t.png"
i2.threshold = 0.7
c3.expr = "项1 or 项2"
d = c3.to_dict()
c4 = Condition.from_dict(d)
check("roundtrip items", [i.name for i in c4.items] == ["项1", "项2"])
check("roundtrip color", c4.item("项1").samples[0].rgb == (3, 4, 5)
      and c4.item("项1").tol == 55)
check("roundtrip tpl", c4.item("项2").template == "t.png"
      and c4.item("项2").threshold == 0.7)
check("roundtrip expr", c4.expr == "项1 or 项2")

# 旧单条件格式 → 项1
legacy = {"kind": "color", "samples": [[1, 2, [9, 8, 7]]], "tol": 30}
c5 = Condition.from_dict(legacy)
check("legacy -> 项1", len(c5.items) == 1 and c5.items[0].name == "项1"
      and c5.items[0].samples[0].rgb == (9, 8, 7))

# 旧构造写法
c6 = Condition(samples=[Sample(1, 1, (1, 2, 3))])
check("legacy ctor", len(c6.items) == 1 and c6.items[0].kind == C_COLOR)

# ---------------- 4) 求值器 ----------------
print("\n== 4) 求值器集成 ==")
img = np.zeros((60, 80, 3), dtype=np.uint8)
frame = Frame(image=img, left=0, top=0)
evr = Evaluator(pathlib.Path("."))

# 项1 命中（颜色全黑）、项2 不命中（颜色不符）
cc = Condition()
a = cc.add_item(C_COLOR)
a.samples = [Sample(5, 5, (0, 0, 0))]
a.tol = 10
b = cc.add_item(C_COLOR)
b.samples = [Sample(5, 5, (255, 0, 0))]
b.tol = 10
check("item1 hit", evr.evaluate_item(a, frame, {}).ok)
check("item2 miss", not evr.evaluate_item(b, frame, {}).ok)

cc.expr = "项1"
check("eval 项1", evr.evaluate(cc, frame, {}).ok)
cc.expr = "项2"
check("eval 项2", not evr.evaluate(cc, frame, {}).ok)
cc.expr = "项1 and 项2"
check("eval and", not evr.evaluate(cc, frame, {}).ok)
cc.expr = "项1 or 项2"
check("eval or", evr.evaluate(cc, frame, {}).ok)
cc.expr = "not 项2"
check("eval not", evr.evaluate(cc, frame, {}).ok)
cc.expr = ""
check("eval default and", not evr.evaluate(cc, frame, {}).ok)

# 变量项
v = CondItem(name="项V", kind=C_VAR, var="gems", op=">", value=100)
cv = Condition(items=[v], expr="项V")
check("var true", evr.evaluate(cv, frame, {"gems": 370}).ok)
check("var false", not evr.evaluate(cv, frame, {"gems": 50}).ok)

# 非法表达式：属于语法硬错误，直接抛出 CondConfigError
c7 = Condition(items=[a], expr="项1 and")
bad_expr_raised = False
try:
    evr.evaluate(c7, frame, {})
except CondConfigError as e:
    bad_expr_raised = "语法错误" in str(e)
check("bad expr -> CondConfigError", bad_expr_raised)

# 空条件
check("empty cond", not evr.evaluate(Condition(), frame, {}).ok)

# ---------------- 5) 框选定向写入 ----------------
print("\n== 5) 框选只写目标项 ==")
import tempfile  # noqa: E402

from AutoFlow.model.workspace import Workspace  # noqa: E402
from AutoFlow.ui.main_window import MainWindow  # noqa: E402

tmp = pathlib.Path(tempfile.mkdtemp(prefix="ap2cond_"))
ws = Workspace(tmp)
ws.ensure()
ws.write_flow(
    tmp / "d.flow",
    FlowFile(name="d", nodes=[Node(type=N_IF)]),
)
win = MainWindow()
win.ws = ws
win.cb_ws.setCurrentText(str(tmp))
win.tree.set_workspace(ws)
win.open_flow(tmp / "d.flow")
win.show()
app.processEvents()

tab = win.tabs.currentWidget()
n = tab.nodes.flow.nodes[0]
big = np.zeros((200, 300, 3), dtype=np.uint8)
big[20:60, 20:70] = (40, 180, 90)
tab.screen.view.set_frame(Frame(image=big, left=0, top=0))
win.props.show_node(n)
app.processEvents()

cond = n.cond
# show_node 已自动建好「项1」，这里再补两项
it_tpl = cond.add_item(C_TEMPLATE)
it_tpl.template = "keep.png"
it_col = cond.add_item(C_COLOR)
cond.expr = "项2 or 项3"
tpl_name, col_name = it_tpl.name, it_col.name

tab.nodes.set_flow(tab.nodes.flow)
tab.nodes.select_node(n.id)
win._rect_target = (id(n), col_name)
win._on_rect(tab, 20, 20, 50, 40)

check("rect wrote target item", len(cond.item(col_name).samples) == 5,
      f"n={len(cond.item(col_name).samples)}")
check("tpl item untouched", cond.item(tpl_name).template == "keep.png",
      cond.item(tpl_name).template)
check("expr untouched", cond.expr == "项2 or 项3", cond.expr)
check("item count stable", len(cond.items) == 3, str(len(cond.items)))

# 框选写入模板类型的项
win._rect_target = (id(n), tpl_name)
win._save_rect_as_template(tab, n, cond.item(tpl_name), 20, 20, 50, 40)
check("tpl written to target", cond.item(tpl_name).template not in ("", "keep.png"),
      cond.item(tpl_name).template)
check("tpl search set", bool(cond.item(tpl_name).search),
      str(cond.item(tpl_name).search))
check("expr still same", cond.expr == "项2 or 项3")

# 新模板能匹配
r2 = Evaluator(ws.assets_dir).evaluate(cond, Frame(image=big, left=0, top=0), {})
check("combined eval ok", r2.ok, r2.detail)

win.close()

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
