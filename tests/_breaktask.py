# -*- coding: utf-8 -*-
"""break 节点自检：跳出层数语义（offscreen）。

运行：.venv\\Scripts\\python.exe _breaktask.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402

from AutoProject.core.capture import Frame  # noqa: E402
from AutoProject.core.engine import Engine, _Ctx  # noqa: E402
from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    A_WAIT,
    L_TIMES,
    N_ACTION,
    N_BREAK,
    N_LOOP,
    Node,
)
from AutoProject.model.workspace import Workspace  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


class FakeGrabber:
    def grab(self, *_a, **_k):
        return Frame(image=np.zeros((10, 10, 3), dtype=np.uint8), left=0, top=0)

    def close(self):
        pass


def run(nodes):
    evs = []
    ws = Workspace(root=pathlib.Path("AutoProject/AutoData"))
    e = Engine(ws, hook=evs.append)
    e._grabber = FakeGrabber()
    ctx = _Ctx(win=None, variables={})
    err = None
    try:
        e._run_nodes(nodes, ctx, 0)
    except Exception as ex:
        err = ex
    return err, [ev.text for ev in evs if ev.kind == "log"]


def mark(tag):
    return Node(type=N_ACTION, action=A_WAIT, seconds=0)


def log_tag(t):
    return t


# ---------------- 1) 单层 break ----------------
print("== 1) 单层 ==")
# 外层循环 3 次，内层循环里第一次就 break
inner = Node(type=N_LOOP, loop_mode=L_TIMES, times=5,
             body=[Node(type=N_BREAK, levels=1)])
outer = Node(type=N_LOOP, loop_mode=L_TIMES, times=3, body=[inner])
err, logs = run([outer])
check("单层 break 无错", err is None, str(err))
check("外层跑满 3 轮", sum(1 for t in logs if t.startswith("循环 ") and "/3" in t) == 3,
      str([t for t in logs if "/3" in t]))
check("跳出有日志", any("跳出循环" in t for t in logs), str(logs))

# ---------------- 2) 双层 break ----------------
print("\n== 2) 双层 ==")
inner = Node(type=N_LOOP, loop_mode=L_TIMES, times=5,
             body=[Node(type=N_BREAK, levels=2)])
outer = Node(type=N_LOOP, loop_mode=L_TIMES, times=3, body=[inner])
err, logs = run([outer])
check("双层 break 无错", err is None, str(err))
outer_runs = sum(1 for t in logs if t.startswith("循环 ") and "/3" in t)
check("外层只跑 1 轮", outer_runs == 1, str(outer_runs))

# ---------------- 3) break 后面节点不执行 ----------------
print("\n== 3) break 后续不执行 ==")
after_break = Node(type=N_ACTION, action=A_CLICK, point=[9, 9])
inner = Node(type=N_LOOP, loop_mode=L_TIMES, times=3,
             body=[Node(type=N_BREAK, levels=1), after_break])
err, logs = run([inner])
check("break 后节点被跳过", err is None, str(err))
check("只跑了 1 轮就跳出", sum(1 for t in logs if t.startswith("循环 ")) == 1, str(logs))

# ---------------- 4) break 后循环外的节点继续 ----------------
print("\n== 4) 循环外继续 ==")
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=3,
            body=[Node(type=N_BREAK, levels=1)])
tail = Node(type=N_LOOP, loop_mode=L_TIMES, times=1, body=[])
err, logs = run([loop, tail])
check("循环后节点继续执行", err is None and any("循环 1/1" in t for t in logs),
      str(logs))

# ---------------- 5) 层数超过嵌套 ----------------
print("\n== 5) 层数超限 ==")
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=2,
            body=[Node(type=N_BREAK, levels=9)])
err, logs = run([loop])
check("超限不报错", err is None, str(err))

# ---------------- 6) until 模式里的 break ----------------
print("\n== 6) until 里的 break ==")
from AutoProject.model.nodes import C_VAR, CondItem, Condition  # noqa: E402

never = Condition(items=[CondItem(name="项1", kind=C_VAR, var="x", op="==", value=1)],
                  expr="项1")
loop = Node(type=N_LOOP, loop_mode="until", max_loops=100, until=never,
            body=[Node(type=N_BREAK, levels=1)])
err, logs = run([loop])
check("until 里 break 生效", err is None, str(err))

# ---------------- 7) 序列化 ----------------
print("\n== 7) 序列化 ==")
n = Node(type=N_BREAK, levels=3)
d = n.to_dict()
n2 = Node.from_dict(d)
check("break 往返 levels", n2.levels == 3, str(n2.levels))
check("break 往返 type", n2.type == N_BREAK, n2.type)
n3 = Node.from_dict({"id": "x", "type": "break"})
check("旧文件默认 levels=1", n3.levels == 1, str(n3.levels))
n4 = Node.from_dict({"id": "x", "type": "break", "levels": 0})
check("levels 最小为 1", n4.levels == 1, str(n4.levels))

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark_ = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark_}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
