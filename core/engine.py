"""执行引擎：把一棵节点树跑起来。

要点：
- 支持无限嵌套：if 的 then/otherwise、loop 的 body 都可以再含任意节点。
- call 节点递归进入另一个 .flow；检测循环引用。
- 停止是全流程级（引擎级取消），不是跳出循环。
- 变量：引擎持有一份变量表，read 写入、set 运算、条件可读。
- 所有 sleep 都走 _sleep()，可被停止信号打断。
"""

from __future__ import annotations

import copy
import math
import random
import threading
import time
import types
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional

from ..model.nodes import (
    N_ACTION,
    N_CALL,
    N_CHECK,
    N_IF,
    N_LOOP,
    N_READ,
    N_SET,
    N_BREAK,
    N_STOP,
    N_RETURN,
    N_PRINT,
    N_PYTHON,
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    A_RANDOM_CLICK,
    L_TIMES,
    L_UNTIL,
    L_FOREACH,
    FlowFile,
    Node,
)
from ..model.workspace import Workspace
from . import control
from .capture import Frame, Grabber
from .format_msg import format_fstring
from .recognize.evaluator import CondConfigError, Evaluator
from .recognize.ocr import DigitReader, OcrError
from .vars import BUILTIN_NAMES, build_builtin_env, eval_expr, exec_set_op, merge_eval_env
from .winenv.window import (
    WindowError,
    WindowHandle,
    find_window,
    focus_window,
    get_frame_pos,
    is_screen_mode,
    resolve_window,
)


class StopRequested(Exception):
    """用户点了停止。"""


class LoopBreak(Exception):
    """跳出循环。levels = 还要往外跳几层。"""

    def __init__(self, levels: int = 1) -> None:
        self.levels = max(1, int(levels))
        super().__init__(f"跳出循环 x{self.levels}")


class FlowReturn(Exception):
    """结束当前流并返回布尔值（成功/失败），可选附带失败原因。"""

    def __init__(self, ok: bool = True, reason: str = "") -> None:
        self.ok = bool(ok)
        self.reason = str(reason or "").strip()
        msg = "返回成功" if self.ok else (f"返回失败：{self.reason}" if self.reason else "返回失败")
        super().__init__(msg)


class StepFailed(RuntimeError):
    """业务/上层不匹配（检测超时、OCR 未读到数字、子流返回失败、Python 主动 fail），走节点失败行为。"""


class RunError(RuntimeError):
    """硬错误（语法/配置/代码/引用缺失/环境错误等），永远直接报错停止，不走 on_fail。"""


@dataclass
class Event:
    """推给界面的一条运行事件。"""

    kind: str                    # node / matched / log / done / stopped / error
    text: str = ""
    node_id: str = ""            # 对应界面上哪一行
    depth: int = 0               # 缩进层级，方便界面高亮
    score: Optional[float] = None
    frame: Optional[Frame] = None
    rect: Optional[tuple[int, int, int, int]] = None


Hook = Callable[[Event], None]


_MISSING = object()


def _split_var_scope(name: str) -> tuple[bool, str]:
    """解析变量名作用域：g.<name> 返回 (True, <name>)，否则返回 (False, name)。"""
    s = (name or "").strip()
    if s.startswith("g.") and len(s) > 2:
        return True, s[2:]
    return False, s


@dataclass
class _Ctx:
    """一次执行的上下文（按 .flow 调用帧隔离局部状态，globals 跨流共享）。"""

    win: Optional[WindowHandle]
    title: str = ""
    variables: dict[str, Any] = field(default_factory=dict)
    globals: dict[str, Any] = field(default_factory=dict)
    loop_depth: int = 0
    call_stack: list[str] = field(default_factory=list)
    last_hit_point: Optional[tuple[int, int]] = None
    last_error: str = ""

    def get_var(self, name: str, default: Any = 0.0) -> Any:
        is_global, key = _split_var_scope(name)
        table = self.globals if is_global else self.variables
        return table.get(key, default)

    def set_var(self, name: str, value: Any) -> None:
        is_global, key = _split_var_scope(name)
        if not key:
            return
        if key in BUILTIN_NAMES or (not is_global and key == "g"):
            raise RunError(f"内置标识符 {name} 为只读，不能写入")
        table = self.globals if is_global else self.variables
        table[key] = value

    def child_frame(self, vars_init: dict[str, Any]) -> "_Ctx":
        """为 call 子流创建独立调用帧：局部变量、上次命中坐标、循环深度均隔离，仅共享 globals 与 call_stack。"""
        return _Ctx(
            win=self.win,
            title=self.title,
            variables=copy.deepcopy(dict(vars_init)),
            globals=self.globals,
            loop_depth=0,
            call_stack=self.call_stack,
            last_hit_point=None,
        )


class Engine:
    def __init__(self, workspace: Workspace, hook: Optional[Hook] = None) -> None:
        self.ws = workspace
        self.hook = hook
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._grabber: Optional[Grabber] = None
        self._eval = Evaluator(workspace.assets_dir)
        self._ocr: Optional[DigitReader] = None

    # ---------------- 生命周期 ----------------
    def start(self, flow_path, title: str,
              expect_size: Optional[tuple[int, int]] = None) -> None:
        if self.is_running():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._guarded, args=(flow_path, title, expect_size), daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---------------- 事件 ----------------
    def _emit(self, ev: Event) -> None:
        if self.hook:
            try:
                self.hook(ev)
            except Exception:
                pass

    def _log(self, text: str) -> None:
        self._emit(Event("log", text=text))

    # ---------------- 主循环 ----------------
    def _guarded(self, flow_path, title: str, expect_size) -> None:
        self._grabber = Grabber()
        try:
            # 窗口名为 None 时以屏幕左上角为原点；否则以窗口外框左上角为原点
            win = None
            if is_screen_mode(title):
                self._log("坐标原点：屏幕左上角（窗口名 = None）")
            else:
                try:
                    win = resolve_window(title, None)
                    focus_window(win.hwnd)
                    ox, oy = get_frame_pos(win.hwnd)
                    if expect_size and win.size != tuple(expect_size):
                        self._log(
                            f"提示：客户区 {win.size[0]}x{win.size[1]}，"
                            f"与设定 {expect_size[0]}x{expect_size[1]} 不同；"
                            f"原点 = 窗口左上角 ({ox},{oy})"
                        )
                    else:
                        self._log(
                            f"窗口就绪：{win.title} 客户区 {win.size[0]}x{win.size[1]}，"
                            f"原点 = 窗口左上角 ({ox},{oy})"
                        )
                except WindowError as e:
                    self._log(f"未找到窗口（暂用屏幕左上角原点）：{e}")

            flow = self.ws.read_flow(flow_path)
            ctx = _Ctx(win=win, title=title, variables=dict(flow.vars_init))
            ctx.call_stack.append(str(flow_path))

            self._run_nodes(flow.nodes, ctx, depth=0)
            self._emit(Event("done", text="运行结束"))
        except StopRequested:
            self._emit(Event("stopped", text="已停止"))
        except control.FailSafeException:
            self._emit(Event("stopped", text="已触发 (0, 0) 紧急保护，流程已停止"))
        except FlowReturn as r:
            if r.ok:
                self._emit(Event("done", text="运行结束（返回成功）"))
            else:
                tail = f"：{r.reason}" if r.reason else ""
                self._emit(Event("done", text=f"运行结束（返回失败{tail}）"))
        except LoopBreak as b:
            self._emit(Event(
                "log",
                text=f"跳出循环的层数超过实际嵌套（还剩 {b.levels} 层），已跳到最外层",
            ))
        except StepFailed as e:
            self._emit(Event("error", text=f"[业务失败] {e}"))
        except (WindowError, RunError, OcrError, CondConfigError) as e:
            self._emit(Event("error", text=f"[硬错误] {e}"))
        except Exception as e:  # 兜底
            self._emit(Event("error", text=f"[硬错误] 内部错误：{e!r}"))
        finally:
            if self._grabber:
                self._grabber.close()
                self._grabber = None

    def _sleep(self, seconds: float) -> None:
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            self._check()
            time.sleep(min(0.05, max(0.0, end - time.time())))

    def _check(self) -> None:
        if self._stop.is_set():
            raise StopRequested
        control.check_failsafe()

    def _grab(self, ctx: _Ctx) -> Frame:
        assert self._grabber
        origin = None
        if not is_screen_mode(ctx.title):
            hwnd = ctx.win.hwnd if ctx.win is not None else find_window(ctx.title)
            if hwnd:
                try:
                    origin = get_frame_pos(hwnd)
                except Exception:
                    origin = None
        return self._grabber.grab(origin=origin)

    # ---------------- 节点执行 ----------------
    def _run_nodes(self, nodes: list[Node], ctx: _Ctx, depth: int) -> None:
        try:
            self._run_nodes_inner(nodes, ctx, depth)
        except LoopBreak as b:
            # 层数超过实际嵌套：收敛为“跳最外层”，只警告不报错
            if ctx.loop_depth == 0:
                self._log(
                    f"跳出循环的层数超过实际嵌套（还剩 {b.levels} 层），已跳到最外层"
                )
                return
            raise

    def _node_desc(self, node: Node) -> str:
        """节点可读描述（带 # 备注，便于在失败/报错详情中快速定位）。"""
        base = self._label(node)
        note = (node.note or "").strip()
        return f"{base} # {note}" if note else base

    @staticmethod
    def _flow_tag(ctx: _Ctx) -> str:
        if not ctx.call_stack:
            return ""
        name = Path(ctx.call_stack[-1]).name
        return f"[{name}] "

    def _run_nodes_inner(self, nodes: list[Node], ctx: _Ctx, depth: int) -> None:
        for node in nodes:
            self._check()
            if not node.enabled:
                continue
            self._emit(Event("node", node_id=node.id, depth=depth, text=self._label(node)))
            try:
                self._run_node(node, ctx, depth)
            except (StopRequested, control.FailSafeException, LoopBreak, FlowReturn):
                raise
            except StepFailed as e:
                # 只有业务/上层不匹配才走节点失败行为（stop / skip / return_false）
                detail = f"{self._flow_tag(ctx)}{self._node_desc(node)}：{e}"
                ctx.last_error = detail
                if node.on_fail == "skip":
                    self._log(f"[业务失败→跳过] {detail}")
                    continue
                if node.on_fail == "return_false":
                    self._log(f"[业务失败→返回失败] {detail}")
                    raise FlowReturn(False, reason=detail) from e
                raise StepFailed(detail) from e
            except Exception as e:
                # 语法/配置/代码/环境等硬错误永远直接报错停止，绝不被 on_fail 吞掉
                if isinstance(e, RunError) and getattr(e, "_tagged", False):
                    raise
                err = RunError(f"{self._flow_tag(ctx)}{self._node_desc(node)}：{e}")
                err._tagged = True  # type: ignore[attr-defined]
                raise err from e

    def _run_node(self, node: Node, ctx: _Ctx, depth: int) -> None:
        if node.type == N_ACTION:
            self._do_action(node, ctx)
        elif node.type == N_CALL:
            self._do_call(node, ctx, depth)
        elif node.type == N_IF:
            self._do_if(node, ctx, depth)
        elif node.type == N_LOOP:
            self._do_loop(node, ctx, depth)
        elif node.type == N_READ:
            self._do_read(node, ctx)
        elif node.type == N_SET:
            self._do_set(node, ctx)
        elif node.type == N_CHECK:
            self._do_check(node, ctx, depth)
        elif node.type == N_STOP:
            raise StopRequested
        elif node.type == N_BREAK:
            raise LoopBreak(max(1, int(node.levels)))
        elif node.type == N_RETURN:
            reason = ""
            if not node.return_ok:
                note = (node.note or "").strip()
                reason = f"{self._flow_tag(ctx)}{note}" if note else f"{self._flow_tag(ctx)}手动返回失败"
            raise FlowReturn(node.return_ok, reason=reason)
        elif node.type == N_PRINT:
            self._do_print(node, ctx, depth)
        elif node.type == N_PYTHON:
            self._do_python(node, ctx, depth)
        else:
            raise RunError(f"未知节点类型 {node.type}")

    def _builtin_env(self, ctx: _Ctx, frame: Optional[Frame] = None) -> dict[str, Any]:
        return build_builtin_env(
            frame=frame,
            win=ctx.win,
            last_hit_point=ctx.last_hit_point,
            last_error=ctx.last_error,
        )

    def _do_action(self, node: Node, ctx: _Ctx) -> None:
        if node.action == A_WAIT:
            self._sleep(node.seconds)
            return

        frame = self._grab(ctx)

        if node.action == A_RANDOM_CLICK:
            candidates: list[tuple[int, int]] = []
            if (node.point_expr or "").strip():
                expr_src = node.point_expr.strip()
                b_env = self._builtin_env(ctx, frame)
                try:
                    raw = eval_expr(expr_src, merge_eval_env(ctx.variables, b_env), ctx.globals)
                except Exception as e:
                    raise RunError(f"计算随机点击列表失败（{expr_src}）：{e}") from None
                if not isinstance(raw, (list, tuple)) or not raw:
                    raise RunError(f"随机点击列表 {expr_src} 必须是非空的坐标列表，实际为 {raw!r}")
                for elem in raw:
                    if not isinstance(elem, (list, tuple)) or len(elem) != 2:
                        raise RunError(f"随机点击列表元素必须是 (x, y)，实际为 {elem!r}")
                    candidates.append((int(round(float(elem[0]))), int(round(float(elem[1])))))
            else:
                if not node.points:
                    raise RunError("随机点击节点没有设置任何候选位置")
                candidates = [(int(p[0]), int(p[1])) for p in node.points if len(p) >= 2]
            bx, by = random.choice(candidates)
            j = max(0, int(node.jitter or 0))
            tx = bx + (random.randint(-j, j) if j else 0)
            ty = by + (random.randint(-j, j) if j else 0)
            self._log(f"随机点击 ({tx}, {ty})（共 {len(candidates)} 个候选位置）")
            control.click(frame, tx, ty, duration=node.duration)
            return

        if node.use_last_hit:
            if ctx.last_hit_point is None:
                raise RunError("没有可用的上次检测命中坐标")
            dx, dy = (int(node.offset[0]), int(node.offset[1])) if len(node.offset) >= 2 else (0, 0)
            tx, ty = ctx.last_hit_point[0] + dx, ctx.last_hit_point[1] + dy
        elif (node.point_expr or "").strip():
            expr_src = node.point_expr.strip()
            b_env = self._builtin_env(ctx, frame)
            try:
                pt = eval_expr(expr_src, merge_eval_env(ctx.variables, b_env), ctx.globals)
            except Exception as e:
                raise RunError(f"计算坐标表达式失败（{expr_src}）：{e}") from None
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise RunError(f"坐标表达式 {expr_src} 结果必须是长度为 2 的元组或列表 (x, y)，实际为 {pt!r}")
            try:
                bx, by = int(round(float(pt[0]))), int(round(float(pt[1])))
            except Exception as e:
                raise RunError(f"坐标表达式 {expr_src} 元素必须是数字：{e}") from None
            dx, dy = (int(node.offset[0]), int(node.offset[1])) if len(node.offset) >= 2 else (0, 0)
            tx, ty = bx + dx, by + dy
        else:
            if not node.point:
                raise RunError("没有设置点击位置")
            tx, ty = int(node.point[0]), int(node.point[1])

        if node.action == A_CLICK:
            control.click(frame, tx, ty, duration=node.duration)
        elif node.action == A_LONGPRESS:
            control.long_press(frame, tx, ty, hold=node.hold)
        else:
            raise RunError(f"未知动作 {node.action}")

    def _do_call(self, node: Node, ctx: _Ctx, depth: int) -> None:
        if not node.ref:
            raise RunError("调用节点没有指定文件")
        p = self.ws.resolve_ref(node.ref)
        if p is None:
            raise RunError(f"引用的文件不存在：{node.ref}")

        key = str(p.resolve())
        if key in ctx.call_stack:
            chain = " → ".join(x.split("\\")[-1] for x in ctx.call_stack + [key])
            raise RunError(f"检测到循环引用：{chain}")

        flow = self.ws.read_flow(p)
        child_ctx = ctx.child_frame(flow.vars_init)

        ctx.call_stack.append(key)
        ok = True
        fail_reason = ""
        try:
            self._run_nodes(flow.nodes, child_ctx, depth + 1)
        except FlowReturn as r:
            ok = r.ok
            fail_reason = r.reason
        finally:
            ctx.call_stack.pop()

        if ok:
            ctx.last_error = ""
            self._log(f"调用 {node.ref} 返回成功")
        else:
            ctx.last_error = fail_reason or f"子流返回失败：{node.ref}"
            tail = f"（{fail_reason}）" if fail_reason else ""
            self._log(f"调用 {node.ref} 返回失败{tail}")

        if node.result_var:
            res_val = 1.0 if ok else 0.0
            ctx.set_var(node.result_var, res_val)
            self._log(f"{node.result_var.strip()} = {res_val}")

        if ok:
            if node.then:
                self._run_nodes(node.then, ctx, depth + 1)
        else:
            if node.otherwise:
                self._run_nodes(node.otherwise, ctx, depth + 1)
            if node.fail_on_false:
                msg = f"子流 {node.ref} 返回失败（{fail_reason}）" if fail_reason else f"子流返回失败：{node.ref}"
                raise StepFailed(msg)

    def _do_check(self, node: Node, ctx: _Ctx, depth: int) -> None:
        """检测节点（多路分支选择）：只看不点。

        每轮只截一帧，按顺序评估所有情况分支，谁先符合自身期望（出现/消失）就立刻走对应分支。
        超时未命中时：
          - 若「超时」分支（otherwise）非空，执行超时分支；仅当 fail_on_timeout 为 True 时再抛错。
          - 若「超时」分支为空，按旧版行为抛 RunError 交给节点 on_fail（stop/skip/return_false）处理。
        """
        from ..model.nodes import CheckCase

        if node.cases:
            cases = node.cases
        elif node.cond is not None:
            cases = [CheckCase(name="情况1", cond=node.cond, expect=node.expect, body=node.then)]
        else:
            raise RunError("检测节点没有设置条件")

        if not any(c.cond is not None for c in cases):
            raise RunError("检测节点没有设置条件")

        deadline = time.time() + max(0.0, node.timeout)
        interval = max(0.02, node.interval)
        last_res = None

        while True:
            self._check()
            frame = self._grab(ctx)
            b_env = self._builtin_env(ctx, frame)
            for c in cases:
                if c.cond is None:
                    continue
                res = self._eval.evaluate(
                    c.cond, frame, ctx.variables, globals_vars=ctx.globals, builtin_env=b_env
                )
                last_res = res
                self._emit(
                    Event(
                        "matched",
                        node_id=node.id,
                        depth=depth,
                        text=f"检测[{c.name}] {'通过' if res.ok else '未通过'}",
                        score=res.score,
                        frame=frame,
                        rect=res.rect,
                    )
                )
                if bool(res.ok) == bool(c.expect):
                    want = "出现" if c.expect else "消失"
                    if res.point is not None:
                        ctx.last_hit_point = res.point
                        ctx.variables["_hit_x"] = float(res.point[0])
                        ctx.variables["_hit_y"] = float(res.point[1])
                    self._log(
                        f"检测通过（{c.name}：{want}）"
                        + (f" 坐标={res.point}" if res.point else "")
                        + (f"  {res.detail}" if res.detail else "")
                    )
                    if c.hit_action in (A_CLICK, A_LONGPRESS):
                        if res.point is None:
                            raise RunError(f"检测[{c.name}] 命中但没有可用坐标，无法执行 {c.hit_action}")
                        dx, dy = (int(c.offset[0]), int(c.offset[1])) if len(c.offset) >= 2 else (0, 0)
                        tx, ty = res.point[0] + dx, res.point[1] + dy
                        if c.hit_action == A_CLICK:
                            self._log(f"命中点击 ({tx},{ty})（基准 {res.point} 偏移 ({dx:+d},{dy:+d})）")
                            control.click(frame, tx, ty, duration=c.duration)
                        else:
                            self._log(f"命中长按 ({tx},{ty}) {c.hold}s（基准 {res.point} 偏移 ({dx:+d},{dy:+d})）")
                            control.long_press(frame, tx, ty, hold=c.hold)
                    if c.body:
                        self._run_nodes(c.body, ctx, depth + 1)
                    return

            if time.time() >= deadline:
                if node.otherwise:
                    self._log(f"检测超时（{node.timeout}s），执行「超时」分支")
                    self._run_nodes(node.otherwise, ctx, depth + 1)
                    if node.fail_on_timeout:
                        raise StepFailed(f"检测超时：{node.timeout}s 内未命中任何情况")
                    return
                want = "出现" if cases[0].expect else "消失"
                self._log(f"检测超时：等了 {node.timeout}s 仍未{want}")
                raise StepFailed(
                    f"检测超时：{node.timeout}s 内未等到条件{want}"
                    + (f"（{last_res.detail}）" if last_res and last_res.detail else "")
                )

            time.sleep(min(interval, max(0.0, deadline - time.time())))

    def _do_if(self, node: Node, ctx: _Ctx, depth: int) -> None:
        if node.cond is None:
            raise RunError("判断节点没有设置条件")
        frame = self._grab(ctx)
        b_env = self._builtin_env(ctx, frame)
        res = self._eval.evaluate(
            node.cond, frame, ctx.variables, globals_vars=ctx.globals, builtin_env=b_env
        )
        self._emit(
            Event(
                "matched",
                node_id=node.id,
                depth=depth,
                text=f"条件 {'成立' if res.ok else '不成立'}",
                score=res.score,
                frame=frame,
                rect=res.rect,
            )
        )
        if res.ok:
            self._run_nodes(node.then, ctx, depth + 1)
            return

        for idx, br in enumerate(node.elifs):
            if br.cond is None:
                continue
            eres = self._eval.evaluate(
                br.cond, frame, ctx.variables, globals_vars=ctx.globals, builtin_env=b_env
            )
            self._emit(
                Event(
                    "matched",
                    node_id=node.id,
                    depth=depth,
                    text=f"elif {idx + 1} {'成立' if eres.ok else '不成立'}",
                    score=eres.score,
                    frame=frame,
                    rect=eres.rect,
                )
            )
            if eres.ok:
                self._run_nodes(br.body, ctx, depth + 1)
                return

        self._run_nodes(node.otherwise, ctx, depth + 1)

    def _set_loop_vars(self, ctx: _Ctx, node: Node, cur_i: int, total_n: int) -> None:
        ctx.variables["_i"] = int(cur_i)
        ctx.variables["_n"] = int(total_n)
        iter_var = (node.iter_var or "").strip()
        if iter_var:
            ctx.set_var(iter_var, int(cur_i))

    def _do_loop(self, node: Node, ctx: _Ctx, depth: int) -> None:
        prev_i = ctx.variables.get("_i", _MISSING)
        prev_n = ctx.variables.get("_n", _MISSING)
        ctx.loop_depth += 1
        try:
            if node.loop_mode == L_TIMES:
                finished = self._run_times(node, ctx, depth)
            elif node.loop_mode == L_UNTIL:
                finished = self._run_until(node, ctx, depth)
            elif node.loop_mode == L_FOREACH:
                finished = self._run_foreach(node, ctx, depth)
            else:
                raise RunError(f"未知循环方式 {node.loop_mode}")

            if finished is None:
                return  # until 条件满足，正常结束
            self._log(f"循环结束：{finished}")
            if node.max_body:
                self._log("执行「达到上限」出口")
                self._run_nodes(node.max_body, ctx, depth + 1)
            return

        except LoopBreak as b:
            # 每层吃掉一层；还剩就在外面继续抛
            b.levels -= 1
            if b.levels > 0:
                raise
            self._log("跳出循环")
            if node.break_body:
                self._log("执行「跳出后」出口")
                self._run_nodes(node.break_body, ctx, depth + 1)
            return
        finally:
            ctx.loop_depth -= 1
            if prev_i is _MISSING:
                ctx.variables.pop("_i", None)
            else:
                ctx.variables["_i"] = prev_i
            if prev_n is _MISSING:
                ctx.variables.pop("_n", None)
            else:
                ctx.variables["_n"] = prev_n

    def _run_times(self, node: Node, ctx: _Ctx, depth: int):
        """返回 None 表示正常结束，否则返回“跑完”的说明。"""
        total = max(0, node.times)
        self._set_loop_vars(ctx, node, 0, total)
        for i in range(total):
            self._check()
            cur = i + 1
            self._set_loop_vars(ctx, node, cur, total)
            self._log(f"循环 {cur}/{total}")
            self._run_nodes(node.body, ctx, depth + 1)
        return f"已跑完 {node.times} 次"

    def _run_until(self, node: Node, ctx: _Ctx, depth: int):
        if node.until is None:
            raise RunError("until 循环没有设置结束条件")
        limit = max(1, node.max_loops)
        self._set_loop_vars(ctx, node, 0, limit)
        for i in range(limit):
            self._check()
            frame = self._grab(ctx)
            b_env = self._builtin_env(ctx, frame)
            if self._eval.evaluate(
                node.until, frame, ctx.variables, globals_vars=ctx.globals, builtin_env=b_env
            ).ok:
                self._log(f"循环结束条件已满足（{i} 次后）")
                return None
            cur = i + 1
            self._set_loop_vars(ctx, node, cur, limit)
            self._run_nodes(node.body, ctx, depth + 1)
        return f"达到上限 {node.max_loops} 次"

    def _run_foreach(self, node: Node, ctx: _Ctx, depth: int):
        expr_src = (node.iterable_expr or "").strip()
        if not expr_src:
            raise RunError("遍历循环没有设置列表/元组表达式")
        b_env = self._builtin_env(ctx)
        try:
            seq = eval_expr(expr_src, merge_eval_env(ctx.variables, b_env), ctx.globals)
        except Exception as e:
            raise RunError(f"计算遍历对象失败（{expr_src}）：{e}") from None
        if not isinstance(seq, (list, tuple, str, range)):
            raise RunError(f"遍历对象必须是列表或元组，实际为 {type(seq).__name__}")
        items = list(seq)
        total = len(items)
        ctx.variables["_i"] = 0
        ctx.variables["_n"] = total
        iter_var = (node.iter_var or "").strip()
        for i, elem in enumerate(items):
            self._check()
            cur = i + 1
            ctx.variables["_i"] = cur
            ctx.variables["_n"] = total
            if iter_var:
                ctx.set_var(iter_var, elem)
            self._log(f"遍历 {cur}/{total}：{elem!r}")
            self._run_nodes(node.body, ctx, depth + 1)
        return f"已遍历完 {total} 项"

    def _do_read(self, node: Node, ctx: _Ctx) -> None:
        var_name = (node.var or "").strip()
        if not var_name:
            raise RunError("读取节点没有设置变量名")
        if not node.region:
            raise RunError("读取节点没有设置区域")
        if self._ocr is None:
            self._ocr = DigitReader()

        frame = self._grab(ctx)
        val = self._ocr.read_digits(frame, tuple(node.region), rotate=node.rotate)
        if val is None:
            raise StepFailed(f"OCR 没读到数字（{var_name}）")
        ctx.set_var(var_name, float(val))
        self._log(f"{var_name} = {val}")

    def _do_set(self, node: Node, ctx: _Ctx) -> None:
        var_name = (node.var or "").strip()
        if not var_name:
            raise RunError("变量节点没有设置变量名")
        b_env = self._builtin_env(ctx)
        full_env = merge_eval_env(ctx.variables, b_env)
        expr_src = (node.value_expr or "").strip()

        if node.op == "pop" and not expr_src:
            rhs_val: Any = None
        elif expr_src:
            try:
                rhs_val = eval_expr(expr_src, full_env, ctx.globals)
            except Exception as e:
                raise RunError(f"计算表达式失败（{expr_src}）：{e}") from None
        else:
            rhs_val = node.value

        try:
            desc, _ = exec_set_op(
                var_name,
                node.op,
                rhs_val,
                ctx.variables,
                ctx.globals,
                eval_env=b_env,
            )
        except Exception as e:
            raise RunError(str(e)) from None
        self._log(desc)

    def _do_print(self, node: Node, ctx: _Ctx, depth: int) -> None:
        b_env = self._builtin_env(ctx)
        text = format_fstring(
            node.message, ctx.variables, globals_vars=ctx.globals, builtin_env=b_env
        )
        self._emit(Event("print", node_id=node.id, depth=depth, text=text))

    def _do_python(self, node: Node, ctx: _Ctx, depth: int) -> None:
        src = (node.code or "").strip()
        if not src:
            return

        class _GlobalProxy:
            """跨流全局变量代理：g.foo = 1 直接读写 ctx.globals['foo']。"""

            def __init__(self, store: dict[str, Any]) -> None:
                object.__setattr__(self, "_store", store)

            def __getattr__(self, key: str) -> Any:
                store = object.__getattribute__(self, "_store")
                if key in store:
                    return store[key]
                raise AttributeError(f"全局变量 g.{key} 未定义")

            def __setattr__(self, key: str, value: Any) -> None:
                if key.startswith("_"):
                    raise AttributeError("全局变量名不能以 _ 开头")
                object.__getattribute__(self, "_store")[key] = value

            def __delattr__(self, key: str) -> None:
                object.__getattribute__(self, "_store").pop(key, None)

            def __getitem__(self, key: str) -> Any:
                return object.__getattribute__(self, "_store")[key]

            def __setitem__(self, key: str, value: Any) -> None:
                object.__getattribute__(self, "_store")[key] = value

            def __contains__(self, key: str) -> bool:
                return key in object.__getattribute__(self, "_store")

            def get(self, key: str, default: Any = None) -> Any:
                return object.__getattribute__(self, "_store").get(key, default)

            def to_dict(self) -> dict[str, Any]:
                return dict(object.__getattribute__(self, "_store"))

        def _py_print(*args: Any, sep: str = " ", end: str = "") -> None:
            msg = sep.join(str(a) for a in args) + (end if end and end != "\n" else "")
            self._emit(Event("print", node_id=node.id, depth=depth, text=msg))

        def _py_grab() -> Frame:
            self._check_stop()
            return self._grab(ctx)

        def _py_click(x: int, y: int, duration: float = 0.1) -> None:
            self._check_stop()
            frame = self._grab(ctx)
            control.click(frame, int(x), int(y), duration=float(duration))

        def _py_long_press(x: int, y: int, hold: float = 1.0) -> None:
            self._check_stop()
            frame = self._grab(ctx)
            control.long_press(frame, int(x), int(y), hold=float(hold))

        def _py_wait(seconds: float) -> None:
            self._sleep(float(seconds))

        def _py_fail(reason: str = "Python 代码触发失败") -> None:
            raise StepFailed(str(reason))

        def _py_break_loop(levels: int = 1) -> None:
            raise LoopBreak(max(1, int(levels)))

        def _py_return_flow(ok: bool = True, reason: str = "") -> None:
            raise FlowReturn(bool(ok), reason=str(reason or ""))

        injected_keys = {
            "g", "print", "click", "long_press", "wait", "grab",
            "fail", "break_loop", "return_flow",
        }
        b_env = self._builtin_env(ctx)
        ns: dict[str, Any] = {}
        ns.update(b_env)
        ns.update(ctx.variables)
        ns.update({
            "g": _GlobalProxy(ctx.globals),
            "print": _py_print,
            "click": _py_click,
            "long_press": _py_long_press,
            "wait": _py_wait,
            "grab": _py_grab,
            "fail": _py_fail,
            "break_loop": _py_break_loop,
            "return_flow": _py_return_flow,
        })

        try:
            compiled = compile(node.code, f"<python:{node.id}>", "exec")
            exec(compiled, ns, ns)
        except (StopRequested, LoopBreak, FlowReturn, StepFailed, RunError):
            raise
        except Exception as e:
            raise RunError(f"Python 执行错误：{type(e).__name__}: {e}") from None
        finally:
            # 写回所有非私有、非内置、非模块/函数/类的普通变量到 ctx.variables
            skip_types = (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type)
            for k, v in ns.items():
                if k.startswith("_") or k in injected_keys or k in BUILTIN_NAMES:
                    continue
                if isinstance(v, skip_types):
                    continue
                ctx.variables[k] = v

    # ---------------- 描述 ----------------
    def _label(self, node: Node) -> str:
        if node.type == N_ACTION:
            if node.action == A_WAIT:
                return f"等待 {node.seconds}s"
            if node.action == A_RANDOM_CLICK:
                if (node.point_expr or "").strip():
                    return f"随机点击 {node.point_expr.strip()}"
                return f"随机点击（{len(node.points)} 个位置）" if node.points else "随机点击（未设位置）"
            name = "点击" if node.action == A_CLICK else "长按"
            if node.use_last_hit:
                return f"{name} 上次命中"
            if (node.point_expr or "").strip():
                return f"{name} {node.point_expr.strip()}"
            return f"{name} {tuple(node.point)}" if node.point else f"{name}（未设位置）"
        if node.type == N_CALL:
            return f"调用 {node.ref or '（未指定）'}"
        if node.type == N_IF:
            return "如果"
        if node.type == N_LOOP:
            iv = f" [{node.iter_var}]" if node.iter_var else ""
            if node.loop_mode == L_TIMES:
                return f"重复 {node.times} 次{iv}"
            if node.loop_mode == L_FOREACH:
                return f"遍历 {node.iterable_expr or '?'}{iv}"
            return f"循环直到条件（上限 {node.max_loops}）{iv}"
        if node.type == N_READ:
            return f"读 {node.var or '?'}"
        if node.type == N_SET:
            rhs = node.value_expr.strip() if (node.value_expr or "").strip() else node.value
            if node.op == "pop" and not (node.value_expr or "").strip():
                return f"{node.var or '?'}.pop()"
            return f"{node.var or '?'} {node.op} {rhs}"
        if node.type == N_STOP:
            return "⏹ 停止流程"
        if node.type == N_BREAK:
            return f"⏭ 跳出循环 x{node.levels}"
        if node.type == N_RETURN:
            return "✅ 返回成功" if node.return_ok else "❌ 返回失败"
        if node.type == N_PRINT:
            return f"💬 打印 {node.message or '（空）'}"
        if node.type == N_PYTHON:
            first = next((ln.strip() for ln in (node.code or "").splitlines() if ln.strip()), "")
            return f"🐍 Python：{first}" if first else "🐍 Python（空）"
        if node.type == N_CHECK:
            want = "出现" if node.expect else "消失"
            return f"检测 等{want}（{node.timeout}s）"
        return node.type
