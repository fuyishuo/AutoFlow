# -*- coding: utf-8 -*-
"""主窗口位置、大小与内部布局记忆（QSettings 隔离 INI）自检（offscreen）。

覆盖：
  1. 窗口位置与大小（geometry）关闭保存、重启恢复
  2. 主三栏水平分割（hsplit）、主区与底部输出垂直分割（main_vsplit）、标签页内分割（tab.vsplit）往返恢复
  3. 底部输出面板收起状态与「详细日志」勾选状态保存与恢复，且收起状态下不丢失上次展开高度
  4. 放大画面模式（F11）下直接关闭窗口，不会把隐藏后的 [0, W, 0] 写入持久化
  5. 超出屏幕范围的坐标在恢复时自动拉回可用屏幕内
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.settings import WindowProfileStore  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


with tempfile.TemporaryDirectory() as td:
    td_path = pathlib.Path(td)
    ini_path = td_path / "layout.ini"
    ws = Workspace(root=td_path / "ws")
    ws.ensure()
    fp = ws.new_flow(ws.root, "demo")

    def make_store() -> WindowProfileStore:
        return WindowProfileStore(settings=QSettings(str(ini_path), QSettings.IniFormat))

    # ---------------- 1) 调整位置、大小与三处分割条后关闭 ----------------
    # offscreen 虚拟屏默认 800x800，使用屏幕内尺寸避免 Qt restoreGeometry 自动夹紧
    print("== 1) 正常调整布局并关闭保存 ==")
    w1 = MainWindow(dpi_mode="offscreen", store=make_store())
    w1.set_workspace(ws.root)
    w1.resize(792, 620)
    w1.move(3, 55)
    w1.show()
    app.processEvents()

    w1.hsplit.setSizes([160, 360, 200])
    w1.main_vsplit.setSizes([400, 160])
    w1.open_flow(fp)
    app.processEvents()
    w1.current_tab.vsplit.setSizes([220, 140])
    w1.output.chk_detail.setChecked(True)
    app.processEvents()

    saved_geo_size = (w1.width(), w1.height())
    saved_geo_pos = (w1.x(), w1.y())
    saved_hs = list(w1.hsplit.sizes())
    saved_vs = list(w1.main_vsplit.sizes())
    saved_tvs = list(w1.current_tab.vsplit.sizes())
    w1.close()
    app.processEvents()

    raw = make_store().ui_layout()
    check("布局已持久化到 QSettings", bool(raw.get("geometry")) and len(raw.get("hsplit", [])) == 3)

    # ---------------- 2) 重新创建 MainWindow，验证完全恢复 ----------------
    print("== 2) 重启恢复位置、大小与分割条 ==")
    w2 = MainWindow(dpi_mode="offscreen", store=make_store())
    w2.set_workspace(ws.root)
    w2.show()
    app.processEvents()

    check(
        "恢复窗口大小",
        abs(w2.width() - saved_geo_size[0]) <= 2 and abs(w2.height() - saved_geo_size[1]) <= 2,
        f"got=({w2.width()},{w2.height()}) want={saved_geo_size}",
    )
    check(
        "恢复窗口位置",
        abs(w2.x() - saved_geo_pos[0]) <= 2 and abs(w2.y() - saved_geo_pos[1]) <= 2,
        f"got=({w2.x()},{w2.y()}) want={saved_geo_pos}",
    )
    hs2 = list(w2.hsplit.sizes())
    check(
        "恢复主三栏 hsplit",
        all(abs(a - b) <= 6 for a, b in zip(hs2, saved_hs)),
        f"got={hs2} want={saved_hs}",
    )
    vs2 = list(w2.main_vsplit.sizes())
    check(
        "恢复主区/输出 main_vsplit",
        all(abs(a - b) <= 6 for a, b in zip(vs2, saved_vs)),
        f"got={vs2} want={saved_vs}",
    )
    check("恢复详细日志开关", w2.output.chk_detail.isChecked() is True)
    check("恢复输出面板展开状态", w2.output.isVisible() is True)

    w2.open_flow(fp)
    app.processEvents()
    tvs2 = list(w2.current_tab.vsplit.sizes())
    check(
        "新开标签页恢复 tab.vsplit",
        all(abs(a - b) <= 6 for a, b in zip(tvs2, saved_tvs)),
        f"got={tvs2} want={saved_tvs}",
    )

    # ---------------- 3) 收起输出面板后关闭，不丢失展开高度 ----------------
    print("== 3) 输出面板收起状态保存与恢复 ==")
    w2.output.collapse()
    app.processEvents()
    w2.close()
    app.processEvents()

    w3 = MainWindow(dpi_mode="offscreen", store=make_store())
    w3.set_workspace(ws.root)
    w3.show()
    app.processEvents()
    check("重启保持输出面板收起", (not w3.output.isVisible()) and w3._output_bar.isVisible())
    check(
        "收起状态下仍保留上次展开高度",
        len(w3._last_main_vsplit_sizes) == 2 and abs(w3._last_main_vsplit_sizes[1] - saved_vs[1]) <= 6,
        f"last={w3._last_main_vsplit_sizes} want={saved_vs}",
    )

    # 展开后恢复正常，再进入放大画面模式直接关闭
    print("== 4) 放大画面模式下关闭不破坏正常布局 ==")
    w3._reopen_output_panel()
    w3.open_flow(fp)
    app.processEvents()
    w3.set_screen_max_mode(True)
    app.processEvents()
    w3.close()
    app.processEvents()

    w4 = MainWindow(dpi_mode="offscreen", store=make_store())
    w4.set_workspace(ws.root)
    w4.show()
    app.processEvents()
    hs4 = list(w4.hsplit.sizes())
    check("放大模式关闭后重启：三栏均可见未塌陷", all(v > 50 for v in hs4), f"hs4={hs4}")
    check("放大模式关闭后重启：输出面板恢复可见", w4.output.isVisible() is True)

    # ---------------- 5) 屏幕外坐标防丢失 ----------------
    print("== 5) 屏幕外窗口自动拉回可用屏幕 ==")
    w4.move(9999, 9999)
    app.processEvents()
    w4._ensure_window_on_screen()
    app.processEvents()
    avail = w4.screen().availableGeometry()
    check(
        "屏幕外窗口被拉回可见区域",
        avail.intersects(w4.frameGeometry()),
        f"fg={w4.frameGeometry()} avail={avail}",
    )
    w4.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
