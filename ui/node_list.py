"""缩进节点列表：一个 .flow 文件的可视化编辑区。

用 QTreeWidget 表现无限嵌套（if 的 then/otherwise、loop 的 body）。
每行右侧有右键菜单：上方插入 / 下方插入 / 包进判断 / 包进循环 / 删除 / 复制。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QItemSelectionModel, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
    QWidgetAction,
)

from ..model.nodes import (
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
    N_PRINT,
    N_PYTHON,
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    A_RANDOM_CLICK,
    FlowFile,
    Node,
    new_id,
)
from ..model.workspace import FLOW_EXT
from .file_tree import MIME_TYPE as MIME_FLOW_PATH

CLIPBOARD_MAGIC = "autoproject.node.v1"

ROLE_NODE = Qt.UserRole + 1
ROLE_LIST = Qt.UserRole + 2   # 该节点所属的 Node 列表的身份标记
ROLE_ANCHOR = Qt.UserRole + 3  # 分支容器锚点（then/else/body 的头行）
ROLE_CHECK_CASE = Qt.UserRole + 4  # 检测节点的情况分支锚点：(check_node, case_index)
ROLE_SPACER = Qt.UserRole + 5      # 底部滚动留白空行（不可选中，itemAt 视为 None）
ROLE_BRANCH_KEY = Qt.UserRole + 6  # 分支锚点稳定标识：(parent_node_id, branch_key)，用于 reload 保留展开/折叠状态
BOTTOM_SPACER_ROWS = 6

# 按节点功能大类配色：(外框颜色, 内部淡色填充)
_NODE_COLORS: dict[str, tuple[str, str]] = {
    N_IF: ("#f59e0b", "#fffbeb"),       # 琥珀橙：条件分支大框
    N_LOOP: ("#8b5cf6", "#f5f3ff"),     # 柔和紫：循环大框
    N_CHECK: ("#06b6d4", "#ecfeff"),    # 青蓝：检测大框
    N_ACTION: ("#3b82f6", "#eff6ff"),   # 浅蓝：动作（点击/长按/等待）
    N_CALL: ("#6366f1", "#eef2ff"),     # 靛蓝：调用子流
    N_SET: ("#10b981", "#ecfdf5"),      # 浅绿：变量运算
    N_READ: ("#10b981", "#ecfdf5"),     # 浅绿：OCR 读数字
    N_PRINT: ("#10b981", "#ecfdf5"),    # 浅绿：打印
    N_PYTHON: ("#0284c7", "#f0f9ff"),   # 深青蓝：Python 代码块
    N_RETURN: ("#f43f5e", "#fff1f2"),   # 玫红：返回结果
    N_BREAK: ("#f97316", "#fff7ed"),    # 暖橙：跳出循环
    N_STOP: ("#ef4444", "#fef2f2"),     # 红色：停止流程
}
_CONTAINER_TYPES = {N_IF, N_LOOP, N_CHECK}


class _InlineNoteEdit(QLineEdit):
    """紧跟在节点/情况文本后的行内备注输入框（Python `# 备注` 风格）。"""

    def __init__(self, tree: "NodeList", target, select_cb, on_text_state=None) -> None:
        super().__init__(target.note)
        self._tree = tree
        self._target = target
        self._select_cb = select_cb
        self._on_text_state = on_text_state
        self.setPlaceholderText("备注...")
        self.setFocusPolicy(Qt.ClickFocus)
        self.setMinimumWidth(60)
        self.apply_font_size(max(9, getattr(tree, "_font_size", 13) - 1))
        self.textChanged.connect(self._notify_state)
        self.returnPressed.connect(self._commit_and_unfocus)
        self.editingFinished.connect(self._commit)

    def apply_font_size(self, px: int) -> None:
        self.setFixedHeight(max(18, px + 8))
        self.setStyleSheet(
            "QLineEdit {"
            "  border: 1px solid transparent;"
            "  border-radius: 3px;"
            "  background: transparent;"
            "  color: #5c7a5e;"
            f"  font-size: {px}px;"
            "  padding: 0 3px;"
            "}"
            "QLineEdit:hover {"
            "  border: 1px solid #d0d0d0;"
            "  background: rgba(255, 255, 255, 0.75);"
            "}"
            "QLineEdit:focus {"
            "  border: 1px solid #4a90e2;"
            "  background: #ffffff;"
            "  color: #222222;"
            "}"
        )

    def _notify_state(self, text: str) -> None:
        if self._on_text_state is not None:
            self._on_text_state(bool(text.strip()))

    def focusInEvent(self, ev) -> None:
        if ev.reason() == Qt.MouseFocusReason and self._select_cb is not None:
            self._select_cb()
        super().focusInEvent(ev)

    def _commit_and_unfocus(self) -> None:
        self._commit()
        self.clearFocus()

    def _commit(self) -> None:
        new_val = self.text().strip()
        if self.text() != new_val:
            self.blockSignals(True)
            self.setText(new_val)
            self.blockSignals(False)
        self._notify_state(new_val)
        if new_val != self._target.note:
            self._target.note = new_val
            self._tree.changed.emit()


class _NodeRowWidget(QWidget):
    """单行显示：左侧节点/情况文本 + 紧跟其后的 `# 备注` 输入框。"""

    def __init__(
        self,
        tree: "NodeList",
        target,
        label_text: str,
        select_cb,
        *,
        label_color: str = "",
    ) -> None:
        super().__init__()
        self.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 4, 0)
        lay.setSpacing(4)

        self._label_color = label_color
        self._has_note = bool(target.note)
        self._font_size = int(getattr(tree, "_font_size", 13))

        lbl = QLabel(label_text)
        lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.label_widget = lbl

        self._hash = QLabel("#")
        self._hash.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.note_edit = _InlineNoteEdit(
            tree, target, select_cb, on_text_state=self._update_hash_style
        )

        lay.addWidget(lbl, 0)
        lay.addSpacing(8)
        lay.addWidget(self._hash, 0)
        lay.addWidget(self.note_edit, 1)
        self.apply_font_size(self._font_size)

    def apply_font_size(self, px: int) -> None:
        self._font_size = px
        color_css = f"color: {self._label_color}; " if self._label_color else ""
        self.label_widget.setStyleSheet(
            f"{color_css}font-size: {px}px; background: transparent;"
        )
        self.note_edit.apply_font_size(max(9, px - 1))
        self._update_hash_style(self._has_note)

    def _update_hash_style(self, has_note: bool) -> None:
        self._has_note = has_note
        color = "#5c7a5e" if has_note else "#b8c4b8"
        note_px = max(9, self._font_size - 1)
        self._hash.setStyleSheet(
            f"color: {color}; font-size: {note_px}px; font-weight: 600; background: transparent;"
        )


class NodeList(QTreeWidget):
    changed = Signal()                 # 结构或数据变化
    selection_changed = Signal(object)  # 选中的 Node，或 None
    flow_dropped = Signal(str, object, int)  # (flow_path_str, target_list, insert_index)
    font_size_changed = Signal(int)    # Ctrl+滚轮调节字号后发出

    DEFAULT_FONT_SIZE = 13
    MIN_FONT_SIZE = 9
    MAX_FONT_SIZE = 26

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.flow: Optional[FlowFile] = None
        self.flow_path: Optional[Path] = None
        self._font_size: int = self.DEFAULT_FONT_SIZE
        self._anchors: dict[int, list[Node]] = {}   # id(item) -> 该分支的真实列表
        self._check_cases: dict[int, tuple[Node, int]] = {}  # id(item) -> (check_node, case_idx)
        self._if_elifs: dict[int, tuple[Node, int]] = {}     # id(item) -> (if_node, elif_idx)
        self._drag_node: Optional[Node] = None      # 正在拖动的节点
        self._drag_nodes: list[Node] = []           # 多选批量拖动的节点列表
        self._drag_case: Optional[tuple[Node, int]] = None  # 正在拖动的情况分支
        self._drag_elif: Optional[tuple[Node, int]] = None  # 正在拖动的 elif 分支
        self._rubber_origin: Optional[QPoint] = None
        self._rubber_rect: Optional[QRect] = None
        self._rubber_base_ids: set[str] = set()
        self.setColumnCount(1)
        self.setHeaderHidden(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.currentItemChanged.connect(self._on_current)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setIndentation(20)
        self.viewport().setAutoFillBackground(False)
        self.setUniformRowHeights(True)
        self.set_font_size(self._font_size, emit=False)
        # 展开/折叠时重绘外框
        self.itemExpanded.connect(lambda _it: self.viewport().update())
        self.itemCollapsed.connect(lambda _it: self.viewport().update())
        # 支持鼠标拖动节点换位与跨层级移动，并支持从左侧文件树拖入 .flow 生成引用节点
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)

    # ---------------- 字号缩放（Ctrl + 滚轮 / Ctrl + 0） ----------------
    def font_size(self) -> int:
        return self._font_size

    def set_font_size(self, size: int, *, emit: bool = True) -> None:
        clamped = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, int(size)))
        changed = clamped != self._font_size
        self._font_size = clamped
        row_h = max(26, int(clamped * 2.15))
        self.setStyleSheet(
            f"QTreeWidget {{ font-size: {clamped}px; background: transparent; border: 1px solid #e1e4e8; border-radius: 6px; }}"
            "QTreeWidget::viewport { background: transparent; }"
            f"QTreeWidget::item {{ height: {row_h}px; padding-left: 4px; background: transparent; }}"
            "QTreeWidget::item:selected { background: rgba(59, 130, 246, 0.14); border-radius: 5px; }"
            "QTreeWidget::item:hover:!selected { background: rgba(15, 23, 42, 0.04); border-radius: 5px; }"
        )
        # 同步更新所有已创建行内控件的字号
        def _sync_rows(parent_item: QTreeWidgetItem) -> None:
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                w = self.itemWidget(ch, 0)
                if isinstance(w, _NodeRowWidget):
                    w.apply_font_size(clamped)
                _sync_rows(ch)

        _sync_rows(self.invisibleRootItem())
        self.doItemsLayout()
        self.viewport().update()
        if emit and changed:
            self.font_size_changed.emit(self._font_size)

    def wheelEvent(self, ev) -> None:
        if ev.modifiers() & Qt.ControlModifier:
            dy = ev.angleDelta().y()
            if dy != 0:
                step = 1 if dy > 0 else -1
                self.set_font_size(self._font_size + step, emit=True)
                ev.accept()
                return
        super().wheelEvent(ev)

    # ---------------- 积木彩色外框 & 容器嵌套大框绘制 ----------------
    def _subtree_visual_rect(self, item: QTreeWidgetItem) -> QRect:
        """计算节点及其所有可见展开后代的联合包围矩形。"""
        rect = self.visualItemRect(item)
        if not rect.isValid():
            return rect
        if item.isExpanded():
            for i in range(item.childCount()):
                ch = item.child(i)
                cr = self._subtree_visual_rect(ch)
                if cr.isValid():
                    rect = rect.united(cr)
        return rect

    def paintEvent(self, ev) -> None:
        vp = self.viewport()
        p = QPainter(vp)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(ev.rect(), QColor("#ffffff"))

        vw = vp.width()

        def draw_items(parent_item: QTreeWidgetItem, depth: int) -> None:
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                r = self.visualItemRect(ch)
                n: Optional[Node] = ch.data(0, ROLE_NODE)
                if n is not None and r.isValid():
                    border_hex, fill_hex = _NODE_COLORS.get(n.type, ("#94a3b8", "#f8fafc"))
                    border_col = QColor(border_hex)
                    fill_col = QColor(fill_hex)
                    if not n.enabled:
                        border_col = QColor("#cbd5e1")
                        fill_col = QColor("#f8fafc")

                    is_container = (
                        n.type in _CONTAINER_TYPES
                        or (n.type == N_CALL and ch.childCount() > 0)
                    )
                    right_margin = 8 + depth * 5
                    box_left = max(4, r.left() - 2)
                    box_right = max(box_left + 40, vw - right_margin)

                    if is_container:
                        sub_r = self._subtree_visual_rect(ch)
                        box = QRect(
                            box_left,
                            sub_r.top() + 2,
                            box_right - box_left,
                            max(16, sub_r.height() - 4),
                        )
                        path = QPainterPath()
                        path.addRoundedRect(box.x() + 0.5, box.y() + 0.5, box.width() - 1, box.height() - 1, 7, 7)
                        p.fillPath(path, fill_col)
                        pen = QPen(border_col, 1.5)
                        p.setPen(pen)
                        p.drawPath(path)

                        # 左侧加粗彩色积木条
                        bar = QPainterPath()
                        bar.addRoundedRect(box.x() + 1, box.y() + 1, 4, max(8, box.height() - 2), 2, 2)
                        p.fillPath(bar, border_col)

                        # 展开时在容器头行下方画一条淡分隔线
                        if ch.isExpanded() and ch.childCount() > 0:
                            sep_y = r.bottom()
                            sep_col = QColor(border_col)
                            sep_col.setAlpha(75)
                            p.setPen(QPen(sep_col, 1.0))
                            p.drawLine(box.x() + 8, sep_y, box.right() - 8, sep_y)
                    else:
                        box = QRect(
                            box_left,
                            r.top() + 2,
                            box_right - box_left,
                            max(16, r.height() - 4),
                        )
                        path = QPainterPath()
                        path.addRoundedRect(box.x() + 0.5, box.y() + 0.5, box.width() - 1, box.height() - 1, 5, 5)
                        p.fillPath(path, fill_col)
                        p.setPen(QPen(border_col, 1.1))
                        p.drawPath(path)

                if ch.isExpanded() and ch.childCount() > 0:
                    draw_items(ch, depth + (1 if n is not None else 0))

        draw_items(self.invisibleRootItem(), 0)
        p.end()
        super().paintEvent(ev)
        if self._rubber_rect is not None and not self._rubber_rect.isNull():
            rp = QPainter(vp)
            rp.setRenderHint(QPainter.Antialiasing, True)
            rp.setBrush(QColor(59, 130, 246, 40))
            rp.setPen(QPen(QColor("#3b82f6"), 1.5))
            rp.drawRect(self._rubber_rect)
            rp.end()

    # ---------------- 底部留白 & 拉框多选 / 退选 ----------------
    def itemAt(self, *args):  # type: ignore[override]
        it = super().itemAt(*args)
        if it is not None and it.data(0, ROLE_SPACER):
            return None
        return it

    def _append_bottom_spacers(self) -> None:
        root = self.invisibleRootItem()
        for _ in range(BOTTOM_SPACER_ROWS):
            sp = QTreeWidgetItem([""])
            sp.setData(0, ROLE_SPACER, True)
            sp.setFlags(Qt.NoItemFlags)
            root.addChild(sp)

    def clear_selection(self) -> None:
        """退选：清空当前所有选中项。"""
        self.clearSelection()
        self.setCurrentItem(None)
        self.selection_changed.emit(None)
        self.viewport().update()

    def select_all_nodes(self) -> None:
        """Ctrl+A：选中当前流中所有可见的节点项（跳过分支锚点与底部留白）。"""
        self.blockSignals(True)
        self.clearSelection()
        first_item = None

        def walk(parent_item: QTreeWidgetItem) -> None:
            nonlocal first_item
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                if ch.data(0, ROLE_SPACER):
                    continue
                if ch.data(0, ROLE_NODE) is not None:
                    ch.setSelected(True)
                    if first_item is None:
                        first_item = ch
                if ch.isExpanded() and ch.childCount() > 0:
                    walk(ch)

        walk(self.invisibleRootItem())
        if first_item is not None:
            self.setCurrentItem(first_item, 0, QItemSelectionModel.NoUpdate)
        self.blockSignals(False)
        self.selection_changed.emit(first_item.data(0, ROLE_NODE) if first_item is not None else None)
        self.viewport().update()

    def select_nodes_by_ids(self, ids: list[str]) -> None:
        want = set(ids)
        if not want:
            return
        self.blockSignals(True)
        self.clearSelection()
        first_item = None

        def walk(parent_item: QTreeWidgetItem) -> None:
            nonlocal first_item
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                n = ch.data(0, ROLE_NODE)
                if n is not None and n.id in want:
                    p = ch.parent()
                    while p is not None:
                        p.setExpanded(True)
                        p = p.parent()
                    ch.setSelected(True)
                    if first_item is None:
                        first_item = ch
                walk(ch)

        walk(self.invisibleRootItem())
        if first_item is not None:
            self.setCurrentItem(first_item, 0, QItemSelectionModel.NoUpdate)
        self.blockSignals(False)
        self.selection_changed.emit(first_item.data(0, ROLE_NODE) if first_item is not None else None)

    def _apply_rubber_selection(self, rect: QRect, additive: bool) -> None:
        self.blockSignals(True)
        last_hit = None

        def walk(parent_item: QTreeWidgetItem) -> None:
            nonlocal last_hit
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                if ch.data(0, ROLE_SPACER):
                    continue
                n = ch.data(0, ROLE_NODE)
                if n is not None:
                    r = self.visualItemRect(ch)
                    hit = r.isValid() and r.intersects(rect)
                    if additive:
                        ch.setSelected(hit or (n.id in self._rubber_base_ids))
                    else:
                        ch.setSelected(hit)
                    if hit:
                        last_hit = ch
                else:
                    if not additive:
                        ch.setSelected(False)
                if ch.isExpanded() and ch.childCount() > 0:
                    walk(ch)

        walk(self.invisibleRootItem())
        if last_hit is not None:
            self.setCurrentItem(last_hit, 0, QItemSelectionModel.NoUpdate)
        self.blockSignals(False)

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            pos = ev.position().toPoint()
            it = self.itemAt(pos)
            if it is None:
                additive = bool(ev.modifiers() & Qt.ControlModifier)
                if additive:
                    self._rubber_base_ids = {n.id for n in self.selected_nodes()}
                else:
                    self._rubber_base_ids = set()
                    self.clear_selection()
                self._rubber_origin = pos
                self._rubber_rect = QRect(pos, pos)
                ev.accept()
                return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if self._rubber_origin is not None:
            pos = ev.position().toPoint()
            self._rubber_rect = QRect(self._rubber_origin, pos).normalized()
            additive = bool(ev.modifiers() & Qt.ControlModifier)
            self._apply_rubber_selection(self._rubber_rect, additive)
            self.viewport().update()
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._rubber_origin is not None and ev.button() == Qt.LeftButton:
            self._rubber_origin = None
            self._rubber_rect = None
            self._rubber_base_ids = set()
            self.viewport().update()
            self.selection_changed.emit(self.selected_node())
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    # ---------------- 绑定 ----------------
    def set_flow(self, flow: FlowFile) -> None:
        self.flow = flow
        self.reload()

    def note_edit_for(self, node_id: str) -> Optional[QLineEdit]:
        def walk(item):
            for i in range(item.childCount()):
                ch = item.child(i)
                n = ch.data(0, ROLE_NODE)
                if n and n.id == node_id:
                    w = self.itemWidget(ch, 0)
                    return w.note_edit if isinstance(w, _NodeRowWidget) else None
                got = walk(ch)
                if got is not None:
                    return got
            return None

        return walk(self.invisibleRootItem())

    def check_case_for(self, item: Optional[QTreeWidgetItem]) -> Optional[tuple[Node, int]]:
        return self._check_cases.get(id(item)) if item is not None else None

    def if_elif_for(self, item: Optional[QTreeWidgetItem]) -> Optional[tuple[Node, int]]:
        return self._if_elifs.get(id(item)) if item is not None else None

    def case_note_edit_for(self, node_id: str, case_index: int) -> Optional[QLineEdit]:
        def walk(item):
            for i in range(item.childCount()):
                ch = item.child(i)
                cc = self._check_cases.get(id(ch))
                if cc is not None and cc[0].id == node_id and cc[1] == case_index:
                    w = self.itemWidget(ch, 0)
                    return w.note_edit if isinstance(w, _NodeRowWidget) else None
                got = walk(ch)
                if got is not None:
                    return got
            return None

        return walk(self.invisibleRootItem())

    def _snapshot_expand_state(self) -> dict[tuple, bool]:
        """采集当前节点树里所有节点与分支锚点的展开/折叠状态。"""
        state: dict[tuple, bool] = {}

        def walk(parent: QTreeWidgetItem) -> None:
            for i in range(parent.childCount()):
                ch = parent.child(i)
                if ch.data(0, ROLE_SPACER):
                    continue
                n = ch.data(0, ROLE_NODE)
                if n is not None:
                    state[("node", n.id)] = ch.isExpanded()
                else:
                    bk = ch.data(0, ROLE_BRANCH_KEY)
                    if bk is not None:
                        state[("branch", bk)] = ch.isExpanded()
                walk(ch)

        walk(self.invisibleRootItem())
        return state

    def _restore_expand_state(self, state: dict[tuple, bool]) -> None:
        """按采集的快照恢复所有已知节点与分支锚点的展开/折叠状态。"""
        if not state:
            return

        def walk(parent: QTreeWidgetItem) -> None:
            for i in range(parent.childCount()):
                ch = parent.child(i)
                if ch.data(0, ROLE_SPACER):
                    continue
                n = ch.data(0, ROLE_NODE)
                if n is not None:
                    k = ("node", n.id)
                    if k in state:
                        ch.setExpanded(state[k])
                else:
                    bk = ch.data(0, ROLE_BRANCH_KEY)
                    if bk is not None:
                        k = ("branch", bk)
                        if k in state:
                            ch.setExpanded(state[k])
                walk(ch)

        walk(self.invisibleRootItem())

    def reload(self) -> None:
        current_id = None
        current_case: Optional[tuple[str, int]] = None
        current_elif: Optional[tuple[str, int]] = None
        it = self.currentItem()
        if it:
            cc = self._check_cases.get(id(it))
            ee = self._if_elifs.get(id(it))
            if cc is not None:
                current_case = (cc[0].id, cc[1])
            elif ee is not None:
                current_elif = (ee[0].id, ee[1])
            else:
                n = it.data(0, ROLE_NODE)
                current_id = n.id if n else None

        expand_state = self._snapshot_expand_state()
        vscroll = self.verticalScrollBar().value()
        hscroll = self.horizontalScrollBar().value()

        self.blockSignals(True)
        self._anchors.clear()
        self._check_cases.clear()
        self._if_elifs.clear()
        self.clear()
        if self.flow:
            self._fill(self.invisibleRootItem(), self.flow.nodes, 0)
            self._append_bottom_spacers()
        self._restore_expand_state(expand_state)
        if current_case is not None:
            self.select_check_case(current_case[0], current_case[1])
        elif current_elif is not None:
            self.select_if_elif(current_elif[0], current_elif[1])
        elif current_id:
            self.select_node(current_id)
        self.verticalScrollBar().setValue(vscroll)
        self.horizontalScrollBar().setValue(hscroll)
        self.blockSignals(False)
        self.viewport().update()

    def select_if_elif(self, node_id: str, elif_index: int) -> bool:
        """精确选中某个 if 节点的第 elif_index 个 elif 锚点行。"""
        def walk(item):
            for i in range(item.childCount()):
                ch = item.child(i)
                n = ch.data(0, ROLE_NODE)
                if n is not None and n.id == node_id and n.type == N_IF and n.elifs:
                    clamped = max(0, min(elif_index, len(n.elifs) - 1))
                    for j in range(ch.childCount()):
                        sub = ch.child(j)
                        ee = self._if_elifs.get(id(sub))
                        if ee is not None and ee[1] == clamped:
                            p = sub.parent()
                            while p is not None:
                                p.setExpanded(True)
                                p = p.parent()
                            self.setCurrentItem(sub)
                            return True
                if walk(ch):
                    return True
            return False

        return walk(self.invisibleRootItem())

    def select_check_case(self, node_id: str, case_index: int) -> bool:
        """精确选中某个检测节点的第 case_index 个情况锚点行（越界时自动夹紧到最后一个情况）。"""
        def walk(item):
            for i in range(item.childCount()):
                ch = item.child(i)
                n = ch.data(0, ROLE_NODE)
                if n is not None and n.id == node_id and n.type == N_CHECK and n.cases:
                    clamped = max(0, min(case_index, len(n.cases) - 1))
                    for j in range(ch.childCount()):
                        sub = ch.child(j)
                        cc = self._check_cases.get(id(sub))
                        if cc is not None and cc[1] == clamped:
                            p = sub.parent()
                            while p is not None:
                                p.setExpanded(True)
                                p = p.parent()
                            self.setCurrentItem(sub)
                            return True
                if walk(ch):
                    return True
            return False

        return walk(self.invisibleRootItem())

    def _fill(self, parent: QTreeWidgetItem, nodes: list[Node], depth: int) -> None:
        for n in nodes:
            item = QTreeWidgetItem([""])
            item.setData(0, ROLE_NODE, n)
            parent.addChild(item)
            row = _NodeRowWidget(
                self,
                n,
                self.label(n),
                lambda nid=n.id: (
                    self.select_node(nid)
                    if (self.selected_node() is None or self.selected_node().id != nid)
                    else None
                ),
                label_color="" if n.enabled else "#9e9e9e",
            )
            self.setItemWidget(item, 0, row)
            if n.type == N_IF:
                self._branch(item, "then", n.then, depth + 1, branch_key=(n.id, "then"))
                for ei, br in enumerate(n.elifs):
                    head = self._branch(item, f"elif {ei + 1}", br.body, depth + 1, branch_key=(n.id, "elif", ei))
                    head.setFlags(head.flags() | Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled)
                    head_text = head.text(0)
                    head.setText(0, "")
                    self._if_elifs[id(head)] = (n, ei)
                    configured = bool(n.enabled and br.cond is not None and br.cond.is_configured())
                    elif_row = _NodeRowWidget(
                        self,
                        br,
                        head_text,
                        lambda nid=n.id, idx=ei: self.select_if_elif(nid, idx),
                        label_color="" if configured else "#a8a8a8",
                    )
                    self.setItemWidget(head, 0, elif_row)
                self._branch(item, "else", n.otherwise, depth + 1, branch_key=(n.id, "else"))
            elif n.type == N_LOOP:
                self._branch(item, "body", n.body, depth + 1, branch_key=(n.id, "body"))
                self._branch(item, "达到上限", n.max_body, depth + 1, branch_key=(n.id, "max_body"))
                self._branch(item, "跳出后", n.break_body, depth + 1, branch_key=(n.id, "break_body"))
            elif n.type == N_CALL:
                self._branch(item, "成功", n.then, depth + 1, branch_key=(n.id, "call_ok"))
                c_suf, c_col = (
                    self._fail_branch_suffix(n.on_fail, bool(n.otherwise))
                    if n.fail_on_false
                    else ("", None)
                )
                self._branch(item, "失败", n.otherwise, depth + 1, suffix=c_suf, color=c_col, branch_key=(n.id, "call_fail"))
            elif n.type == N_CHECK:
                cases = n.ensure_check_cases()
                for ci, c in enumerate(cases):
                    want = "出现" if c.expect else "消失"
                    act_tag = ""
                    if c.hit_action == A_CLICK:
                        act_tag = "·点击"
                    elif c.hit_action == A_LONGPRESS:
                        act_tag = "·长按"
                    tag = f"{c.name}·等{want}{act_tag}"
                    head = self._branch(item, tag, c.body, depth + 1, branch_key=(n.id, "case", ci))
                    # 情况分支支持拖拽换序 + 行内 `# 备注`
                    head.setFlags(head.flags() | Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled)
                    head_text = head.text(0)
                    head.setText(0, "")
                    self._check_cases[id(head)] = (n, ci)
                    configured = bool(n.enabled and c.cond is not None and c.cond.is_configured())
                    case_row = _NodeRowWidget(
                        self,
                        c,
                        head_text,
                        lambda nid=n.id, idx=ci: self.select_check_case(nid, idx),
                        label_color="" if configured else "#a8a8a8",
                    )
                    self.setItemWidget(head, 0, case_row)
                t_suf, t_col = (
                    self._fail_branch_suffix(n.on_fail, bool(n.otherwise))
                    if (not n.otherwise or n.fail_on_timeout)
                    else ("", None)
                )
                self._branch(item, "超时", n.otherwise, depth + 1, suffix=t_suf, color=t_col, branch_key=(n.id, "timeout"))

    @staticmethod
    def _fail_branch_suffix(on_fail: str, has_nodes: bool) -> tuple[str, Optional[str]]:
        """返回 (分支后缀文字, 醒目颜色或 None)，用于提示超时/失败分支会触发的后续行为。"""
        if on_fail == "return_false":
            return (" → 后返回失败" if has_nodes else " → 自动返回失败", "#e11d48")
        if on_fail == "stop":
            return (" → 后报错停止" if has_nodes else " → 报错停止", "#dc2626")
        if on_fail == "skip":
            return (" → 后跳过继续" if has_nodes else " → 跳过继续", None)
        return ("", None)

    def _branch(
        self,
        node_item,
        tag: str,
        nodes: list[Node],
        depth: int,
        *,
        suffix: str = "",
        color: Optional[str] = None,
        branch_key: Optional[tuple] = None,
    ) -> QTreeWidgetItem:
        """分支头是可选锚点：选中它，插入的节点就进这个列表。

        Qt 的 setData 会把 Python list 转换掉，取回来不是原对象，
        所以锚点注册在 self._anchors 里（用 item 作为键）。
        """
        count_txt = str(len(nodes)) if nodes else "空"
        head = QTreeWidgetItem([f"▸ {tag}（{count_txt}{suffix}）"])
        head.setData(0, ROLE_ANCHOR, True)
        if branch_key is not None:
            head.setData(0, ROLE_BRANCH_KEY, branch_key)
        # 分支锚点可接收拖入，但本身不可拖动
        head.setFlags((head.flags() & ~Qt.ItemIsDragEnabled) | Qt.ItemIsDropEnabled)
        head.setForeground(0, QColor(color or "#7a7a7a"))
        node_item.addChild(head)
        self._anchors[id(head)] = nodes
        self._fill(head, nodes, depth)
        if nodes:
            head.setExpanded(True)
        return head

    # ---------------- 标签 ----------------
    @staticmethod
    def label(n: Node) -> str:
        if n.type == N_ACTION:
            if n.action == A_WAIT:
                return f"⏱ 等待 {n.seconds}s"
            if n.action == A_RANDOM_CLICK:
                if (n.point_expr or "").strip():
                    return f"🎲 随机点击 {n.point_expr.strip()}"
                return f"🎲 随机点击（{len(n.points)} 个位置）" if n.points else "🎲 随机点击（未设位置）"
            dx, dy = (int(n.offset[0]), int(n.offset[1])) if len(n.offset) >= 2 else (0, 0)
            off = f" ({dx:+d},{dy:+d})" if (dx or dy) else ""
            prefix = "👆 点击" if n.action == A_CLICK else "✊ 长按"
            if n.use_last_hit:
                return f"{prefix} 上次命中{off}"
            if (n.point_expr or "").strip():
                return f"{prefix} {n.point_expr.strip()}{off}"
            if n.action == A_CLICK:
                return f"👆 点击 {tuple(n.point)}" if n.point else "👆 点击（未设位置）"
            if n.action == A_LONGPRESS:
                return f"✊ 长按 {tuple(n.point)}" if n.point else "✊ 长按（未设位置）"
        if n.type == N_CALL:
            base = f"📦 调用 {n.ref or '（未指定）'}"
            if n.result_var:
                base += f" → {n.result_var}"
            if n.then or n.otherwise:
                base += f"（成功 {len(n.then)} / 失败 {len(n.otherwise)}）"
            return base
        if n.type == N_IF:
            if n.elifs:
                return f"❓ 如果（then {len(n.then)} / {len(n.elifs)} elif / else {len(n.otherwise)}）"
            return f"❓ 如果（then {len(n.then)} / else {len(n.otherwise)}）"
        if n.type == N_LOOP:
            from ..model.nodes import L_FOREACH, L_TIMES

            iv = f" [{n.iter_var}]" if n.iter_var else ""
            if n.loop_mode == L_TIMES:
                return (f"🔁 重复 {n.times} 次{iv}（{len(n.body)}）"
                        f"  上限出口 {len(n.max_body)} / 跳出出口 {len(n.break_body)}")
            if n.loop_mode == L_FOREACH:
                return (f"🔁 遍历 {n.iterable_expr or '?'}{iv}（{len(n.body)}）"
                        f"  完成出口 {len(n.max_body)} / 跳出出口 {len(n.break_body)}")
            return (f"🔁 循环直到条件{iv}（上限 {n.max_loops}，{len(n.body)}）"
                    f"  上限出口 {len(n.max_body)} / 跳出出口 {len(n.break_body)}")
        if n.type == N_READ:
            from ..core.recognize.ocr import format_rotate_label

            rot = format_rotate_label(n.rotate)
            return f"📝 读 {n.var or '?'}" + (f" ({rot})" if rot else "")
        if n.type == N_SET:
            rhs = n.value_expr.strip() if (n.value_expr or "").strip() else n.value
            if n.op == "pop" and not (n.value_expr or "").strip():
                return f"🧮 {n.var or '?'}.pop()"
            if n.op in ("append", "pop", "remove"):
                return f"🧮 {n.var or '?'}.{n.op}({rhs})"
            return f"🧮 {n.var or '?'} {n.op} {rhs}"
        if n.type == N_STOP:
            return "⏹ 停止流程"
        if n.type == N_BREAK:
            return f"⏭ 跳出循环 x{n.levels}"
        if n.type == N_RETURN:
            return "✅ 返回成功" if n.return_ok else "❌ 返回失败"
        if n.type == N_PRINT:
            return f"💬 打印 {n.message}" if n.message else "💬 打印（空）"
        if n.type == N_PYTHON:
            first = next((ln.strip() for ln in (n.code or "").splitlines() if ln.strip()), "")
            if len(first) > 42:
                first = first[:41] + "…"
            return f"🐍 Python：{first}" if first else "🐍 Python（空）"
        if n.type == N_CHECK:
            if len(n.cases) > 1:
                return f"🔍 检测（{len(n.cases)} 个情况，{n.timeout}s）"
            want = "出现" if n.expect else "消失"
            return f"🔍 检测 等{want}（{n.timeout}s）"
        return n.type

    # ---------------- 选中 ----------------
    def _on_current(self, cur, _prev) -> None:
        if cur is None:
            self.selection_changed.emit(None)
            return
        cc = self._check_cases.get(id(cur))
        if cc is not None:
            check_node, ci = cc
            check_node._ap2_cur_case = ci
            self.selection_changed.emit(check_node)
            return
        ee = self._if_elifs.get(id(cur))
        if ee is not None:
            if_node, ei = ee
            if_node._ap2_cur_elif = ei
            self.selection_changed.emit(if_node)
            return
        n = cur.data(0, ROLE_NODE)
        if n is not None and n.type == N_IF:
            n._ap2_cur_elif = -1
        self.selection_changed.emit(n)

    def selected_node(self) -> Optional[Node]:
        it = self.currentItem()
        if it is None or it.data(0, ROLE_SPACER):
            return None
        n = it.data(0, ROLE_NODE)
        if n is not None:
            return n
        cc = self._check_cases.get(id(it))
        if cc is not None:
            return cc[0]
        ee = self._if_elifs.get(id(it))
        return ee[0] if ee is not None else None

    def selected_nodes(self) -> list[Node]:
        """返回当前多选的全部顶层有效节点（按树顺序，已自动排除被父节点包含的后代）。"""
        picked_items = set(id(it) for it in self.selectedItems() if not it.data(0, ROLE_SPACER))
        out: list[Node] = []

        def walk(parent_item: QTreeWidgetItem) -> None:
            for i in range(parent_item.childCount()):
                ch = parent_item.child(i)
                if ch.data(0, ROLE_SPACER):
                    continue
                n = ch.data(0, ROLE_NODE)
                if n is not None and id(ch) in picked_items:
                    out.append(n)
                    # 父节点已选中，跳过其内部后代避免重复删除/复制/拖拽
                    continue
                walk(ch)

        walk(self.invisibleRootItem())
        if not out:
            single = self.selected_node()
            if single is not None and self.currentItem() is not None and self.currentItem().data(0, ROLE_NODE) is single:
                out.append(single)
        return out

    def select_node(self, node_id: str) -> None:
        def walk(item):
            for i in range(item.childCount()):
                ch = item.child(i)
                n = ch.data(0, ROLE_NODE)
                if n and n.id == node_id:
                    p = ch.parent()
                    while p is not None:
                        p.setExpanded(True)
                        p = p.parent()
                    self.setCurrentItem(ch)
                    return True
                if walk(ch):
                    return True
            return False

        walk(self.invisibleRootItem())

    # ---------------- 定位父列表 ----------------
    def _owner(self, target: Node) -> list[Node]:
        """返回 target 所在的节点列表（按 id 比较）。"""
        if not self.flow:
            return []

        def walk(nodes):
            for n in nodes:
                if n.id == target.id:
                    return nodes
                for sub in (n.then, n.otherwise, n.body, n.max_body, n.break_body):
                    got = walk(sub)
                    if got is not None:
                        return got
                for c in n.cases:
                    got = walk(c.body)
                    if got is not None:
                        return got
                for b in n.elifs:
                    got = walk(b.body)
                    if got is not None:
                        return got
            return None

        return walk(self.flow.nodes) or self.flow.nodes

    def _target_list(self) -> list[Node]:
        """新节点插入到哪。

        优先级：
            1. 选中了分支锚点（then/else/body 头）  → 插进那个列表
            2. 选中了 if                              → 插进 then
            3. 选中了 loop                            → 插进 body
            4. 选中了普通节点                          → 插进它所在的列表（同级）
        """
        if not self.flow:
            return []
        it = self.currentItem()
        if it is None:
            return self.flow.nodes

        if it.data(0, ROLE_ANCHOR) is not None:
            return self._anchors.get(id(it), self.flow.nodes)

        n = it.data(0, ROLE_NODE)
        if n is None:
            return self.flow.nodes
        if n.type == N_IF:
            return n.then
        if n.type == N_LOOP:
            return n.body
        if n.type == N_CHECK:
            return n.ensure_check_cases()[0].body
        return self._owner(n)

    # ---------------- 插入 / 删除 ----------------
    def _insert(self, node: Node, target: list[Node] | None = None) -> None:
        """插入节点。target 为 None 时才按当前选中行推断。"""
        if not self.flow:
            return
        (target if target is not None else self._target_list()).append(node)
        self.reload()
        self.select_node(node.id)
        self.changed.emit()

    def _insert_sibling(self, node: Node, anchor: Node, before: bool = False) -> None:
        """插到 anchor 之前或之后，与它同级。"""
        if not self.flow:
            return
        lst = self._owner(anchor)
        idx = next((i for i, x in enumerate(lst) if x.id == anchor.id), None)
        if idx is None:
            lst.append(node)
        else:
            lst.insert(idx if before else idx + 1, node)
        self.reload()
        self.select_node(node.id)
        self.changed.emit()

    def insert_templates(self) -> dict[str, Node]:
        return {
            "click": Node(type=N_ACTION, action=A_CLICK, on_fail="return_false"),
            "longpress": Node(type=N_ACTION, action=A_LONGPRESS, on_fail="return_false"),
            "random_click": Node(type=N_ACTION, action=A_RANDOM_CLICK, on_fail="return_false"),
            "wait": Node(type=N_ACTION, action=A_WAIT, on_fail="return_false"),
            "if": Node(type=N_IF, on_fail="return_false"),
            "check": Node(type=N_CHECK, on_fail="return_false"),
            "loop": Node(type=N_LOOP, on_fail="return_false"),
            "call": Node(type=N_CALL, on_fail="return_false", fail_on_false=True),
            "read": Node(type=N_READ, on_fail="return_false"),
            "set": Node(type=N_SET, on_fail="return_false"),
            "print": Node(type=N_PRINT, on_fail="return_false"),
            "python": Node(type=N_PYTHON, on_fail="return_false"),
            "stop": Node(type=N_STOP, on_fail="return_false"),
            "break": Node(type=N_BREAK, on_fail="return_false"),
            "return_ok": Node(type=N_RETURN, return_ok=True, on_fail="return_false"),
            "return_fail": Node(type=N_RETURN, return_ok=False, on_fail="return_false"),
        }

    def _delete(self, n: Node) -> None:
        self.delete_nodes([n])

    def delete_nodes(self, nodes: list[Node]) -> bool:
        """批量删除指定节点列表。"""
        if not nodes:
            return False
        removed = False
        for n in nodes:
            lst = self._owner(n)
            for i, x in enumerate(lst):
                if x.id == n.id:
                    lst.pop(i)
                    removed = True
                    break
        if removed:
            self.reload()
            self.changed.emit()
        return removed

    def set_nodes_enabled(self, nodes: list[Node], enabled: bool) -> bool:
        """批量启用或禁用节点。"""
        if not nodes:
            return False
        changed = False
        for n in nodes:
            if n.enabled != bool(enabled):
                n.enabled = bool(enabled)
                changed = True
        if changed:
            ids = [n.id for n in nodes]
            self.reload()
            self.select_nodes_by_ids(ids)
            self.changed.emit()
        return changed

    def _duplicate(self, n: Node) -> None:
        import copy

        dup = copy.deepcopy(n)
        self._reid(dup)
        lst = self._owner(n)
        idx = next(i for i, x in enumerate(lst) if x.id == n.id)
        lst.insert(idx + 1, dup)
        self.reload()
        self.changed.emit()

    def _reid(self, n: Node) -> None:
        n.id = new_id()
        for sub in (n.then, n.otherwise, n.body, n.max_body, n.break_body):
            for c in sub:
                self._reid(c)
        for cc in n.cases:
            for c in cc.body:
                self._reid(c)
        for br in n.elifs:
            for c in br.body:
                self._reid(c)

    # ---------------- 复制 / 剪切 / 粘贴（支持单选与多选） ----------------
    def copy_node(self, n: Optional[Node]) -> bool:
        """把指定节点（含全部子节点）序列化写入系统剪贴板。"""
        if n is None:
            return False
        return self.copy_nodes([n])

    def copy_nodes(self, nodes: list[Node]) -> bool:
        if not nodes:
            return False
        if len(nodes) == 1:
            payload = {"_magic": CLIPBOARD_MAGIC, "node": nodes[0].to_dict()}
        else:
            payload = {"_magic": CLIPBOARD_MAGIC, "nodes": [n.to_dict() for n in nodes]}
        QApplication.clipboard().setText(json.dumps(payload, ensure_ascii=False))
        return True

    def copy_selected(self) -> bool:
        sel = self.selected_nodes()
        if sel:
            return self.copy_nodes(sel)
        return self.copy_node(self.selected_node())

    def cut_node(self, n: Optional[Node]) -> bool:
        """复制指定节点到系统剪贴板并从当前流删除。"""
        if n is None or not self.copy_node(n):
            return False
        self._delete(n)
        return True

    def cut_nodes(self, nodes: list[Node]) -> bool:
        if not nodes or not self.copy_nodes(nodes):
            return False
        self.delete_nodes(nodes)
        return True

    def cut_selected(self) -> bool:
        sel = self.selected_nodes()
        if sel:
            return self.cut_nodes(sel)
        return self.cut_node(self.selected_node())

    def _clipboard_nodes(self) -> list[Node]:
        """从系统剪贴板解析节点列表（兼容单节点 node 与多节点 nodes），并重新生成全树 id。"""
        text = QApplication.clipboard().text()
        if not text:
            return []
        try:
            data = json.loads(text)
        except Exception:
            return []
        if not isinstance(data, dict) or data.get("_magic") != CLIPBOARD_MAGIC:
            return []
        raw_list: list = []
        if isinstance(data.get("nodes"), list):
            raw_list = data["nodes"]
        elif isinstance(data.get("node"), dict):
            raw_list = [data["node"]]
        out: list[Node] = []
        for raw_node in raw_list:
            if not isinstance(raw_node, dict):
                continue
            try:
                node = Node.from_dict(raw_node)
            except Exception:
                return []
            self._reid(node)
            out.append(node)
        return out

    def _clipboard_node(self) -> Optional[Node]:
        nodes = self._clipboard_nodes()
        return nodes[0] if nodes else None

    def can_paste(self) -> bool:
        return self.flow is not None and bool(self._clipboard_nodes())

    def _resolve_paste_target(self) -> Optional[tuple[list[Node], int]]:
        """解析 Ctrl+V 粘贴目标：(目标列表, 插入索引)。"""
        if not self.flow:
            return None
        cur = self.currentItem()
        if cur is not None and not cur.data(0, ROLE_SPACER):
            if cur.data(0, ROLE_ANCHOR) is not None:
                lst = self._anchors.get(id(cur))
                if lst is not None:
                    return lst, len(lst)
            nd = cur.data(0, ROLE_NODE)
            if isinstance(nd, Node):
                lst = self._owner(nd)
                idx = next((i for i, x in enumerate(lst) if x.id == nd.id), len(lst) - 1)
                return lst, idx + 1
        return self.flow.nodes, len(self.flow.nodes)

    def paste_node_at(self, target_list: list[Node], index: int) -> Optional[Node]:
        """从系统剪贴板粘贴节点（支持单个或多个）到指定列表与位置，并自动选中。"""
        if not self.flow:
            return None
        nodes = self._clipboard_nodes()
        if not nodes:
            return None
        idx = max(0, min(index, len(target_list)))
        for off, nd in enumerate(nodes):
            target_list.insert(idx + off, nd)
        self.reload()
        if len(nodes) == 1:
            self.select_node(nodes[0].id)
        else:
            self.select_nodes_by_ids([nd.id for nd in nodes])
        self.changed.emit()
        return nodes[0]

    def paste_node(self) -> Optional[Node]:
        """按当前选中项粘贴节点。"""
        target = self._resolve_paste_target()
        if target is None:
            return None
        return self.paste_node_at(target[0], target[1])

    def keyPressEvent(self, ev) -> None:
        if (ev.modifiers() & Qt.ControlModifier) and ev.key() == Qt.Key_0:
            self.set_font_size(self.DEFAULT_FONT_SIZE, emit=True)
            ev.accept()
            return
        if ev.matches(QKeySequence.SelectAll):
            self.select_all_nodes()
            ev.accept()
            return
        if ev.key() == Qt.Key_Escape:
            if self.selectedItems() or self.currentItem() is not None:
                self.clear_selection()
                ev.accept()
                return
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            sel = self.selected_nodes()
            if sel:
                self.delete_nodes(sel)
                ev.accept()
                return
        if ev.matches(QKeySequence.Copy):
            if self.copy_selected():
                ev.accept()
                return
        elif ev.matches(QKeySequence.Cut):
            if self.cut_selected():
                ev.accept()
                return
        elif ev.matches(QKeySequence.Paste):
            if self.paste_node() is not None:
                ev.accept()
                return
        super().keyPressEvent(ev)

    def _wrap_nodes(self, nodes: list[Node], wrapper: Node) -> None:
        """把一个或多个节点按顺序包进「如果」或「循环」容器。"""
        if not nodes:
            return
        anchor = nodes[0]
        first_lst = self._owner(anchor)
        first_idx = next((i for i, x in enumerate(first_lst) if x.id == anchor.id), len(first_lst))
        for nd in nodes:
            lst = self._owner(nd)
            for i, x in enumerate(lst):
                if x.id == nd.id:
                    lst.pop(i)
                    if lst is first_lst and i < first_idx:
                        first_idx -= 1
                    break
        if wrapper.type == N_IF:
            wrapper.then.extend(nodes)
        else:
            wrapper.body.extend(nodes)
        first_lst.insert(max(0, min(first_idx, len(first_lst))), wrapper)
        self.reload()
        self.select_node(wrapper.id)
        self.changed.emit()

    def _wrap(self, n: Node, wrapper: Node) -> None:
        self._wrap_nodes([n], wrapper)

    def _move(self, delta: int) -> None:
        n = self.selected_node()
        if not n:
            return
        lst = self._owner(n)
        i = next(k for k, x in enumerate(lst) if x.id == n.id)
        j = i + delta
        if 0 <= j < len(lst):
            lst[i], lst[j] = lst[j], lst[i]
            self.reload()
            self.select_node(n.id)
            self.changed.emit()

    # ---------------- 鼠标拖动换位 / 换层级 ----------------
    @staticmethod
    def _contains_list(node: Node, target_list: list[Node]) -> bool:
        """判断 target_list 是否属于 node 自身的子分支（防止把父节点拖进自己内部）。"""
        for sub in (node.then, node.otherwise, node.body, node.max_body, node.break_body):
            if sub is target_list:
                return True
            for ch in sub:
                if NodeList._contains_list(ch, target_list):
                    return True
        for c in node.cases:
            if c.body is target_list:
                return True
            for ch in c.body:
                if NodeList._contains_list(ch, target_list):
                    return True
        for b in node.elifs:
            if b.body is target_list:
                return True
            for ch in b.body:
                if NodeList._contains_list(ch, target_list):
                    return True
        return False

    def _resolve_drop(
        self, target_item: Optional[QTreeWidgetItem], pos_hint: QAbstractItemView.DropIndicatorPosition
    ) -> Optional[tuple[list[Node], int]]:
        """把拖拽落点解析成 (目标列表, 插入索引)。"""
        if not self.flow:
            return None

        if target_item is None or pos_hint == QAbstractItemView.OnViewport:
            return self.flow.nodes, len(self.flow.nodes)

        if target_item.data(0, ROLE_ANCHOR) is not None:
            lst = self._anchors.get(id(target_item))
            if lst is None:
                return None
            if pos_hint == QAbstractItemView.AboveItem:
                parent = target_item.parent()
                if parent is not None:
                    idx_in_p = parent.indexOfChild(target_item)
                    if idx_in_p > 0:
                        prev_item = parent.child(idx_in_p - 1)
                        prev_lst = self._anchors.get(id(prev_item))
                        if prev_lst is not None:
                            return prev_lst, len(prev_lst)
                return lst, 0
            if pos_hint == QAbstractItemView.BelowItem:
                return lst, 0
            return lst, len(lst)

        target_node: Optional[Node] = target_item.data(0, ROLE_NODE)
        if target_node is None:
            return self.flow.nodes, len(self.flow.nodes)

        if pos_hint == QAbstractItemView.OnItem:
            if target_node.type in (N_IF, N_CALL):
                return target_node.then, len(target_node.then)
            if target_node.type == N_LOOP:
                return target_node.body, len(target_node.body)
            if target_node.type == N_CHECK:
                cases = target_node.ensure_check_cases()
                return cases[0].body, len(cases[0].body)
            lst = self._owner(target_node)
            idx = next((i for i, x in enumerate(lst) if x.id == target_node.id), len(lst) - 1)
            return lst, idx + 1

        lst = self._owner(target_node)
        idx = next((i for i, x in enumerate(lst) if x.id == target_node.id), None)
        if idx is None:
            return lst, len(lst)
        return lst, (idx if pos_hint == QAbstractItemView.AboveItem else idx + 1)

    def move_node(self, node: Node, target_list: list[Node], index: int) -> bool:
        """把 node 移动到 target_list 的 index 位置（支持同级换位与跨层级移动）。"""
        if not self.flow or self._contains_list(node, target_list):
            return False

        src_list = self._owner(node)
        old_idx = next((i for i, x in enumerate(src_list) if x.id == node.id), None)
        if old_idx is None:
            return False

        index = max(0, min(index, len(target_list)))
        if src_list is target_list:
            if old_idx < index:
                index -= 1
            if index == old_idx:
                return False

        src_list.pop(old_idx)
        target_list.insert(index, node)
        self.reload()
        self.select_node(node.id)
        self.changed.emit()
        return True

    def _resolve_case_drop(
        self,
        chk_node: Node,
        target_item: Optional[QTreeWidgetItem],
        pos_hint: QAbstractItemView.DropIndicatorPosition,
    ) -> Optional[int]:
        """解析情况分支的拖拽落点：只允许在同一个检测节点的情况列表内调整顺序。"""
        if target_item is None:
            return None
        cc = self._check_cases.get(id(target_item))
        if cc is not None and cc[0].id == chk_node.id:
            target_idx = cc[1]
            if pos_hint == QAbstractItemView.AboveItem:
                return target_idx
            return target_idx + 1
        # 拖到同一个检测节点的「▸ 超时」上方 -> 移到情况列表末尾
        parent = target_item.parent()
        if (
            parent is not None
            and parent.data(0, ROLE_NODE) is chk_node
            and target_item.data(0, ROLE_ANCHOR) is not None
            and id(target_item) not in self._check_cases
            and pos_hint == QAbstractItemView.AboveItem
        ):
            return len(chk_node.cases)
        return None

    def move_check_case(self, chk_node: Node, old_idx: int, new_idx: int) -> bool:
        """在同一检测节点内移动情况分支的顺序。"""
        cases = chk_node.ensure_check_cases()
        if not (0 <= old_idx < len(cases)):
            return False
        new_idx = max(0, min(new_idx, len(cases)))
        if old_idx < new_idx:
            new_idx -= 1
        if new_idx == old_idx:
            return False
        moved = cases.pop(old_idx)
        cases.insert(new_idx, moved)
        chk_node._ap2_cur_case = new_idx
        chk_node.ensure_check_cases()
        self.reload()
        self.select_check_case(chk_node.id, new_idx)
        self.changed.emit()
        return True

    def _resolve_elif_drop(
        self,
        if_node: Node,
        target_item: Optional[QTreeWidgetItem],
        pos_hint: QAbstractItemView.DropIndicatorPosition,
    ) -> Optional[int]:
        """解析 elif 分支的拖拽落点：只允许在同一个 if 节点的 elif 列表内调整顺序。"""
        if target_item is None:
            return None
        ee = self._if_elifs.get(id(target_item))
        if ee is not None and ee[0].id == if_node.id:
            target_idx = ee[1]
            return target_idx if pos_hint == QAbstractItemView.AboveItem else target_idx + 1
        parent = target_item.parent()
        if (
            parent is not None
            and parent.data(0, ROLE_NODE) is if_node
            and target_item.data(0, ROLE_ANCHOR) is not None
            and id(target_item) not in self._if_elifs
            and pos_hint == QAbstractItemView.AboveItem
            and self._anchors.get(id(target_item)) is if_node.otherwise
        ):
            return len(if_node.elifs)
        return None

    def move_if_elif(self, if_node: Node, old_idx: int, new_idx: int) -> bool:
        """在同一 if 节点内移动 elif 分支的顺序。"""
        if not (0 <= old_idx < len(if_node.elifs)):
            return False
        new_idx = max(0, min(new_idx, len(if_node.elifs)))
        if old_idx < new_idx:
            new_idx -= 1
        if new_idx == old_idx:
            return False
        moved = if_node.elifs.pop(old_idx)
        if_node.elifs.insert(new_idx, moved)
        if_node._ap2_cur_elif = new_idx
        self.reload()
        self.select_if_elif(if_node.id, new_idx)
        self.changed.emit()
        return True

    def move_nodes(self, nodes: list[Node], target_list: list[Node], index: int) -> bool:
        """把多个节点按当前顺序整体移动到 target_list 的 index 位置。"""
        if not self.flow or not nodes:
            return False
        if len(nodes) == 1:
            return self.move_node(nodes[0], target_list, index)
        for nd in nodes:
            if self._contains_list(nd, target_list):
                return False

        index = max(0, min(index, len(target_list)))
        removed: list[Node] = []
        for nd in nodes:
            src_list = self._owner(nd)
            old_idx = next((i for i, x in enumerate(src_list) if x.id == nd.id), None)
            if old_idx is None:
                continue
            src_list.pop(old_idx)
            if src_list is target_list and old_idx < index:
                index -= 1
            removed.append(nd)
        if not removed:
            return False
        for off, nd in enumerate(removed):
            target_list.insert(index + off, nd)
        self.reload()
        self.select_nodes_by_ids([nd.id for nd in removed])
        self.changed.emit()
        return True

    def startDrag(self, supportedActions) -> None:
        cur = self.currentItem()
        cc = self._check_cases.get(id(cur)) if cur is not None else None
        ee = self._if_elifs.get(id(cur)) if cur is not None else None
        if cc is not None:
            self._drag_case = cc
            self._drag_elif = None
            self._drag_node = None
            self._drag_nodes = []
        elif ee is not None:
            self._drag_elif = ee
            self._drag_case = None
            self._drag_node = None
            self._drag_nodes = []
        else:
            self._drag_case = None
            self._drag_elif = None
            sel = self.selected_nodes()
            cur_nd = cur.data(0, ROLE_NODE) if cur is not None else None
            if len(sel) > 1 and cur_nd is not None and any(x.id == cur_nd.id for x in sel):
                self._drag_nodes = sel
                self._drag_node = sel[0]
            else:
                self._drag_node = self.selected_node()
                self._drag_nodes = [self._drag_node] if self._drag_node is not None else []
            if not self._drag_nodes:
                return
        try:
            super().startDrag(supportedActions)
        finally:
            self._drag_node = None
            self._drag_nodes = []
            self._drag_case = None
            self._drag_elif = None

    def insert_node_at(self, node: Node, target_list: list[Node], index: int) -> None:
        """在指定列表的指定位置插入节点、刷新列表并选中它。"""
        idx = max(0, min(index, len(target_list)))
        target_list.insert(idx, node)
        self.reload()
        self.select_node(node.id)
        self.changed.emit()

    @staticmethod
    def _extract_flow_mime(ev) -> Optional[str]:
        mime = ev.mimeData()
        if mime is None or not mime.hasFormat(MIME_FLOW_PATH):
            return None
        raw = bytes(mime.data(MIME_FLOW_PATH)).decode("utf-8", errors="ignore").strip()
        return raw or None

    def can_accept_flow(self, path_str: Optional[str]) -> bool:
        if not path_str or not self.flow:
            return False
        if not path_str.lower().endswith(FLOW_EXT):
            return False
        if self.flow_path is not None:
            try:
                if Path(path_str).resolve() == self.flow_path.resolve():
                    return False
            except OSError:
                return False
        return True

    def dragEnterEvent(self, ev) -> None:
        if ev.source() is self:
            super().dragEnterEvent(ev)
            return
        flow_path = self._extract_flow_mime(ev)
        if self.can_accept_flow(flow_path):
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            return
        ev.ignore()

    def dragMoveEvent(self, ev) -> None:
        if ev.source() is not self:
            flow_path = self._extract_flow_mime(ev)
            if not self.can_accept_flow(flow_path):
                ev.ignore()
                return
            super().dragMoveEvent(ev)
            target_item = self.itemAt(ev.position().toPoint())
            resolved = self._resolve_drop(target_item, self.dropIndicatorPosition())
            if resolved is None:
                ev.ignore()
            else:
                ev.setDropAction(Qt.CopyAction)
                ev.accept()
            return
        if self._drag_case is not None:
            super().dragMoveEvent(ev)
            target_item = self.itemAt(ev.position().toPoint())
            idx = self._resolve_case_drop(self._drag_case[0], target_item, self.dropIndicatorPosition())
            if idx is None:
                ev.ignore()
            return
        if self._drag_elif is not None:
            super().dragMoveEvent(ev)
            target_item = self.itemAt(ev.position().toPoint())
            idx = self._resolve_elif_drop(self._drag_elif[0], target_item, self.dropIndicatorPosition())
            if idx is None:
                ev.ignore()
            return
        dragged_list = self._drag_nodes or ([self._drag_node] if self._drag_node else [])
        if not dragged_list:
            s = self.selected_node()
            dragged_list = [s] if s is not None else []
        if not dragged_list:
            ev.ignore()
            return
        super().dragMoveEvent(ev)
        target_item = self.itemAt(ev.position().toPoint())
        resolved = self._resolve_drop(target_item, self.dropIndicatorPosition())
        if resolved is None or any(self._contains_list(d, resolved[0]) for d in dragged_list):
            ev.ignore()

    def dropEvent(self, ev) -> None:
        if not self.flow:
            ev.ignore()
            return
        target_item = self.itemAt(ev.position().toPoint())
        pos_hint = self.dropIndicatorPosition()

        if ev.source() is not self:
            flow_path = self._extract_flow_mime(ev)
            if not self.can_accept_flow(flow_path):
                ev.ignore()
                return
            resolved = self._resolve_drop(target_item, pos_hint)
            if resolved is None:
                ev.ignore()
                return
            target_list, idx = resolved
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
            assert flow_path is not None
            self.flow_dropped.emit(flow_path, target_list, idx)
            return

        if self._drag_case is not None:
            chk_node, old_idx = self._drag_case
            new_idx = self._resolve_case_drop(chk_node, target_item, pos_hint)
            if new_idx is not None and self.move_check_case(chk_node, old_idx, new_idx):
                ev.setDropAction(Qt.IgnoreAction)
                ev.accept()
            else:
                ev.ignore()
            return

        if self._drag_elif is not None:
            if_node, old_idx = self._drag_elif
            new_idx = self._resolve_elif_drop(if_node, target_item, pos_hint)
            if new_idx is not None and self.move_if_elif(if_node, old_idx, new_idx):
                ev.setDropAction(Qt.IgnoreAction)
                ev.accept()
            else:
                ev.ignore()
            return

        dragged_list = self._drag_nodes or ([self._drag_node] if self._drag_node else [])
        if not dragged_list:
            s = self.selected_node()
            dragged_list = [s] if s is not None else []
        if not dragged_list:
            ev.ignore()
            return

        resolved = self._resolve_drop(target_item, pos_hint)
        if resolved is None:
            ev.ignore()
            return

        target_list, idx = resolved
        if self.move_nodes(dragged_list, target_list, idx):
            # 必须把 dropAction 设为 IgnoreAction，防止 Qt 的 InternalMove 在
            # startDrag 返回 MoveAction 后把刚 reload 并选中的行再次删掉！
            ev.setDropAction(Qt.IgnoreAction)
            ev.accept()
        else:
            ev.ignore()

    def _build_add_menu(
        self,
        parent_menu: QMenu,
        title: str,
        picked_holder: Optional[list] = None,
    ) -> dict:
        """构建分类上色、跟随编辑区字号的“插入节点类型”子菜单，返回 {QAction: Node} 映射。"""
        px = self._font_size
        sub = parent_menu.addMenu(title)
        sub.setStyleSheet(
            f"QMenu {{ font-size: {px}px; background: #ffffff; border: 1px solid #d0d7de; "
            "border-radius: 8px; padding: 6px 6px; }"
        )
        tmpl = self.insert_templates()
        groups: list[tuple[str, list[tuple[str, str]]]] = [
            ("动作", [
                ("👆 点击", "click"),
                ("✊ 长按", "longpress"),
                ("🎲 随机点击", "random_click"),
                ("⏱ 等待", "wait"),
            ]),
            ("流程控制", [
                ("❓ 如果", "if"),
                ("🔍 检测", "check"),
                ("🔁 循环", "loop"),
                ("📦 调用另一个流", "call"),
            ]),
            ("数据与日志", [
                ("📝 读数字到变量", "read"),
                ("🧮 变量运算", "set"),
                ("💬 打印", "print"),
                ("🐍 Python 代码", "python"),
            ]),
            ("结束与跳转", [
                ("⏭ 跳出循环", "break"),
                ("✅ 返回成功", "return_ok"),
                ("❌ 返回失败", "return_fail"),
                ("⏹ 停止流程", "stop"),
            ]),
        ]

        acts: dict = {}
        hdr_px = max(10, px - 2)
        for gi, (gname, entries) in enumerate(groups):
            hdr_act = QWidgetAction(sub)
            hdr_lbl = QLabel(gname)
            top_pad = 2 if gi == 0 else 6
            hdr_lbl.setStyleSheet(
                f"color: #64748b; font-size: {hdr_px}px; font-weight: 600; "
                f"padding: {top_pad}px 6px 2px 6px; background: transparent;"
            )
            hdr_act.setDefaultWidget(hdr_lbl)
            hdr_act.setEnabled(False)
            sub.addAction(hdr_act)

            for text, key in entries:
                node = tmpl[key]
                border_hex, fill_hex = _NODE_COLORS.get(node.type, ("#94a3b8", "#f8fafc"))
                wa = QWidgetAction(sub)
                wrap = QWidget()
                wrap.setStyleSheet("background: transparent;")
                wlay = QHBoxLayout(wrap)
                wlay.setContentsMargins(2, 2, 2, 2)
                wlay.setSpacing(0)

                btn = QPushButton(text)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.setStyleSheet(
                    f"QPushButton {{"
                    f"  text-align: left;"
                    f"  font-size: {px}px;"
                    f"  color: #1f2328;"
                    f"  background: {fill_hex};"
                    f"  border: 1px solid {border_hex};"
                    f"  border-left: 4px solid {border_hex};"
                    f"  border-radius: 5px;"
                    f"  padding: {max(3, px // 4)}px 12px {max(3, px // 4)}px 8px;"
                    f"}}"
                    f"QPushButton:hover {{"
                    f"  background: #ffffff;"
                    f"  border: 1.5px solid {border_hex};"
                    f"  border-left: 5px solid {border_hex};"
                    f"}}"
                )

                def _on_pick(_checked=False, a=wa) -> None:
                    if picked_holder is not None:
                        picked_holder[0] = a
                    sub.close()
                    parent_menu.close()

                btn.clicked.connect(_on_pick)
                wlay.addWidget(btn)
                wa.setDefaultWidget(wrap)
                sub.addAction(wa)
                acts[wa] = node

        return acts

    # ---------------- 右键菜单 ----------------
    def _menu(self, pos) -> None:
        if not self.flow:
            return
        item = self.itemAt(pos)
        n = item.data(0, ROLE_NODE) if item else None
        is_anchor = bool(item is not None and item.data(0, ROLE_ANCHOR) is not None)

        menu = QMenu(self)
        px = self._font_size
        menu.setStyleSheet(
            f"QMenu {{ font-size: {px}px; background: #ffffff; border: 1px solid #d0d7de; border-radius: 6px; padding: 4px; }}"
            f"QMenu::item {{ padding: {max(4, px // 3)}px 16px {max(4, px // 3)}px 10px; border-radius: 4px; }}"
            "QMenu::item:selected { background: #e8f0fe; color: #1f2328; }"
            "QMenu::separator { height: 1px; background: #e5e7eb; margin: 4px 6px; }"
        )
        picked_holder: list = [None]
        append_acts: dict = {}
        append_target: list[Node] = self.flow.nodes
        before_acts: dict = {}
        after_acts: dict = {}

        # 右键处的真实插入目标。空白处 = 顶层末尾，绝不回退到“当前选中行”
        if item is None:
            append_target = self.flow.nodes
            append_acts = self._build_add_menu(menu, "插入到顶层末尾", picked_holder)
        elif is_anchor:
            append_target = self._anchors.get(id(item), self.flow.nodes)
            cc_tmp = self._check_cases.get(id(item))
            ee_tmp = self._if_elifs.get(id(item))
            if cc_tmp is not None:
                anchor_label = f"▸ {cc_tmp[0].cases[cc_tmp[1]].name}"
            elif ee_tmp is not None:
                anchor_label = f"▸ elif {ee_tmp[1] + 1}"
            else:
                anchor_label = item.text(0)
            append_acts = self._build_add_menu(menu, f"插入到 {anchor_label}", picked_holder)
        elif n is not None and n.type == N_IF:
            append_target = n.then
            append_acts = self._build_add_menu(menu, "插入到 if 的 then", picked_holder)
            menu.addSeparator()
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）", picked_holder)
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）", picked_holder)
        elif n is not None and n.type == N_LOOP:
            append_target = n.body
            append_acts = self._build_add_menu(menu, "插入到循环 body", picked_holder)
            menu.addSeparator()
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）", picked_holder)
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）", picked_holder)
        elif n is not None:
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）", picked_holder)
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）", picked_holder)
        else:
            append_target = self.flow.nodes
            append_acts = self._build_add_menu(menu, "插入到顶层末尾", picked_holder)

        a_add_case = a_ren_case = a_del_case = None
        a_add_elif = a_del_elif = None
        cc_info = self._check_cases.get(id(item)) if item is not None else None
        ee_info = self._if_elifs.get(id(item)) if item is not None else None
        if n is not None and n.type == N_CHECK:
            menu.addSeparator()
            a_add_case = menu.addAction("＋ 添加情况分支")
        elif cc_info is not None:
            chk_nd, chk_ci = cc_info
            menu.addSeparator()
            a_ren_case = menu.addAction("重命名情况…")
            if len(chk_nd.cases) > 1:
                a_del_case = menu.addAction("删除该情况")
        elif n is not None and n.type == N_IF:
            menu.addSeparator()
            a_add_elif = menu.addAction("＋ 添加 elif 分支")
        elif ee_info is not None:
            menu.addSeparator()
            a_add_elif = menu.addAction("＋ 在下方添加 elif 分支")
            a_del_elif = menu.addAction("删除该 elif 分支")

        sel_nodes = self.selected_nodes()
        is_multi = (
            n is not None
            and len(sel_nodes) > 1
            and any(x.id == n.id for x in sel_nodes)
        )
        a_copy = a_cut = a_paste = a_dup = a_del = a_up = a_down = a_wrap_if = a_wrap_loop = None
        a_enable = a_disable = a_sel_all = a_deselect = None
        can_paste = self.can_paste()
        if is_multi:
            cnt = len(sel_nodes)
            menu.addSeparator()
            a_copy = menu.addAction(f"复制已选 {cnt} 项\tCtrl+C")
            a_cut = menu.addAction(f"剪切已选 {cnt} 项\tCtrl+X")
            a_paste = menu.addAction("粘贴\tCtrl+V")
            a_paste.setEnabled(can_paste)
            menu.addSeparator()
            a_enable = menu.addAction(f"批量启用 ({cnt})")
            a_disable = menu.addAction(f"批量禁用 ({cnt})")
            a_del = menu.addAction(f"删除已选 {cnt} 项\tDel")
            menu.addSeparator()
            a_wrap_if = menu.addAction(f"批量包进「如果」({cnt})")
            a_wrap_loop = menu.addAction(f"批量包进「循环」({cnt})")
            menu.addSeparator()
            a_deselect = menu.addAction("取消选择\tEsc")
        elif n is not None:
            menu.addSeparator()
            a_copy = menu.addAction("复制\tCtrl+C")
            a_cut = menu.addAction("剪切\tCtrl+X")
            a_paste = menu.addAction("粘贴\tCtrl+V")
            a_paste.setEnabled(can_paste)
            menu.addSeparator()
            a_dup = menu.addAction("创建副本")
            a_del = menu.addAction("删除\tDel")
            menu.addSeparator()
            a_up = menu.addAction("上移")
            a_down = menu.addAction("下移")
            if n.type != N_IF:
                menu.addSeparator()
                a_wrap_if = menu.addAction("包进「如果」")
            if n.type != N_LOOP:
                a_wrap_loop = menu.addAction("包进「循环」")
            menu.addSeparator()
            a_sel_all = menu.addAction("全选\tCtrl+A")
            a_deselect = menu.addAction("取消选择\tEsc")
        else:
            menu.addSeparator()
            a_paste = menu.addAction("粘贴\tCtrl+V")
            a_paste.setEnabled(can_paste)
            a_sel_all = menu.addAction("全选\tCtrl+A")
            if sel_nodes:
                a_deselect = menu.addAction("取消选择\tEsc")

        act = menu.exec(self.viewport().mapToGlobal(pos))
        if picked_holder[0] is not None:
            act = picked_holder[0]
        if act is None:
            return

        if act in before_acts and before_acts[act] is not None and n is not None:
            node = before_acts[act]
            if node.type != N_CALL or self._prompt_call_ref(node):
                self._insert_sibling(node, n, before=True)
            return

        if act in after_acts and after_acts[act] is not None and n is not None:
            node = after_acts[act]
            if node.type != N_CALL or self._prompt_call_ref(node):
                self._insert_sibling(node, n, before=False)
            return

        if act in append_acts and append_acts[act] is not None:
            node = append_acts[act]
            if node.type != N_CALL or self._prompt_call_ref(node):
                self._insert(node, append_target)
            return

        if act == a_add_case and n is not None:
            n.add_check_case()
            n._ap2_cur_case = len(n.cases) - 1
            self.reload()
            self.select_node(n.id)
            self.changed.emit()
        elif act == a_ren_case and cc_info is not None:
            chk_nd, chk_ci = cc_info
            old_name = chk_nd.cases[chk_ci].name
            new_name, ok = QInputDialog.getText(self, "重命名情况", "情况名称：", text=old_name)
            if ok and new_name.strip() and new_name.strip() != old_name:
                chk_nd.cases[chk_ci].name = new_name.strip()
                self.reload()
                self.select_node(chk_nd.id)
                self.changed.emit()
        elif act == a_del_case and cc_info is not None:
            chk_nd, chk_ci = cc_info
            if len(chk_nd.cases) > 1:
                chk_nd.cases.pop(chk_ci)
                chk_nd._ap2_cur_case = max(0, min(chk_ci, len(chk_nd.cases) - 1))
                chk_nd.ensure_check_cases()
                self.reload()
                self.select_node(chk_nd.id)
                self.changed.emit()
        elif act == a_add_elif and n is not None and n.type == N_IF:
            n.add_elif()
            new_ei = len(n.elifs) - 1
            n._ap2_cur_elif = new_ei
            self.reload()
            self.select_if_elif(n.id, new_ei)
            self.changed.emit()
        elif act == a_add_elif and ee_info is not None:
            if_nd, ei = ee_info
            if_nd.add_elif(ei + 1)
            if_nd._ap2_cur_elif = ei + 1
            self.reload()
            self.select_if_elif(if_nd.id, ei + 1)
            self.changed.emit()
        elif act == a_del_elif and ee_info is not None:
            if_nd, ei = ee_info
            if 0 <= ei < len(if_nd.elifs):
                if_nd.elifs.pop(ei)
                if_nd._ap2_cur_elif = min(ei, len(if_nd.elifs) - 1) if if_nd.elifs else -1
                self.reload()
                if if_nd.elifs:
                    self.select_if_elif(if_nd.id, if_nd._ap2_cur_elif)
                else:
                    self.select_node(if_nd.id)
                self.changed.emit()
        elif act == a_copy and n is not None:
            self.copy_nodes(sel_nodes) if is_multi else self.copy_node(n)
        elif act == a_cut and n is not None:
            self.cut_nodes(sel_nodes) if is_multi else self.cut_node(n)
        elif act == a_paste:
            if n is not None:
                lst = self._owner(n)
                idx = next((i for i, x in enumerate(lst) if x.id == n.id), len(lst) - 1)
                self.paste_node_at(lst, idx + 1)
            elif is_anchor:
                self.paste_node_at(append_target, len(append_target))
            else:
                self.paste_node_at(self.flow.nodes, len(self.flow.nodes))
        elif act == a_dup and n is not None:
            self._duplicate(n)
        elif act == a_del and n is not None:
            self.delete_nodes(sel_nodes) if is_multi else self._delete(n)
        elif act == a_enable and is_multi:
            self.set_nodes_enabled(sel_nodes, True)
        elif act == a_disable and is_multi:
            self.set_nodes_enabled(sel_nodes, False)
        elif act == a_up:
            self._move(-1)
        elif act == a_down:
            self._move(1)
        elif act == a_wrap_if and n is not None:
            wrap_nd = Node(type=N_IF, on_fail="return_false")
            self._wrap_nodes(sel_nodes, wrap_nd) if is_multi else self._wrap(n, wrap_nd)
        elif act == a_wrap_loop and n is not None:
            wrap_nd = Node(type=N_LOOP, on_fail="return_false")
            self._wrap_nodes(sel_nodes, wrap_nd) if is_multi else self._wrap(n, wrap_nd)
        elif act == a_sel_all:
            self.select_all_nodes()
        elif act == a_deselect:
            self.clear_selection()

    def _prompt_call_ref(self, node: Node) -> bool:
        ref, ok = QInputDialog.getText(
            self, "调用另一个流",
            "输入被调用文件的路径（相对工作区根，如 ab2/components/翻牌）：",
        )
        if not ok or not ref.strip():
            return False
        node.ref = ref.strip()
        return True

    def _insert_call(self, node: Node, target: list[Node] | None = None) -> None:
        if self._prompt_call_ref(node):
            self._insert(node, target)
