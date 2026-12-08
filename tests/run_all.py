# -*- coding: utf-8 -*-
"""一键运行 AutoFlow 回归测试。

用法：
    .venv\\Scripts\\python.exe tests\\run_all.py            # 跑全部纯离屏回归测试（默认）
    .venv\\Scripts\\python.exe tests\\run_all.py --all      # 连同依赖桌面/注册表的窗口测试一起跑
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

OFFSCREEN_SUITES = [
    "_devcheck.py",
    "_checktest.py",
    "_condtest.py",
    "_anchortest.py",
    "_inserttest.py",
    "_dragtest.py",
    "_copypastetest.py",
    "_returntest.py",
    "_looptest.py",
    "_breaktask.py",
    "_proptest.py",
    "_pantest.py",
    "_viewtest.py",
    "_coordtest.py",
    "_autosavetest.py",
    "_hotkeytest.py",
    "_previewtest.py",
    "_checkbranchtest.py",
    "_refactortest.py",
    "_printtest.py",
    "_scopelooptest.py",
    "_vartypetest.py",
    "_layouttest.py",
    "_eliftest.py",
    "_pythontest.py",
    "_multiselecttest.py",
    "_assettest.py",
    "_ocrrotatetest.py",
    "_errorlayertest.py",
]

DESKTOP_SUITES = [
    "_profcheck.py",
    "_savewintest.py",
    "_testwintest.py",
]


def main() -> int:
    include_desktop = "--all" in sys.argv or "--desktop" in sys.argv
    suites = list(OFFSCREEN_SUITES) + (DESKTOP_SUITES if include_desktop else [])

    env = os.environ.copy()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    passed: list[str] = []
    failed: list[tuple[str, int, str]] = []

    for name in suites:
        script = TESTS_DIR / name
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(TESTS_DIR.parent),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0:
            passed.append(name)
            print(f"[PASS] {name}")
        else:
            out = (proc.stdout + "\n" + proc.stderr).strip()
            failed.append((name, proc.returncode, out))
            print(f"[FAIL] {name} (exit={proc.returncode})")

    print(f"\n合计：{len(passed)}/{len(suites)} 个测试套件通过")
    if failed:
        print("\n---- 失败详情 ----")
        for name, code, out in failed:
            print(f"\n=== {name} (exit={code}) ===")
            print(out[-1500:])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
