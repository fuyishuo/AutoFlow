# -*- coding: utf-8 -*-
"""检测节点多路分支选择（Wait-Any）回归测试（offscreen）。

覆盖：
  1. CheckCase 模型序列化往返 + 旧版单条件兼容 + Workspace 引用重写
  2. Engine 多情况轮询（命中情况1 / 命中情况2 / 同时命中按顺序优先 / 独立 expect=False / 超时分支与 fail_on_timeout）
  3. UI 树与属性面板双向联动（点 ▸ 情况2 锚点 → 属性面板切换 + 画面框选写入情况2 + 撤销恢复）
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

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.core.capture.grabber import Frame  # noqa: E402
from AutoProject.core import control as core_control  # noqa: E402
from AutoProject.core.engine import Engine, Event, _Ctx  # noqa: E402
from AutoProject.model.nodes import (  # noqa: E402
    A_CLICK,
    A_LONGPRESS,
    C_TEMPLATE,
    C_VAR,
    CheckCase,
    CondItem,
    Condition,
    FlowFile,
    N_ACTION,
    N_CALL,
    N_CHECK,
    N_SET,
    Node,
)
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.node_list import ROLE_CHECK_CASE  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


def var_cond(var: str, op: str, val: float) -> Condition:
    return Condition(items=[CondItem(name="项1", kind=C_VAR, var=var, op=op, value=val)], expr="")


def set_node(var: str, val: float) -> Node:
    return Node(type=N_SET, var=var, op="=", value=val)


with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    # ---------------- 1) 模型序列化 + 旧版兼容 + 引用重写 ----------------
    print("== 1) 模型与引用重写 ==")
    sub_fp = ws.new_flow(ws.root, "sub_a")
    chk = Node(
        type=N_CHECK,
        timeout=0.08,
        interval=0.02,
        fail_on_timeout=True,
        cases=[
            CheckCase(name="广告弹窗", cond=var_cond("flag", "==", 1), expect=True, body=[Node(type=N_CALL, ref="sub_a.flow")]),
            CheckCase(name="加载消失", cond=var_cond("loading", "==", 1), expect=False, body=[set_node("hit", 2)]),
        ],
        otherwise=[set_node("hit", 99)],
    )
    d = chk.to_dict()
    chk2 = Node.from_dict(d)
    check("多情况往返数量", len(chk2.cases) == 2 and len(chk2.otherwise) == 1)
    check("情况名与独立 expect 往返", chk2.cases[0].name == "广告弹窗" and chk2.cases[1].expect is False)
    check("fail_on_timeout 往返", chk2.fail_on_timeout is True)

    # 旧版无 cases 的 JSON 平滑迁移
    legacy = Node.from_dict({"id": "old1", "type": "check", "cond": var_cond("x", ">", 0).to_dict(), "expect": False, "timeout": 3.0})
    cases_leg = legacy.ensure_check_cases()
    check("旧版单条件平滑迁移为情况1", len(cases_leg) == 1 and cases_leg[0].expect is False)

    # Workspace 改名重写 check.cases[i].body 里的 call 引用
    main_fp = ws.root / "main.flow"
    ws.write_flow(main_fp, FlowFile(name="main", nodes=[chk]))
    ws.rename(sub_fp, "sub_b")
    rewritten = ws.read_flow(main_fp)
    check("目录/文件改名重写 check 情况分支内引用", rewritten.nodes[0].cases[0].body[0].ref == "sub_b.flow")

    # ---------------- 2) Engine 多路分支执行 ----------------
    print("\n== 2) Engine 多路分支执行 ==")
    dummy_frame = Frame(image=np.zeros((20, 20, 3), dtype=np.uint8))

    def run_check_node(node: Node, init_vars: dict[str, float]) -> tuple[dict[str, float], Optional[Exception]]:
        events: list[Event] = []
        eng = Engine(ws, hook=events.append)
        eng._grab = lambda _ctx: dummy_frame
        ctx = _Ctx(win=None, title="None", variables=dict(init_vars))
        err = None
        try:
            eng._run_nodes([node], ctx, depth=0)
        except Exception as e:
            err = e
        return ctx.variables, err

    def make_multi(fail_on_timeout: bool = False, with_timeout_body: bool = True) -> Node:
        return Node(
            type=N_CHECK,
            timeout=0.06,
            interval=0.02,
            fail_on_timeout=fail_on_timeout,
            cases=[
                CheckCase(name="情况A", cond=var_cond("a", "==", 1), expect=True, body=[set_node("out", 1)]),
                CheckCase(name="情况B", cond=var_cond("b", "==", 1), expect=False, body=[set_node("out", 2)]),
            ],
            otherwise=[set_node("out", 9)] if with_timeout_body else [],
        )

    # 命中情况A
    vs, err = run_check_node(make_multi(), {"a": 1, "b": 1})
    check("命中情况A", err is None and vs.get("out") == 1, str((vs, err)))

    # 命中情况B（expect=False：b != 1 即条件不成立 = 消失）
    vs, err = run_check_node(make_multi(), {"a": 0, "b": 0})
    check("命中情况B（独立 expect=False）", err is None and vs.get("out") == 2, str((vs, err)))

    # 同时命中 A 与 B -> 按顺序优先走 A
    vs, err = run_check_node(make_multi(), {"a": 1, "b": 0})
    check("同时命中按列表顺序优先走情况A", err is None and vs.get("out") == 1, str((vs, err)))

    # 全部超时 + 有超时分支 + fail_on_timeout=False -> 走超时分支且不报错
    vs, err = run_check_node(make_multi(fail_on_timeout=False, with_timeout_body=True), {"a": 0, "b": 1})
    check("超时走超时分支且正常继续", err is None and vs.get("out") == 9, str((vs, err)))

    # 全部超时 + 有超时分支 + fail_on_timeout=True -> 走超时分支后再按失败行为报错
    vs, err = run_check_node(make_multi(fail_on_timeout=True, with_timeout_body=True), {"a": 0, "b": 1})
    check("fail_on_timeout=True 先走超时分支再报错", err is not None and vs.get("out") == 9, str((vs, err)))

    # 全部超时 + 无超时分支 -> 兼容旧行为直接报错
    vs, err = run_check_node(make_multi(fail_on_timeout=False, with_timeout_body=False), {"a": 0, "b": 1})
    check("无超时分支时兼容旧行为直接报错", err is not None, str(err))

    # ---------------- 3) UI 双向联动 + 框选写入选中情况 ----------------
    print("\n== 3) UI 双向联动 ==")
    ui_fp = ws.new_flow(ws.root, "ui_check")
    w = MainWindow(dpi_mode="offscreen")
    w.set_workspace(ws.root)
    w.open_flow(ui_fp)
    tab = w.current_tab
    tab.screen.view.set_frame(Frame(image=np.full((200, 200, 3), (30, 60, 90), dtype=np.uint8)))

    n_ui = Node(type=N_CHECK, timeout=5.0)
    n_ui.ensure_check_cases()
    n_ui.add_check_case("广告弹窗")
    tab.nodes.flow.nodes.append(n_ui)
    tab.nodes.reload()
    tab.nodes.changed.emit()

    # 找到「▸ 广告弹窗·等出现」锚点行并点击选中
    top_item = tab.nodes.topLevelItem(0)
    check("检测节点展开为 2 个情况 + 1 个超时 = 3 个子锚点", top_item.childCount() == 3, str(top_item.childCount()))
    case2_anchor = top_item.child(1)
    check("锚点携带 check_case=(node, 1)", tab.nodes.check_case_for(case2_anchor) == (n_ui, 1))

    tab.nodes.setCurrentItem(case2_anchor)
    check("点击情况2锚点自动切换 _ap2_cur_case=1", getattr(n_ui, "_ap2_cur_case", -1) == 1)

    # 画面框选 -> 应写入情况2，不动情况1
    w._on_rect(tab, 20, 20, 40, 30)
    check(
        "框选直接写入情况2的模板",
        bool(n_ui.cases[1].cond.items[0].template) and not n_ui.cases[0].cond.items[0].template,
    )

    # 撤销恢复
    check("撤销恢复情况2未设模板", w.undo_current() is True and not tab.nodes.flow.nodes[0].cases[1].cond.items[0].template)

    # ---------------- 4) 模板命中坐标 + 快捷点击/长按 + 偏移量 + 子节点复用 + 搜索范围 ----------------
    print("\n== 4) 模板命中动作与偏移量 ==")
    import cv2

    # 造一张带明显特征块（60, 80 处 20x20 亮块）的合成帧 + 对应模板
    scene = np.zeros((200, 200, 3), dtype=np.uint8)
    # 画一个带渐变的 20x20 图案，确保 TM_CCOEFF_NORMED 唯一高亮命中 (60,80) -> 中心 (70,90)
    patch = np.zeros((20, 20, 3), dtype=np.uint8)
    for yy in range(20):
        for xx in range(20):
            patch[yy, xx] = (xx * 12, yy * 12, (xx + yy) * 6)
    scene[80:100, 60:80] = patch
    cv2.imwrite(str(ws.asset_path("btn.png")), patch)
    tpl_frame = Frame(image=scene)

    clicks_log: list[tuple] = []
    orig_click = core_control.click
    orig_lp = core_control.long_press
    core_control.click = lambda fr, x, y, duration=0.1: clicks_log.append(("click", x, y, duration))
    core_control.long_press = lambda fr, x, y, hold=1.0: clicks_log.append(("longpress", x, y, hold))
    try:
        tpl_item = CondItem(name="项1", kind=C_TEMPLATE, template="btn.png", search=None, threshold=0.9)
        chk_hit = Node(
            type=N_CHECK,
            timeout=0.1,
            interval=0.02,
            cases=[
                CheckCase(
                    name="点按钮",
                    cond=Condition(items=[tpl_item], expr=""),
                    expect=True,
                    hit_action=A_CLICK,
                    offset=[15, -5],
                    duration=0.2,
                    body=[
                        Node(type=N_ACTION, action=A_LONGPRESS, use_last_hit=True, offset=[-10, 20], hold=1.5),
                    ],
                )
            ],
        )
        # 往返序列化校验
        chk_rt = Node.from_dict(chk_hit.to_dict())
        check("hit_action / offset 序列化往返", chk_rt.cases[0].hit_action == A_CLICK and chk_rt.cases[0].offset == [15, -5])
        check("action use_last_hit 序列化往返", chk_rt.cases[0].body[0].use_last_hit is True and chk_rt.cases[0].body[0].offset == [-10, 20])

        eng2 = Engine(ws, hook=lambda _e: None)
        eng2._grab = lambda _c: tpl_frame
        ctx2 = _Ctx(win=None, title="None")
        eng2._run_nodes([chk_rt], ctx2, depth=0)

        check("命中中心写入 ctx.last_hit_point=(70,90)", ctx2.last_hit_point == (70, 90), str(ctx2.last_hit_point))
        check("命中快捷点击坐标=(85,85)", len(clicks_log) >= 1 and clicks_log[0] == ("click", 85, 85, 0.2), str(clicks_log))
        check("子动作复用上次命中长按=(60,110)", len(clicks_log) == 2 and clicks_log[1] == ("longpress", 60, 110, 1.5), str(clicks_log))
    finally:
        core_control.click = orig_click
        core_control.long_press = orig_lp

    # UI 文案已去掉「只看不点」且搜索范围可切换
    check("属性面板标题已去掉「只看不点」", w.props._header(Node(type=N_CHECK)) == "检测")
    it_scope = CondItem(name="项1", kind=C_TEMPLATE, template="btn.png", search=[10, 10, 50, 50])
    n_sc = Node(type=N_CHECK, cases=[CheckCase(name="情况1", cond=Condition(items=[it_scope]))])
    w.props.show_node(n_sc)
    w.props._set_template_scope(n_sc, it_scope, "full")
    check("搜索范围切到全屏 -> search=None", it_scope.search is None)
    w.props._set_template_scope(n_sc, it_scope, "near")
    check("搜索范围切回框选附近 -> 恢复原 search", it_scope.search == [10, 10, 50, 50])

    # ---------------- 5) 情况行内备注 + 拖拽换序 ----------------
    print("\n== 5) 情况行内备注与拖拽换序 ==")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QAbstractItemView

    n_ord = tab.nodes.flow.nodes[0]
    n_ord.add_check_case("情况3")
    tab.nodes.reload()
    tab.nodes.changed.emit()

    chk_item = tab.nodes.topLevelItem(0)
    c0_item, c1_item, c2_item, to_item = (
        chk_item.child(0), chk_item.child(1), chk_item.child(2), chk_item.child(3)
    )
    check("情况锚点可拖拽，超时锚点不可拖拽", bool(c0_item.flags() & Qt.ItemIsDragEnabled) and not bool(to_item.flags() & Qt.ItemIsDragEnabled))

    # 情况行内备注写回 + 属性面板同步 + JSON 持久化
    tab.nodes.setCurrentItem(c1_item)
    c1_ed = tab.nodes.case_note_edit_for(n_ord.id, 1)
    check("情况行存在行内备注框", c1_ed is not None)
    c1_ed.setText("  出现弹窗时关掉  ")
    c1_ed.editingFinished.emit()
    check("情况行内备注写回模型", n_ord.cases[1].note == "出现弹窗时关掉")
    check("属性面板情况备注同步", w.props._case_note_edit is not None and w.props._case_note_edit.text() == "出现弹窗时关掉")
    w.flush_all()
    check("情况备注持久化到 JSON", ws.read_flow(ui_fp).nodes[0].cases[1].note == "出现弹窗时关掉")

    # 拖拽换序：把情况3（索引2）拖到情况1（索引0）上方
    idx_drop = tab.nodes._resolve_case_drop(n_ord, c0_item, QAbstractItemView.AboveItem)
    check("解析拖到情况1上方 -> 0", idx_drop == 0, str(idx_drop))
    check("move_check_case 2 -> 0 成功", tab.nodes.move_check_case(n_ord, 2, idx_drop) is True)
    check("顺序变为 [情况3, 情况1, 广告弹窗]", [c.name for c in n_ord.cases] == ["情况3", "情况1", "广告弹窗"], str([c.name for c in n_ord.cases]))

    # 拖到超时上方 -> 移到末尾
    chk_item = tab.nodes.topLevelItem(0)
    to_item = chk_item.child(3)
    idx_end = tab.nodes._resolve_case_drop(n_ord, to_item, QAbstractItemView.AboveItem)
    check("拖到超时上方 -> 移到末尾", idx_end == 3 and tab.nodes.move_check_case(n_ord, 0, idx_end) is True)
    check("顺序变为 [情况1, 广告弹窗, 情况3]", [c.name for c in n_ord.cases] == ["情况1", "广告弹窗", "情况3"], str([c.name for c in n_ord.cases]))

    # ---------------- 6) 情况条件已设置正常显示 / 未设置低亮显示 ----------------
    print("\n== 6) 情况条件高亮/低亮状态 ==")
    n_ord.cases[0].cond = Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="")], expr="")
    n_ord.cases[1].cond = Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="btn.png")], expr="")
    n_ord.cases[2].cond = Condition(items=[CondItem(name="项1", kind=C_VAR, var="hp", op=">", value=0)], expr="")
    tab.nodes.reload()
    chk_item = tab.nodes.topLevelItem(0)
    w0 = tab.nodes.itemWidget(chk_item.child(0), 0)
    w1 = tab.nodes.itemWidget(chk_item.child(1), 0)
    w2 = tab.nodes.itemWidget(chk_item.child(2), 0)
    check("未设条件的情况低亮显示 (#a8a8a8)", "#a8a8a8" in w0.label_widget.styleSheet(), w0.label_widget.styleSheet())
    check("已设看图片的情况正常显示", "#a8a8a8" not in w1.label_widget.styleSheet(), w1.label_widget.styleSheet())
    check("已设变量条件的情况正常显示", "#a8a8a8" not in w2.label_widget.styleSheet(), w2.label_widget.styleSheet())

    # ---------------- 7) 添加/删除情况不跳回首行 ----------------
    print("\n== 7) 添加/删除情况保持当前节点选中 ==")
    head_set = set_node("net_err", 0)
    tab.nodes.flow.nodes.insert(0, head_set)
    tab.nodes.reload()
    tab.nodes.changed.emit()
    tab.nodes.select_check_case(n_ord.id, len(n_ord.cases) - 1)
    w.props.show_node(n_ord)
    w.show()
    app.processEvents()

    # 模拟点击「＋情况」和「删除」按钮
    from PySide6.QtWidgets import QPushButton
    add_btns = [b for b in w.props.findChildren(QPushButton) if b.text() == "＋情况"]
    check("找到「＋情况」按钮", len(add_btns) == 1)
    add_btns[0].setFocus()
    add_btns[0].click()
    app.processEvents()
    check("点「＋情况」后仍停在检测节点（未跳回首行）", tab.nodes.selected_node() is not None and tab.nodes.selected_node().id == n_ord.id)

    del_btns = [b for b in w.props.findChildren(QPushButton) if b.text() == "删除"]
    del_btns[0].setFocus()
    del_btns[0].click()
    app.processEvents()
    check("点「删除」最后一条情况后仍停在检测节点", tab.nodes.selected_node() is not None and tab.nodes.selected_node().id == n_ord.id)

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
