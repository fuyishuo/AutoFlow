"""缩进节点列表：一个 .flow 文件的可视化编辑区。

用 QTreeWidget 表现无限嵌套（if 的 then/otherwise、loop 的 body）。
每行右侧有右键菜单：上方插入 / 下方插入 / 包进判断 / 包进循环 / 删除 / 复制。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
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
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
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
        self.setFixedHeight(20)
        self.setMinimumWidth(60)
        self.setStyleSheet(
            "QLineEdit {"
            "  border: 1px solid transparent;"
            "  border-radius: 3px;"
            "  background: transparent;"
            "  color: #5c7a5e;"
            "  font-size: 12px;"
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
        self.textChanged.connect(self._notify_state)
        self.returnPressed.connect(self._commit_and_unfocus)
        self.editingFinished.connect(self._commit)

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

        lbl = QLabel(label_text)
        lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if label_color:
            lbl.setStyleSheet(f"color: {label_color}; background: transparent;")
        else:
            lbl.setStyleSheet("background: transparent;")
        self.label_widget = lbl

        self._hash = QLabel("#")
        self._hash.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._update_hash_style(bool(target.note))

        self.note_edit = _InlineNoteEdit(
            tree, target, select_cb, on_text_state=self._update_hash_style
        )

        lay.addWidget(lbl, 0)
        lay.addSpacing(8)
        lay.addWidget(self._hash, 0)
        lay.addWidget(self.note_edit, 1)

    def _update_hash_style(self, has_note: bool) -> None:
        color = "#5c7a5e" if has_note else "#b8c4b8"
        self._hash.setStyleSheet(
            f"color: {color}; font-size: 12px; font-weight: 600; background: transparent;"
        )


class NodeList(QTreeWidget):
    changed = Signal()                 # 结构或数据变化
    selection_changed = Signal(object)  # 选中的 Node，或 None
    flow_dropped = Signal(str, object, int)  # (flow_path_str, target_list, insert_index)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.flow: Optional[FlowFile] = None
        self.flow_path: Optional[Path] = None
        self._anchors: dict[int, list[Node]] = {}   # id(item) -> 该分支的真实列表
        self._check_cases: dict[int, tuple[Node, int]] = {}  # id(item) -> (check_node, case_idx)
        self._drag_node: Optional[Node] = None      # 正在拖动的节点
        self._drag_case: Optional[tuple[Node, int]] = None  # 正在拖动的情况分支
        self.setColumnCount(1)
        self.setHeaderHidden(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.currentItemChanged.connect(self._on_current)
        self.setIndentation(18)
        # 行高和字号放大一点，长时间看节点树更舒服
        self.setStyleSheet(
            "QTreeWidget { font-size: 13px; }"
            "QTreeWidget::item { height: 24px; padding-left: 2px; }"
        )
        self.setUniformRowHeights(True)
        # 支持鼠标拖动节点换位与跨层级移动，并支持从左侧文件树拖入 .flow 生成引用节点
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)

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

    def reload(self) -> None:
        current_id = None
        current_case: Optional[tuple[str, int]] = None
        it = self.currentItem()
        if it:
            cc = self._check_cases.get(id(it))
            if cc is not None:
                current_case = (cc[0].id, cc[1])
            else:
                n = it.data(0, ROLE_NODE)
                current_id = n.id if n else None

        self.blockSignals(True)
        self._anchors.clear()
        self._check_cases.clear()
        self.clear()
        if self.flow:
            self._fill(self.invisibleRootItem(), self.flow.nodes, 0)
        if current_case is not None:
            self.select_check_case(current_case[0], current_case[1])
        elif current_id:
            self.select_node(current_id)
        self.blockSignals(False)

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
                self._branch(item, "then", n.then, depth + 1)
                self._branch(item, "else", n.otherwise, depth + 1)
            elif n.type == N_LOOP:
                self._branch(item, "body", n.body, depth + 1)
                self._branch(item, "达到上限", n.max_body, depth + 1)
                self._branch(item, "跳出后", n.break_body, depth + 1)
            elif n.type == N_CALL:
                self._branch(item, "成功", n.then, depth + 1)
                self._branch(item, "失败", n.otherwise, depth + 1)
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
                    head = self._branch(item, tag, c.body, depth + 1)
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
                self._branch(item, "超时", n.otherwise, depth + 1)

    def _branch(self, node_item, tag: str, nodes: list[Node], depth: int) -> QTreeWidgetItem:
        """分支头是可选锚点：选中它，插入的节点就进这个列表。

        Qt 的 setData 会把 Python list 转换掉，取回来不是原对象，
        所以锚点注册在 self._anchors 里（用 item 作为键）。
        """
        head = QTreeWidgetItem([f"▸ {tag}（{len(nodes)}）" if nodes else f"▸ {tag}（空）"])
        head.setData(0, ROLE_ANCHOR, True)
        # 分支锚点可接收拖入，但本身不可拖动
        head.setFlags((head.flags() & ~Qt.ItemIsDragEnabled) | Qt.ItemIsDropEnabled)
        head.setForeground(0, QColor("#7a7a7a"))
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
            return f"📝 读 {n.var or '?'}"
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
        n = cur.data(0, ROLE_NODE)
        self.selection_changed.emit(n)

    def selected_node(self) -> Optional[Node]:
        it = self.currentItem()
        if it is None:
            return None
        n = it.data(0, ROLE_NODE)
        if n is not None:
            return n
        cc = self._check_cases.get(id(it))
        return cc[0] if cc is not None else None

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
            "wait": Node(type=N_ACTION, action=A_WAIT, on_fail="return_false"),
            "if": Node(type=N_IF, on_fail="return_false"),
            "check": Node(type=N_CHECK, on_fail="return_false"),
            "loop": Node(type=N_LOOP, on_fail="return_false"),
            "call": Node(type=N_CALL, on_fail="return_false", fail_on_false=True),
            "read": Node(type=N_READ, on_fail="return_false"),
            "set": Node(type=N_SET, on_fail="return_false"),
            "print": Node(type=N_PRINT, on_fail="return_false"),
            "stop": Node(type=N_STOP, on_fail="return_false"),
            "break": Node(type=N_BREAK, on_fail="return_false"),
            "return_ok": Node(type=N_RETURN, return_ok=True, on_fail="return_false"),
            "return_fail": Node(type=N_RETURN, return_ok=False, on_fail="return_false"),
        }

    def _delete(self, n: Node) -> None:
        lst = self._owner(n)
        for i, x in enumerate(lst):
            if x.id == n.id:
                lst.pop(i)
                break
        self.reload()
        self.changed.emit()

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

    # ---------------- 复制 / 剪切 / 粘贴 ----------------
    def copy_node(self, n: Optional[Node]) -> bool:
        """把指定节点（含全部子节点）序列化写入系统剪贴板。"""
        if n is None:
            return False
        payload = {"_magic": CLIPBOARD_MAGIC, "node": n.to_dict()}
        QApplication.clipboard().setText(json.dumps(payload, ensure_ascii=False))
        return True

    def copy_selected(self) -> bool:
        return self.copy_node(self.selected_node())

    def cut_node(self, n: Optional[Node]) -> bool:
        """复制指定节点到系统剪贴板并从当前流删除。"""
        if n is None or not self.copy_node(n):
            return False
        self._delete(n)
        return True

    def cut_selected(self) -> bool:
        return self.cut_node(self.selected_node())

    def _clipboard_node(self) -> Optional[Node]:
        """从系统剪贴板解析节点并重新生成全树 id；无效返回 None。"""
        text = QApplication.clipboard().text()
        if not text:
            return None
        try:
            data = json.loads(text)
        except Exception:
            return None
        if not isinstance(data, dict) or data.get("_magic") != CLIPBOARD_MAGIC:
            return None
        raw_node = data.get("node")
        if not isinstance(raw_node, dict):
            return None
        try:
            node = Node.from_dict(raw_node)
        except Exception:
            return None
        self._reid(node)
        return node

    def can_paste(self) -> bool:
        return self.flow is not None and self._clipboard_node() is not None

    def _resolve_paste_target(self) -> Optional[tuple[list[Node], int]]:
        """解析 Ctrl+V 粘贴目标：(目标列表, 插入索引)。"""
        if not self.flow:
            return None
        cur = self.currentItem()
        if cur is not None:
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
        """从系统剪贴板粘贴节点到指定列表与位置，并自动选中。"""
        if not self.flow:
            return None
        node = self._clipboard_node()
        if node is None:
            return None
        self.insert_node_at(node, target_list, index)
        return node

    def paste_node(self) -> Optional[Node]:
        """按当前选中项粘贴节点。"""
        target = self._resolve_paste_target()
        if target is None:
            return None
        return self.paste_node_at(target[0], target[1])

    def keyPressEvent(self, ev) -> None:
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

    def _wrap(self, n: Node, wrapper: Node) -> None:
        lst = self._owner(n)
        idx = next(i for i, x in enumerate(lst) if x.id == n.id)
        lst.pop(idx)
        if wrapper.type == N_IF:
            wrapper.then.append(n)
        else:
            wrapper.body.append(n)
        lst.insert(idx, wrapper)
        self.reload()
        self.select_node(wrapper.id)
        self.changed.emit()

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

    def startDrag(self, supportedActions) -> None:
        cur = self.currentItem()
        cc = self._check_cases.get(id(cur)) if cur is not None else None
        if cc is not None:
            self._drag_case = cc
            self._drag_node = None
        else:
            self._drag_case = None
            self._drag_node = self.selected_node()
            if self._drag_node is None:
                return
        try:
            super().startDrag(supportedActions)
        finally:
            self._drag_node = None
            self._drag_case = None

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
        dragged = self._drag_node or self.selected_node()
        if dragged is None:
            ev.ignore()
            return
        super().dragMoveEvent(ev)
        target_item = self.itemAt(ev.position().toPoint())
        resolved = self._resolve_drop(target_item, self.dropIndicatorPosition())
        if resolved is None or self._contains_list(dragged, resolved[0]):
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

        dragged = self._drag_node or self.selected_node()
        if dragged is None:
            ev.ignore()
            return

        resolved = self._resolve_drop(target_item, pos_hint)
        if resolved is None:
            ev.ignore()
            return

        target_list, idx = resolved
        if self.move_node(dragged, target_list, idx):
            # 必须把 dropAction 设为 IgnoreAction，防止 Qt 的 InternalMove 在
            # startDrag 返回 MoveAction 后把刚 reload 并选中的行再次删掉！
            ev.setDropAction(Qt.IgnoreAction)
            ev.accept()
        else:
            ev.ignore()

    def _build_add_menu(self, parent_menu: QMenu, title: str) -> dict:
        """构建一个“插入节点类型”子菜单，返回 {QAction: Node} 映射。"""
        sub = parent_menu.addMenu(title)
        tmpl = self.insert_templates()
        return {
            sub.addAction("👆 点击"): tmpl["click"],
            sub.addAction("✊ 长按"): tmpl["longpress"],
            sub.addAction("⏱ 等待"): tmpl["wait"],
            sub.addSeparator(): None,
            sub.addAction("❓ 如果"): tmpl["if"],
            sub.addAction("🔍 检测"): tmpl["check"],
            sub.addAction("🔁 循环"): tmpl["loop"],
            sub.addAction("📦 调用另一个流"): tmpl["call"],
            sub.addSeparator(): None,
            sub.addAction("📝 读数字到变量"): tmpl["read"],
            sub.addAction("🧮 变量运算"): tmpl["set"],
            sub.addAction("💬 打印"): tmpl["print"],
            sub.addAction("⏹ 停止流程"): tmpl["stop"],
            sub.addAction("⏭ 跳出循环"): tmpl["break"],
            sub.addAction("✅ 返回成功"): tmpl["return_ok"],
            sub.addAction("❌ 返回失败"): tmpl["return_fail"],
        }

    # ---------------- 右键菜单 ----------------
    def _menu(self, pos) -> None:
        if not self.flow:
            return
        item = self.itemAt(pos)
        n = item.data(0, ROLE_NODE) if item else None
        is_anchor = bool(item is not None and item.data(0, ROLE_ANCHOR) is not None)

        menu = QMenu(self)
        append_acts: dict = {}
        append_target: list[Node] = self.flow.nodes
        before_acts: dict = {}
        after_acts: dict = {}

        # 右键处的真实插入目标。空白处 = 顶层末尾，绝不回退到“当前选中行”
        if item is None:
            append_target = self.flow.nodes
            append_acts = self._build_add_menu(menu, "插入到顶层末尾")
        elif is_anchor:
            append_target = self._anchors.get(id(item), self.flow.nodes)
            cc_tmp = self._check_cases.get(id(item))
            anchor_label = f"▸ {cc_tmp[0].cases[cc_tmp[1]].name}" if cc_tmp is not None else item.text(0)
            append_acts = self._build_add_menu(menu, f"插入到 {anchor_label}")
        elif n is not None and n.type == N_IF:
            append_target = n.then
            append_acts = self._build_add_menu(menu, "插入到 if 的 then")
            menu.addSeparator()
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）")
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）")
        elif n is not None and n.type == N_LOOP:
            append_target = n.body
            append_acts = self._build_add_menu(menu, "插入到循环 body")
            menu.addSeparator()
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）")
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）")
        elif n is not None:
            before_acts = self._build_add_menu(menu, "插到该节点之前（同级）")
            after_acts = self._build_add_menu(menu, "插到该节点之后（同级）")
        else:
            append_target = self.flow.nodes
            append_acts = self._build_add_menu(menu, "插入到顶层末尾")

        a_add_case = a_ren_case = a_del_case = None
        cc_info = self._check_cases.get(id(item)) if item is not None else None
        if n is not None and n.type == N_CHECK:
            menu.addSeparator()
            a_add_case = menu.addAction("＋ 添加情况分支")
        elif cc_info is not None:
            chk_nd, chk_ci = cc_info
            menu.addSeparator()
            a_ren_case = menu.addAction("重命名情况…")
            if len(chk_nd.cases) > 1:
                a_del_case = menu.addAction("删除该情况")

        a_copy = a_cut = a_paste = a_dup = a_del = a_up = a_down = a_wrap_if = a_wrap_loop = None
        can_paste = self.can_paste()
        if n is not None:
            menu.addSeparator()
            a_copy = menu.addAction("复制\tCtrl+C")
            a_cut = menu.addAction("剪切\tCtrl+X")
            a_paste = menu.addAction("粘贴\tCtrl+V")
            a_paste.setEnabled(can_paste)
            menu.addSeparator()
            a_dup = menu.addAction("创建副本")
            a_del = menu.addAction("删除")
            menu.addSeparator()
            a_up = menu.addAction("上移")
            a_down = menu.addAction("下移")
            if n.type != N_IF:
                menu.addSeparator()
                a_wrap_if = menu.addAction("包进「如果」")
            if n.type != N_LOOP:
                a_wrap_loop = menu.addAction("包进「循环」")
        else:
            menu.addSeparator()
            a_paste = menu.addAction("粘贴\tCtrl+V")
            a_paste.setEnabled(can_paste)

        act = menu.exec(self.viewport().mapToGlobal(pos))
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
        elif act == a_copy and n is not None:
            self.copy_node(n)
        elif act == a_cut and n is not None:
            self.cut_node(n)
        elif act == a_paste:
            if n is not None:
                lst = self._owner(n)
                idx = next((i for i, x in enumerate(lst) if x.id == n.id), len(lst) - 1)
                self.paste_node_at(lst, idx + 1)
            elif is_anchor:
                self.paste_node_at(append_target, len(append_target))
            else:
                self.paste_node_at(self.flow.nodes, len(self.flow.nodes))
        elif act == a_dup:
            self._duplicate(n)
        elif act == a_del:
            self._delete(n)
        elif act == a_up:
            self._move(-1)
        elif act == a_down:
            self._move(1)
        elif act == a_wrap_if:
            self._wrap(n, Node(type=N_IF, on_fail="return_false"))
        elif act == a_wrap_loop:
            self._wrap(n, Node(type=N_LOOP, on_fail="return_false"))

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
