"""右侧属性面板：显示选中节点的参数。

按节点类型切换显示哪些字段。改动立即写回模型并发 changed 信号。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..model.nodes import (
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    C_COLOR,
    C_TEMPLATE,
    C_VAR,
    L_TIMES,
    L_UNTIL,
    N_ACTION,
    N_CALL,
    N_IF,
    N_LOOP,
    N_READ,
    N_SET,
    N_STOP,
    N_BREAK,
    N_RETURN,
    N_CHECK,
    CondItem,
    Condition,
    Node,
)


class _NoAccidentalWheelFilter(QObject):
    """防止在属性面板滚动鼠标滚轮时，误改路过的 QComboBox / QSpinBox。

    只有当控件已获得键盘焦点时才允许滚轮修改其值；否则忽略事件让外层 QScrollArea 正常滚动。
    """

    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:
        if ev.type() == QEvent.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox)):
            if not obj.hasFocus():
                ev.ignore()
                return True
        return False


class _ImagePreviewDialog(QDialog):
    """点击模板缩略图后弹出的原图预览框。"""

    def __init__(self, pix: QPixmap, title: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignCenter)
        screen = self.screen().availableGeometry() if self.screen() else None
        max_w = int(screen.width() * 0.8) if screen else 1000
        max_h = int(screen.height() * 0.8) if screen else 700
        if pix.width() > max_w or pix.height() > max_h:
            shown = pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        else:
            shown = pix
        lbl.setPixmap(shown)
        lay.addWidget(lbl)
        info = QLabel(f"原图尺寸：{pix.width()} × {pix.height()} px")
        info.setAlignment(Qt.AlignCenter)
        info.setStyleSheet("color:#666; font-size:12px;")
        lay.addWidget(info)


class _ClickableImageLabel(QLabel):
    """可点击放大查看原图的缩略图标签。"""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(ev)


class PropsPanel(QWidget):
    changed = Signal()
    item_selected = Signal()            # 切换条件项列表选中行（供画面区刷新标注）
    pick_point_requested = Signal(Node)
    pick_rect_requested = Signal(Node)
    pick_rect_for = Signal(Node, str)   # (节点, 项名)
    browse_ref_requested = Signal(Node)

    THUMB_MAX_W = 240
    THUMB_MAX_H = 150

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._node: Optional[Node] = None
        self._active_cond = None
        self._ws = None
        self._note_edit: Optional[QLineEdit] = None
        self._case_note_edit: Optional[QLineEdit] = None
        self.last_coalesce_key: Optional[str] = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._title = QLabel("未选中节点")
        self._title.setStyleSheet("font-weight:600; padding:4px;")
        self._layout.addWidget(self._title)

        self._wheel_guard = _NoAccidentalWheelFilter(self)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 4, 0)
        self._scroll.setWidget(self._body)
        self._layout.addWidget(self._scroll, 1)

    def set_workspace(self, ws) -> None:
        self._ws = ws
        if self._node is not None:
            self._rebuild()

    def _resolve_asset(self, name: str) -> Optional[Path]:
        if not name or self._ws is None:
            return None
        return self._ws.asset_path(name)

    def clear(self) -> None:
        self._node = None
        self._title.setText("未选中节点")
        self._rebuild()

    def show_node(self, n: Optional[Node]) -> None:
        self._node = n
        self._title.setText(self._header(n) if n else "未选中节点")
        self._rebuild()

    @staticmethod
    def _header(n: Node) -> str:
        return {
            N_ACTION: "动作节点",
            N_CALL: "调用节点",
            N_IF: "判断节点",
            N_LOOP: "循环节点",
            N_READ: "读取变量",
            N_SET: "变量运算",
            N_STOP: "停止流程",
            N_BREAK: "跳出循环",
            N_RETURN: "返回结果",
            N_CHECK: "检测",
        }.get(n.type, n.type)

    def sync_note(self, n: Optional[Node]) -> None:
        """节点列表右侧行内修改备注时，同步刷新属性面板里的节点/情况备注框（不重建整个面板）。"""
        if n is None or self._node is None or n.id != self._node.id:
            return
        if self._note_edit is not None and self._note_edit.text() != n.note:
            self._note_edit.blockSignals(True)
            self._note_edit.setText(n.note)
            self._note_edit.blockSignals(False)
        if self._case_note_edit is not None and n.type == N_CHECK and n.cases:
            ci = max(0, min(int(getattr(n, "_ap2_cur_case", 0) or 0), len(n.cases) - 1))
            cnote = n.cases[ci].note
            if self._case_note_edit.text() != cnote:
                self._case_note_edit.blockSignals(True)
                self._case_note_edit.setText(cnote)
                self._case_note_edit.blockSignals(False)

    def _rebuild(self) -> None:
        self._note_edit = None
        self._case_note_edit = None
        # 若当前焦点在即将被销毁的子控件上，先把焦点留在面板容器上，防止 Qt 把焦点转移到节点树第一行
        fw = self.focusWidget()
        if fw is not None and self._body.isAncestorOf(fw):
            self._scroll.setFocus(Qt.OtherFocusReason)
        # 彻底清空：必须先 hide() 再 setParent(None)，否则可见子控件脱离父级瞬间会闪现为顶层小弹窗
        while self._body_layout.count():
            it = self._body_layout.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            sub = it.layout()
            if sub is not None:
                while sub.count():
                    c = sub.takeAt(0)
                    cw = c.widget()
                    if cw:
                        cw.hide()
                        cw.setParent(None)
                        cw.deleteLater()
                sub.deleteLater()

        n = self._node
        if n is None:
            tip = QLabel("在左侧节点列表里选中一行，这里显示它的参数。")
            tip.setWordWrap(True)
            tip.setStyleSheet("color:#888; padding:8px;")
            self._body_layout.addWidget(tip)
            return

        form = QFormLayout()

        chk = QCheckBox("启用")
        chk.setChecked(n.enabled)
        chk.stateChanged.connect(lambda _=0: self._set("enabled", chk.isChecked()))
        form.addRow("", chk)

        cb_fail = QComboBox()
        cb_fail.addItem("失败则停止", "stop")
        cb_fail.addItem("失败则跳过", "skip")
        cb_fail.addItem("失败则返回失败（子流）", "return_false")
        cb_fail.setCurrentIndex(max(0, cb_fail.findData(n.on_fail)))
        cb_fail.currentIndexChanged.connect(
            lambda _=0: self._set("on_fail", cb_fail.currentData())
        )
        form.addRow("失败行为", cb_fail)

        ed_note = QLineEdit(n.note)
        ed_note.setPlaceholderText("可选，写明这一步的作用")
        ed_note.editingFinished.connect(lambda e=ed_note: self._set("note", e.text().strip()))
        self._note_edit = ed_note
        form.addRow("备注", ed_note)

        if n.type == N_ACTION:
            self._build_action(n, form)
        elif n.type == N_CALL:
            self._build_call(n, form)
        elif n.type == N_IF:
            self._build_if(n, form)
        elif n.type == N_LOOP:
            self._build_loop(n, form)
        elif n.type == N_READ:
            self._build_read(n, form)
        elif n.type == N_SET:
            self._build_set(n, form)
        elif n.type == N_CHECK:
            self._build_check(n, form)
        elif n.type == N_BREAK:
            self._build_break(n, form)
        elif n.type == N_RETURN:
            self._build_return(n, form)
        elif n.type == N_STOP:
            form.addRow("", QLabel("执行到这里时，整个流程停止（等你接手）"))

        wrap = QWidget()
        wrap.setLayout(form)
        # 给所有下拉框/数值框装上防误滚过滤，并允许窄面板下正常收缩不出现横向裁剪
        for w in wrap.findChildren(QComboBox) + wrap.findChildren(QAbstractSpinBox):
            w.setFocusPolicy(Qt.StrongFocus)
            w.installEventFilter(self._wheel_guard)
            w.setMinimumWidth(0)
        for le in wrap.findChildren(QLineEdit):
            le.setMinimumWidth(0)
        for btn in wrap.findChildren(QPushButton):
            btn.setMinimumWidth(0)
        self._body_layout.addWidget(wrap)
        self._body_layout.addStretch(1)

    # ---------------- 各类节点 ----------------
    def _build_action(self, n: Node, form: QFormLayout) -> None:
        cb = QComboBox()
        for v, t in ((A_CLICK, "点击"), (A_LONGPRESS, "长按"), (A_WAIT, "等待")):
            cb.addItem(t, v)
        cb.setCurrentIndex(max(0, cb.findData(n.action)))
        cb.currentIndexChanged.connect(
            lambda _=0: (self._set("action", cb.currentData()), self._rebuild())
        )
        form.addRow("动作", cb)

        if n.action in (A_CLICK, A_LONGPRESS):
            chk_hit = QCheckBox("使用上次检测命中的位置")
            chk_hit.setChecked(n.use_last_hit)
            chk_hit.stateChanged.connect(
                lambda _=0: (self._set("use_last_hit", chk_hit.isChecked()), self._rebuild())
            )
            form.addRow("", chk_hit)

            if n.use_last_hit:
                off_row = QHBoxLayout()
                dx, dy = (int(n.offset[0]), int(n.offset[1])) if len(n.offset) >= 2 else (0, 0)
                sp_x = QSpinBox()
                sp_x.setRange(-5000, 5000)
                sp_x.setValue(dx)
                sp_x.setPrefix("X ")
                sp_y = QSpinBox()
                sp_y.setRange(-5000, 5000)
                sp_y.setValue(dy)
                sp_y.setPrefix("Y ")

                def _upd_action_off(_=0):
                    self._set("offset", [sp_x.value(), sp_y.value()])

                sp_x.valueChanged.connect(_upd_action_off)
                sp_y.valueChanged.connect(_upd_action_off)
                off_row.addWidget(sp_x)
                off_row.addWidget(sp_y)
                form.addRow("偏移量", off_row)
            else:
                form.addRow("位置", QLabel(str(tuple(n.point)) if n.point else "未设置"))
                b = QPushButton("在画面上点选")
                b.clicked.connect(lambda: self.pick_point_requested.emit(n))
                form.addRow("", b)

            if n.action == A_CLICK:
                sp = QDoubleSpinBox()
                sp.setRange(0, 5)
                sp.setSingleStep(0.05)
                sp.setValue(n.duration)
                sp.valueChanged.connect(lambda v: self._set("duration", v))
                form.addRow("点击时长", sp)
            else:
                sp = QDoubleSpinBox()
                sp.setRange(0.1, 30)
                sp.setValue(n.hold)
                sp.valueChanged.connect(lambda v: self._set("hold", v))
                form.addRow("按住秒数", sp)
        else:
            sp = QDoubleSpinBox()
            sp.setRange(0, 3600)
            sp.setValue(n.seconds)
            sp.valueChanged.connect(lambda v: self._set("seconds", v))
            form.addRow("等待秒数", sp)

    def _build_call(self, n: Node, form: QFormLayout) -> None:
        ed = QLineEdit(n.ref)
        ed.setPlaceholderText("相对工作区根，如 ab2/components/翻牌")
        ed.editingFinished.connect(lambda: self._set("ref", ed.text()))
        form.addRow("引用文件", ed)
        b = QPushButton("从文件树选择…")
        b.clicked.connect(lambda: self.browse_ref_requested.emit(n))
        form.addRow("", b)

        ed_var = QLineEdit(n.result_var)
        ed_var.setPlaceholderText("可选，如 ok（成功=1，失败=0）")
        ed_var.editingFinished.connect(lambda: self._set("result_var", ed_var.text().strip()))
        form.addRow("结果写入变量", ed_var)

        chk_fail = QCheckBox("子流返回失败时，也触发本节点失败行为")
        chk_fail.setChecked(n.fail_on_false)
        chk_fail.stateChanged.connect(
            lambda _=0: self._set("fail_on_false", chk_fail.isChecked())
        )
        form.addRow("", chk_fail)

        form.addRow("成功出口", QLabel(f"{len(n.then)} 个节点"))
        form.addRow("失败出口", QLabel(f"{len(n.otherwise)} 个节点"))
        form.addRow("", QLabel("两个出口都在左侧节点树里编辑（▸ 成功 / ▸ 失败）"))

    def _build_if(self, n: Node, form: QFormLayout) -> None:
        self._build_cond_editor(n, form)
        form.addRow("then", QLabel(f"{len(n.then)} 个节点"))
        form.addRow("else", QLabel(f"{len(n.otherwise)} 个节点"))

    # ---------------- 条件编辑器（项列表 + 表达式） ----------------
    def _ensure_cond(self, n: Node) -> Condition:
        if n.cond is None or not isinstance(n.cond, Condition):
            n.cond = Condition(items=[], expr="")
        if not n.cond.items:
            n.cond.add_item(C_TEMPLATE)
        return n.cond

    def _build_cond_editor(self, n: Node, form: QFormLayout) -> None:
        """节点自身的 cond。"""
        self._active_cond = self._ensure_cond(n)
        self._build_cond_editor_for(n, self._active_cond, form, "cond")

    def _build_cond_editor_for(self, n: Node, cond, form: QFormLayout, slot: str) -> None:
        """渲染指定的 Condition 对象。slot 标记它属于节点的哪个字段。"""
        self._active_cond = cond
        if not cond.items:
            cond.add_item(C_TEMPLATE)

        # ---- 项列表 ----
        lb = QListWidget()
        lb.setMinimumHeight(80)
        lb.setMaximumHeight(140)
        for it in cond.items:
            lb.addItem(f"{it.name}   {it.summary()}")
        cur = self._cur_item_name(n)
        names = [it.name for it in cond.items]
        if cur in names:
            lb.setCurrentRow(names.index(cur))
        elif names:
            lb.setCurrentRow(0)
            self._set_cur_item(n, names[0])
        lb.currentRowChanged.connect(lambda r: self._on_item_row(n, lb, r))
        form.addRow("项", lb)

        row = QHBoxLayout()
        b_add = QPushButton("＋项")
        b_del = QPushButton("删除")
        b_up = QPushButton("↑")
        b_dn = QPushButton("↓")
        b_add.clicked.connect(lambda: self._add_item(n))
        b_del.clicked.connect(lambda: self._del_item(n))
        b_up.clicked.connect(lambda: self._move_item(n, -1))
        b_dn.clicked.connect(lambda: self._move_item(n, 1))
        for b in (b_add, b_del, b_up, b_dn):
            row.addWidget(b)
        form.addRow("", row)

        # ---- 选中项的细节 ----
        it = cond.item(self._cur_item_name(n) or (cond.items[0].name if cond.items else ""))
        if it is not None:
            self._build_item_detail(n, it, form)

        # ---- 表达式 ----
        ed = QLineEdit(cond.expr)
        ed.setPlaceholderText("留空 = 全部项用 and 连接，如：(项1 or 项2) and not 项3")
        ed.editingFinished.connect(lambda: self._set_expr(n, ed.text()))
        form.addRow("表达式", ed)

        err = _validate_expr(cond)
        hint = QLabel(err or f"生效：{cond.effective_expr()}")
        if err:
            hint.setStyleSheet("color:#c62828;")
        else:
            hint.setStyleSheet("color:#666;")
        hint.setWordWrap(True)
        form.addRow("", hint)

    def _build_item_detail(self, n: Node, it: CondItem, form: QFormLayout) -> None:
        cb = QComboBox()
        for v, t in ((C_TEMPLATE, "看图片"), (C_COLOR, "看颜色"), (C_VAR, "比较变量")):
            cb.addItem(t, v)
        cb.setCurrentIndex(max(0, cb.findData(it.kind)))
        cb.currentIndexChanged.connect(
            lambda _=0, i=it, b=cb: self._set_item(n, i, "kind", b.currentData(), rebuild=True)
        )
        form.addRow(f"{it.name} 类型", cb)

        if it.kind == C_COLOR:
            form.addRow("采样点", QLabel(f"{len(it.samples)} 个（全部命中才算）"))
            if it.samples:
                pts_box = QWidget()
                pts_lay = QVBoxLayout(pts_box)
                pts_lay.setContentsMargins(0, 2, 0, 2)
                pts_lay.setSpacing(3)
                for idx, s in enumerate(it.samples, 1):
                    r, g, b = (int(v) for v in s.rgb)
                    row = QHBoxLayout()
                    row.setContentsMargins(0, 0, 0, 0)
                    row.setSpacing(6)
                    num_lbl = QLabel(f"#{idx}")
                    num_lbl.setStyleSheet("color:#666; font-size:11px;")
                    num_lbl.setFixedWidth(20)
                    swatch = QLabel()
                    swatch.setFixedSize(14, 14)
                    swatch.setStyleSheet(
                        f"background-color: rgb({r},{g},{b}); "
                        f"border: 1px solid #666; border-radius: 2px;"
                    )
                    coord_lbl = QLabel(f"({s.x}, {s.y})  RGB({r},{g},{b})")
                    coord_lbl.setStyleSheet("font-family: Consolas, monospace; font-size:11px;")
                    row.addWidget(num_lbl)
                    row.addWidget(swatch)
                    row.addWidget(coord_lbl, 1)
                    pts_lay.addLayout(row)
                form.addRow("颜色点", pts_box)
            sp = QSpinBox()
            sp.setRange(0, 255)
            sp.setValue(it.tol)
            sp.setToolTip("单通道最大允许差值，越大越宽松")
            sp.valueChanged.connect(lambda v, i=it: self._set_item(n, i, "tol", v))
            form.addRow("容差", sp)
            b = QPushButton(f"在画面上框选 → 写入 {it.name}")
            b.clicked.connect(lambda _=0, i=it: self.pick_rect_for.emit(n, i.name))
            form.addRow("", b)

        elif it.kind == C_TEMPLATE:
            self._build_template_preview(it, form)
            cb_scope = QComboBox()
            cb_scope.addItem("全屏搜索", "full")
            cb_scope.addItem("框选附近", "near")
            cb_scope.setCurrentIndex(1 if it.search else 0)
            cb_scope.currentIndexChanged.connect(
                lambda _=0, i=it, b=cb_scope: self._set_template_scope(n, i, b.currentData())
            )
            form.addRow("搜索范围", cb_scope)
            sp = QDoubleSpinBox()
            sp.setRange(0.1, 1.0)
            sp.setSingleStep(0.05)
            sp.setValue(it.threshold)
            sp.valueChanged.connect(lambda v, i=it: self._set_item(n, i, "threshold", v))
            form.addRow("相似度阈值", sp)
            b = QPushButton(f"在画面上框选生成模板 → {it.name}")
            b.clicked.connect(lambda _=0, i=it: self.pick_rect_for.emit(n, i.name))
            form.addRow("", b)

        elif it.kind == C_VAR:
            ed = QLineEdit(it.var)
            ed.setPlaceholderText("变量名")
            ed.editingFinished.connect(lambda i=it, e=ed: self._set_item(n, i, "var", e.text()))
            form.addRow("变量", ed)

            cb2 = QComboBox()
            for op in (">", ">=", "<", "<=", "==", "!="):
                cb2.addItem(op, op)
            cb2.setCurrentIndex(max(0, cb2.findData(it.op)))
            cb2.currentIndexChanged.connect(
                lambda _=0, i=it, b=cb2: self._set_item(n, i, "op", b.currentData())
            )
            form.addRow("比较", cb2)

            sp = QDoubleSpinBox()
            sp.setRange(-1e9, 1e9)
            sp.setValue(it.value)
            sp.valueChanged.connect(lambda v, i=it: self._set_item(n, i, "value", v))
            form.addRow("值", sp)

        # ---- 点选坐标（动作节点用，这里给个提示项无关）----
        # 保留兼容：旧调用方可能还在用 _set_cond

    def _build_template_preview(self, it: CondItem, form: QFormLayout) -> None:
        """在右侧详情里渲染模板图缩略图（过大等比缩小，点击看原图）及尺寸/搜索区信息。"""
        if not it.template:
            form.addRow("模板", QLabel("（框选生成，或拖图片进画面区）"))
            return

        asset = self._resolve_asset(it.template)
        pix = QPixmap(str(asset)) if (asset is not None and asset.is_file()) else QPixmap()
        if pix.isNull():
            warn = QLabel(f"{it.template}（文件未找到）")
            warn.setStyleSheet("color:#c62828;")
            warn.setWordWrap(True)
            form.addRow("模板", warn)
            return

        if pix.width() > self.THUMB_MAX_W or pix.height() > self.THUMB_MAX_H:
            thumb = pix.scaled(
                self.THUMB_MAX_W, self.THUMB_MAX_H,
                Qt.KeepAspectRatio, Qt.SmoothTransformation,
            )
        else:
            thumb = pix

        preview = _ClickableImageLabel()
        preview.setObjectName("template_preview")
        preview.setPixmap(thumb)
        preview.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        preview.setStyleSheet(
            "QLabel { border: 1px solid #999; background: #1e1e1e; padding: 2px; }"
        )
        preview.setToolTip("点击查看原图")
        preview.clicked.connect(
            lambda p=pix, name=it.template: _ImagePreviewDialog(p, f"模板原图 - {name}", self).exec()
        )
        form.addRow("模板图", preview)

        search_txt = (
            f"搜索区 {tuple(it.search)}" if it.search else "全屏搜索"
        )
        meta = QLabel(f"{it.template}  ({pix.width()}×{pix.height()})\n{search_txt}")
        meta.setStyleSheet("color:#666; font-size:11px;")
        meta.setWordWrap(True)
        form.addRow("", meta)

    # ---- 项操作 ----
    def _cur_item_name(self, n: Node) -> str:
        return getattr(n, "_ap2_cur_item", "") or ""

    def _set_cur_item(self, n: Node, name: str) -> None:
        n._ap2_cur_item = name

    def _on_item_row(self, n: Node, lb: QListWidget, row: int) -> None:
        if self._active_cond is None or not (0 <= row < len(self._active_cond.items)):
            return
        self._set_cur_item(n, self._active_cond.items[row].name)
        self._rebuild()
        self.item_selected.emit()

    def _add_item(self, n: Node) -> None:
        cond = self._active_cond or self._ensure_cond(n)
        it = cond.add_item(C_TEMPLATE)
        self._set_cur_item(n, it.name)
        self._emit_changed()
        self._rebuild()

    def _del_item(self, n: Node) -> None:
        cond = self._active_cond or self._ensure_cond(n)
        name = self._cur_item_name(n)
        if not name:
            return
        cond.remove_item(name)
        self._set_cur_item(n, cond.items[0].name if cond.items else "")
        self._emit_changed()
        self._rebuild()

    def _move_item(self, n: Node, delta: int) -> None:
        cond = self._active_cond or self._ensure_cond(n)
        name = self._cur_item_name(n)
        cond.move_item(name, delta)   # 只挪顺序，名字不变
        self._emit_changed()
        self._rebuild()

    def _set_item(self, n: Node, it: CondItem, attr: str, value, rebuild: bool = False) -> None:
        setattr(it, attr, value)
        if rebuild and attr == "kind":
            # 切换类型时清掉旧类型的残留值
            it.samples = []
            it.template = ""
            it.search = None
            it.var = ""
        ck = f"item:{n.id}:{it.name}:{attr}" if attr in ("tol", "threshold", "value") else None
        self._emit_changed(ck)
        if rebuild:
            self._rebuild()

    def _set_expr(self, n: Node, text: str) -> None:
        cond = self._active_cond or n.cond
        if cond is None:
            return
        cond.expr = text.strip()
        self._emit_changed()
    def _cur_case_index(self, n: Node) -> int:
        cases = n.ensure_check_cases()
        idx = int(getattr(n, "_ap2_cur_case", 0) or 0)
        idx = max(0, min(idx, len(cases) - 1))
        n._ap2_cur_case = idx
        return idx

    def _on_case_row(self, n: Node, row: int) -> None:
        if not (0 <= row < len(n.cases)):
            return
        n._ap2_cur_case = row
        self._rebuild()
        self.item_selected.emit()

    def _add_case(self, n: Node) -> None:
        n.add_check_case()
        n._ap2_cur_case = len(n.cases) - 1
        self._emit_changed()
        self._rebuild()

    def _del_case(self, n: Node) -> None:
        cases = n.ensure_check_cases()
        if len(cases) <= 1:
            return
        idx = self._cur_case_index(n)
        cases.pop(idx)
        n._ap2_cur_case = max(0, min(idx, len(cases) - 1))
        n.ensure_check_cases()
        self._emit_changed()
        self._rebuild()

    def _move_case(self, n: Node, delta: int) -> None:
        cases = n.ensure_check_cases()
        idx = self._cur_case_index(n)
        j = idx + delta
        if 0 <= j < len(cases):
            cases[idx], cases[j] = cases[j], cases[idx]
            n._ap2_cur_case = j
            n.ensure_check_cases()
            self._emit_changed()
            self._rebuild()

    def _set_case_name(self, n: Node, idx: int, text: str) -> None:
        cases = n.ensure_check_cases()
        if not (0 <= idx < len(cases)):
            return
        name = text.strip() or f"情况{idx + 1}"
        if cases[idx].name != name:
            cases[idx].name = name
            self._emit_changed()
            self._rebuild()

    def _set_template_scope(self, n: Node, it: CondItem, mode: str) -> None:
        if mode == "full":
            if it.search is not None:
                it._saved_search = list(it.search)
                it.search = None
        else:
            saved = getattr(it, "_saved_search", None)
            if saved is not None:
                it.search = list(saved)
        self._emit_changed()
        self._rebuild()

    def _set_case_expect(self, n: Node, idx: int, expect: bool) -> None:
        cases = n.ensure_check_cases()
        if not (0 <= idx < len(cases)):
            return
        cases[idx].expect = bool(expect)
        if not cases[idx].expect:
            cases[idx].hit_action = ""
        if idx == 0:
            n.expect = bool(expect)
        self._emit_changed()
        self._rebuild()

    def _set_case_attr(self, n: Node, idx: int, attr: str, value, rebuild: bool = False) -> None:
        cases = n.ensure_check_cases()
        if not (0 <= idx < len(cases)):
            return
        setattr(cases[idx], attr, value)
        ck = f"case:{n.id}:{idx}:{attr}" if attr in ("offset", "duration", "hold") else None
        self._emit_changed(ck)
        if rebuild:
            self._rebuild()

    def _build_check(self, n: Node, form: QFormLayout) -> None:
        """检测节点（多路分支选择）：支持多个情况分支 + 超时分支，只看不点。"""
        cases = n.ensure_check_cases()
        ci = self._cur_case_index(n)
        cur_case = cases[ci]
        if cur_case.cond is None:
            cur_case.cond = Condition(items=[], expr="")
            if ci == 0:
                n.cond = cur_case.cond

        # ---- 情况分支列表 ----
        lb_cases = QListWidget()
        lb_cases.setObjectName("check_cases_list")
        lb_cases.setMinimumHeight(72)
        lb_cases.setMaximumHeight(130)
        for c in cases:
            want = "出现" if c.expect else "消失"
            lb_cases.addItem(f"{c.name}  (等{want}，{len(c.body)} 步)")
        lb_cases.setCurrentRow(ci)
        lb_cases.currentRowChanged.connect(lambda r: self._on_case_row(n, r))
        form.addRow("情况分支", lb_cases)

        crow = QHBoxLayout()
        b_add_c = QPushButton("＋情况")
        b_del_c = QPushButton("删除")
        b_del_c.setEnabled(len(cases) > 1)
        b_up_c = QPushButton("↑")
        b_dn_c = QPushButton("↓")
        b_add_c.clicked.connect(lambda: self._add_case(n))
        b_del_c.clicked.connect(lambda: self._del_case(n))
        b_up_c.clicked.connect(lambda: self._move_case(n, -1))
        b_dn_c.clicked.connect(lambda: self._move_case(n, 1))
        for b in (b_add_c, b_del_c, b_up_c, b_dn_c):
            crow.addWidget(b)
        form.addRow("", crow)

        # ---- 当前选中情况的名称、期望与条件 ----
        ed_cname = QLineEdit(cur_case.name)
        ed_cname.setPlaceholderText("如：广告弹窗 / 进入主页")
        ed_cname.editingFinished.connect(
            lambda idx=ci, e=ed_cname: self._set_case_name(n, idx, e.text())
        )
        form.addRow("情况名称", ed_cname)

        ed_cnote = QLineEdit(cur_case.note)
        ed_cnote.setPlaceholderText("可选，写明该情况的说明")
        ed_cnote.editingFinished.connect(
            lambda idx=ci, e=ed_cnote: self._set_case_attr(n, idx, "note", e.text().strip())
        )
        self._case_note_edit = ed_cnote
        form.addRow("情况备注", ed_cnote)

        cb_exp = QComboBox()
        cb_exp.addItem("等到出现", True)
        cb_exp.addItem("等到消失", False)
        cb_exp.setCurrentIndex(0 if cur_case.expect else 1)
        cb_exp.currentIndexChanged.connect(
            lambda _=0, idx=ci, b=cb_exp: self._set_case_expect(n, idx, bool(b.currentData()))
        )
        form.addRow("期望", cb_exp)

        # ---- 命中动作（点击 / 长按 + 偏移量） ----
        cb_act = QComboBox()
        cb_act.addItem("不操作（仅检测）", "")
        cb_act.addItem("点击命中位置", A_CLICK)
        cb_act.addItem("长按命中位置", A_LONGPRESS)
        cb_act.setCurrentIndex(max(0, cb_act.findData(cur_case.hit_action)))
        cb_act.setEnabled(bool(cur_case.expect))
        if not cur_case.expect:
            cb_act.setToolTip("仅「等到出现」时可点击/长按命中坐标")
        cb_act.currentIndexChanged.connect(
            lambda _=0, idx=ci, b=cb_act: self._set_case_attr(n, idx, "hit_action", b.currentData(), rebuild=True)
        )
        form.addRow("命中动作", cb_act)

        if cur_case.expect and cur_case.hit_action in (A_CLICK, A_LONGPRESS):
            dx, dy = (int(cur_case.offset[0]), int(cur_case.offset[1])) if len(cur_case.offset) >= 2 else (0, 0)
            off_row = QHBoxLayout()
            sp_dx = QSpinBox()
            sp_dx.setRange(-5000, 5000)
            sp_dx.setValue(dx)
            sp_dx.setPrefix("X ")
            sp_dy = QSpinBox()
            sp_dy.setRange(-5000, 5000)
            sp_dy.setValue(dy)
            sp_dy.setPrefix("Y ")

            def _upd_case_off(_=0, idx=ci, sx=sp_dx, sy=sp_dy):
                self._set_case_attr(n, idx, "offset", [sx.value(), sy.value()])

            sp_dx.valueChanged.connect(_upd_case_off)
            sp_dy.valueChanged.connect(_upd_case_off)
            off_row.addWidget(sp_dx)
            off_row.addWidget(sp_dy)
            form.addRow("偏移量", off_row)

            if cur_case.hit_action == A_CLICK:
                sp_d = QDoubleSpinBox()
                sp_d.setRange(0, 5)
                sp_d.setSingleStep(0.05)
                sp_d.setValue(cur_case.duration)
                sp_d.valueChanged.connect(
                    lambda v, idx=ci: self._set_case_attr(n, idx, "duration", v)
                )
                form.addRow("点击时长", sp_d)
            else:
                sp_h = QDoubleSpinBox()
                sp_h.setRange(0.1, 30)
                sp_h.setValue(cur_case.hold)
                sp_h.valueChanged.connect(
                    lambda v, idx=ci: self._set_case_attr(n, idx, "hold", v)
                )
                form.addRow("按住秒数", sp_h)

        sub = QGroupBox(f"{cur_case.name} 的条件")
        sv = QFormLayout(sub)
        self._build_cond_editor_for(n, cur_case.cond, sv, f"case:{ci}")
        form.addRow("", sub)

        # ---- 公共轮询与超时参数 ----
        sp_t = QDoubleSpinBox()
        sp_t.setRange(0, 3600)
        sp_t.setValue(n.timeout)
        sp_t.setToolTip("超过此时长均未命中则走「▸ 超时」分支（超时分支为空则按失败行为处理）")
        sp_t.valueChanged.connect(lambda v: self._set("timeout", v))
        form.addRow("最多等(秒)", sp_t)

        sp_i = QDoubleSpinBox()
        sp_i.setRange(0.02, 10)
        sp_i.setSingleStep(0.05)
        sp_i.setValue(n.interval)
        sp_i.setToolTip("多久看一次屏幕")
        sp_i.valueChanged.connect(lambda v: self._set("interval", v))
        form.addRow("轮询间隔(秒)", sp_i)

        chk_ft = QCheckBox("有超时分支时，跑完超时分支后仍触发失败行为")
        chk_ft.setChecked(n.fail_on_timeout)
        chk_ft.stateChanged.connect(
            lambda _=0: self._set("fail_on_timeout", chk_ft.isChecked())
        )
        form.addRow("", chk_ft)

        form.addRow("超时出口", QLabel(f"{len(n.otherwise)} 个节点（在左侧 ▸ 超时 编辑）"))
        tip = QLabel("每帧按顺序检测各情况，命中后可点击/长按模板中心+偏移并执行子分支；全超时走「▸ 超时」。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666; font-size:11px;")
        form.addRow("", tip)

    def _build_loop(self, n: Node, form: QFormLayout) -> None:
        cb = QComboBox()
        cb.addItem("重复固定次数", L_TIMES)
        cb.addItem("循环直到条件", L_UNTIL)
        cb.setCurrentIndex(max(0, cb.findData(n.loop_mode)))

        def on_mode(_=0):
            n.loop_mode = cb.currentData()
            self._emit_changed()
            self._rebuild()

        cb.currentIndexChanged.connect(on_mode)
        form.addRow("方式", cb)

        if n.loop_mode == L_TIMES:
            sp = QSpinBox()
            sp.setRange(0, 100000)
            sp.setValue(n.times)
            sp.valueChanged.connect(lambda v: self._set("times", v))
            form.addRow("次数", sp)
            form.addRow("", QLabel("跑完这些次数即正常结束"))
        else:
            sp = QSpinBox()
            sp.setRange(1, 100000)
            sp.setValue(n.max_loops)
            sp.setToolTip("防止死循环的安全上限")
            sp.valueChanged.connect(lambda v: self._set("max_loops", v))
            form.addRow("最多循环次数", sp)

            # 结束条件：复用条件编辑器，绑定到 until
            sub = QGroupBox("结束条件（成立就停）")
            sv = QFormLayout(sub)
            if n.until is None:
                n.until = Condition(items=[], expr="")
            self._build_cond_editor_for(n, n.until, sv, "until")
            form.addRow("", sub)


        form.addRow("循环体", QLabel(f"{len(n.body)} 个节点"))
        form.addRow("达到上限出口", QLabel(f"{len(n.max_body)} 个节点"))
        form.addRow("跳出后出口", QLabel(f"{len(n.break_body)} 个节点"))
        form.addRow("", QLabel("两个出口都在左侧节点树里编辑（▸ 达到上限 / ▸ 跳出后）"))

    def _build_break(self, n: Node, form: QFormLayout) -> None:
        """跳出循环节点：指定跳出的层数。"""
        sp = QSpinBox()
        sp.setRange(1, 10)
        sp.setValue(max(1, n.levels))
        sp.setToolTip("1 = 跳出最近的一层；2 = 连外面一层一起跳出")
        sp.valueChanged.connect(lambda v: self._set("levels", v))
        form.addRow("跳出层数", sp)
        form.addRow("", QLabel(
            "只能在循环体内使用。跳出后会继续执行该循环后面的节点。\n"
            "要和「停止流程」区分：停止是整个流程结束。"
        ))

    def _build_return(self, n: Node, form: QFormLayout) -> None:
        """返回结果节点：结束当前流并返回成功/失败。"""
        cb = QComboBox()
        cb.addItem("成功 (True)", True)
        cb.addItem("失败 (False)", False)
        cb.setCurrentIndex(0 if n.return_ok else 1)
        cb.currentIndexChanged.connect(
            lambda _=0: self._set("return_ok", bool(cb.currentData()))
        )
        form.addRow("返回结果", cb)
        form.addRow("", QLabel(
            "在子流中执行时，立刻结束该子流并把结果返回给调用方；\n"
            "在顶层流中执行时，结束整个流程。"
        ))

    def _build_read(self, n: Node, form: QFormLayout) -> None:
        ed = QLineEdit(n.var)
        ed.setPlaceholderText("变量名，如 gems")
        ed.editingFinished.connect(lambda: self._set("var", ed.text()))
        form.addRow("变量名", ed)

        form.addRow("区域", QLabel(str(tuple(n.region)) if n.region else "未设置"))
        b = QPushButton("在画面上框选数字区域")
        b.clicked.connect(lambda: self.pick_rect_requested.emit(n))
        form.addRow("", b)

    def _build_set(self, n: Node, form: QFormLayout) -> None:
        ed = QLineEdit(n.var)
        ed.setPlaceholderText("变量名")
        ed.editingFinished.connect(lambda: self._set("var", ed.text()))
        form.addRow("变量名", ed)

        cb = QComboBox()
        for op in ("=", "+=", "-="):
            cb.addItem(op, op)
        cb.setCurrentIndex(max(0, cb.findData(n.op)))
        cb.currentIndexChanged.connect(lambda _=0: self._set("op", cb.currentData()))
        form.addRow("运算", cb)

        sp = QDoubleSpinBox()
        sp.setRange(-1e9, 1e9)
        sp.setValue(n.value)
        sp.valueChanged.connect(lambda v: self._set("value", v))
        form.addRow("数值", sp)

    _COALESCE_ATTRS = frozenset(
        {"duration", "hold", "seconds", "timeout", "interval", "times", "max_loops", "levels", "value"}
    )

    def _emit_changed(self, coalesce_key: Optional[str] = None) -> None:
        self.last_coalesce_key = coalesce_key
        self.changed.emit()

    def _set(self, attr: str, value) -> None:
        """写节点属性。所有简单字段的编辑回调都走这里。"""
        if self._node is None:
            return
        setattr(self._node, attr, value)
        if attr == "expect" and self._node.type == N_CHECK and self._node.cases:
            self._node.cases[0].expect = bool(value)
        ck = f"prop:{self._node.id}:{attr}" if attr in self._COALESCE_ATTRS else None
        self._emit_changed(ck)

    def _set_cond(self, n: Node, attr: str, value) -> None:
        """兼容旧调用：写第一个项（loop.until 等仍走这里）。"""
        if n.cond is None:
            n.cond = Condition(items=[], expr="")
        if not n.cond.items:
            n.cond.add_item(C_COLOR)
        setattr(n.cond.items[0], attr, value)
        ck = f"item:{n.id}:0:{attr}" if attr in ("tol", "threshold", "value") else None
        self._emit_changed(ck)


def _validate_expr(cond) -> str:
    """校验表达式，返回错误文本；正常返回空串。"""
    from ..core.recognize.logic import ExprError, collect_items, parse

    text = cond.effective_expr()
    if not text.strip():
        return ""
    names = [it.name for it in cond.items]
    try:
        tree = parse(text)
    except ExprError as e:
        return f"语法错误：{e}"
    unknown = [u for u in collect_items(tree) if u not in names]
    if unknown:
        return f"引用了不存在的项：{', '.join(unknown)}"
    return ""
