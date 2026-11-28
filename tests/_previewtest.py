# -*- coding: utf-8 -*-
"""默认看图片 + 右侧模板缩略图/颜色点坐标预览 + 画面区标注 + loop.until 框选自检（offscreen）。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

import numpy as np  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QLabel  # noqa: E402

from AutoProject.core.capture.grabber import Frame  # noqa: E402
from AutoProject.model.nodes import (  # noqa: E402
    C_COLOR,
    C_TEMPLATE,
    CondItem,
    Condition,
    L_UNTIL,
    N_CHECK,
    N_IF,
    N_LOOP,
    Node,
    Sample,
)
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.props_panel import PropsPanel, _ClickableImageLabel  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    # ---------------- 1) 默认「看图片」 ----------------
    print("== 1) 默认看图片 ==")
    pp = PropsPanel()
    pp.set_workspace(ws)

    for nt, extra in ((N_IF, {}), (N_CHECK, {}), (N_LOOP, {"loop_mode": L_UNTIL})):
        nd = Node(type=nt, **extra)
        pp.show_node(nd)
        cond = nd.until if nt == N_LOOP else nd.cond
        check(
            f"{nt} 默认项1为看图片",
            cond is not None and len(cond.items) == 1 and cond.items[0].kind == C_TEMPLATE,
            str(cond),
        )
        pp._add_item(nd)
        check(
            f"{nt} +项默认看图片",
            len(cond.items) == 2 and cond.items[1].kind == C_TEMPLATE,
        )

    # 下拉框第一项是「看图片」
    nd_if = Node(type=N_IF)
    pp.show_node(nd_if)
    type_combos = [c for c in pp.findChildren(QComboBox) if c.count() == 3 and c.itemData(0) == C_TEMPLATE]
    check("类型下拉框首项为「看图片」", len(type_combos) == 1)

    # ---------------- 2) 模板图预览（小图 1:1 / 大图等比缩小 / 缺失提示） ----------------
    print("\n== 2) 模板图预览 ==")
    small_img = QImage(60, 40, QImage.Format_RGB32)
    small_img.fill(0x336699)
    small_img.save(str(ws.asset_path("small.png")))

    big_img = QImage(800, 600, QImage.Format_RGB32)
    big_img.fill(0x996633)
    big_img.save(str(ws.asset_path("big.png")))

    nd_small = Node(type=N_CHECK, cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="small.png", search=[10, 20, 80, 60])]))
    pp.show_node(nd_small)
    prev_s = pp.findChild(_ClickableImageLabel, "template_preview")
    check("小图显示缩略图且不拉糊 (60x40)", prev_s is not None and prev_s.pixmap().width() == 60 and prev_s.pixmap().height() == 40)

    nd_big = Node(type=N_CHECK, cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="big.png")]))
    pp.show_node(nd_big)
    prev_b = pp.findChild(_ClickableImageLabel, "template_preview")
    check(
        "大图等比缩小至不超过最大尺寸",
        prev_b is not None
        and prev_b.pixmap().width() <= PropsPanel.THUMB_MAX_W
        and prev_b.pixmap().height() <= PropsPanel.THUMB_MAX_H
        and prev_b.pixmap().width() == 200 and prev_b.pixmap().height() == 150,
        f"{prev_b.pixmap().width()}x{prev_b.pixmap().height()}" if prev_b else "None",
    )

    nd_miss = Node(type=N_CHECK, cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="missing.png")]))
    pp.show_node(nd_miss)
    texts = [l.text() for l in pp.findChildren(QLabel)]
    check("缺失模板给出提示", any("未找到" in t for t in texts))

    # ---------------- 3) 看颜色点坐标与色块 ----------------
    print("\n== 3) 看颜色点与坐标显示 ==")
    nd_col = Node(
        type=N_IF,
        cond=Condition(items=[
            CondItem(
                name="项1",
                kind=C_COLOR,
                samples=[Sample(12, 34, (255, 128, 0)), Sample(56, 78, (10, 20, 30))],
            )
        ]),
    )
    pp.show_node(nd_col)
    col_texts = [l.text() for l in pp.findChildren(QLabel)]
    col_styles = [l.styleSheet() for l in pp.findChildren(QLabel)]
    check("显示采样点坐标与 RGB", any("(12, 34)" in t and "RGB(255,128,0)" in t for t in col_texts))
    check("显示第2点坐标与 RGB", any("(56, 78)" in t and "RGB(10,20,30)" in t for t in col_texts))
    check("显示色块样式", any("rgb(255,128,0)" in s for s in col_styles))

    # ---------------- 4) MainWindow 框选默认看图片 + loop.until + 画面标注 ----------------
    print("\n== 4) MainWindow 框选与画面标注 ==")
    fp = ws.new_flow(ws.root, "f")
    w = MainWindow(dpi_mode="offscreen")
    w.set_workspace(ws.root)
    w.open_flow(fp)
    tab = w.current_tab

    # 给画面区塞一张合成帧
    img_bgr = np.full((300, 400, 3), (40, 80, 120), dtype=np.uint8)
    frame = Frame(image=img_bgr)
    tab.screen.view.set_frame(frame)

    # 4a) loop.until 框选默认生成看图片模板 + 画面虚线框标注
    nd_loop = Node(type=N_LOOP, loop_mode=L_UNTIL)
    tab.nodes.flow.nodes.append(nd_loop)
    tab.nodes.reload()
    tab.nodes.select_node(nd_loop.id)
    check("loop.until 开启自动框选", tab.screen.view.auto_rect is True)

    w._on_rect(tab, 50, 60, 40, 30)
    check(
        "loop.until 框选默认写入看图片模板",
        nd_loop.until is not None
        and len(nd_loop.until.items) == 1
        and nd_loop.until.items[0].kind == C_TEMPLATE
        and bool(nd_loop.until.items[0].template),
    )
    check("看图片在画面区标出虚线搜索框", tab.screen.view._mark_rect is not None and tab.screen.view._mark_rect_dashed is True)

    # 4b) 选中看颜色节点 -> 画面区标出颜色采样点
    tab.nodes.flow.nodes.append(nd_col)
    tab.nodes.reload()
    tab.nodes.select_node(nd_col.id)
    tab.nodes.changed.emit()
    check("看颜色在画面区标出颜色点", len(tab.screen.view._color_samples) == 2)
    tab.screen.view.grab()  # 触发一次离屏 paintEvent 确保绘制无异常

    # ---------------- 5) 节点行右侧备注输入框 + 双向同步 + 撤销/持久化 ----------------
    print("\n== 5) 节点行右侧备注输入框 ==")
    ed_col = tab.nodes.note_edit_for(nd_col.id)
    check("节点行右侧有备注输入框", ed_col is not None)
    ed_col.setText("  判断首页弹窗  ")
    ed_col.editingFinished.emit()
    check("行内备注写回模型并去首尾空格", nd_col.note == "判断首页弹窗")
    check("属性面板备注同步更新", w.props._note_edit is not None and w.props._note_edit.text() == "判断首页弹窗")
    w.flush_all()
    reread_notes = [x.note for x in ws.read_flow(fp).nodes if x.id == nd_col.id]
    check("备注持久化到 .flow JSON", reread_notes == ["判断首页弹窗"], str(reread_notes))

    # 撤销恢复空备注
    check("撤销备注修改", w.undo_current() is True)
    undone_ed = tab.nodes.note_edit_for(nd_col.id)
    check("撤销后行内备注清空", undone_ed is not None and undone_ed.text() == "")

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
