"""统一变量与安全 Python 表达式引擎（不含 Qt，供 engine / evaluator / format_msg / UI 共用）。

支持：
- Python 数据类型：int / float / bool / str / None / list / tuple / dict
- 内置只读变量：
    _mouse, _mouse_x, _mouse_y, _screen_mouse,
    _hit, _hit_x, _hit_y,
    _i, _n,
    _win_size, _win_w, _win_h,
    now, _ts
- 元素读取：下标与切片（如 pts[0], pts[-1], matrix[0][1], arr[1:3]）
- 元素写入与列表操作：
    =   （支持普通变量、g.全局变量、下标写入 arr[i] = v、解包赋值 x, y = _mouse）
    +=  （数值累加、列表扩展拼接、元组拼接、字符串拼接）
    -=  （数值累减）
    append （向列表末尾追加单个元素；变量未定义时自动按 [] 初始化）
    pop    （按索引弹出删除列表元素，留空默认删末尾 -1）
    remove （按值移除列表中的第一个匹配元素）
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from decimal import Decimal
import math
import operator
import time
from typing import Any, Optional


@dataclass(frozen=True)
class BuiltinVarSpec:
    name: str
    desc: str
    group: str  # "coord" | "loop" | "window" | "time"


BUILTIN_VARS: tuple[BuiltinVarSpec, ...] = (
    BuiltinVarSpec("_mouse", "当前鼠标窗口坐标 (x, y)", "coord"),
    BuiltinVarSpec("_mouse_x", "当前鼠标窗口 X", "coord"),
    BuiltinVarSpec("_mouse_y", "当前鼠标窗口 Y", "coord"),
    BuiltinVarSpec("_screen_mouse", "当前鼠标屏幕绝对坐标 (x, y)", "coord"),
    BuiltinVarSpec("_hit", "上次检测命中坐标 (x, y)", "coord"),
    BuiltinVarSpec("_hit_x", "上次检测命中 X", "coord"),
    BuiltinVarSpec("_hit_y", "上次检测命中 Y", "coord"),
    BuiltinVarSpec("_win_size", "目标窗口/画面尺寸 (宽, 高)", "window"),
    BuiltinVarSpec("_win_w", "目标窗口/画面宽", "window"),
    BuiltinVarSpec("_win_h", "目标窗口/画面高", "window"),
    BuiltinVarSpec("_i", "循环当前第几次（从 1 开始）", "loop"),
    BuiltinVarSpec("_n", "循环总次数 / 上限 / 列表长度", "loop"),
    BuiltinVarSpec("now", "当前时间字符串 (HH:MM:SS)", "time"),
    BuiltinVarSpec("_ts", "当前时间戳（秒）", "time"),
    BuiltinVarSpec("_last_error", "最近一次业务失败或子流返回失败的原因", "status"),
)

BUILTIN_NAMES: frozenset[str] = frozenset(b.name for b in BUILTIN_VARS)

SET_OPS: tuple[tuple[str, str], ...] = (
    ("=", "=  赋值 / 存元素 / 解包"),
    ("+=", "+= 累加 / 拼接"),
    ("-=", "-= 累减"),
    ("append", "append 追加元素到列表"),
    ("pop", "pop 按索引删除列表元素"),
    ("remove", "remove 按值移除列表元素"),
)

CMP_OPS: tuple[tuple[str, str], ...] = (
    (">", ">"),
    (">=", ">="),
    ("<", "<"),
    ("<=", "<="),
    ("==", "=="),
    ("!=", "!="),
    ("in", "in（在列表/元组/字符串中）"),
    ("not in", "not in（不在其中）"),
)

_VAR_REL_TOL = 1e-9
_VAR_ABS_TOL = 1e-9
_MAX_RANGE_LEN = 10000


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _safe_range(*args: int) -> range:
    r = range(*args)
    if len(r) > _MAX_RANGE_LEN:
        raise ValueError(f"range 长度超过上限 {_MAX_RANGE_LEN}")
    return r


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_CMP_OPS = {
    ast.Eq: lambda a, b: compare_values(a, "==", b),
    ast.NotEq: lambda a, b: compare_values(a, "!=", b),
    ast.Lt: lambda a, b: compare_values(a, "<", b),
    ast.LtE: lambda a, b: compare_values(a, "<=", b),
    ast.Gt: lambda a, b: compare_values(a, ">", b),
    ast.GtE: lambda a, b: compare_values(a, ">=", b),
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_SAFE_FUNCS: dict[str, Any] = {
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "list": list,
    "tuple": tuple,
    "dict": dict,
    "len": len,
    "round": round,
    "abs": abs,
    "min": min,
    "max": max,
    "sum": sum,
    "sorted": sorted,
    "reversed": lambda x: list(reversed(x)),
    "range": _safe_range,
}


def get_mouse_screen_pos() -> tuple[int, int]:
    """读取当前鼠标屏幕绝对坐标；不可用时安全回退 (0, 0)。"""
    try:
        import pyautogui

        p = pyautogui.position()
        return int(p[0]), int(p[1])
    except Exception:
        return 0, 0


def build_builtin_env(
    *,
    frame: Any = None,
    win: Any = None,
    last_hit_point: Optional[tuple[int, int]] = None,
    mouse_screen_pos: Optional[tuple[int, int]] = None,
    last_error: str = "",
) -> dict[str, Any]:
    """构建当前时刻的只读内置变量字典。"""
    sx, sy = mouse_screen_pos if mouse_screen_pos is not None else get_mouse_screen_pos()

    ox, oy = 0, 0
    if frame is not None and hasattr(frame, "origin"):
        ox, oy = frame.origin
    elif win is not None and hasattr(win, "hwnd"):
        try:
            from .winenv.window import get_frame_pos

            ox, oy = get_frame_pos(win.hwnd)
        except Exception:
            ox, oy = 0, 0

    ww, wh = 0, 0
    if win is not None and hasattr(win, "size") and win.size:
        ww, wh = int(win.size[0]), int(win.size[1])
    elif frame is not None and hasattr(frame, "width") and hasattr(frame, "height"):
        ww, wh = int(frame.width), int(frame.height)

    mx, my = int(sx - ox), int(sy - oy)
    hit_tuple = (int(last_hit_point[0]), int(last_hit_point[1])) if last_hit_point is not None else None

    env: dict[str, Any] = {
        "_mouse": (mx, my),
        "_mouse_x": mx,
        "_mouse_y": my,
        "_screen_mouse": (int(sx), int(sy)),
        "_hit": hit_tuple,
        "_win_size": (ww, wh),
        "_win_w": ww,
        "_win_h": wh,
        "now": time.strftime("%H:%M:%S"),
        "_ts": time.time(),
        "_last_error": str(last_error or ""),
    }
    if hit_tuple is not None:
        env["_hit_x"] = hit_tuple[0]
        env["_hit_y"] = hit_tuple[1]
    return env


def merge_eval_env(
    variables: Optional[dict[str, Any]] = None,
    builtin_env: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """合并内置变量与当前流局部变量（保留调用方在 variables 中传入的 _i/_n/_hit_x 等）。"""
    env = dict(builtin_env) if builtin_env is not None else build_builtin_env()
    if variables:
        env.update(variables)
        if env.get("_hit") is None and "_hit_x" in variables and "_hit_y" in variables:
            hx, hy = variables["_hit_x"], variables["_hit_y"]
            if _is_number(hx) and _is_number(hy):
                ix = int(hx) if float(hx).is_integer() else hx
                iy = int(hy) if float(hy).is_integer() else hy
                env["_hit"] = (ix, iy)
    return env


def compare_values(left: Any, op: str, right: Any) -> bool:
    """通用值比较：数值走浮点容差，容器/字符串/布尔等走 Python 语义，支持 in / not in。"""
    if _is_number(left) and _is_number(right) and op in ("==", "!=", ">=", "<=", ">", "<"):
        lv = float(left)
        rv = float(right)
        close = math.isclose(lv, rv, rel_tol=_VAR_REL_TOL, abs_tol=_VAR_ABS_TOL)
        if op == "==":
            return close
        if op == "!=":
            return not close
        if op == ">=":
            return lv > rv or close
        if op == "<=":
            return lv < rv or close
        if op == ">":
            return lv > rv and not close
        if op == "<":
            return lv < rv and not close

    if op == "==":
        return bool(left == right)
    if op == "!=":
        return bool(left != right)
    if op == ">":
        return bool(left > right)
    if op == ">=":
        return bool(left >= right)
    if op == "<":
        return bool(left < right)
    if op == "<=":
        return bool(left <= right)
    if op == "in":
        return bool(left in right)
    if op == "not in":
        return bool(left not in right)
    raise ValueError(f"不支持的比较运算符：{op}")


def _eval_subscript_key(slice_node: ast.AST, env: dict[str, Any], globals_env: dict[str, Any]) -> Any:
    if isinstance(slice_node, ast.Slice):
        lo = eval_ast(slice_node.lower, env, globals_env) if slice_node.lower is not None else None
        hi = eval_ast(slice_node.upper, env, globals_env) if slice_node.upper is not None else None
        st = eval_ast(slice_node.step, env, globals_env) if slice_node.step is not None else None
        return slice(lo, hi, st)
    return eval_ast(slice_node, env, globals_env)


def eval_ast(node: ast.AST, env: dict[str, Any], globals_env: dict[str, Any]) -> Any:
    """安全求值单个 AST 节点。"""
    if isinstance(node, ast.Expression):
        return eval_ast(node.body, env, globals_env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [eval_ast(e, env, globals_env) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(eval_ast(e, env, globals_env) for e in node.elts)
    if isinstance(node, ast.Set):
        return {eval_ast(e, env, globals_env) for e in node.elts}
    if isinstance(node, ast.Dict):
        out: dict[Any, Any] = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                val = eval_ast(v, env, globals_env)
                if not isinstance(val, dict):
                    raise ValueError("字典解包对象必须是 dict")
                out.update(val)
            else:
                out[eval_ast(k, env, globals_env)] = eval_ast(v, env, globals_env)
        return out
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise NameError(node.id)
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name) and node.value.id == "g":
            if node.attr in globals_env:
                return globals_env[node.attr]
            raise NameError(f"g.{node.attr}")
        raise ValueError("仅允许使用 g.变量名 访问全局变量")
    if isinstance(node, ast.Subscript):
        container = eval_ast(node.value, env, globals_env)
        key = _eval_subscript_key(node.slice, env, globals_env)
        return container[key]
    if isinstance(node, ast.UnaryOp):
        fn = _UNARY_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"不支持的一元运算 {type(node.op).__name__}")
        return fn(eval_ast(node.operand, env, globals_env))
    if isinstance(node, ast.BinOp):
        fn = _BIN_OPS.get(type(node.op))
        if fn is None:
            raise ValueError(f"不支持的二元运算 {type(node.op).__name__}")
        return fn(eval_ast(node.left, env, globals_env), eval_ast(node.right, env, globals_env))
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            val: Any = True
            for v in node.values:
                val = eval_ast(v, env, globals_env)
                if not val:
                    return val
            return val
        if isinstance(node.op, ast.Or):
            val = False
            for v in node.values:
                val = eval_ast(v, env, globals_env)
                if val:
                    return val
            return val
        raise ValueError("不支持的逻辑运算")
    if isinstance(node, ast.Compare):
        left = eval_ast(node.left, env, globals_env)
        for op_node, comp in zip(node.ops, node.comparators):
            fn = _CMP_OPS.get(type(op_node))
            if fn is None:
                raise ValueError(f"不支持的比较 {type(op_node).__name__}")
            right = eval_ast(comp, env, globals_env)
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return (
            eval_ast(node.body, env, globals_env)
            if eval_ast(node.test, env, globals_env)
            else eval_ast(node.orelse, env, globals_env)
        )
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
            raise ValueError("仅允许调用安全内置函数（如 int/float/str/list/tuple/len/round/min/max/range）")
        if node.keywords:
            raise ValueError("不支持关键字参数")
        args = [eval_ast(a, env, globals_env) for a in node.args]
        return _SAFE_FUNCS[node.func.id](*args)
    raise ValueError(f"不支持的表达式语法：{type(node).__name__}")


def eval_expr(
    expr_text: str,
    env: dict[str, Any],
    globals_env: Optional[dict[str, Any]] = None,
) -> Any:
    """求值一条安全 Python 表达式字符串。"""
    src = (expr_text or "").strip()
    if not src:
        raise ValueError("表达式为空")
    tree = ast.parse(src, mode="eval")
    return eval_ast(tree, env, globals_env if globals_env is not None else {})


# ---------------- 左值写入与列表操作 ----------------
def _apply_numeric_delta(cur: Any, op: str, rhs: Any) -> int | float:
    if isinstance(cur, int) and not isinstance(cur, bool) and isinstance(rhs, int) and not isinstance(rhs, bool):
        return cur + rhs if op == "+=" else cur - rhs
    fc = float(cur)
    fv = float(rhs)
    if math.isfinite(fc) and math.isfinite(fv):
        dc = Decimal(str(fc))
        dv = Decimal(str(fv))
        res = dc + dv if op == "+=" else dc - dv
        return float(res)
    return fc + fv if op == "+=" else fc - fv


def _compute_compound_value(cur: Any, op: str, rhs: Any, target_desc: str) -> Any:
    if op == "+=":
        if _is_number(cur) and _is_number(rhs):
            return _apply_numeric_delta(cur, "+=", rhs)
        if isinstance(cur, list):
            if not isinstance(rhs, (list, tuple)):
                raise ValueError(f"{target_desc} 是列表，+= 右侧必须是列表或元组（若要追加单个元素请用 append）")
            return list(cur) + list(rhs)
        if isinstance(cur, tuple):
            if not isinstance(rhs, tuple):
                raise ValueError(f"{target_desc} 是元组，+= 右侧必须是元组")
            return cur + rhs
        if isinstance(cur, str):
            return cur + str(rhs)
        raise ValueError(f"{target_desc}（类型 {type(cur).__name__}）不支持 += 运算")

    if op == "-=":
        if _is_number(cur) and _is_number(rhs):
            return _apply_numeric_delta(cur, "-=", rhs)
        raise ValueError(f"{target_desc}（类型 {type(cur).__name__}）不支持 -= 运算")

    raise ValueError(f"未知变量运算：{op}")


def _mutate_list_in_place(cur: Any, op: str, rhs: Any, target_desc: str) -> Any:
    if isinstance(cur, tuple):
        raise ValueError(f"{target_desc} 是元组 (tuple)，不可增删或修改元素；如需修改请使用列表 [...]")
    if not isinstance(cur, list):
        raise ValueError(f"{target_desc} 不是列表（当前为 {type(cur).__name__}），无法执行 {op}")

    if op == "append":
        cur.append(rhs)
        return cur
    if op == "pop":
        if not cur:
            raise ValueError(f"列表 {target_desc} 为空，无法 pop")
        idx = -1 if rhs is None else int(rhs)
        cur.pop(idx)
        return cur
    if op == "remove":
        try:
            cur.remove(rhs)
        except ValueError:
            raise ValueError(f"列表 {target_desc} 中不存在元素 {rhs!r}，无法 remove") from None
        return cur
    raise ValueError(f"未知列表操作：{op}")


def _assign_single_ast(
    lhs: ast.AST,
    val: Any,
    local_vars: dict[str, Any],
    global_vars: dict[str, Any],
    full_env: dict[str, Any],
) -> None:
    if isinstance(lhs, ast.Name):
        if lhs.id in BUILTIN_NAMES or lhs.id == "g":
            raise ValueError(f"内置标识符 {lhs.id} 为只读，不能赋值")
        local_vars[lhs.id] = val
        full_env[lhs.id] = val
        return
    if isinstance(lhs, ast.Attribute):
        if isinstance(lhs.value, ast.Name) and lhs.value.id == "g":
            if lhs.attr in BUILTIN_NAMES:
                raise ValueError(f"g.{lhs.attr} 与内置变量重名，禁止赋值")
            global_vars[lhs.attr] = val
            return
        raise ValueError("仅允许使用 g.变量名 写入全局变量")
    if isinstance(lhs, ast.Subscript):
        container = eval_ast(lhs.value, full_env, global_vars)
        if isinstance(container, tuple):
            raise ValueError("元组 (tuple) 元素不可修改；如需修改元素请使用列表 [...]")
        if not isinstance(container, (list, dict)):
            raise ValueError(f"类型 {type(container).__name__} 不支持按下标存元素")
        key = _eval_subscript_key(lhs.slice, full_env, global_vars)
        container[key] = val
        return
    if isinstance(lhs, (ast.Tuple, ast.List)):
        if not isinstance(val, (list, tuple)):
            raise ValueError(f"解包赋值右侧必须是列表或元组，实际为 {type(val).__name__}")
        if len(val) != len(lhs.elts):
            raise ValueError(f"解包赋值元素个数不匹配：左侧 {len(lhs.elts)} 个，右侧 {len(val)} 个")
        for sub_lhs, sub_val in zip(lhs.elts, val):
            _assign_single_ast(sub_lhs, sub_val, local_vars, global_vars, full_env)
        return
    raise ValueError("无效的赋值目标（支持 变量名、g.变量名、列表下标 arr[i]、解包 x, y）")


def exec_set_op(
    target_expr: str,
    op: str,
    rhs_val: Any,
    local_vars: dict[str, Any],
    global_vars: dict[str, Any],
    eval_env: Optional[dict[str, Any]] = None,
) -> tuple[str, Any]:
    """执行变量运算 / 存元素操作，返回 (日志摘要文本, 结果值)。"""
    raw_target = (target_expr or "").strip()
    if not raw_target:
        raise ValueError("变量节点没有设置变量名")

    try:
        lhs = ast.parse(raw_target, mode="eval").body
    except SyntaxError as e:
        raise ValueError(f"变量目标语法错误：{raw_target}（{e.msg}）") from None

    full_env = merge_eval_env(local_vars, eval_env)

    # 1) 解包赋值：x, y = _mouse
    if isinstance(lhs, (ast.Tuple, ast.List)):
        if op != "=":
            raise ValueError("解包赋值（如 x, y = ...）仅支持 = 运算")
        _assign_single_ast(lhs, rhs_val, local_vars, global_vars, full_env)
        return f"{raw_target} = {rhs_val!r}", rhs_val

    # 2) 普通局部 / 全局变量：x 或 g.x
    if isinstance(lhs, ast.Name) or (
        isinstance(lhs, ast.Attribute) and isinstance(lhs.value, ast.Name) and lhs.value.id == "g"
    ):
        is_global = isinstance(lhs, ast.Attribute)
        key = lhs.attr if is_global else lhs.id
        if key in BUILTIN_NAMES or (not is_global and key == "g"):
            raise ValueError(f"内置标识符 {raw_target} 为只读，不能修改")
        table = global_vars if is_global else local_vars

        if op == "=":
            table[key] = rhs_val
            return f"{raw_target} = {rhs_val!r}", rhs_val

        if op == "append":
            if key not in table:
                table[key] = []
            res = _mutate_list_in_place(table[key], "append", rhs_val, raw_target)
            return f"{raw_target}.append({rhs_val!r}) -> {res!r}", res

        if op in ("pop", "remove"):
            if key not in table:
                raise ValueError(f"列表变量 {raw_target} 未定义，无法执行 {op}")
            res = _mutate_list_in_place(table[key], op, rhs_val, raw_target)
            arg_txt = "" if (op == "pop" and rhs_val is None) else repr(rhs_val)
            return f"{raw_target}.{op}({arg_txt}) -> {res!r}", res

        if op in ("+=", "-="):
            if key in table:
                cur = table[key]
            elif op == "+=" and isinstance(rhs_val, list):
                cur = []
            elif op == "+=" and isinstance(rhs_val, str):
                cur = ""
            else:
                cur = 0.0
            new_val = _compute_compound_value(cur, op, rhs_val, raw_target)
            table[key] = new_val
            return f"{raw_target} = {new_val!r}", new_val

        raise ValueError(f"未知变量运算：{op}")

    # 3) 下标目标：arr[0] / arr[_i - 1] / g.grid[0][1]
    if isinstance(lhs, ast.Subscript):
        container = eval_ast(lhs.value, full_env, global_vars)
        if isinstance(container, tuple):
            raise ValueError("元组 (tuple) 元素不可修改；如需修改元素请使用列表 [...]")
        if not isinstance(container, (list, dict)):
            raise ValueError(f"类型 {type(container).__name__} 不支持按下标存元素")
        key = _eval_subscript_key(lhs.slice, full_env, global_vars)

        if op == "=":
            container[key] = rhs_val
            return f"{raw_target} = {rhs_val!r}", rhs_val

        cur_elem = container[key]
        if op in ("+=", "-="):
            new_val = _compute_compound_value(cur_elem, op, rhs_val, raw_target)
            container[key] = new_val
            return f"{raw_target} = {new_val!r}", new_val

        if op in ("append", "pop", "remove"):
            res = _mutate_list_in_place(cur_elem, op, rhs_val, raw_target)
            arg_txt = "" if (op == "pop" and rhs_val is None) else repr(rhs_val)
            return f"{raw_target}.{op}({arg_txt}) -> {res!r}", res

        raise ValueError(f"未知变量运算：{op}")

    raise ValueError(f"无效的变量目标：{raw_target}")


# ---------------- 静态扫描流/工作区中出现过的变量名（供 UI 候选列表展示） ----------------
def _extract_names_from_expr(expr_text: str, locals_out: set[str], globals_out: set[str]) -> None:
    src = (expr_text or "").strip()
    if not src:
        return
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError:
        return
    for nd in ast.walk(tree):
        if isinstance(nd, ast.Name):
            if nd.id not in BUILTIN_NAMES and nd.id not in _SAFE_FUNCS and nd.id != "g":
                locals_out.add(nd.id)
        elif isinstance(nd, ast.Attribute) and isinstance(nd.value, ast.Name) and nd.value.id == "g":
            if nd.attr and nd.attr not in BUILTIN_NAMES:
                globals_out.add(f"g.{nd.attr}")


def _extract_names_from_code(code_text: str, locals_out: set[str], globals_out: set[str]) -> None:
    """用 ast.parse 静态扫描 Python 代码块里赋值/引用的局部变量与 g.全局变量。"""
    src = (code_text or "").strip()
    if not src:
        return
    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError:
        return
    for nd in ast.walk(tree):
        if isinstance(nd, ast.Name) and isinstance(nd.ctx, ast.Store):
            if not nd.id.startswith("_") and nd.id not in BUILTIN_NAMES and nd.id != "g":
                locals_out.add(nd.id)
        elif isinstance(nd, ast.Attribute) and isinstance(nd.value, ast.Name) and nd.value.id == "g":
            if nd.attr and not nd.attr.startswith("_") and nd.attr not in BUILTIN_NAMES:
                globals_out.add(f"g.{nd.attr}")


def _extract_from_cond(cond: Any, locals_out: set[str], globals_out: set[str]) -> None:
    if cond is None:
        return
    for it in getattr(cond, "items", []) or []:
        if getattr(it, "var", ""):
            _extract_names_from_expr(it.var, locals_out, globals_out)
        if getattr(it, "value_expr", ""):
            _extract_names_from_expr(it.value_expr, locals_out, globals_out)


def collect_flow_vars(flow: Any) -> tuple[list[str], list[str]]:
    """扫描单个 FlowFile，返回 (局部变量名列表, g.全局变量名列表)。"""
    locals_set: set[str] = set()
    globals_set: set[str] = set()
    if flow is None:
        return [], []

    for k in (getattr(flow, "vars_init", None) or {}).keys():
        if k.startswith("g.") and len(k) > 2:
            globals_set.add(k)
        elif k and k not in BUILTIN_NAMES and k != "g":
            locals_set.add(k)

    def walk(nodes: list[Any]) -> None:
        for n in nodes:
            for attr in ("var", "result_var", "iter_var", "iterable_expr", "point_expr", "value_expr"):
                val = getattr(n, attr, "")
                if val:
                    _extract_names_from_expr(val, locals_set, globals_set)
            if getattr(n, "code", ""):
                _extract_names_from_code(n.code, locals_set, globals_set)
            _extract_from_cond(getattr(n, "cond", None), locals_set, globals_set)
            _extract_from_cond(getattr(n, "until", None), locals_set, globals_set)
            for br in getattr(n, "elifs", []) or []:
                _extract_from_cond(getattr(br, "cond", None), locals_set, globals_set)
                walk(getattr(br, "body", []) or [])
            for cc in getattr(n, "cases", []) or []:
                _extract_from_cond(getattr(cc, "cond", None), locals_set, globals_set)
                walk(getattr(cc, "body", []) or [])
            for branch in ("then", "otherwise", "body", "max_body", "break_body"):
                walk(getattr(n, branch, []) or [])

    walk(getattr(flow, "nodes", []) or [])
    return sorted(locals_set), sorted(globals_set)


def collect_workspace_globals(ws: Any, extra_flows: tuple[Any, ...] = ()) -> list[str]:
    """扫描工作区全部 .flow 文件及内存中的额外流，返回去重排序后的 ['g.xxx', ...] 列表。"""
    globals_set: set[str] = set()
    for f in extra_flows:
        if f is not None:
            _, gs = collect_flow_vars(f)
            globals_set.update(gs)
    if ws is not None and hasattr(ws, "root") and ws.root.is_dir():
        for fp in ws.root.rglob("*.flow"):
            try:
                fl = ws.read_flow(fp)
            except Exception:
                continue
            _, gs = collect_flow_vars(fl)
            globals_set.update(gs)
    return sorted(globals_set)
