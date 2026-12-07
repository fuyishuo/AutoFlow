# -*- coding: utf-8 -*-
"""打印节点（安全 f-string）+ PyCharm 风格多标签输出面板自检（offscreen）。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.core.engine import Engine, Event, _Ctx  # noqa: E402
from AutoProject.core.format_msg import format_fstring  # noqa: E402
from AutoProject.model.nodes import N_PRINT, N_SET, Node  # noqa: E402
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


# ---------------- 1) 安全 f-string 求值 ----------------
print("== 1) format_fstring ==")
env = {"net_err": 3.0, "_hit_x": 128.0, "_hit_y": 456.0}
check("基本插值与格式化", format_fstring("断网={net_err:.0f}", env) == "断网=3")
check("算术与函数调用", format_fstring("next={int(net_err + 1)} hit=({int(_hit_x)},{int(_hit_y)})", env) == "next=4 hit=(128,456)")
check("条件表达式", format_fstring("状态={'危险' if net_err >= 3 else '正常'}", env) == "状态=危险")
check("转义大括号", format_fstring("{{ok}}={net_err:.0f}", env) == "{ok}=3")
check("内置 now 时间", len(format_fstring("{now}", env)) == 8)
check("未定义变量友好提示不抛错", "<未定义: nope>" in format_fstring("{nope}", env))
check("禁用危险调用不抛错", "<错误:" in format_fstring("{__import__('os')}", env))

# ---------------- 2) 模型序列化 + Engine 执行 ----------------
print("\n== 2) Node & Engine ==")
pn = Node(type=N_PRINT, message="断网={net_err:.0f}")
pn2 = Node.from_dict(pn.to_dict())
check("N_PRINT 序列化往返", pn2.type == N_PRINT and pn2.message == "断网={net_err:.0f}")

with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    evs: list[Event] = []
    eng = Engine(ws, hook=evs.append)
    ctx = _Ctx(win=None, title="None", variables={})
    eng._run_nodes([Node(type=N_SET, var="net_err", op="=", value=2.0), pn2], ctx, depth=0)
    print_evs = [e for e in evs if e.kind == "print"]
    check("Engine 发出 print 事件且内容正确", len(print_evs) == 1 and print_evs[0].text == "断网=2", str(print_evs))

    # ---------------- 3) PyCharm 风格多标签输出面板 ----------------
    print("\n== 3) OutputPanel 与 MainWindow ==")
    w = MainWindow(dpi_mode="offscreen")
    w.set_workspace(ws.root)
    w.show()

    run_tab = w.output.open_run_tab("宝箱翻牌")
    w._active_run_tab = run_tab
    w._on_engine_event(Event("node", text="等待 1.0s", depth=1))
    w._on_engine_event(Event("matched", text="检测[情况1] 未通过", score=0.12, depth=1))
    w._on_engine_event(Event("print", text="第 1 次翻牌"))
    w._on_engine_event(Event("done", text="运行结束"))

    txt_clean = run_tab.view.toPlainText()
    check("默认只显示打印和结束，屏蔽详细日志", "第 1 次翻牌" in txt_clean and "运行结束" in txt_clean and "score=" not in txt_clean, txt_clean)

    # 勾选「详细日志」立即重绘出调试信息
    w.output.chk_detail.setChecked(True)
    txt_detail = run_tab.view.toPlainText()
    check("勾选详细日志后显示 score 与节点轨迹", "score=0.12" in txt_detail and "等待 1.0s" in txt_detail)

    # 取消勾选后恢复干净
    w.output.chk_detail.setChecked(False)
    check("取消勾选后恢复清爽输出", "score=" not in run_tab.view.toPlainText() and "第 1 次翻牌" in run_tab.view.toPlainText())

    # 关闭所有标签页 -> 自动收起输出面板并显示底部展开栏
    while w.output.tabs.count() > 0:
        w.output._close_tab(0)
    check("关闭全部输出标签页后自动收起", not w.output.isVisible() and w._output_bar.isVisible())

    # 再次打开运行标签页 -> 自动展开
    w.output.open_run_tab("宝箱翻牌")
    check("新运行自动展开输出面板", w.output.isVisible() and not w._output_bar.isVisible())

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
