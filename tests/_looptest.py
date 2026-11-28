# -*- coding: utf-8 -*-
"""循环行为自检：break 跳出、出口分支执行（offscreen）。

运行：.venv\\Scripts\\python.exe _looptest.py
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
from AutoProject.core.engine import Engine, RunError, _Ctx  # noqa: E402
from AutoProject.model.nodes import (  # noqa: E402
    A_WAIT,
    C_VAR,
    L_TIMES,
    L_UNTIL,
    N_ACTION,
    N_LOOP,
    N_BREAK,
    CondItem,
    Condition,
    Node,
)
from AutoProject.model.workspace import Workspace  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


class FakeGrabber:
    def __init__(self):
        self.n = 0

    def grab(self, *_a, **_k):
        self.n += 1
        return Frame(image=np.zeros((20, 30, 3), dtype=np.uint8), left=0, top=0)

    def close(self):
        pass


def var_cond(name, op, v):
    return Condition(items=[CondItem(name="项1", kind=C_VAR, var=name, op=op,
                                     value=v)], expr="项1")


def run(nodes, variables=None):
    """执行节点列表，返回 (错误, 日志, 抓帧次数)。"""
    evs = []
    ws = Workspace(root=pathlib.Path("AutoProject/AutoData"))
    e = Engine(ws, hook=evs.append)
    g = FakeGrabber()
    e._grabber = g
    ctx = _Ctx(win=None, variables=dict(variables or {}))
    err = None
    try:
        e._run_nodes(nodes, ctx, 0)
    except Exception as ex:
        err = ex
    logs = [ev.text for ev in evs if ev.kind == "log"]
    return err, logs, g.n


def count_runs(n):
    """用一个变量统计循环体执行了多少次。"""
    return Node(type="set", var="run", op="+=", value=1)


# ---------------- 1) 固定次数 ----------------
print("== 1) 固定次数 ==")
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=3, body=[count_runs(1)])
err, logs, _ = run([loop], {"run": 0})
check("times 循环无错", err is None, str(err))
# 用 _Ctx 拿不到变量，改用日志判断轮数
turns = [t for t in logs if t.startswith("循环 ")]
check("times 跑了 3 轮", len(turns) == 3, str(turns))

# ---------------- 2) break_on 提前跳出 ----------------
print("\n== 2) break_on ==")
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=10,
            body=[Node(type=N_BREAK, levels=1)])
err, logs, _ = run([loop])
check("break 立即跳出", err is None, str(logs[:3]))
check("break 有日志", any("跳出" in t for t in logs), str(logs))

# 无 break → 正常跑完
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=2, body=[count_runs(1)])
err, logs, _ = run([loop], {"stop": 0})
turns = [t for t in logs if t.startswith("循环 ")]
check("无 break 照常跑", len(turns) == 2, str(turns))

# ---------------- 3) 达到上限出口 ----------------
print("\n== 3) max 出口 ==")
max_exit = Node(type="set", var="hit_max", op="+=", value=1)
loop = Node(type=N_LOOP, loop_mode=L_UNTIL, max_loops=2,
            until=var_cond("done", "==", 1),
            body=[count_runs(1)],
            max_body=[max_exit])
err, logs, _ = run([loop], {"done": 0})
check("max 出口不报错", err is None, str(err))
check("max 出口被执行", any("hit_max = 1" in t for t in logs), str(logs))
check("跑满 max_loops", "run = 2.0" in logs, str(logs))
check("max 出口有日志", any("达到上限" in t for t in logs), str(logs))

# ---------------- 4) until 满足时不走 max 出口 ----------------
print("\n== 4) until 满足 ==")
max_exit = Node(type="set", var="hit_max", op="+=", value=1)
loop = Node(type=N_LOOP, loop_mode=L_UNTIL, max_loops=5,
            until=var_cond("done", "==", 1),
            body=[],
            max_body=[max_exit])
err, logs, _ = run([loop], {"done": 1, "hit_max": 0})
check("until 满足不报错", err is None, str(err))
check("until 满足有日志", any("已满足" in t for t in logs), str(logs))
check("until 满足不走 max 出口", "hit_max = 0.0" not in logs
      and not any("达到上限" in t for t in logs), str(logs))

# ---------------- 5) until 达到上限前满足 ----------------
print("\n== 5) until ==")
loop = Node(type=N_LOOP, loop_mode=L_UNTIL, max_loops=100,
            until=var_cond("done", "==", 1), body=[])
err, logs, _ = run([loop], {"done": 1})
check("until 立刻满足", err is None and any("已满足" in t for t in logs), str(logs))

# until 无条件 → 报错
loop = Node(type=N_LOOP, loop_mode=L_UNTIL, until=None)
err, logs, _ = run([loop], {})
check("until 缺条件报错", isinstance(err, RunError), repr(err))

# ---------------- 6) break_on 在 until 模式也生效 ----------------
print("\n== 6) break + until ==")
loop = Node(type=N_LOOP, loop_mode=L_UNTIL, max_loops=100,
            until=var_cond("done", "==", 1),
            body=[Node(type=N_BREAK, levels=1)])
err, logs, _ = run([loop], {"done": 0})
check("until 模式 break 生效", err is None and any("跳出" in t for t in logs),
      str(logs))

# ---------------- 7) 跳出后出口 ----------------
print("\n== 7) break 出口 ==")
brk_exit = Node(type="set", var="hit_break", op="+=", value=1)
loop = Node(type=N_LOOP, loop_mode=L_TIMES, times=5,
            body=[Node(type=N_BREAK, levels=1)],
            break_body=[brk_exit])
err, logs, _ = run([loop], {"hit_break": 0})
check("break 出口不报错", err is None, str(err))
check("break 出口被执行", any("hit_break = 1" in t for t in logs), str(logs))
check("break 出口有日志", any("跳出后" in t for t in logs), str(logs))
check("跑满时不走 break 出口", not any("达到上限" in t for t in logs), str(logs))

# ---------------- 汇总 ----------------
passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
