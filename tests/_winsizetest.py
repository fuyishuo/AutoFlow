# -*- coding: utf-8 -*-
"""窗口尺寸调整自检：把客户区调到目标值（需要真实窗口，可选）。

运行：.venv\\Scripts\\python.exe _winsizetest.py [窗口标题关键字]

没有真实窗口时只跑纯逻辑部分。
"""
import ctypes
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware

ensure_dpi_aware()

from AutoProject.core.winenv.window import (  # noqa: E402
    WindowError,
    find_window,
    fit_client_size,
    get_client_box,
    resolve_window,
    set_client_size,
)

results: list[tuple[str, bool, str]] = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


# ---------------- 1) 函数存在且可调用 ----------------
print("== 1) API ==")
check("set_client_size 可调用", callable(set_client_size))
check("fit_client_size 可调用", callable(fit_client_size))

title = sys.argv[1] if len(sys.argv) > 1 else ""
hwnd = find_window(title) if title else None

if hwnd is None:
    print("\n（没有找到目标窗口，跳过真实调整测试）")
    print("  用法：_winsizetest.py <窗口标题关键字>")
else:
    print(f"\n== 2) 真实调整：{title} ==")
    before = get_client_box(hwnd)
    print(f"  调整前客户区：{before.width}x{before.height}")

    # 试一个明显不同的尺寸
    target = (before.width - 20, before.height - 30)
    box = set_client_size(hwnd, *target)
    check("调整后客户区宽接近目标", abs(box.width - target[0]) <= 2,
          f"{box.width} vs {target[0]}")
    check("调整后客户区高接近目标", abs(box.height - target[1]) <= 2,
          f"{box.height} vs {target[1]}")

    # fit_client_size 应能精确命中
    box2 = fit_client_size(hwnd, *target)
    check("fit 精确命中宽", box2.width == target[0], str(box2.width))
    check("fit 精确命中高", box2.height == target[1], str(box2.height))

    # 恢复原尺寸
    box3 = fit_client_size(hwnd, before.width, before.height)
    check("能恢复原尺寸", box3.width == before.width and box3.height == before.height,
          f"{box3.width}x{box3.height}")

    # 调整后 resolve_window 应通过
    try:
        resolve_window(title, (before.width, before.height))
        ok = True
    except WindowError as e:
        ok = False
    check("调整后 resolve_window 通过", ok)

passed = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    extra = f"   [{detail}]" if detail else ""
    print(f"[{mark}] {name}{extra}")
print(f"\n合计 {passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
