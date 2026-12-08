"""条件求值：把 Condition（项列表 + 表达式）变成 Result。

每项按 kind 求值：
- color    ：该项的一组采样点全部命中（AND）
- template ：在搜索区域内匹配模板图，相似度 >= threshold
- var      ：变量比较
项之间由 logic.py 解析的表达式组合（and / or / not / 括号）。
"""

from __future__ import annotations

import math
from typing import Any, Optional

import cv2

from ..capture import Frame
from ..vars import build_builtin_env, compare_values, eval_expr, merge_eval_env
from ...model.nodes import C_COLOR, C_TEMPLATE, C_VAR, CondItem, Condition
from .checks import ColorCheck, Result, SamplePoint, TemplateCheck
from .logic import ExprError, parse


class CondConfigError(RuntimeError):
    """条件配置或语法错误（模板图缺失、条件表达式语法错、变量表达式错等），属于硬错误。"""

_VAR_REL_TOL = 1e-9
_VAR_ABS_TOL = 1e-9


def _compare_var(val: float, op: str, target: float) -> bool:
    """带浮点容差的变量比较，避免 0.1 + 0.2 != 0.3 类二进制误差。"""
    close = math.isclose(val, target, rel_tol=_VAR_REL_TOL, abs_tol=_VAR_ABS_TOL)
    if op == "==":
        return close
    if op == "!=":
        return not close
    if op == ">=":
        return val > target or close
    if op == "<=":
        return val < target or close
    if op == ">":
        return val > target and not close
    if op == "<":
        return val < target and not close
    return close


class Evaluator:
    """把 Condition 求值。模板图按文件名从 assets/ 加载并缓存。"""

    def __init__(self, assets_dir) -> None:
        self.assets_dir = assets_dir
        self._template_cache: dict[str, object] = {}

    # ---------- 对外 ----------
    def evaluate(
        self,
        cond: Condition,
        frame: Frame,
        variables: dict[str, Any],
        globals_vars: Optional[dict[str, Any]] = None,
        builtin_env: Optional[dict[str, Any]] = None,
    ) -> Result:
        if cond is None or not cond.items:
            return Result(False, detail="没有条件项")

        table = {it.name: it for it in cond.items}
        results: dict[str, Result] = {}
        b_env = builtin_env if builtin_env is not None else build_builtin_env(frame=frame)

        def lookup(name: str) -> bool:
            it = table.get(name)
            if it is None:
                raise CondConfigError(f"条件表达式引用了不存在的项：{name}")
            r = self.evaluate_item(
                it, frame, variables, globals_vars=globals_vars, builtin_env=b_env
            )
            results[name] = r
            return r.ok

        expr_text = cond.effective_expr()
        try:
            tree = parse(expr_text)
        except ExprError as e:
            raise CondConfigError(f"条件表达式语法错误（{expr_text}）：{e}") from None

        ok, detail = tree.eval(lookup)

        # 评分：取所有已求值项里最低的那个，便于界面看
        scores = [r.score for r in results.values() if r.score is not None]
        score = min(scores) if scores else (1.0 if ok else 0.0)

        # 命中矩形与命中点：优先取第一个成立的模板项中心，其次取其他成立项的中心/坐标
        rect = None
        point = None
        for name, r in results.items():
            if not r.ok:
                continue
            it = table.get(name)
            if rect is None and r.rect:
                rect = r.rect
            if it is not None and it.kind == C_TEMPLATE and r.point is not None:
                point = r.point
                if r.rect:
                    rect = r.rect
                break
        if point is None:
            for r in results.values():
                if not r.ok:
                    continue
                if r.rect:
                    rx, ry, rw, rh = r.rect
                    point = (rx + rw // 2, ry + rh // 2)
                    break
                if r.point is not None:
                    point = r.point
                    break

        return Result(ok, score=round(float(score), 3), point=point, rect=rect,
                      detail=f"[{expr_text}] -> {detail}")

    # ---------- 单项 ----------
    def evaluate_item(
        self,
        it: CondItem,
        frame: Frame,
        variables: dict[str, Any],
        globals_vars: Optional[dict[str, Any]] = None,
        builtin_env: Optional[dict[str, Any]] = None,
    ) -> Result:
        if it.kind == C_COLOR:
            check = ColorCheck(
                samples=[SamplePoint(x=s.x, y=s.y, rgb=s.rgb) for s in it.samples],
                tol=it.tol,
            )
            return check.evaluate(frame)

        if it.kind == C_TEMPLATE:
            tpl_name = (it.template or "").strip()
            if not tpl_name:
                raise CondConfigError(f"{it.name} 未设置模板图")
            img = self._template(tpl_name)
            if img is None:
                raise CondConfigError(f"{it.name} 模板图不存在或无法读取：{tpl_name}")
            check = TemplateCheck(
                image=img,
                search=tuple(it.search) if it.search else None,
                threshold=it.threshold,
            )
            return check.evaluate(frame)

        if it.kind == C_VAR:
            lhs_expr = (it.var or "").strip()
            if not lhs_expr:
                raise CondConfigError(f"{it.name} 变量名未设置")
            b_env = builtin_env if builtin_env is not None else build_builtin_env(frame=frame)
            env = merge_eval_env(variables, b_env)
            g_env = globals_vars if globals_vars is not None else {}

            try:
                left_val = eval_expr(lhs_expr, env, g_env)
            except NameError as e:
                missing = str(e)
                if missing.startswith("g."):
                    return Result(False, detail=f"全局变量未定义：{missing}")
                return Result(False, detail=f"变量未定义：{missing}")
            except Exception as e:
                raise CondConfigError(f"{it.name} 变量表达式错误（{lhs_expr}）：{e}") from None

            rhs_expr = (it.value_expr or "").strip()
            if rhs_expr:
                try:
                    right_val = eval_expr(rhs_expr, env, g_env)
                except NameError as e:
                    missing = str(e)
                    if missing.startswith("g."):
                        return Result(False, detail=f"全局变量未定义：{missing}")
                    return Result(False, detail=f"变量未定义：{missing}")
                except Exception as e:
                    raise CondConfigError(f"{it.name} 比较值表达式错误（{rhs_expr}）：{e}") from None
            else:
                right_val = it.value

            try:
                ok = compare_values(left_val, it.op, right_val)
            except Exception as e:
                raise CondConfigError(f"{it.name} 比较错误（{left_val!r} {it.op} {right_val!r}）：{e}") from None

            return Result(
                ok,
                score=1.0 if ok else 0.0,
                detail=f"{lhs_expr}={left_val!r} {it.op} {right_val!r}",
            )

        return Result(False, detail=f"未知项类型 {it.kind}")

    def _template(self, name: str):
        if not name:
            return None
        if name in self._template_cache:
            return self._template_cache[name]
        p = self.assets_dir / name
        if p.exists():
            import numpy as np

            data = np.frombuffer(p.read_bytes(), dtype=np.uint8)
            img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        else:
            img = None
        self._template_cache[name] = img
        return img

    def clear_cache(self) -> None:
        self._template_cache.clear()
