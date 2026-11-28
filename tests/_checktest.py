# -*- coding: utf-8 -*-
"""检测节点（只看不点）自检：用假帧驱动引擎，验证通过/超时/on_fail 语义。"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

import numpy as np

from AutoProject.core import engine as eng_mod
from AutoProject.core.capture import Frame
from AutoProject.core.engine import Engine, Event
from AutoProject.model.nodes import (
    N_CHECK,
    C_COLOR,
    Condition,
    FlowFile,
    Node,
    Sample,
)
from AutoProject.model.workspace import Workspace

ok, bad = [], []


def check(name, cond):
    (ok if cond else bad).append(name)


# ---- 假 grabber：每调用一次就换一帧，模拟"状态随时间变化" ----
class FakeGrabber:
    def __init__(self, frames):
        self.frames = frames
        self.n = 0

    def grab(self, *_a, **_k):
        f = self.frames[min(self.n, len(self.frames) - 1)]
        self.n += 1
        return f

    def close(self):
        pass


def make_frame(hit: bool) -> Frame:
    img = np.zeros((40, 60, 3), dtype=np.uint8)
    if hit:
        img[10, 20] = (10, 20, 30)   # BGR -> RGB (30,20,10)
    else:
        img[10, 20] = (200, 200, 200)
    return Frame(image=img, left=0, top=0)


HIT = make_frame(True)
MISS = make_frame(False)
SAMPLE = [Sample(20, 10, (30, 20, 10))]


def cond():
    return Condition(kind=C_COLOR, samples=SAMPLE, tol=10)


def run(nodes, frames):
    evs = []
    ws = Workspace(root=pathlib.Path("AutoProject/AutoData"))
    e = Engine(ws, hook=evs.append)
    e._grabber = FakeGrabber(frames)

    class FakeWin:
        pass

    # 直接调内部执行，绕开窗口解析
    from AutoProject.core.engine import _Ctx

    ctx = _Ctx(win=FakeWin(), variables={})
    try:
        e._run_nodes(nodes, ctx, 0)
        err = None
    except Exception as ex:
        err = ex
    return evs, err


# 1) 期望出现，立即命中 → 通过
evs, err = run([Node(type=N_CHECK, cond=cond(), expect=True, timeout=2, interval=0.02)],
               [HIT])
check("check hit passes", err is None)

# 2) 期望出现，一直不命中 → 超时抛错
t0 = time.time()
evs, err = run([Node(type=N_CHECK, cond=cond(), expect=True, timeout=0.3, interval=0.02)],
               [MISS])
dt = time.time() - t0
check("check miss times out", err is not None)
check("timeout roughly honored", 0.2 <= dt <= 1.5)

# 3) 期望消失，画面一开始是 MISS → 立即通过
evs, err = run([Node(type=N_CHECK, cond=cond(), expect=False, timeout=1, interval=0.02)],
               [MISS])
check("expect-disappear passes", err is None)

# 4) 先 MISS 后 HIT，期望出现 → 应当等到 HIT 才通过
evs, err = run([Node(type=N_CHECK, cond=cond(), expect=True, timeout=2, interval=0.02)],
               [MISS, MISS, HIT])
check("waits until hit", err is None)
matched = [e for e in evs if e.kind == "matched"]
check("polled multiple times", len(matched) >= 3)

# 5) on_fail=skip 时超时不中断后续
nodes = [
    Node(type=N_CHECK, cond=cond(), expect=True, timeout=0.2, interval=0.02, on_fail="skip"),
    Node(type=N_CHECK, cond=cond(), expect=False, timeout=0.2, interval=0.02),
]
evs, err = run(nodes, [MISS])
check("skip continues", err is None)

# 6) on_fail=stop 时超时中断
nodes = [
    Node(type=N_CHECK, cond=cond(), expect=True, timeout=0.2, interval=0.02, on_fail="stop"),
    Node(type=N_CHECK, cond=cond(), expect=False, timeout=0.2, interval=0.02),
]
evs, err = run(nodes, [MISS])
check("stop aborts", err is not None)

# 7) 检测节点不产生任何点击 —— 用 monkeypatch 拦截 control
import AutoProject.core.control as ctrl


class Guard:
    def __init__(self):
        self.calls = 0

    def __call__(self, *a, **k):
        self.calls += 1


orig = eng_mod.control.click
g = Guard()
eng_mod.control.click = g
try:
    run([Node(type=N_CHECK, cond=cond(), expect=True, timeout=0.3, interval=0.02)], [HIT])
finally:
    eng_mod.control.click = orig
check("no clicks from check node", g.calls == 0)

# 8) 序列化往返
n = Node(type=N_CHECK, cond=cond(), expect=False, timeout=7.5, interval=0.33)
d = n.to_dict()
n2 = Node.from_dict(d)
check("check roundtrip",
      n2.type == N_CHECK and n2.expect is False
      and n2.timeout == 7.5 and n2.interval == 0.33
      and len(n2.cond.samples) == 1)

# 9) 缺条件时报错
evs, err = run([Node(type=N_CHECK, cond=None, timeout=0.1, interval=0.02)], [HIT])
check("missing cond errors", err is not None)

print("PASS:", ok)
print("FAIL:", bad)
raise SystemExit(1 if bad else 0)
