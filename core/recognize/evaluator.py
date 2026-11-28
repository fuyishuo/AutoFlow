"""条件求值：把 Condition（项列表 + 表达式）变成 Result。

每项按 kind 求值：
- color    ：该项的一组采样点全部命中（AND）
- template ：在搜索区域内匹配模板图，相似度 >= threshold
- var      ：变量比较
项之间由 logic.py 解析的表达式组合（and / or / not / 括号）。
"""

from __future__ import annotations

import operator

import cv2

from ..capture import Frame
from ...model.nodes import C_COLOR, C_TEMPLATE, C_VAR, CondItem, Condition
from .checks import ColorCheck, Result, SamplePoint, TemplateCheck
from .logic import ExprError, parse

_OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}


class Evaluator:
    """把 Condition 求值。模板图按文件名从 assets/ 加载并缓存。"""

    def __init__(self, assets_dir) -> None:
        self.assets_dir = assets_dir
        self._template_cache: dict[str, object] = {}

    # ---------- 对外 ----------
    def evaluate(self, cond: Condition, frame: Frame, variables: dict[str, float]) -> Result:
        if cond is None or not cond.items:
            return Result(False, detail="没有条件项")

        table = {it.name: it for it in cond.items}
        results: dict[str, Result] = {}

        def lookup(name: str) -> bool:
            it = table.get(name)
            if it is None:
                return False
            r = self.evaluate_item(it, frame, variables)
            results[name] = r
            return r.ok

        expr_text = cond.effective_expr()
        try:
            tree = parse(expr_text)
        except ExprError as e:
            return Result(False, detail=f"表达式错误：{e}")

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
    def evaluate_item(self, it: CondItem, frame: Frame,
                      variables: dict[str, float]) -> Result:
        if it.kind == C_COLOR:
            check = ColorCheck(
                samples=[SamplePoint(x=s.x, y=s.y, rgb=s.rgb) for s in it.samples],
                tol=it.tol,
            )
            return check.evaluate(frame)

        if it.kind == C_TEMPLATE:
            img = self._template(it.template)
            if img is None:
                return Result(False, detail=f"模板缺失：{it.template}")
            check = TemplateCheck(
                image=img,
                search=tuple(it.search) if it.search else None,
                threshold=it.threshold,
            )
            return check.evaluate(frame)

        if it.kind == C_VAR:
            if it.var not in variables:
                return Result(False, detail=f"变量未定义：{it.var}")
            val = variables[it.var]
            fn = _OPS.get(it.op, operator.eq)
            ok = fn(val, it.value)
            return Result(
                ok,
                score=1.0 if ok else 0.0,
                detail=f"{it.var}={val} {it.op} {it.value}",
            )

        return Result(False, detail=f"未知项类型 {it.kind}")

    def _template(self, name: str):
        if not name:
            return None
        if name in self._template_cache:
            return self._template_cache[name]
        p = self.assets_dir / name
        img = cv2.imread(str(p), cv2.IMREAD_COLOR) if p.exists() else None
        self._template_cache[name] = img
        return img

    def clear_cache(self) -> None:
        self._template_cache.clear()
