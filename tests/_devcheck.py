# -*- coding: utf-8 -*-
"""离线自检：不依赖真实窗口，验证引擎与判定的基本行为。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

import numpy as np

from AutoProject.core.capture import Frame
from AutoProject.core.recognize import ColorCheck, SamplePoint, TemplateCheck
from AutoProject.model.nodes import Condition, FlowFile, Node, Sample

ok = []
bad = []


def check(name, cond):
    (ok if cond else bad).append(name)


# ---------- 帧与颜色判定 ----------
img = np.zeros((100, 200, 3), dtype=np.uint8)   # BGR
img[:, :] = (10, 20, 30)                        # B=10 G=20 R=30
frame = Frame(image=img, left=0, top=0)

c1 = ColorCheck(samples=[SamplePoint(5, 5, (30, 20, 10))], tol=10)
check("color exact hit", c1.evaluate(frame).ok)

c2 = ColorCheck(samples=[SamplePoint(5, 5, (30, 20, 10)),
                         SamplePoint(50, 50, (200, 0, 0))], tol=10)
check("color AND fails on one bad point", not c2.evaluate(frame).ok)

c3 = ColorCheck(samples=[SamplePoint(500, 5, (30, 20, 10))], tol=10)
check("out of bounds fails", not c3.evaluate(frame).ok)

# ---------- 模板判定 ----------
tpl = np.zeros((10, 10, 3), dtype=np.uint8)
tpl[2:8, 2:8] = (255, 255, 255)
timg = np.zeros((100, 200, 3), dtype=np.uint8)
timg[40:50, 70:80] = tpl
tframe = Frame(image=timg, left=0, top=0)
tc = TemplateCheck(image=tpl, search=None, threshold=0.8)
r = tc.evaluate(tframe)
check("template hit", r.ok)
check("template center right", r.point == (75, 45))

# ---------- 模型往返 ----------
n = Node(type="if", cond=Condition(samples=[Sample(1, 2, (3, 4, 5))]),
         then=[Node(type="action", point=[7, 8])], otherwise=[])
d = n.to_dict()
n2 = Node.from_dict(d)
check("node roundtrip", n2.type == "if" and n2.then[0].point == [7, 8])
check("cond roundtrip", n2.cond.samples[0].rgb == (3, 4, 5))

f = FlowFile(name="t", nodes=[n])
check("flow roundtrip", FlowFile.from_dict(f.to_dict()).nodes[0].type == "if")

# ---------- 变量十进制运算与浮点容差比较 ----------
from AutoProject.core.engine import Engine, _Ctx
from AutoProject.core.recognize.evaluator import Evaluator
from AutoProject.model.nodes import C_VAR, CondItem, N_SET
from AutoProject.model.workspace import Workspace

events = []
ws = Workspace(root=pathlib.Path("AutoProject/AutoData"))
eng = Engine(ws, hook=events.append)

ctx = _Ctx(win=None, title="None", variables={})
eng._run_nodes([
    Node(type=N_SET, var="x", op="=", value=0.1),
    Node(type=N_SET, var="x", op="+=", value=0.2),
], ctx, depth=0)
check("decimal add 0.1+0.2 == 0.3", ctx.variables["x"] == 0.3)

eng._run_nodes([Node(type=N_SET, var="y", op="=", value=1.0)]
               + [Node(type=N_SET, var="y", op="-=", value=0.1) for _ in range(10)],
               ctx, depth=0)
check("decimal sub 1.0 - 0.1*10 == 0.0", ctx.variables["y"] == 0.0)

ev = Evaluator(ws.assets_dir)
raw_vars = {"z": 0.1 + 0.2}  # 0.30000000000000004
check("var == tol", ev.evaluate_item(CondItem(kind=C_VAR, var="z", op="==", value=0.3), frame, raw_vars).ok)
check("var != tol", not ev.evaluate_item(CondItem(kind=C_VAR, var="z", op="!=", value=0.3), frame, raw_vars).ok)
check("var <= tol", ev.evaluate_item(CondItem(kind=C_VAR, var="z", op="<=", value=0.3), frame, raw_vars).ok)
check("var >= tol", ev.evaluate_item(CondItem(kind=C_VAR, var="z", op=">=", value=0.3), frame, raw_vars).ok)
check("var > tol", not ev.evaluate_item(CondItem(kind=C_VAR, var="z", op=">", value=0.3), frame, raw_vars).ok)
check("var < tol", not ev.evaluate_item(CondItem(kind=C_VAR, var="z", op="<", value=0.3), frame, raw_vars).ok)
check("var > real diff", ev.evaluate_item(CondItem(kind=C_VAR, var="z", op=">", value=0.29), frame, raw_vars).ok)

# ---------- 引擎无窗口时报错 ----------
eng.start(ws.root / "ab2/flows/x.flow", "不存在的窗口标题ZZZ", None)
eng._thread.join(timeout=10)
kinds = [e.kind for e in events]
# 窗口找不到不再阻断；真正会报的是 flow 文件不存在
check("engine reports missing flow", "error" in kinds)

print("PASS:", ok)
print("FAIL:", bad)
print("engine events:", [(e.kind, e.text[:60]) for e in events])
raise SystemExit(1 if bad else 0)
