"""安全 f-string 模板求值（不含 Qt，供「打印」节点使用）。

支持：
  - {变量名}、{变量名:.0f}、{变量名:+g}、{变量名!r}
  - 列表/元组与下标切片：{pts[0]}、{_mouse}、{arr[-1]}、{len(pts)}
  - 简单算术/比较/条件表达式：{net_err + 1}、{int(_hit_x)}、{'高' if hp > 50 else '低'}
  - 内置只读辅助函数：int / float / str / bool / list / tuple / len / round / abs / min / max / sum / sorted / range
  - 内置变量：_mouse / _mouse_x / _mouse_y / _screen_mouse / _hit / _hit_x / _hit_y / _i / _n / _win_size / _win_w / _win_h / now / _ts
  - 转义大括号：{{ 与 }}
  - 变量未定义或表达式错误时返回友好占位文本，不中断自动化流程。
"""

from __future__ import annotations

import ast
from typing import Any, Optional

from .vars import eval_ast, merge_eval_env


def _split_field(raw: str) -> tuple[str, str, str]:
    """把花括号内部拆成 (expr, conv, format_spec)，跳过字符串字面量内的冒号与感叹号。"""
    depth = 0
    quote = ""
    colon_idx = -1
    i = 0
    while i < len(raw):
        ch = raw[i]
        if quote:
            if ch == "\\" and i + 1 < len(raw):
                i += 2
                continue
            if ch == quote:
                quote = ""
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                colon_idx = i
                break
        i += 1

    if colon_idx >= 0:
        head, spec = raw[:colon_idx], raw[colon_idx + 1 :]
    else:
        head, spec = raw, ""

    conv = ""
    stripped = head.rstrip()
    if len(stripped) >= 2 and stripped[-2] == "!" and stripped[-1] in ("r", "s", "a"):
        conv = stripped[-1]
        head = stripped[:-2]

    return head.strip(), conv, spec


def _eval_field(raw: str, env: dict[str, Any], globals_env: dict[str, Any]) -> str:
    expr, conv, spec = _split_field(raw)
    if not expr:
        return "{}"
    try:
        tree = ast.parse(expr, mode="eval")
        val = eval_ast(tree, env, globals_env)
    except NameError as e:
        return f"<未定义: {e}>"
    except Exception as e:
        return f"<错误: {e}>"

    if conv == "r":
        val = repr(val)
    elif conv == "s":
        val = str(val)
    elif conv == "a":
        val = ascii(val)

    if spec:
        try:
            return format(val, spec)
        except Exception as e:
            return f"<格式错误: {e}>"
    return str(val)


def format_fstring(
    template: str,
    variables: dict[str, Any],
    globals_vars: Optional[dict[str, Any]] = None,
    builtin_env: Optional[dict[str, Any]] = None,
) -> str:
    """把 f-string 风格模板按当前局部变量表与全局变量表求值为字符串（绝不抛异常）。"""
    if not template:
        return ""
    env: dict[str, Any] = merge_eval_env(variables, builtin_env)
    globals_env: dict[str, Any] = dict(globals_vars) if globals_vars is not None else {}

    out: list[str] = []
    i = 0
    n = len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if i + 1 < n and template[i + 1] == "{":
                out.append("{")
                i += 2
                continue
            # 查找匹配的 }
            depth = 1
            j = i + 1
            quote = ""
            while j < n and depth > 0:
                c = template[j]
                if quote:
                    if c == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if c == quote:
                        quote = ""
                else:
                    if c in ("'", '"'):
                        quote = c
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                j += 1
            if depth != 0:
                out.append(template[i:])
                break
            raw = template[i + 1 : j - 1]
            out.append(_eval_field(raw, env, globals_env))
            i = j
        elif ch == "}":
            if i + 1 < n and template[i + 1] == "}":
                out.append("}")
                i += 2
                continue
            out.append("}")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)
