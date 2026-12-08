# -*- coding: utf-8 -*-
"""回归测试：读数字节点（N_READ）旋转角度、任意角度旋转算法、预览与引擎透传。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT.parent))

import numpy as np
from PySide6.QtWidgets import QApplication, QPushButton, QSpinBox

from AutoFlow.core.capture import Frame
from AutoFlow.core.engine import Engine, _Ctx
from AutoFlow.core.recognize.ocr import (
    crop_region,
    format_rotate_label,
    normalize_rotate,
    rotate_image,
)
from AutoFlow.model.nodes import FlowFile, N_READ, Node
from AutoFlow.ui.node_list import NodeList
from AutoFlow.ui.props_panel import PropsPanel


def test_normalize_and_format() -> None:
    assert normalize_rotate(0) == 0.0
    assert normalize_rotate("none") == 0.0
    assert normalize_rotate("ccw90") == -90.0
    assert normalize_rotate("cw90") == 90.0
    assert normalize_rotate("180") == 180.0
    assert normalize_rotate(-180) == 180.0
    assert normalize_rotate(270) == -90.0
    assert normalize_rotate(-270) == 90.0
    assert normalize_rotate(-15) == -15.0

    assert format_rotate_label(0) == ""
    assert format_rotate_label(-90) == "↺90°"
    assert format_rotate_label(90) == "↻90°"
    assert format_rotate_label(180) == "180°"
    assert format_rotate_label(-15) == "↺15°"
    assert format_rotate_label(25) == "↻25°"


def test_rotate_image() -> None:
    # 构造 20x40 的浅底图，并在左上角放一个深色标记块便于验证旋转方向
    img = np.full((20, 40, 3), 240, dtype=np.uint8)
    img[0:5, 0:6] = (10, 20, 30)

    r0 = rotate_image(img, 0)
    assert r0.shape == (20, 40, 3)

    # 逆时针 90°：宽 40 高 20 → 高 40 宽 20，原左上角转到左下角
    rccw = rotate_image(img, -90)
    assert rccw.shape == (40, 20, 3)
    assert tuple(int(v) for v in rccw[39, 0]) == (10, 20, 30)

    # 顺时针 90°：原左上角转到右上角
    rcw = rotate_image(img, 90)
    assert rcw.shape == (40, 20, 3)
    assert tuple(int(v) for v in rcw[0, 19]) == (10, 20, 30)

    # 180°：原左上角转到右下角
    r180 = rotate_image(img, 180)
    assert r180.shape == (20, 40, 3)
    assert tuple(int(v) for v in r180[19, 39]) == (10, 20, 30)

    # 任意角度 -30°：画布自动扩大，且四角用背景中值色（240）填充而非纯黑（0）
    r30 = rotate_image(img, -30)
    assert r30.shape[0] > 20 and r30.shape[1] > 40
    assert int(r30[0, 0, 0]) >= 220

    # 灰度图任意角度也用背景中值色补边
    gray = np.full((20, 40), 245, dtype=np.uint8)
    gray[8:12, 15:25] = 20
    g15 = rotate_image(gray, 15)
    assert g15.shape[0] > 20 and g15.shape[1] > 40
    assert int(g15[0, 0]) >= 220


def test_node_serialization() -> None:
    n0 = Node(type=N_READ, var="gems", region=[10, 20, 30, 50], rotate=0)
    d0 = n0.to_dict()
    assert "rotate" not in d0
    assert Node.from_dict(d0).rotate == 0

    n1 = Node(type=N_READ, var="gems", region=[10, 20, 30, 50], rotate=-90)
    d1 = n1.to_dict()
    assert d1["rotate"] == -90
    assert Node.from_dict(d1).rotate == -90

    # 兼容字符串旧值
    assert Node.from_dict({"type": N_READ, "var": "x", "rotate": "ccw90"}).rotate == -90
    assert Node.from_dict({"type": N_READ, "var": "x", "rotate": "cw90"}).rotate == 90
    assert Node.from_dict({"type": N_READ, "var": "x", "rotate": "180"}).rotate == 180
    assert Node.from_dict({"type": N_READ, "var": "x", "rotate": -180}).rotate == 180


def test_engine_passes_rotate() -> None:
    captured = {}

    class _FakeOCR:
        def read_digits(self, frame, region, rotate=0):
            captured["region"] = region
            captured["rotate"] = rotate
            return 42

    img = np.full((100, 100, 3), 255, dtype=np.uint8)
    frame = Frame(image=img)

    import tempfile
    from AutoFlow.model.workspace import Workspace

    with tempfile.TemporaryDirectory() as td:
        eng = Engine(Workspace(Path(td)))
        eng._ocr = _FakeOCR()  # type: ignore[assignment]
        eng._grab = lambda _ctx: frame  # type: ignore[method-assign]

        ctx = _Ctx(win=None, title="屏幕")
        nd = Node(type=N_READ, var="gems", region=[10, 20, 30, 40], rotate=-90)
        eng._do_read(nd, ctx)
        assert captured["region"] == (10, 20, 30, 40)
        assert captured["rotate"] == -90
        assert ctx.variables["gems"] == 42.0


def test_ui_controls_and_preview() -> None:
    app = QApplication.instance() or QApplication([])
    img = np.full((120, 120, 3), 240, dtype=np.uint8)
    img[30:70, 20:50] = (30, 120, 200)
    frame = Frame(image=img)
    assert crop_region(frame, (20, 30, 30, 40)) is not None

    nd = Node(type=N_READ, var="gems", region=[20, 30, 30, 40], rotate=0)
    flow = FlowFile(name="t", nodes=[nd])

    nl = NodeList()
    nl.set_flow(flow)
    assert "读 gems" in nl.label(nd)
    assert "↺90°" not in nl.label(nd)

    props = PropsPanel()
    props.set_frame_provider(lambda: frame)
    props.show_node(nd)

    # 找到旋转角度 spinbox 与 ↺90° 快捷按钮
    spins = props.findChildren(QSpinBox)
    assert len(spins) == 1
    sp = spins[0]
    assert sp.value() == 0

    btn_ccw = next(b for b in props.findChildren(QPushButton) if b.text() == "↺90°")
    btn_ccw.click()
    assert nd.rotate == -90
    assert sp.value() == -90
    assert "↺90°" in nl.label(nd)

    # 自定义角度 -15°
    sp.setValue(-15)
    assert nd.rotate == -15
    assert "↺15°" in nl.label(nd)

    # 刷新画面预览不抛异常
    props.refresh_frame_preview()
    app.processEvents()


if __name__ == "__main__":
    test_normalize_and_format()
    test_rotate_image()
    test_node_serialization()
    test_engine_passes_rotate()
    test_ui_controls_and_preview()
    print("ALL OCR ROTATE TESTS PASSED")
