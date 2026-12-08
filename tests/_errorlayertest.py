# -*- coding: utf-8 -*-
"""回归测试：硬错误 vs 业务失败分层、失败详情透传（含备注与 _last_error）、属性面板失败行为显隐。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT.parent))

import numpy as np
from PySide6.QtWidgets import QApplication, QComboBox

from AutoFlow.core.capture import Frame
from AutoFlow.core.engine import Engine, FlowReturn, RunError, StepFailed, _Ctx
from AutoFlow.core.recognize.evaluator import CondConfigError, Evaluator
from AutoFlow.model.nodes import (
    C_TEMPLATE,
    C_VAR,
    CondItem,
    Condition,
    FlowFile,
    N_ACTION,
    N_BREAK,
    N_CALL,
    N_CHECK,
    N_IF,
    N_LOOP,
    N_PRINT,
    N_PYTHON,
    N_READ,
    N_RETURN,
    N_SET,
    N_STOP,
    Node,
)
from AutoFlow.model.workspace import Workspace
from AutoFlow.ui.props_panel import PropsPanel


def test_hard_errors_never_swallowed() -> None:
    """语法/配置/代码/模板缺失等硬错误，即便 on_fail='return_false' 或 'skip' 也必须直接抛 RunError。"""
    img = np.full((60, 60, 3), 255, dtype=np.uint8)
    frame = Frame(image=img)

    with tempfile.TemporaryDirectory() as td:
        ws = Workspace(Path(td))
        ws.ensure()
        eng = Engine(ws)
        eng._grab = lambda _ctx: frame  # type: ignore[method-assign]

        # 1) set 除零（硬错误）
        for mode in ("return_false", "skip"):
            ctx = _Ctx(win=None)
            try:
                eng._run_nodes([
                    Node(type=N_SET, var="x", op="=", value_expr="1 / 0", note="除零测试", on_fail=mode)
                ], ctx, 0)
                raise AssertionError(f"除零应直接抛 RunError (on_fail={mode})")
            except RunError as e:
                assert "除零测试" in str(e)

        # 2) Python 未捕获异常（硬错误）
        ctx = _Ctx(win=None)
        try:
            eng._run_nodes([
                Node(type=N_PYTHON, code="x = 1 / 0", note="脚本除零", on_fail="return_false")
            ], ctx, 0)
            raise AssertionError("Python 除零应直接抛 RunError")
        except RunError as e:
            assert "脚本除零" in str(e)

        # 3) call 引用不存在的 .flow（硬错误）
        ctx = _Ctx(win=None)
        try:
            eng._run_nodes([
                Node(type=N_CALL, ref="missing.flow", on_fail="return_false")
            ], ctx, 0)
            raise AssertionError("引用缺失应直接抛 RunError")
        except RunError as e:
            assert "missing.flow" in str(e)

        # 4) 条件里模板图缺失（硬错误）
        cond_missing_tpl = Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="not_exist.png")])
        ctx = _Ctx(win=None)
        try:
            eng._run_nodes([
                Node(type=N_CHECK, cond=cond_missing_tpl, timeout=0.05, on_fail="return_false")
            ], ctx, 0)
            raise AssertionError("模板缺失应直接抛 RunError")
        except RunError as e:
            assert "not_exist.png" in str(e)

        # 5) 条件里变量表达式语法错误（硬错误）
        evr = Evaluator(ws.assets_dir)
        cond_bad_var = Condition(items=[CondItem(name="项1", kind=C_VAR, var="1 / 0", op=">", value=0)])
        try:
            evr.evaluate(cond_bad_var, frame, {})
            raise AssertionError("变量表达式除零应抛 CondConfigError")
        except CondConfigError:
            pass


def test_business_failures_and_last_error() -> None:
    """业务失败走 on_fail，且备注、失败原因自动透传到父流与 {_last_error}。"""
    img = np.full((60, 60, 3), 255, dtype=np.uint8)
    frame = Frame(image=img)

    with tempfile.TemporaryDirectory() as td:
        ws = Workspace(Path(td))
        ws.ensure()

        # 子流 A：手动返回失败 + 备注
        ws.write_flow(ws.root / "sub_manual.flow", FlowFile(name="sub_manual", nodes=[
            Node(type=N_RETURN, return_ok=False, note="背包已满"),
        ]))

        # 子流 B：OCR 未读到数字 + on_fail="return_false" + 备注
        ws.write_flow(ws.root / "sub_ocr.flow", FlowFile(name="sub_ocr", nodes=[
            Node(type=N_READ, var="gems", region=[0, 0, 20, 20], note="读宝石数", on_fail="return_false"),
        ]))

        class _NoneOCR:
            def read_digits(self, frame, region, rotate=0):
                return None

        eng = Engine(ws)
        eng._grab = lambda _ctx: frame  # type: ignore[method-assign]
        eng._ocr = _NoneOCR()  # type: ignore[assignment]

        # 1) 父流调用 sub_manual（不传播失败），检查 _last_error 与打印
        printed: list[str] = []
        eng.hook = lambda ev: printed.append(ev.text) if ev.kind == "print" else None
        ctx = _Ctx(win=None)
        eng._run_nodes([
            Node(type=N_CALL, ref="sub_manual.flow", fail_on_false=False),
            Node(type=N_PRINT, message="原因={_last_error}"),
        ], ctx, 0)
        assert "背包已满" in ctx.last_error
        assert any("背包已满" in p for p in printed), printed

        # 2) 父流调用 sub_ocr（传播失败 + return_false），向上透传原因
        ctx2 = _Ctx(win=None)
        try:
            eng._run_nodes([
                Node(type=N_CALL, ref="sub_ocr.flow", fail_on_false=True, on_fail="return_false")
            ], ctx2, 0)
            raise AssertionError("应级联抛出 FlowReturn(False)")
        except FlowReturn as r:
            assert r.ok is False
            assert "读宝石数" in r.reason
            assert "OCR 没读到数字" in r.reason

        # 3) Python fail() + on_fail="skip" 跳过并写入 _last_error
        ctx3 = _Ctx(win=None)
        eng._run_nodes([
            Node(type=N_PYTHON, code="fail('金币不足')", note="校验金币", on_fail="skip"),
            Node(type=N_SET, var="after", op="=", value=1),
        ], ctx3, 0)
        assert ctx3.variables.get("after") == 1.0
        assert "金币不足" in ctx3.last_error


def test_props_panel_on_fail_visibility() -> None:
    """只有 4 类业务失败节点显示失败行为下拉框，其余节点隐藏。"""
    app = QApplication.instance() or QApplication([])
    panel = PropsPanel()

    def _has_fail_combo(node: Node) -> bool:
        panel.show_node(node)
        for cb in panel.findChildren(QComboBox):
            items = [cb.itemData(i) for i in range(cb.count())]
            if "return_false" in items and "skip" in items and "stop" in items:
                return True
        return False

    for t in (N_CHECK, N_CALL, N_READ, N_PYTHON):
        assert _has_fail_combo(Node(type=t)), f"{t} 应显示失败行为下拉框"

    for t in (N_ACTION, N_IF, N_LOOP, N_SET, N_PRINT, N_RETURN, N_BREAK, N_STOP):
        assert not _has_fail_combo(Node(type=t)), f"{t} 不应显示失败行为下拉框"

    app.processEvents()


def test_branch_fail_annotations() -> None:
    """检测的 ▸ 超时 和调用子流的 ▸ 失败 分支应动态标注自动返回失败/报错停止/跳过及醒目颜色。"""
    from AutoFlow.ui.node_list import NodeList

    app = QApplication.instance() or QApplication([])
    chk_empty = Node(type=N_CHECK, on_fail="return_false")
    chk_with_body = Node(
        type=N_CHECK,
        on_fail="stop",
        fail_on_timeout=True,
        otherwise=[Node(type=N_PRINT, message="timeout")],
    )
    call_prop = Node(type=N_CALL, ref="a.flow", fail_on_false=True, on_fail="return_false")
    call_no_prop = Node(type=N_CALL, ref="b.flow", fail_on_false=False, on_fail="return_false")

    nl = NodeList()
    nl.set_flow(FlowFile(name="t", nodes=[chk_empty, chk_with_body, call_prop, call_no_prop]))

    top0 = nl.topLevelItem(0)
    timeout0 = top0.child(top0.childCount() - 1)
    assert "空 → 自动返回失败" in timeout0.text(0), timeout0.text(0)
    assert timeout0.foreground(0).color().name().lower() == "#e11d48"

    top1 = nl.topLevelItem(1)
    timeout1 = top1.child(top1.childCount() - 1)
    assert "1 → 后报错停止" in timeout1.text(0), timeout1.text(0)
    assert timeout1.foreground(0).color().name().lower() == "#dc2626"

    top2 = nl.topLevelItem(2)
    fail2 = top2.child(1)
    assert "空 → 自动返回失败" in fail2.text(0), fail2.text(0)
    assert fail2.foreground(0).color().name().lower() == "#e11d48"

    top3 = nl.topLevelItem(3)
    fail3 = top3.child(1)
    assert fail3.text(0) == "▸ 失败（空）", fail3.text(0)
    assert fail3.foreground(0).color().name().lower() == "#7a7a7a"
    app.processEvents()


def test_reload_preserves_expand_state() -> None:
    """右侧改属性触发 reload() 时，编辑区所有手动展开/折叠的节点与分支应保持原样，不自动折回。"""
    from AutoFlow.ui.node_list import NodeList

    app = QApplication.instance() or QApplication([])
    chk = Node(type=N_CHECK, on_fail="return_false")
    if_nd = Node(type=N_IF, then=[Node(type=N_PRINT, message="hi")])

    nl = NodeList()
    nl.set_flow(FlowFile(name="t", nodes=[chk, if_nd]))

    # 首次加载：非空分支默认展开；手动展开 chk，手动折叠 if_nd 的非空 then 分支
    it_chk = nl.topLevelItem(0)
    it_if = nl.topLevelItem(1)
    it_if_then = it_if.child(0)
    assert it_if_then.isExpanded() is True

    it_chk.setExpanded(True)
    it_if.setExpanded(True)
    it_if_then.setExpanded(False)
    nl.select_node(chk.id)

    # 模拟右侧把失败行为改成 stop 并触发 reload
    chk.on_fail = "stop"
    nl.reload()

    it_chk2 = nl.topLevelItem(0)
    it_if2 = nl.topLevelItem(1)
    it_if_then2 = it_if2.child(0)
    assert it_chk2.isExpanded() is True, "检测节点刷新后不应自动折回"
    assert it_if2.isExpanded() is True, "如果节点刷新后应保持展开"
    assert it_if_then2.isExpanded() is False, "手动折叠的非空分支刷新后不应被强制重新展开"
    assert "空 → 报错停止" in it_chk2.child(it_chk2.childCount() - 1).text(0)
    app.processEvents()


if __name__ == "__main__":
    test_hard_errors_never_swallowed()
    test_business_failures_and_last_error()
    test_props_panel_on_fail_visibility()
    test_branch_fail_annotations()
    test_reload_preserves_expand_state()
    print("ALL ERROR LAYER TESTS PASSED")
