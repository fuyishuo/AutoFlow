"""数据模型：一个 .flow 文件 = 一串节点；节点可嵌套。

核心只有一种东西：FlowFile，里面是 Node 列表。Node 有四种：
    action   点一下 / 长按 / 等待
    call     引用另一个 .flow（这就是"组件复用"）
    if       条件成立走 then，否则走 else（两个分支都是 Node 列表）
    loop     重复 N 次 / 满足条件前重复，body 是 Node 列表
    read     读屏幕上的数字到变量（OCR）
    set      对变量做加减

"组件"与"流"不是两种类型，只是同一个 FlowFile 被调用的方式不同。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

# ---- 节点类型 ----
N_ACTION = "action"    # click / longpress / wait
N_CALL = "call"        # 引用另一个 flow 文件
N_IF = "if"            # 条件分支
N_LOOP = "loop"        # 循环
N_READ = "read"        # OCR 读数字到变量
N_SET = "set"          # 变量运算
N_STOP = "stop"        # 主动结束整个流程
N_CHECK = "check"      # 检测：只看不点，断言失败则按 on_fail 处理
N_BREAK = "break"      # 跳出循环，可指定层数
N_RETURN = "return"    # 结束当前流并返回 成功(True) / 失败(False)
N_PRINT = "print"      # 打印信息（支持安全 f-string 插值）
N_PYTHON = "python"    # Python 代码块（直接读写流程变量与自动化助手）

# ---- 动作子类型 ----
A_CLICK = "click"
A_LONGPRESS = "longpress"
A_WAIT = "wait"
A_RANDOM_CLICK = "random_click"

# ---- 条件类型（项的类型） ----
C_COLOR = "color"      # 采样点颜色（该项内所有点全部命中）
C_TEMPLATE = "template"  # 模板相似度
C_VAR = "var"          # 变量比较

COND_LEAVES = (C_COLOR, C_TEMPLATE, C_VAR)

# ---- 循环方式 ----
L_TIMES = "times"      # 固定次数
L_UNTIL = "until"      # 直到条件满足
L_FOREACH = "foreach"  # 遍历列表/元组


def new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class Point:
    x: int
    y: int

    def to_list(self) -> list[int]:
        return [self.x, self.y]


@dataclass
class Sample:
    """颜色采样点。RGB 存储，运行时转 BGR。"""

    x: int
    y: int
    rgb: tuple[int, int, int]


@dataclass
class CondItem:
    """判断节点里的一个「项」：一个具体判定。名字固定，与顺序无关。"""

    name: str = ""              # "项1" / "项2" ...（固定，不随排序变化）
    kind: str = C_COLOR
    # color
    samples: list[Sample] = field(default_factory=list)
    tol: int = 40
    # template
    template: str = ""
    template_rect: Optional[list[int]] = None  # 框选模板时的逻辑矩形 [x, y, w, h]，用于在画面区回显模板框
    search: Optional[list[int]] = None
    threshold: float = 0.8
    # var
    var: str = ""
    op: str = ">"
    value: float = 0.0
    value_expr: str = ""  # Python 表达式（为空时回退使用旧字段 value）

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"name": self.name, "kind": self.kind}
        if self.kind == C_COLOR:
            d["samples"] = [[s.x, s.y, list(s.rgb)] for s in self.samples]
            d["tol"] = self.tol
        elif self.kind == C_TEMPLATE:
            d["template"] = self.template
            if self.template_rect:
                d["template_rect"] = self.template_rect
            d["search"] = self.search
            d["threshold"] = self.threshold
        elif self.kind == C_VAR:
            d["var"] = self.var
            d["op"] = self.op
            d["value"] = self.value
            if self.value_expr:
                d["value_expr"] = self.value_expr
        return d

    @staticmethod
    def from_dict(d: dict) -> "CondItem":
        it = CondItem(name=d.get("name", ""), kind=d.get("kind", C_COLOR))
        if it.kind == C_COLOR:
            it.samples = [Sample(x=s[0], y=s[1], rgb=tuple(s[2]))
                          for s in d.get("samples", [])]
            it.tol = int(d.get("tol", 40))
        elif it.kind == C_TEMPLATE:
            it.template = d.get("template", "")
            tr = d.get("template_rect")
            it.template_rect = list(tr) if isinstance(tr, list) and len(tr) == 4 else None
            it.search = d.get("search")
            it.threshold = float(d.get("threshold", 0.8))
        elif it.kind == C_VAR:
            it.var = d.get("var", "")
            it.op = d.get("op", ">")
            raw_v = d.get("value", 0.0)
            if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                it.value = float(raw_v)
            else:
                it.value = 0.0
            if "value_expr" in d:
                it.value_expr = str(d.get("value_expr", ""))
            elif not (isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool)):
                it.value_expr = repr(raw_v)
        return it

    def is_configured(self) -> bool:
        """该条件项是否已实际配置了判定内容（模板/采样点/变量名）。"""
        if self.kind == C_TEMPLATE:
            return bool((self.template or "").strip())
        if self.kind == C_COLOR:
            return bool(self.samples)
        if self.kind == C_VAR:
            return bool((self.var or "").strip())
        return False

    def summary(self) -> str:
        """一行摘要，给界面显示。"""
        if self.kind == C_COLOR:
            return f"看颜色 {len(self.samples)} 点 tol={self.tol}"
        if self.kind == C_TEMPLATE:
            return f"看图片 {self.template or '(未设)'} ≥{self.threshold}"
        if self.kind == C_VAR:
            rhs = self.value_expr.strip() if self.value_expr.strip() else self.value
            return f"变量 {self.var or '?'} {self.op} {rhs}"
        return self.kind


@dataclass
class Condition:
    """判断节点的条件：一组「项」+ 一条表达式。

    表达式用项名书写，例如： (项1 or 项2) and not 项3
    为空时默认全部项用 and 连接。
    """

    items: list[CondItem] = field(default_factory=list)
    expr: str = ""

    # ---- 兼容旧构造写法：Condition(kind=..., samples=[...]) ----
    # 这些字段只是“入口”，构造后会被折叠进 items[0]，不再单独使用。
    kind: Optional[str] = None
    samples: Optional[list[Sample]] = None
    tol: int = 40
    template: str = ""
    search: Optional[list[int]] = None
    threshold: float = 0.8
    var: str = ""
    op: str = ">"
    value: float = 0.0

    # 不是 dataclass 字段：标记初始化完成，供 __setattr__ 判断
    _ap2_init_done = False

    def __post_init__(self) -> None:
        # 旧写法 Condition(kind=..., samples=[...]) 且没给 items 时，折叠成第一项。
        # 没写 kind 但给了 samples/template/var 的，推断类型。
        if not self.items and self.kind is None:
            if self.samples:
                self.kind = C_COLOR
            elif self.template:
                self.kind = C_TEMPLATE
            elif self.var:
                self.kind = C_VAR
        if self.kind is not None and not self.items:
            it = CondItem(name="项1", kind=self.kind)
            it.samples = list(self.samples or [])
            it.tol = self.tol
            it.template = self.template
            it.search = self.search
            it.threshold = self.threshold
            it.var = self.var
            it.op = self.op
            it.value = self.value
            if not self.items:
                self.items = [it]
        # 兼容字段始终镜像第一项，读旧字段的代码不会拿到 None
        it0 = self.items[0] if self.items else CondItem(name="项1")
        object.__setattr__(self, "kind", it0.kind)
        object.__setattr__(self, "samples", it0.samples)
        object.__setattr__(self, "tol", it0.tol)
        object.__setattr__(self, "template", it0.template)
        object.__setattr__(self, "search", it0.search)
        object.__setattr__(self, "threshold", it0.threshold)
        object.__setattr__(self, "var", it0.var)
        object.__setattr__(self, "op", it0.op)
        object.__setattr__(self, "value", it0.value)
        object.__setattr__(self, "_ap2_init_done", True)

    @property
    def first(self) -> Optional[CondItem]:
        return self.items[0] if self.items else None

    def __setattr__(self, name: str, value) -> None:
        """兼容旧写法 n.cond.samples = [...]：写入第一项，而不是本对象。

        注意：dataclass 初始化期间不能走这条路，否则会把默认值 None
        写进 items[0]，把真实的采样点抹掉。
        """
        busy = self.__dict__.get("_ap2_init_done", False) is False
        if (not busy
                and name in ("samples", "tol", "template", "threshold", "var", "op", "value")
                and self.__dict__.get("items")):
            setattr(self.__dict__["items"][0], name, value)
            object.__setattr__(self, name, value)
            return
        object.__setattr__(self, name, value)

    # ---- 项的操作 ----
    def next_item_name(self) -> str:
        """生成一个未被占用的项名：项1、项2 ……"""
        used = {it.name for it in self.items}
        n = 1
        while f"项{n}" in used:
            n += 1
        return f"项{n}"

    def add_item(self, kind: str = C_COLOR) -> CondItem:
        it = CondItem(name=self.next_item_name(), kind=kind)
        self.items.append(it)
        return it

    def remove_item(self, name: str) -> None:
        self.items = [it for it in self.items if it.name != name]

    def move_item(self, name: str, delta: int) -> None:
        """只调整显示顺序，**项名不变**。"""
        idx = next((i for i, it in enumerate(self.items) if it.name == name), -1)
        if idx < 0:
            return
        j = idx + delta
        if 0 <= j < len(self.items):
            self.items[idx], self.items[j] = self.items[j], self.items[idx]

    def item(self, name: str) -> Optional[CondItem]:
        return next((it for it in self.items if it.name == name), None)

    def is_configured(self) -> bool:
        """是否至少有一个条件项已配置了判定内容。"""
        return any(it.is_configured() for it in self.items)

    def effective_expr(self) -> str:
        """生效的表达式：空则所有项用 and 连接。"""
        if self.expr.strip():
            return self.expr.strip()
        return " and ".join(it.name for it in self.items)

    # ---- 序列化 ----
    def to_dict(self) -> dict:
        return {
            "items": [it.to_dict() for it in self.items],
            "expr": self.expr,
        }

    @staticmethod
    def from_dict(d: dict) -> "Condition":
        # 兼容旧格式：单条件 {kind, samples/template/var...}
        if "items" not in d and "kind" in d:
            it = CondItem.from_dict({"name": "项1", **d})
            return Condition(items=[it], expr="")
        return Condition(
            items=[CondItem.from_dict(x) for x in d.get("items", [])],
            expr=d.get("expr", ""),
        )



@dataclass
class CheckCase:
    """检测节点的一个情况分支：独立条件 + 期望(出现/消失) + 命中动作(可选) + 命中后执行的子节点列表。"""

    name: str = "情况1"
    cond: Optional[Condition] = None
    expect: bool = True
    body: list["Node"] = field(default_factory=list)
    note: str = ""
    # 命中后快捷动作：""(不操作) | click | longpress
    hit_action: str = ""
    offset: list[int] = field(default_factory=lambda: [0, 0])
    duration: float = 0.1
    hold: float = 1.0

    def to_dict(self) -> dict:
        d: dict[str, Any] = {
            "name": self.name,
            "cond": self.cond.to_dict() if self.cond else None,
            "expect": self.expect,
            "body": [n.to_dict() for n in self.body],
        }
        if self.note:
            d["note"] = self.note
        if self.hit_action:
            d["hit_action"] = self.hit_action
            d["offset"] = [int(self.offset[0]), int(self.offset[1])] if len(self.offset) >= 2 else [0, 0]
            if self.hit_action == A_CLICK:
                d["duration"] = self.duration
            elif self.hit_action == A_LONGPRESS:
                d["hold"] = self.hold
        return d

    @staticmethod
    def from_dict(d: dict) -> "CheckCase":
        off = d.get("offset")
        offset = [int(off[0]), int(off[1])] if isinstance(off, list) and len(off) >= 2 else [0, 0]
        return CheckCase(
            name=str(d.get("name") or "情况1"),
            cond=Condition.from_dict(d["cond"]) if d.get("cond") else None,
            expect=bool(d.get("expect", True)),
            body=[Node.from_dict(x) for x in d.get("body", [])],
            note=str(d.get("note", "")),
            hit_action=str(d.get("hit_action", "")),
            offset=offset,
            duration=float(d.get("duration", 0.1)),
            hold=float(d.get("hold", 1.0)),
        )


@dataclass
class IfBranch:
    """如果节点的一条 elif 分支：独立条件 + 子节点列表 + 备注。"""

    cond: Optional[Condition] = None
    body: list["Node"] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict:
        d: dict[str, Any] = {
            "cond": self.cond.to_dict() if self.cond else None,
            "body": [n.to_dict() for n in self.body],
        }
        if self.note:
            d["note"] = self.note
        return d

    @staticmethod
    def from_dict(d: dict) -> "IfBranch":
        return IfBranch(
            cond=Condition.from_dict(d["cond"]) if d.get("cond") else None,
            body=[Node.from_dict(x) for x in d.get("body", [])],
            note=str(d.get("note", "")),
        )


@dataclass
class Node:
    """一个节点。字段按 type 使用。"""

    id: str = field(default_factory=new_id)
    type: str = N_ACTION
    enabled: bool = True
    on_fail: str = "stop"      # stop | skip | return_false
    note: str = ""             # 操作备注（显示在节点行右侧，让流程更清晰）

    # action
    action: str = A_CLICK
    point: Optional[list[int]] = None      # [x,y]
    points: list[list[int]] = field(default_factory=list)  # random_click 固定候选坐标 [[x,y], ...]
    jitter: int = 0                        # random_click 随机微偏移 ±px
    use_last_hit: bool = False             # True=点击上次检测命中的位置 + offset
    point_expr: str = ""                   # 非空时用表达式计算坐标 (x, y)，如 pt / pts[0] / _mouse
    offset: list[int] = field(default_factory=lambda: [0, 0])
    duration: float = 0.1
    hold: float = 1.0
    seconds: float = 1.0

    # call
    ref: str = ""              # 相对工作区根的路径，如 "ab2/components/翻牌.flow"
    result_var: str = ""       # 可选：把子流返回值(1/0)写入该变量
    fail_on_false: bool = False  # 子流返回失败时，是否也按本节点失败行为处理

    # return
    return_ok: bool = True     # True=返回成功，False=返回失败

    # print
    message: str = ""          # 打印模板（支持 {变量} / {变量:.0f} / 简单运算）

    # python
    code: str = ""             # Python 代码块源码

    # if
    cond: Optional[Condition] = None
    then: list["Node"] = field(default_factory=list)
    elifs: list[IfBranch] = field(default_factory=list)
    otherwise: list["Node"] = field(default_factory=list)

    # loop
    loop_mode: str = L_TIMES
    times: int = 10
    until: Optional[Condition] = None
    iterable_expr: str = ""    # foreach 模式下要遍历的列表/元组表达式
    body: list["Node"] = field(default_factory=list)
    max_loops: int = 1000      # until 模式的保险上限
    iter_var: str = ""         # 可选：循环计数/当前元素写入自定义变量名（默认始终维护内置 _i / _n）
    # 达到上限/次数用尽后：success=当成功继续，fail=按节点失败行为处理
    # 两条出口分支：跑满次数后 / break 跳出后各走一段
    max_body: list["Node"] = field(default_factory=list)
    break_body: list["Node"] = field(default_factory=list)
    # break 节点：跳出的层数（1 = 最近一层）
    levels: int = 1

    # read / set
    var: str = ""
    region: Optional[list[int]] = None     # OCR 区域 [x,y,w,h]
    rotate: int = 0                        # OCR 旋转角度（-180~180，正=顺时针，负=逆时针）
    op: str = "="
    value: float = 0.0
    value_expr: str = ""       # Python 表达式（为空时回退使用旧字段 value）

    # check：只看不点（支持多路情况分支 + 超时分支 otherwise）
    expect: bool = True         # 兼容单条件字段（镜像 cases[0].expect）
    timeout: float = 5.0        # 最多等多少秒
    interval: float = 0.2       # 轮询间隔
    cases: list[CheckCase] = field(default_factory=list)
    fail_on_timeout: bool = False  # 有超时分支时，跑完超时分支后是否仍触发失败行为

    def ensure_check_cases(self) -> list[CheckCase]:
        """确保检测节点至少有一个情况分支，并把旧版单条件平滑迁移为情况1。"""
        if not self.cases:
            c0 = CheckCase(
                name="情况1",
                cond=self.cond if isinstance(self.cond, Condition)
                else Condition(items=[CondItem(name="项1", kind=C_TEMPLATE)], expr=""),
                expect=self.expect,
                body=self.then,
            )
            self.cases = [c0]
        self.cond = self.cases[0].cond
        self.expect = self.cases[0].expect
        return self.cases

    def next_case_name(self) -> str:
        used = {c.name for c in self.cases}
        i = 1
        while f"情况{i}" in used:
            i += 1
        return f"情况{i}"

    def add_check_case(self, name: str = "") -> CheckCase:
        self.ensure_check_cases()
        c = CheckCase(
            name=name.strip() or self.next_case_name(),
            cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE)], expr=""),
            expect=True,
            body=[],
        )
        self.cases.append(c)
        return c

    def add_elif(self, index: Optional[int] = None) -> IfBranch:
        br = IfBranch(
            cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE)], expr=""),
            body=[],
        )
        if index is None or not (0 <= index <= len(self.elifs)):
            self.elifs.append(br)
        else:
            self.elifs.insert(index, br)
        return br

    def to_dict(self) -> dict:
        d: dict[str, Any] = {
            "id": self.id,
            "type": self.type,
            "enabled": self.enabled,
            "on_fail": self.on_fail,
        }
        if self.note:
            d["note"] = self.note
        if self.type == N_ACTION:
            d.update(action=self.action, point=self.point, duration=self.duration,
                     hold=self.hold, seconds=self.seconds)
            if self.action == A_RANDOM_CLICK:
                d["points"] = [[int(p[0]), int(p[1])] for p in self.points if len(p) >= 2]
                if self.jitter:
                    d["jitter"] = int(self.jitter)
                if self.point_expr:
                    d["point_expr"] = self.point_expr
            elif self.use_last_hit:
                d["use_last_hit"] = True
                d["offset"] = [int(self.offset[0]), int(self.offset[1])] if len(self.offset) >= 2 else [0, 0]
            elif self.point_expr:
                d["point_expr"] = self.point_expr
                d["offset"] = [int(self.offset[0]), int(self.offset[1])] if len(self.offset) >= 2 else [0, 0]
        elif self.type == N_CALL:
            d["ref"] = self.ref
            if self.result_var:
                d["result_var"] = self.result_var
            if self.fail_on_false:
                d["fail_on_false"] = True
            if self.then:
                d["then"] = [n.to_dict() for n in self.then]
            if self.otherwise:
                d["otherwise"] = [n.to_dict() for n in self.otherwise]
        elif self.type == N_RETURN:
            d["return_ok"] = self.return_ok
        elif self.type == N_PRINT:
            d["message"] = self.message
        elif self.type == N_PYTHON:
            d["code"] = self.code
        elif self.type == N_IF:
            d["cond"] = self.cond.to_dict() if self.cond else None
            d["then"] = [n.to_dict() for n in self.then]
            if self.elifs:
                d["elifs"] = [b.to_dict() for b in self.elifs]
            d["otherwise"] = [n.to_dict() for n in self.otherwise]
        elif self.type == N_LOOP:
            d.update(loop_mode=self.loop_mode, times=self.times, max_loops=self.max_loops,
                     until=self.until.to_dict() if self.until else None,
                     body=[n.to_dict() for n in self.body],
                     max_body=[n.to_dict() for n in self.max_body],
                     break_body=[n.to_dict() for n in self.break_body])
            if self.iter_var:
                d["iter_var"] = self.iter_var
            if self.iterable_expr:
                d["iterable_expr"] = self.iterable_expr
        elif self.type == N_READ:
            d.update(var=self.var, region=self.region)
            if self.rotate:
                d["rotate"] = int(self.rotate)
        elif self.type == N_SET:
            d.update(var=self.var, op=self.op, value=self.value)
            if self.value_expr:
                d["value_expr"] = self.value_expr
        elif self.type == N_BREAK:
            d.update(levels=self.levels)
        elif self.type == N_CHECK:
            d.update(cond=self.cond.to_dict() if self.cond else None,
                     expect=self.expect, timeout=self.timeout, interval=self.interval)
            if self.cases:
                d["cases"] = [c.to_dict() for c in self.cases]
            if self.otherwise:
                d["otherwise"] = [n.to_dict() for n in self.otherwise]
            if self.fail_on_timeout:
                d["fail_on_timeout"] = True
        return d

    @staticmethod
    def from_dict(d: dict) -> "Node":
        n = Node(
            id=d.get("id") or new_id(),
            type=d.get("type", N_ACTION),
            enabled=bool(d.get("enabled", True)),
            on_fail=d.get("on_fail", "stop"),
            note=str(d.get("note", "")),
        )
        if n.type == N_ACTION:
            n.action = d.get("action", A_CLICK)
            n.point = d.get("point")
            raw_pts = d.get("points") or []
            n.points = [
                [int(p[0]), int(p[1])]
                for p in raw_pts
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ]
            n.jitter = max(0, int(d.get("jitter", 0)))
            n.use_last_hit = bool(d.get("use_last_hit", False))
            n.point_expr = str(d.get("point_expr", "")).strip()
            off = d.get("offset")
            n.offset = [int(off[0]), int(off[1])] if isinstance(off, list) and len(off) >= 2 else [0, 0]
            n.duration = float(d.get("duration", 0.1))
            n.hold = float(d.get("hold", 1.0))
            n.seconds = float(d.get("seconds", 1.0))
        elif n.type == N_CALL:
            n.ref = d.get("ref", "")
            n.result_var = d.get("result_var", "")
            n.fail_on_false = bool(d.get("fail_on_false", False))
            n.then = [Node.from_dict(x) for x in d.get("then", [])]
            n.otherwise = [Node.from_dict(x) for x in d.get("otherwise", [])]
        elif n.type == N_RETURN:
            n.return_ok = bool(d.get("return_ok", True))
        elif n.type == N_PRINT:
            n.message = str(d.get("message", ""))
        elif n.type == N_PYTHON:
            n.code = str(d.get("code", ""))
        elif n.type == N_IF:
            n.cond = Condition.from_dict(d["cond"]) if d.get("cond") else None
            n.then = [Node.from_dict(x) for x in d.get("then", [])]
            n.elifs = [IfBranch.from_dict(x) for x in d.get("elifs", [])]
            n.otherwise = [Node.from_dict(x) for x in d.get("otherwise", [])]
        elif n.type == N_LOOP:
            n.loop_mode = d.get("loop_mode", L_TIMES)
            n.times = int(d.get("times", 10))
            n.max_loops = int(d.get("max_loops", 1000))
            n.iter_var = str(d.get("iter_var", "")).strip()
            n.iterable_expr = str(d.get("iterable_expr", "")).strip()
            n.until = Condition.from_dict(d["until"]) if d.get("until") else None
            n.body = [Node.from_dict(x) for x in d.get("body", [])]
            n.max_body = [Node.from_dict(x) for x in d.get("max_body", [])]
            n.break_body = [Node.from_dict(x) for x in d.get("break_body", [])]
        elif n.type == N_READ:
            n.var = d.get("var", "")
            n.region = d.get("region")
            raw_rot = d.get("rotate", 0)
            if isinstance(raw_rot, str):
                _rot_map = {"none": 0, "": 0, "ccw90": -90, "cw90": 90, "180": 180}
                s_rot = raw_rot.strip().lower()
                if s_rot in _rot_map:
                    n.rotate = _rot_map[s_rot]
                else:
                    try:
                        n.rotate = int(round(float(s_rot)))
                    except ValueError:
                        n.rotate = 0
            else:
                try:
                    n.rotate = int(round(float(raw_rot)))
                except (TypeError, ValueError):
                    n.rotate = 0
            # 规范到 [-180, 180]
            n.rotate = ((n.rotate + 180) % 360) - 180
            if n.rotate == -180:
                n.rotate = 180
        elif n.type == N_SET:
            n.var = d.get("var", "")
            n.op = d.get("op", "=")
            raw_v = d.get("value", 0.0)
            if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                n.value = float(raw_v)
            else:
                n.value = 0.0
            if "value_expr" in d:
                n.value_expr = str(d.get("value_expr", ""))
            elif not (isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool)):
                n.value_expr = repr(raw_v)
        elif n.type == N_BREAK:
            n.levels = max(1, int(d.get("levels", 1)))
        elif n.type == N_CHECK:
            n.cond = Condition.from_dict(d["cond"]) if d.get("cond") else None
            n.expect = bool(d.get("expect", True))
            n.timeout = float(d.get("timeout", 5.0))
            n.interval = float(d.get("interval", 0.2))
            n.cases = [CheckCase.from_dict(x) for x in d.get("cases", [])]
            n.otherwise = [Node.from_dict(x) for x in d.get("otherwise", [])]
            n.fail_on_timeout = bool(d.get("fail_on_timeout", False))
            if n.cases:
                n.cond = n.cases[0].cond
                n.expect = n.cases[0].expect
        return n


@dataclass
class FlowFile:
    """一个 .flow 文件。"""

    name: str = "未命名"
    nodes: list[Node] = field(default_factory=list)
    # 局部变量初值
    vars_init: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "nodes": [n.to_dict() for n in self.nodes],
            "vars_init": self.vars_init,
        }

    @staticmethod
    def from_dict(d: dict, fallback_name: str = "未命名") -> "FlowFile":
        return FlowFile(
            name=d.get("name", fallback_name),
            nodes=[Node.from_dict(x) for x in d.get("nodes", [])],
            vars_init=dict(d.get("vars_init", {})),
        )
