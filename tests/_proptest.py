# -*- coding: utf-8 -*-
"""属性面板写回自检（offscreen）。

覆盖每种节点的每个可编辑字段，确认「改 UI → 写进模型」这条链路不断。
运行：.venv\\Scripts\\python.exe _proptest.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    C_COLOR,
    C_TEMPLATE,
    C_VAR,
    L_TIMES,
    L_UNTIL,
    N_ACTION,
    N_CALL,
    N_CHECK,
    N_IF,
    N_LOOP,
    N_READ,
    N_SET,
    N_STOP,
    N_BREAK,
    CondItem,
    Condition,
    Node,
    Sample,
)
from AutoProject.ui.props_panel import PropsPanel, _validate_expr  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


pp = PropsPanel()
pp.show()

# ---------------- 1) 通用字段 ----------------
print("== 1) 通用字段 ==")
for nt in (N_ACTION, N_CALL, N_IF, N_LOOP, N_READ, N_SET, N_STOP, N_CHECK):
    n = Node(type=nt)
    pp.show_node(n)
    pp._set("enabled", False)
    ok1 = n.enabled is False
    pp._set("on_fail", "skip")
    ok2 = n.on_fail == "skip"
    check(f"{nt}: enabled/on_fail", ok1 and ok2, f"enabled={n.enabled} on_fail={n.on_fail}")

# ---------------- 2) 动作节点 ----------------
print("\n== 2) 动作节点 ==")
n = Node(type=N_ACTION, action=A_CLICK, point=[1, 2])
pp.show_node(n)
pp._set("action", A_LONGPRESS)
check("action 切换", n.action == A_LONGPRESS, n.action)
pp._set("hold", 2.5)
check("hold", n.hold == 2.5, n.hold)
pp._set("duration", 0.3)
check("duration", n.duration == 0.3, n.duration)
pp._set("seconds", 7.0)
check("seconds", n.seconds == 7.0, n.seconds)
pp._set("point", [100, 200])
check("point", n.point == [100, 200], str(n.point))

# ---------------- 3) 调用节点 ----------------
print("\n== 3) 调用节点 ==")
n = Node(type=N_CALL)
pp.show_node(n)
pp._set("ref", "ab2/components/x.flow")
check("ref", n.ref == "ab2/components/x.flow", n.ref)

# ---------------- 4) 如果：项与表达式 ----------------
print("\n== 4) 如果：项与表达式 ==")
n = Node(type=N_IF, cond=Condition(items=[], expr=""))
pp.show_node(n)
check("cond auto-created", n.cond is not None and len(n.cond.items) >= 1,
      str(len(n.cond.items) if n.cond else None))

pp._add_item(n)
check("add_item", len(n.cond.items) == 2, str(len(n.cond.items)))
names = [i.name for i in n.cond.items]
check("auto names", names == ["项1", "项2"], str(names))

it = n.cond.items[0]
pp._set_item(n, it, "tol", 77)
check("item tol", it.tol == 77, str(it.tol))
pp._set_item(n, it, "kind", C_TEMPLATE, rebuild=True)
check("item kind", it.kind == C_TEMPLATE and it.samples == [], it.kind)
pp._set_item(n, it, "threshold", 0.65)
check("item threshold", it.threshold == 0.65, str(it.threshold))

pp._set_expr(n, "项1 or 项2")
check("expr", n.cond.expr == "项1 or 项2", n.cond.expr)

# 移动不改名
before = [i.name for i in n.cond.items]
pp._set_cur_item(n, "项2")
pp._move_item(n, -1)
check("move keeps names", sorted([i.name for i in n.cond.items]) == sorted(before),
      str([i.name for i in n.cond.items]))
check("move keeps expr", n.cond.expr == "项1 or 项2", n.cond.expr)

# 删除
cnt = len(n.cond.items)
pp._set_cur_item(n, "项1")
pp._del_item(n)
check("del_item", len(n.cond.items) == cnt - 1, str(len(n.cond.items)))

# 表达式校验
bad = Condition()
bad.add_item(C_COLOR)
bad.expr = "项1 and"
check("validate bad", _validate_expr(bad) != "")
bad.expr = "项9"
check("validate unknown", _validate_expr(bad) != "")
bad.expr = "项1"
check("validate ok", _validate_expr(bad) == "")

# ---------------- 5) 循环：四修复 ----------------
print("\n== 5) 循环 ==")
n = Node(type=N_LOOP, loop_mode=L_TIMES)
pp.show_node(n)

# 方式保持（点别的节点再回来）
n.loop_mode = L_UNTIL
pp.changed.emit()
pn = Node(type=N_ACTION, action=A_WAIT)
pp.show_node(pn)
pp.show_node(n)
check("loop_mode persists", n.loop_mode == L_UNTIL, n.loop_mode)

# until 条件自动建
check("until created", n.until is not None and len(n.until.items) >= 1,
      str(len(n.until.items) if n.until else None))

# until 可编辑：加项、设表达式
pp._build_cond_editor_for(n, n.until, __import__("PySide6.QtWidgets",
                                                 fromlist=["QFormLayout"]).QFormLayout(), "until")
pp._active_cond = n.until
pp._add_item(n)
check("until editable (add item)", len(n.until.items) == 2,
      str(len(n.until.items)))
pp._set_expr(n, "项1")
check("until editable (expr)", n.until.expr == "项1", n.until.expr)

# 两条出口分支
n.max_body = [Node(type=N_ACTION, action=A_WAIT)]
n.break_body = [Node(type=N_ACTION, action=A_WAIT)]
check("max_body", len(n.max_body) == 1, str(len(n.max_body)))
check("break_body", len(n.break_body) == 1, str(len(n.break_body)))


# times / max_loops
pp._set("times", 42)
check("times", n.times == 42, str(n.times))
pp._set("max_loops", 999)
check("max_loops", n.max_loops == 999, str(n.max_loops))

# break 节点
bn = Node(type=N_BREAK)
pp.show_node(bn)
pp._set("levels", 2)
check("break levels", bn.levels == 2, str(bn.levels))

# ---------------- 6) 读数字 ----------------
print("\n== 6) 读数字 ==")
n = Node(type=N_READ)
pp.show_node(n)
pp._set("var", "gems")
check("read var", n.var == "gems", n.var)
pp._set("region", [10, 20, 30, 40])
check("read region", n.region == [10, 20, 30, 40], str(n.region))

# ---------------- 7) 变量运算 ----------------
print("\n== 7) 变量运算 ==")
n = Node(type=N_SET)
pp.show_node(n)
pp._set("var", "gems")
pp._set("op", "+=")
pp._set("value", 50.0)
check("set node", n.var == "gems" and n.op == "+=" and n.value == 50.0,
      f"{n.var}{n.op}{n.value}")

# ---------------- 8) 检测专属 ----------------
print("\n== 8) 检测专属 ==")
n = Node(type=N_CHECK, cond=Condition(items=[], expr=""))
pp.show_node(n)
pp._set("expect", False)
check("check expect", n.expect is False, str(n.expect))
pp._set("timeout", 12.5)
check("check timeout", n.timeout == 12.5, str(n.timeout))
pp._set("interval", 0.5)
check("check interval", n.interval == 0.5, str(n.interval))

# ---------------- 9) 写回后能序列化 ----------------
print("\n== 9) 写回后序列化 ==")
n = Node(type=N_LOOP, loop_mode=L_UNTIL)
n.until = Condition(items=[CondItem(name="项1", kind=C_VAR, var="g", op=">", value=1)],
                    expr="项1")
n.body = [Node(type=N_ACTION, action=A_CLICK, point=[5, 5])]
n.max_body = [Node(type=N_ACTION, action=A_CLICK, point=[6, 6])]
n.break_body = [Node(type=N_ACTION, action=A_CLICK, point=[7, 7])]
d = n.to_dict()
n2 = Node.from_dict(d)
check("loop roundtrip mode", n2.loop_mode == L_UNTIL, n2.loop_mode)
check("loop roundtrip max_body", len(n2.max_body) == 1, str(len(n2.max_body)))
check("loop roundtrip break_body", len(n2.break_body) == 1, str(len(n2.break_body)))
check("loop roundtrip until", n2.until is not None and n2.until.expr == "项1")
check("loop roundtrip body", len(n2.body) == 1 and n2.body[0].point == [5, 5])

# 旧文件无新字段 → 默认值
legacy = {"id": "x", "type": "loop", "loop_mode": "until", "max_loops": 5}
n3 = Node.from_dict(legacy)
check("legacy loop defaults", n3.max_body == [] and n3.break_body == [])

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
