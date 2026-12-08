"""右侧属性面板：显示选中节点的参数。

按节点类型切换显示哪些字段。改动立即写回模型并发 changed 信号。
"""

from __future__ import annotations

import ast
import keyword
from pathlib import Path
import re
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPixmap, QSyntaxHighlighter, QTextCharFormat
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
    QLayout,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.vars import (
    BUILTIN_VARS,
    CMP_OPS,
    SET_OPS,
    collect_flow_vars,
    collect_workspace_globals,
)
from ..model.nodes import (
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    A_RANDOM_CLICK,
    C_COLOR,
    C_TEMPLATE,
    C_VAR,
    L_FOREACH,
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
    N_PRINT,
    N_PYTHON,
    CondItem,
    Condition,
    Node,
)

# 与编辑区 NodeList 一致的节点大类配色：(边框色, 淡背景色, 标题强调色)
_PROP_COLORS: dict[str, tuple[str, str, str]] = {
    N_IF: ("#f59e0b", "#fffbeb", "#b45309"),
    N_LOOP: ("#8b5cf6", "#f5f3ff", "#6d28d9"),
    N_CHECK: ("#06b6d4", "#ecfeff", "#0e7490"),
    N_ACTION: ("#3b82f6", "#eff6ff", "#1d4ed8"),
    N_CALL: ("#6366f1", "#eef2ff", "#4338ca"),
    N_SET: ("#10b981", "#ecfdf5", "#047857"),
    N_READ: ("#10b981", "#ecfdf5", "#047857"),
    N_PRINT: ("#10b981", "#ecfdf5", "#047857"),
    N_PYTHON: ("#0284c7", "#f0f9ff", "#0369a1"),
    N_RETURN: ("#f43f5e", "#fff1f2", "#be123c"),
    N_BREAK: ("#f97316", "#fff7ed", "#c2410c"),
    N_STOP: ("#ef4444", "#fef2f2", "#b91c1c"),
}


class _FlowLayout(QLayout):
    """自动换行的横向流式布局，用于横向彩色标签行。"""

    def __init__(self, parent=None, margin: int = 0, hspacing: int = 4, vspacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self._hspacing = hspacing
        self._vspacing = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._hspacing
            if next_x - self._hspacing > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._vspacing
                next_x = x + sz.width() + self._hspacing
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


class _SectionCard(QFrame):
    """带颜色边框、淡色背景、左侧色条与短缩进的分级卡片容器。"""

    def __init__(
        self,
        title: str,
        border_hex: str,
        fill_hex: str,
        title_hex: str,
        *,
        indent: int = 0,
        font_px: int = 12,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PropCard")
        self.setStyleSheet(
            f"QFrame#PropCard {{"
            f"  background: {fill_hex};"
            f"  border: 1px solid {border_hex};"
            f"  border-left: 3px solid {border_hex};"
            f"  border-radius: 6px;"
            f"}}"
        )
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(8 + indent, 6, 8, 8)
        self.vbox.setSpacing(6)

        if title:
            lbl = QLabel(title)
            hdr_px = max(9, font_px - 1)
            lbl.setStyleSheet(
                f"color: {title_hex}; font-size: {hdr_px}px; font-weight: 700; background: transparent;"
            )
            self.vbox.addWidget(lbl)

    def make_form(self) -> QFormLayout:
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(5)
        self.vbox.addLayout(form)
        return form


def _make_pill(
    text: str,
    *,
    active: bool,
    accent_hex: str,
    fill_hex: str,
    tooltip: str = "",
    font_px: int = 12,
) -> QPushButton:
    """横向彩色胶囊标签按钮。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFocusPolicy(Qt.NoFocus)
    if tooltip:
        btn.setToolTip(tooltip)
    if active:
        btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {accent_hex};"
            f"  color: #ffffff;"
            f"  border: 1px solid {accent_hex};"
            f"  border-radius: 11px;"
            f"  padding: 2px 10px;"
            f"  font-size: {font_px}px;"
            f"  font-weight: 600;"
            f"}}"
        )
    else:
        btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: {fill_hex};"
            f"  color: #334155;"
            f"  border: 1px solid {accent_hex};"
            f"  border-radius: 11px;"
            f"  padding: 2px 10px;"
            f"  font-size: {font_px}px;"
            f"}}"
            f"QPushButton:hover {{"
            f"  background: #ffffff;"
            f"}}"
        )
    return btn


def _make_tool_chip(text: str, tooltip: str = "", font_px: int = 12) -> QPushButton:
    """标签栏旁边的紧凑操作小按钮（＋ / ← / → / 删除）。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFocusPolicy(Qt.NoFocus)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setStyleSheet(
        f"QPushButton {{"
        f"  background: #ffffff;"
        f"  color: #334155;"
        f"  border: 1px solid #cbd5e1;"
        f"  border-radius: 5px;"
        f"  padding: 2px 7px;"
        f"  font-size: {font_px}px;"
        f"}}"
        "QPushButton:hover:enabled {"
        "  background: #f1f5f9;"
        "  border-color: #94a3b8;"
        "}"
        "QPushButton:disabled {"
        "  color: #cbd5e1;"
        "  border-color: #e2e8f0;"
        "}"
    )
    return btn


def _make_badge(
    text: str,
    border_hex: str = "#cbd5e1",
    fill_hex: str = "#ffffff",
    font_px: int = 12,
) -> QLabel:
    lbl = QLabel(text)
    bpx = max(9, font_px - 1)
    lbl.setStyleSheet(
        f"background: {fill_hex}; color: #475569; border: 1px solid {border_hex}; "
        f"border-radius: 9px; padding: 1px 8px; font-size: {bpx}px;"
    )
    return lbl


class _PythonHighlighter(QSyntaxHighlighter):
    """轻量 Python 语法高亮（关键字 / 内置函数 / 字符串 / 数字 / 注释）。"""

    _BUILTINS = (
        "print", "len", "range", "int", "float", "str", "bool", "list", "dict", "tuple", "set",
        "min", "max", "sum", "abs", "round", "enumerate", "zip", "sorted", "reversed",
        "click", "long_press", "wait", "grab", "fail", "break_loop", "return_flow", "g",
    )

    def __init__(self, doc) -> None:
        super().__init__(doc)
        self._rules: list[tuple[re.Pattern, QTextCharFormat]] = []

        def _fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Bold)
            if italic:
                f.setFontItalic(True)
            return f

        kw_pat = r"\b(?:" + "|".join(re.escape(k) for k in keyword.kwlist) + r")\b"
        self._rules.append((re.compile(kw_pat), _fmt("#7c3aed", bold=True)))

        bi_pat = r"\b(?:" + "|".join(self._BUILTINS) + r")\b"
        self._rules.append((re.compile(bi_pat), _fmt("#0284c7")))

        self._rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), _fmt("#d97706")))
        self._rules.append((re.compile(r"(?:[rfubRFUB]{0,2})'(?:\\.|[^'\\])*'"), _fmt("#059669")))
        self._rules.append((re.compile(r'(?:[rfubRFUB]{0,2})"(?:\\.|[^"\\])*"'), _fmt("#059669")))
        self._rules.append((re.compile(r"#[^\n]*"), _fmt("#64748b", italic=True)))

    def highlightBlock(self, text: str) -> None:
        for pat, fmt in self._rules:
            for m in pat.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class _PythonCodeEdit(QPlainTextEdit):
    """支持语法高亮、Tab 转 4 空格、Shift+Tab 反缩进与回车自动缩进的代码框。"""

    def __init__(self, code: str = "", font_px: int = 12, parent=None) -> None:
        super().__init__(code, parent)
        self.setPlaceholderText("# 在此编写 Python 代码，直接读写流程变量与 g.全局变量\n# 示例：t0 = time.monotonic()")
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setStyleSheet(
            f"QPlainTextEdit {{"
            f"  font-family: Consolas, 'Cascadia Code', 'Microsoft YaHei UI', monospace;"
            f"  font-size: {font_px}px;"
            f"  background: #ffffff;"
            f"  color: #1e293b;"
            f"  border: 1px solid #cbd5e1;"
            f"  border-radius: 5px;"
            f"  padding: 4px;"
            f"}}"
            "QPlainTextEdit:focus { border: 1.5px solid #0284c7; }"
        )
        self._hl = _PythonHighlighter(self.document())

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Tab and not (ev.modifiers() & Qt.ControlModifier):
            self.insertPlainText("    ")
            ev.accept()
            return
        if ev.key() == Qt.Key_Backtab:
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.StartOfLine)
            line_txt = cur.block().text()
            spaces = min(4, len(line_txt) - len(line_txt.lstrip(" ")))
            if spaces > 0:
                for _ in range(spaces):
                    cur.deleteChar()
            ev.accept()
            return
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter) and not (ev.modifiers() & Qt.ControlModifier):
            cur = self.textCursor()
            line_txt = cur.block().text()
            indent = line_txt[: len(line_txt) - len(line_txt.lstrip(" \t"))]
            stripped = line_txt.rstrip()
            if stripped.endswith(":"):
                indent += "    "
            super().keyPressEvent(ev)
            self.insertPlainText(indent)
            return
        super().keyPressEvent(ev)


def _check_python_syntax(code: str) -> tuple[bool, str]:
    src = (code or "").strip()
    if not src:
        return True, "（空代码块）"
    try:
        ast.parse(code, mode="exec")
        return True, "✓ 语法正常"
    except SyntaxError as e:
        ln = e.lineno or 1
        return False, f"✗ 第 {ln} 行语法错误：{e.msg}"


class _PythonEditorDialog(QDialog):
    """放大编辑 Python 代码块的独立弹窗。"""

    def __init__(self, code: str, font_px: int = 13, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Python 代码块编辑")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        self.editor = _PythonCodeEdit(code, font_px=max(12, font_px + 1))
        lay.addWidget(self.editor, 1)

        self.status_lbl = QLabel()
        lay.addWidget(self.status_lbl)

        def _sync_status() -> None:
            ok, msg = _check_python_syntax(self.editor.toPlainText())
            color = "#059669" if ok else "#dc2626"
            self.status_lbl.setText(msg)
            self.status_lbl.setStyleSheet(f"color: {color}; font-size: 12px;")

        self.editor.textChanged.connect(_sync_status)
        _sync_status()

        bar = QHBoxLayout()
        tip = QLabel("可用：局部流程变量 / g.全局变量 / print() / click(x,y) / wait(s) / grab() / fail() / break_loop() / return_flow()")
        tip.setStyleSheet("color: #64748b; font-size: 11px;")
        tip.setWordWrap(True)
        bar.addWidget(tip, 1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("确定")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self.accept)
        bar.addWidget(b_cancel)
        bar.addWidget(b_ok)
        lay.addLayout(bar)

    def code_text(self) -> str:
        return self.editor.toPlainText()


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


_SIMPLE_VAR_RE = re.compile(r"^(?:g\.)?[A-Za-z_]\w*$")


class _VarPickerRow(QWidget):
    """可自由输入的编辑框 + 右侧「▾」可选变量/类型模板下拉菜单。"""

    committed = Signal(str)

    def __init__(
        self,
        panel: "PropsPanel",
        initial: str = "",
        *,
        mode: str = "expr",
        placeholder: str = "",
        strip: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._panel = panel
        self._mode = mode  # "write" | "lvalue" | "expr" | "fstring"
        self._strip = strip

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        self.edit = QLineEdit(initial)
        if placeholder:
            self.edit.setPlaceholderText(placeholder)
        self.edit.editingFinished.connect(self._on_edit_finished)

        self.btn = QToolButton()
        self.btn.setText("▾")
        self.btn.setFixedWidth(24)
        self.btn.setToolTip("查看并选用可选变量（当前流变量 / 全局变量 / 内置变量 / 列表元组语法）")
        self.btn.clicked.connect(self._popup_menu)

        lay.addWidget(self.edit, 1)
        lay.addWidget(self.btn, 0)

    def _on_edit_finished(self) -> None:
        txt = self.edit.text().strip() if self._strip else self.edit.text()
        self.committed.emit(txt)

    def _apply_choice(self, token: str) -> None:
        if self._mode == "fstring":
            insertion = f"{{{token}}}"
            if self.edit.hasSelectedText():
                self.edit.insert(insertion)
            else:
                cur = self.edit.text()
                pos = self.edit.cursorPosition()
                new_txt = cur[:pos] + insertion + cur[pos:]
                self.edit.setText(new_txt)
                self.edit.setCursorPosition(pos + len(insertion))
        elif self._mode in ("write", "lvalue"):
            self.edit.setText(token)
            if token == "g.":
                self.edit.setFocus()
                self.edit.setCursorPosition(len(token))
                return
        else:
            # expr 模式：若有选区则替换选区；若当前是空/默认0/纯单一变量名则整体替换；否则插在光标处
            if self.edit.hasSelectedText():
                self.edit.insert(token)
            else:
                cur = self.edit.text().strip()
                if not cur or cur in ("0", "0.0") or _SIMPLE_VAR_RE.match(cur):
                    self.edit.setText(token)
                else:
                    raw = self.edit.text()
                    pos = self.edit.cursorPosition()
                    new_txt = raw[:pos] + token + raw[pos:]
                    self.edit.setText(new_txt)
                    self.edit.setCursorPosition(pos + len(token))

        self.edit.setFocus()
        txt = self.edit.text().strip() if self._strip else self.edit.text()
        self.committed.emit(txt)

    def build_menu(self) -> QMenu:
        menu = QMenu(self)
        local_vars, global_vars = self._panel.available_user_vars()

        # 1) 当前流局部变量
        sec_local = menu.addAction("── 当前流变量 ──")
        sec_local.setEnabled(False)
        if local_vars:
            for v in local_vars:
                act = menu.addAction(f"{v}")
                act.setData(v)
                act.triggered.connect(lambda _=False, tok=v: self._apply_choice(tok))
        else:
            empty_l = menu.addAction("  （当前流暂无自定义变量）")
            empty_l.setEnabled(False)

        # 2) 跨流全局变量 g.*
        menu.addSeparator()
        sec_global = menu.addAction("── 跨流全局变量 (g.*) ──")
        sec_global.setEnabled(False)
        for gv in global_vars:
            act = menu.addAction(f"{gv}")
            act.setData(gv)
            act.triggered.connect(lambda _=False, tok=gv: self._apply_choice(tok))
        if self._mode in ("write", "lvalue"):
            act_new_g = menu.addAction("＋ 新建全局变量 (填入 g.)")
            act_new_g.setData("g.")
            act_new_g.triggered.connect(lambda _=False: self._apply_choice("g."))
        elif not global_vars:
            empty_g = menu.addAction("  （工作区暂无 g.* 全局变量）")
            empty_g.setEnabled(False)

        # 3) 内置只读变量 / 存取元素模板
        if self._mode in ("expr", "fstring"):
            menu.addSeparator()
            sec_coord = menu.addAction("── 内置变量（坐标与窗口） ──")
            sec_coord.setEnabled(False)
            for b in BUILTIN_VARS:
                if b.group in ("coord", "window"):
                    act = menu.addAction(f"{b.name}    — {b.desc}")
                    act.setData(b.name)
                    act.triggered.connect(lambda _=False, tok=b.name: self._apply_choice(tok))

            menu.addSeparator()
            sec_loop = menu.addAction("── 内置变量（循环、时间与状态） ──")
            sec_loop.setEnabled(False)
            for b in BUILTIN_VARS:
                if b.group in ("loop", "time", "status"):
                    act = menu.addAction(f"{b.name}    — {b.desc}")
                    act.setData(b.name)
                    act.triggered.connect(lambda _=False, tok=b.name: self._apply_choice(tok))

            menu.addSeparator()
            sub_py = menu.addMenu("Python 列表 / 元组 / 取元素写法")
            sample_var = local_vars[0] if local_vars else "pts"
            py_templates = (
                ("[]", "[]    — 空列表"),
                ("[1, 2, 3]", "[1, 2, 3]    — 列表示例"),
                ("(100, 200)", "(100, 200)    — 元组坐标示例"),
                ("'文本'", "'文本'    — 字符串字面量"),
                ("True", "True    — 布尔真"),
                ("False", "False    — 布尔假"),
                ("None", "None    — 空值"),
                (f"{sample_var}[0]", f"{sample_var}[0]    — 取第 1 个元素（下标从 0 开始）"),
                (f"{sample_var}[-1]", f"{sample_var}[-1]    — 取最后 1 个元素"),
                (f"{sample_var}[_i - 1]", f"{sample_var}[_i - 1]    — 按循环轮次取元素"),
                (f"len({sample_var})", f"len({sample_var})    — 列表/元组长度"),
            )
            for tok, label in py_templates:
                act = sub_py.addAction(label)
                act.setData(tok)
                act.triggered.connect(lambda _=False, t=tok: self._apply_choice(t))
        else:
            if self._mode == "lvalue":
                menu.addSeparator()
                sec_lv = menu.addAction("── 存元素 / 解包赋值写法 ──")
                sec_lv.setEnabled(False)
                sample_var = local_vars[0] if local_vars else "pts"
                lv_templates = (
                    (f"{sample_var}[0]", f"{sample_var}[0]    — 修改列表第 1 个元素"),
                    (f"{sample_var}[_i - 1]", f"{sample_var}[_i - 1]    — 按循环轮次修改元素"),
                    ("x, y", "x, y    — 解包赋值（如右侧填 _mouse）"),
                )
                for tok, label in lv_templates:
                    act = menu.addAction(label)
                    act.setData(tok)
                    act.triggered.connect(lambda _=False, t=tok: self._apply_choice(t))

            menu.addSeparator()
            ro_sub = menu.addMenu("内置变量（只读，不可写入）")
            for b in BUILTIN_VARS:
                ro_act = ro_sub.addAction(f"{b.name}    — {b.desc}（只读）")
                ro_act.setEnabled(False)

        return menu

    def _popup_menu(self) -> None:
        menu = self.build_menu()
        menu.exec(self.btn.mapToGlobal(self.btn.rect().bottomLeft()))


class PropsPanel(QWidget):
    changed = Signal()
    item_selected = Signal()            # 切换条件项列表选中行（供画面区刷新标注）
    pick_point_requested = Signal(Node)
    pick_rect_requested = Signal(Node)
    pick_rect_for = Signal(Node, str)     # (节点, 项名) 框选生成模板/颜色
    pick_search_for = Signal(Node, str)   # (节点, 项名) 仅框选模板搜索范围
    browse_ref_requested = Signal(Node)

    THUMB_MAX_W = 240
    THUMB_MAX_H = 150

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._node: Optional[Node] = None
        self._active_cond = None
        self._ws = None
        self._flow_provider: Optional[Callable[[], tuple[object, tuple[object, ...]]]] = None
        self._frame_provider: Optional[Callable[[], object]] = None
        self._ocr_reader = None
        self._read_preview_updater: Optional[Callable[[], None]] = None
        self._cond_list_widget: Optional[QListWidget] = None
        self._cond_items_ref: Optional[list[CondItem]] = None
        self._note_edit: Optional[QLineEdit] = None
        self._case_note_edit: Optional[QLineEdit] = None
        self._font_size: int = 12
        self.last_coalesce_key: Optional[str] = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._title = QLabel("未选中节点")
        self._title.setStyleSheet("font-weight:600; padding:4px; font-size:13px;")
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

    def set_font_size(self, px: int) -> None:
        px = max(9, min(22, int(px)))
        self._font_size = px
        f = self.font()
        f.setPixelSize(px)
        self.setFont(f)
        self._title.setStyleSheet(f"font-weight:600; padding:4px; font-size:{px + 1}px;")
        self._body.setStyleSheet(
            f"QLabel, QCheckBox, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QPushButton "
            f"{{ font-size: {px}px; }}"
        )
        self._rebuild()

    def set_workspace(self, ws) -> None:
        self._ws = ws
        if self._node is not None:
            self._rebuild()

    def set_flow_provider(self, provider: Callable[[], tuple[object, tuple[object, ...]]]) -> None:
        """注入获取 (当前打开 FlowFile, 所有已打开标签页 FlowFile 元组) 的回调，供变量选择器实时扫描。"""
        self._flow_provider = provider

    def set_frame_provider(self, provider: Callable[[], object]) -> None:
        """注入获取当前画面 Frame 的回调，供 OCR 旋转预览与实时测试识别使用。"""
        self._frame_provider = provider

    def refresh_frame_preview(self) -> None:
        """抓取新画面后刷新当前节点的画面预览（如读取数字节点的旋转预览）。"""
        if self._read_preview_updater is not None:
            try:
                self._read_preview_updater()
            except RuntimeError:
                self._read_preview_updater = None

    def available_user_vars(self) -> tuple[list[str], list[str]]:
        """返回 (当前流局部变量列表, 工作区及打开流中的 g.* 全局变量列表)。"""
        cur_flow = None
        extra_flows: tuple[object, ...] = ()
        if self._flow_provider is not None:
            try:
                cur_flow, extra_flows = self._flow_provider()
            except Exception:
                cur_flow, extra_flows = None, ()
        local_vars, cur_globals = collect_flow_vars(cur_flow) if cur_flow is not None else ([], [])
        ws_globals = collect_workspace_globals(self._ws, extra_flows=extra_flows)
        all_globals = sorted(set(cur_globals) | set(ws_globals))
        return local_vars, all_globals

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
            N_PRINT: "打印",
            N_PYTHON: "Python 代码",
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
        self._cond_list_widget = None
        self._cond_items_ref = None
        self._read_preview_updater = None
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

        wrap = QWidget()
        wrap_lay = QVBoxLayout(wrap)
        wrap_lay.setContentsMargins(4, 2, 4, 6)
        wrap_lay.setSpacing(8)

        # ---- 卡片 1：基础设置（启用 + 失败行为合并同行，备注单行） ----
        _BUSINESS_FAIL_HINTS = {
            N_CHECK: "仅在检测超时未命中时触发；模板缺失或表达式语法错会直接报错停止",
            N_CALL: "仅在子流返回失败时触发；文件缺失或循环引用会直接报错停止",
            N_READ: "仅在区域内未读到数字时触发；未设区域/变量或 OCR 异常会直接报错停止",
            N_PYTHON: "仅在代码主动调用 fail() 时触发；语法错或未捕获异常会直接报错停止",
        }
        px = self._font_size
        base_card = _SectionCard("基础设置", "#cbd5e1", "#f8fafc", "#475569", font_px=px)
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        chk = QCheckBox("启用")
        chk.setChecked(n.enabled)
        chk.stateChanged.connect(lambda _=0: self._set("enabled", chk.isChecked()))
        top_row.addWidget(chk, 0)

        fail_hint_text = _BUSINESS_FAIL_HINTS.get(n.type)
        if fail_hint_text is not None:
            cb_fail = QComboBox()
            cb_fail.addItem("失败则返回失败（子流）", "return_false")
            cb_fail.addItem("失败则停止", "stop")
            cb_fail.addItem("失败则跳过", "skip")
            cb_fail.setCurrentIndex(max(0, cb_fail.findData(n.on_fail)))

            def _on_fail_changed(_=0):
                val = cb_fail.currentData()
                need_rebuild = False
                if n.type == N_CALL and val == "return_false" and not n.fail_on_false:
                    n.fail_on_false = True
                    need_rebuild = True
                self._set("on_fail", val)
                if need_rebuild:
                    self._rebuild()

            cb_fail.currentIndexChanged.connect(_on_fail_changed)
            top_row.addWidget(cb_fail, 1)
        else:
            top_row.addStretch(1)
        base_card.vbox.addLayout(top_row)

        if fail_hint_text is not None:
            lbl_fhint = QLabel(fail_hint_text)
            lbl_fhint.setWordWrap(True)
            lbl_fhint.setStyleSheet(
                f"color: #64748b; font-size: {max(10, px - 1)}px; background: transparent;"
            )
            base_card.vbox.addWidget(lbl_fhint)

        note_row = QHBoxLayout()
        note_row.setContentsMargins(0, 0, 0, 0)
        note_row.setSpacing(6)
        lbl_note = QLabel("备注")
        lbl_note.setStyleSheet("color: #64748b; background: transparent;")
        ed_note = QLineEdit(n.note)
        ed_note.setPlaceholderText("可选，写明这一步的作用")
        ed_note.editingFinished.connect(lambda e=ed_note: self._set("note", e.text().strip()))
        self._note_edit = ed_note
        note_row.addWidget(lbl_note, 0)
        note_row.addWidget(ed_note, 1)
        base_card.vbox.addLayout(note_row)
        wrap_lay.addWidget(base_card)

        # ---- 卡片 2：节点主参数卡片（按功能大类上色边框） ----
        b_hex, f_hex, t_hex = _PROP_COLORS.get(n.type, ("#94a3b8", "#f8fafc", "#334155"))
        main_card = _SectionCard(f"{self._header(n)}参数", b_hex, f_hex, t_hex, font_px=px)
        form = main_card.make_form()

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
        elif n.type == N_PRINT:
            self._build_print(n, form)
        elif n.type == N_PYTHON:
            self._build_python(n, form)
        elif n.type == N_STOP:
            form.addRow("", QLabel("执行到这里时，整个流程停止（等你接手）"))

        wrap_lay.addWidget(main_card)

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
        for v, t in (
            (A_CLICK, "点击"),
            (A_LONGPRESS, "长按"),
            (A_RANDOM_CLICK, "随机点击"),
            (A_WAIT, "等待"),
        ):
            cb.addItem(t, v)
        cb.setCurrentIndex(max(0, cb.findData(n.action)))
        cb.currentIndexChanged.connect(
            lambda _=0: (self._set("action", cb.currentData()), self._rebuild())
        )
        form.addRow("动作", cb)

        if n.action == A_RANDOM_CLICK:
            src_mode = getattr(n, "_ap2_rand_mode", "")
            if (n.point_expr or "").strip():
                src_mode = "expr"
            elif not src_mode:
                src_mode = "fixed"

            cb_src = QComboBox()
            cb_src.addItem("固定位置列表（画面点选）", "fixed")
            cb_src.addItem("变量 / 表达式列表", "expr")
            cb_src.setCurrentIndex(1 if src_mode == "expr" else 0)

            def _on_rand_src(_=0) -> None:
                m = cb_src.currentData()
                n._ap2_rand_mode = m
                if m == "fixed":
                    n.point_expr = ""
                self._emit_changed()
                self._rebuild()

            cb_src.currentIndexChanged.connect(_on_rand_src)
            form.addRow("候选来源", cb_src)

            if src_mode == "expr":
                vp_pts = _VarPickerRow(
                    self,
                    n.point_expr,
                    mode="expr",
                    placeholder="坐标列表变量或表达式，如 pts 或 [(100,200),(300,400)]",
                )
                vp_pts.committed.connect(lambda txt: self._set("point_expr", txt))
                form.addRow("坐标列表", vp_pts)
            else:
                pts_card = _SectionCard(
                    f"候选位置（共 {len(n.points)} 个，在画面上点击即可追加）",
                    "#93c5fd",
                    "#ffffff",
                    "#1d4ed8",
                    indent=4,
                    font_px=self._font_size,
                )
                if not n.points:
                    empty_lbl = QLabel("还没有候选位置，点击下方按钮后在画面上连续点选即可添加。")
                    empty_lbl.setWordWrap(True)
                    empty_lbl.setStyleSheet(
                        f"color: #64748b; font-size: {max(9, self._font_size - 1)}px; background: transparent;"
                    )
                    pts_card.vbox.addWidget(empty_lbl)
                else:
                    fl = _FlowLayout(margin=0, hspacing=5, vspacing=4)
                    for idx, pt in enumerate(n.points):
                        chip = _make_tool_chip(
                            f"#{idx + 1} ({pt[0]},{pt[1]}) ×",
                            f"点击删除候选位置 #{idx + 1}",
                            font_px=self._font_size,
                        )

                        def _del_pt(_=0, i=idx) -> None:
                            if 0 <= i < len(n.points):
                                n.points.pop(i)
                                self._emit_changed()
                                self._rebuild()
                                self.item_selected.emit()

                        chip.clicked.connect(_del_pt)
                        fl.addWidget(chip)
                    pts_card.vbox.addLayout(fl)

                btn_row = QHBoxLayout()
                btn_row.setSpacing(6)
                b_pick = QPushButton("在画面上点选添加位置")
                b_pick.clicked.connect(lambda: self.pick_point_requested.emit(n))
                b_clear = _make_tool_chip("清空", "清空全部候选位置", font_px=self._font_size)
                b_clear.setEnabled(bool(n.points))

                def _clear_pts() -> None:
                    n.points.clear()
                    self._emit_changed()
                    self._rebuild()
                    self.item_selected.emit()

                b_clear.clicked.connect(_clear_pts)
                btn_row.addWidget(b_pick, 1)
                btn_row.addWidget(b_clear)
                pts_card.vbox.addLayout(btn_row)
                form.addRow(pts_card)

            sp_j = QSpinBox()
            sp_j.setRange(0, 100)
            sp_j.setValue(max(0, int(n.jitter or 0)))
            sp_j.setToolTip("在选中的候选坐标基础上，X/Y 各自随机偏移 [-jitter, +jitter] 像素")
            sp_j.valueChanged.connect(lambda v: self._set("jitter", v))
            form.addRow("随机微偏移(±px)", sp_j)

            sp_d = QDoubleSpinBox()
            sp_d.setRange(0.0, 2.0)
            sp_d.setSingleStep(0.05)
            sp_d.setValue(n.duration)
            sp_d.valueChanged.connect(lambda v: self._set("duration", v))
            form.addRow("移动耗时(s)", sp_d)
            return

        if n.action in (A_CLICK, A_LONGPRESS):
            # 位置来源：固定坐标 / 上次检测命中 / 变量或表达式坐标
            pos_mode = getattr(n, "_ap2_pos_mode", "")
            if n.use_last_hit:
                pos_mode = "last_hit"
            elif (n.point_expr or "").strip():
                pos_mode = "expr"
            elif pos_mode not in ("point", "last_hit", "expr"):
                pos_mode = "point"

            cb_pos = QComboBox()
            cb_pos.addItem("固定坐标（画面点选）", "point")
            cb_pos.addItem("上次检测命中的位置", "last_hit")
            cb_pos.addItem("变量 / 表达式坐标 (x, y)", "expr")
            cb_pos.setCurrentIndex(max(0, cb_pos.findData(pos_mode)))

            def _on_pos_mode(_=0):
                m = cb_pos.currentData()
                n._ap2_pos_mode = m
                if m == "last_hit":
                    n.use_last_hit = True
                    n.point_expr = ""
                elif m == "expr":
                    n.use_last_hit = False
                else:
                    n.use_last_hit = False
                    n.point_expr = ""
                self._emit_changed()
                self._rebuild()

            cb_pos.currentIndexChanged.connect(_on_pos_mode)
            form.addRow("位置来源", cb_pos)

            if pos_mode == "last_hit":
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
            elif pos_mode == "expr":
                vp_pt = _VarPickerRow(
                    self,
                    n.point_expr,
                    mode="expr",
                    placeholder="如 pt、pts[_i - 1]、_mouse、(x, y)",
                )
                vp_pt.committed.connect(lambda txt: self._set("point_expr", txt))
                form.addRow("坐标表达式", vp_pt)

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

                def _upd_expr_off(_=0):
                    self._set("offset", [sp_x.value(), sp_y.value()])

                sp_x.valueChanged.connect(_upd_expr_off)
                sp_y.valueChanged.connect(_upd_expr_off)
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

        vp_var = _VarPickerRow(
            self,
            n.result_var,
            mode="write",
            placeholder="可选，如 ok（当前流局部）或 g.ok（全局）",
        )
        vp_var.committed.connect(lambda txt: self._set("result_var", txt))
        form.addRow("结果写入变量", vp_var)

        chk_fail = QCheckBox("子流返回失败时，也触发本节点失败行为")
        chk_fail.setChecked(n.fail_on_false)
        chk_fail.stateChanged.connect(
            lambda _=0: self._set("fail_on_false", chk_fail.isChecked())
        )
        form.addRow("", chk_fail)

        form.addRow("成功出口", QLabel(f"{len(n.then)} 个节点"))
        form.addRow("失败出口", QLabel(f"{len(n.otherwise)} 个节点"))
        form.addRow("", QLabel("两个出口都在左侧节点树里编辑（▸ 成功 / ▸ 失败）"))

    def _cur_elif_index(self, n: Node) -> int:
        """-1 表示主 if 条件；0..len(elifs)-1 表示第 i 个 elif 分支。"""
        idx = int(getattr(n, "_ap2_cur_elif", -1) if getattr(n, "_ap2_cur_elif", None) is not None else -1)
        if idx >= len(n.elifs):
            idx = len(n.elifs) - 1
        if idx < -1:
            idx = -1
        n._ap2_cur_elif = idx
        return idx

    def _on_if_branch_row(self, n: Node, row: int) -> None:
        # row 0 -> if (-1), row 1..k -> elif 0..k-1
        n._ap2_cur_elif = row - 1
        self._rebuild()
        self.item_selected.emit()

    def _add_elif(self, n: Node) -> None:
        n.add_elif()
        n._ap2_cur_elif = len(n.elifs) - 1
        self._emit_changed()
        self._rebuild()

    def _del_elif(self, n: Node) -> None:
        ei = self._cur_elif_index(n)
        if not (0 <= ei < len(n.elifs)):
            return
        n.elifs.pop(ei)
        n._ap2_cur_elif = min(ei, len(n.elifs) - 1) if n.elifs else -1
        self._emit_changed()
        self._rebuild()

    def _move_elif(self, n: Node, delta: int) -> None:
        ei = self._cur_elif_index(n)
        j = ei + delta
        if 0 <= ei < len(n.elifs) and 0 <= j < len(n.elifs):
            n.elifs[ei], n.elifs[j] = n.elifs[j], n.elifs[ei]
            n._ap2_cur_elif = j
            self._emit_changed()
            self._rebuild()

    def _build_if(self, n: Node, form: QFormLayout) -> None:
        ei = self._cur_elif_index(n)

        # ---- 横向彩色分支标签（if + elif 1..N）----
        px = self._font_size
        pill_box = QWidget()
        pill_box.setStyleSheet("background: transparent;")
        fl = _FlowLayout(pill_box, margin=0, hspacing=5, vspacing=4)

        b_if = _make_pill(
            f"if ({len(n.then)})",
            active=(ei == -1),
            accent_hex="#f59e0b",
            fill_hex="#fef3c7",
            tooltip=f"主 if 条件（then 分支 {len(n.then)} 个节点）",
            font_px=px,
        )
        b_if.clicked.connect(lambda: self._on_if_branch_row(n, 0))
        fl.addWidget(b_if)

        for idx, br in enumerate(n.elifs):
            tip = f"elif {idx + 1}（{len(br.body)} 个节点）" + (f"\n备注: {br.note}" if br.note else "")
            b_el = _make_pill(
                f"elif {idx + 1} ({len(br.body)})",
                active=(ei == idx),
                accent_hex="#d97706",
                fill_hex="#ffedd5",
                tooltip=tip,
                font_px=px,
            )
            b_el.clicked.connect(lambda _=0, r=idx + 1: self._on_if_branch_row(n, r))
            fl.addWidget(b_el)

        b_add = _make_tool_chip("＋elif", "添加一个新的 elif 条件分支", font_px=px)
        b_add.clicked.connect(lambda: self._add_elif(n))
        fl.addWidget(b_add)

        if ei >= 0:
            b_up = _make_tool_chip("←", "把当前 elif 前移", font_px=px)
            b_dn = _make_tool_chip("→", "把当前 elif 后移", font_px=px)
            b_del = _make_tool_chip("删除", "删除当前 elif 分支", font_px=px)
            b_up.setEnabled(ei > 0)
            b_dn.setEnabled(0 <= ei < len(n.elifs) - 1)
            b_up.clicked.connect(lambda: self._move_elif(n, -1))
            b_dn.clicked.connect(lambda: self._move_elif(n, 1))
            b_del.clicked.connect(lambda: self._del_elif(n))
            for b in (b_up, b_dn, b_del):
                fl.addWidget(b)

        form.addRow(pill_box)

        if 0 <= ei < len(n.elifs):
            br = n.elifs[ei]
            if br.cond is None:
                br.cond = Condition(items=[CondItem(name="项1", kind=C_TEMPLATE)], expr="")
            en = QLineEdit(br.note)
            en.setPlaceholderText("可选，写明此 elif 分支的作用")
            en.textChanged.connect(lambda t, b=br: (setattr(b, "note", t), self._emit_changed()))
            form.addRow(f"elif {ei + 1} 备注", en)
            self._build_cond_editor_for(n, br.cond, form, f"elif_{ei}")
        else:
            self._build_cond_editor(n, form)

        # 底部一行紧凑徽章摘要
        badges = QHBoxLayout()
        badges.setContentsMargins(0, 2, 0, 0)
        badges.setSpacing(6)
        badges.addWidget(_make_badge(f"then {len(n.then)}", "#fcd34d", "#fffbeb", font_px=px))
        if n.elifs:
            badges.addWidget(_make_badge(f"elif {len(n.elifs)}", "#fdba74", "#fff7ed", font_px=px))
        badges.addWidget(_make_badge(f"else {len(n.otherwise)}", "#cbd5e1", "#ffffff", font_px=px))
        badges.addStretch(1)
        form.addRow(badges)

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

    def _select_cond_item(self, n: Node, name: str) -> None:
        if name == self._cur_item_name(n):
            return
        self._set_cur_item(n, name)
        self._rebuild()
        self.item_selected.emit()

    def _build_cond_editor_for(self, n: Node, cond, form: QFormLayout, slot: str) -> None:
        """渲染指定的 Condition 对象（内层短缩进彩色卡片 + 横向胶囊项标签）。"""
        self._active_cond = cond
        if not cond.items:
            cond.add_item(C_TEMPLATE)
        self._cond_items_ref = cond.items

        cur = self._cur_item_name(n)
        names = [it.name for it in cond.items]
        if cur not in names and names:
            cur = names[0]
            self._set_cur_item(n, cur)

        # ---- 内层短缩进「条件项」彩色卡片 ----
        px = self._font_size
        cond_card = _SectionCard("条件项", "#93c5fd", "#ffffff", "#1d4ed8", indent=6, font_px=px)
        cform = cond_card.make_form()

        item_box = QWidget()
        item_box.setStyleSheet("background: transparent;")
        ifl = _FlowLayout(item_box, margin=0, hspacing=5, vspacing=4)
        kind_icon = {C_TEMPLATE: "📷", C_COLOR: "🎨", C_VAR: "🧮"}
        kind_color = {
            C_TEMPLATE: ("#2563eb", "#dbeafe"),
            C_COLOR: ("#7c3aed", "#ede9fe"),
            C_VAR: ("#059669", "#d1fae5"),
        }
        cur_idx = names.index(cur) if cur in names else 0
        for it in cond.items:
            acc, fl_c = kind_color.get(it.kind, ("#3b82f6", "#eff6ff"))
            ic = kind_icon.get(it.kind, "•")
            b_it = _make_pill(
                f"{ic} {it.name}",
                active=(it.name == cur),
                accent_hex=acc,
                fill_hex=fl_c,
                tooltip=f"{it.name}：{it.summary()}",
                font_px=px,
            )
            b_it.clicked.connect(lambda _=0, nm=it.name: self._select_cond_item(n, nm))
            ifl.addWidget(b_it)

        b_add = _make_tool_chip("＋项", "添加一个新的条件判定项", font_px=px)
        b_up = _make_tool_chip("←", "前移当前项", font_px=px)
        b_dn = _make_tool_chip("→", "后移当前项", font_px=px)
        b_del = _make_tool_chip("删除", "删除当前项", font_px=px)
        b_del.setEnabled(len(cond.items) > 1)
        b_up.setEnabled(cur_idx > 0)
        b_dn.setEnabled(cur_idx < len(cond.items) - 1)
        b_add.clicked.connect(lambda: self._add_item(n))
        b_del.clicked.connect(lambda: self._del_item(n))
        b_up.clicked.connect(lambda: self._move_item(n, -1))
        b_dn.clicked.connect(lambda: self._move_item(n, 1))
        for b in (b_add, b_up, b_dn, b_del):
            ifl.addWidget(b)
        cform.addRow(item_box)

        # ---- 选中项的细节 ----
        it = cond.item(cur or (cond.items[0].name if cond.items else ""))
        if it is not None:
            self._build_item_detail(n, it, cform)

        # ---- 表达式 ----
        ed = QLineEdit(cond.expr)
        ed.setPlaceholderText("留空 = 全部项用 and 连接，如：(项1 or 项2) and not 项3")
        ed.editingFinished.connect(lambda: self._set_expr(n, ed.text()))
        cform.addRow("表达式", ed)

        err = _validate_expr(cond)
        hint = QLabel(err or f"生效：{cond.effective_expr()}")
        hpx = max(9, px - 1)
        if err:
            hint.setStyleSheet(f"color:#c62828; font-size:{hpx}px; background:transparent;")
        else:
            hint.setStyleSheet(f"color:#64748b; font-size:{hpx}px; background:transparent;")
        hint.setWordWrap(True)
        cform.addRow("", hint)

        form.addRow(cond_card)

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

            sp = QDoubleSpinBox()
            sp.setRange(0.1, 1.0)
            sp.setSingleStep(0.05)
            sp.setValue(it.threshold)
            sp.valueChanged.connect(lambda v, i=it: self._set_item(n, i, "threshold", v))
            form.addRow("相似度阈值", sp)

            b = QPushButton(f"在画面上框选生成模板 → {it.name}")
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                f"QPushButton {{"
                f"  background: #fffbeb; color: #b45309; font-weight: 600;"
                f"  border: 1px solid #f59e0b; border-left: 4px solid #f59e0b;"
                f"  border-radius: 5px; padding: 4px 10px; font-size: {self._font_size}px;"
                f"}}"
                "QPushButton:hover { background: #fef3c7; border-color: #d97706; }"
            )
            b.clicked.connect(lambda _=0, i=it: self.pick_rect_for.emit(n, i.name))
            form.addRow("", b)

            cb_scope = QComboBox()
            cb_scope.setObjectName("template_scope_combo")
            cb_scope.addItem("全屏搜索", "full")
            cb_scope.addItem("指定区域", "near")
            cb_scope.setCurrentIndex(1 if it.search else 0)
            cb_scope.currentIndexChanged.connect(
                lambda _=0, i=it, b=cb_scope: self._set_template_scope(n, i, b.currentData())
            )
            form.addRow("搜索范围", cb_scope)

            if it.search:
                b_search = QPushButton("在画面上框选搜索范围")
                b_search.setObjectName("btn_pick_search")
                b_search.setCursor(Qt.PointingHandCursor)
                b_search.setStyleSheet(
                    f"QPushButton {{"
                    f"  background: #ecfeff; color: #0e7490; font-weight: 600;"
                    f"  border: 1px solid #06b6d4; border-left: 4px solid #06b6d4;"
                    f"  border-radius: 5px; padding: 4px 10px; font-size: {self._font_size}px;"
                    f"}}"
                    "QPushButton:hover { background: #cffafe; border-color: #0891b2; }"
                )
                b_search.clicked.connect(lambda _=0, i=it: self.pick_search_for.emit(n, i.name))
                form.addRow("", b_search)

        elif it.kind == C_VAR:
            vp_lhs = _VarPickerRow(
                self,
                it.var,
                mode="expr",
                placeholder="变量或表达式，如 hp、_mouse[0]、pts[0]、len(pts)",
            )
            vp_lhs.committed.connect(lambda txt, i=it: self._set_item(n, i, "var", txt))
            form.addRow("变量", vp_lhs)

            cb2 = QComboBox()
            for op_val, op_label in CMP_OPS:
                cb2.addItem(op_label, op_val)
            cb2.setCurrentIndex(max(0, cb2.findData(it.op)))
            cb2.currentIndexChanged.connect(
                lambda _=0, i=it, b=cb2: self._set_item(n, i, "op", b.currentData())
            )
            form.addRow("比较", cb2)

            init_rhs = it.value_expr if it.value_expr.strip() else str(it.value)
            vp_rhs = _VarPickerRow(
                self,
                init_rhs,
                mode="expr",
                placeholder="数字 / 字符串 / 列表 / 元组 / 变量，如 0、(100,200)、[1,2]、g.limit",
            )

            def _on_cond_rhs(txt: str, item_obj: CondItem = it) -> None:
                item_obj.value_expr = txt
                try:
                    item_obj.value = float(txt)
                except ValueError:
                    if not txt:
                        item_obj.value = 0.0
                self._sync_cond_item_summary(item_obj)
                self._emit_changed(f"item:{n.id}:{item_obj.name}:value")

            vp_rhs.committed.connect(_on_cond_rhs)
            form.addRow("值", vp_rhs)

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

    def _sync_cond_item_summary(self, it: CondItem) -> None:
        if self._cond_list_widget is None or self._cond_items_ref is None:
            return
        for idx, cur_it in enumerate(self._cond_items_ref):
            if cur_it is it and idx < self._cond_list_widget.count():
                self._cond_list_widget.item(idx).setText(f"{it.name}   {it.summary()}")
                break

    def _set_item(self, n: Node, it: CondItem, attr: str, value, rebuild: bool = False) -> None:
        setattr(it, attr, value)
        if rebuild and attr == "kind":
            # 切换类型时清掉旧类型的残留值
            it.samples = []
            it.template = ""
            it.search = None
            it.var = ""
            it.value_expr = ""
        self._sync_cond_item_summary(it)
        ck = f"item:{n.id}:{it.name}:{attr}" if attr in ("tol", "threshold", "value", "search") else None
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
            if saved is not None and len(saved) >= 4:
                it.search = list(saved)
            elif it.search is None:
                it.search = [0, 0, 200, 200]
                it._saved_search = list(it.search)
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

        # ---- 横向彩色情况分支标签 ----
        px = self._font_size
        case_box = QWidget()
        case_box.setStyleSheet("background: transparent;")
        cfl = _FlowLayout(case_box, margin=0, hspacing=5, vspacing=4)
        for idx, c in enumerate(cases):
            want = "出现" if c.expect else "消失"
            tip = f"{c.name}（等{want}，{len(c.body)} 步）" + (f"\n备注: {c.note}" if c.note else "")
            b_c = _make_pill(
                f"{c.name} ({len(c.body)})",
                active=(idx == ci),
                accent_hex="#0891b2",
                fill_hex="#cffafe",
                tooltip=tip,
                font_px=px,
            )
            b_c.clicked.connect(lambda _=0, r=idx: self._on_case_row(n, r))
            cfl.addWidget(b_c)

        b_add_c = _make_tool_chip("＋情况", "添加新情况分支", font_px=px)
        b_up_c = _make_tool_chip("←", "提高优先级", font_px=px)
        b_dn_c = _make_tool_chip("→", "降低优先级", font_px=px)
        b_del_c = _make_tool_chip("删除", "删除当前情况分支", font_px=px)
        b_del_c.setEnabled(len(cases) > 1)
        b_up_c.setEnabled(ci > 0)
        b_dn_c.setEnabled(ci < len(cases) - 1)
        b_add_c.clicked.connect(lambda: self._add_case(n))
        b_del_c.clicked.connect(lambda: self._del_case(n))
        b_up_c.clicked.connect(lambda: self._move_case(n, -1))
        b_dn_c.clicked.connect(lambda: self._move_case(n, 1))
        for b in (b_add_c, b_up_c, b_dn_c, b_del_c):
            cfl.addWidget(b)
        form.addRow(case_box)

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
        cb.addItem("遍历列表/元组 (foreach)", L_FOREACH)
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
        elif n.loop_mode == L_FOREACH:
            vp_seq = _VarPickerRow(
                self,
                n.iterable_expr,
                mode="expr",
                placeholder="列表或元组，如 pts、[(100,200), (300,400)]、g.items、range(5)",
            )
            vp_seq.committed.connect(lambda txt: self._set("iterable_expr", txt))
            form.addRow("遍历对象", vp_seq)
            form.addRow("", QLabel("逐项遍历列表/元组，每轮把当前元素写入下方「循环变量名」，同时更新 _i / _n"))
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

        iv_placeholder = (
            "接收当前元素的变量名，如 pt（留空仅维护 {_i}/{_n}）"
            if n.loop_mode == L_FOREACH
            else "可选，如 round（留空默认维护 {_i}/{_n}）"
        )
        vp_iv = _VarPickerRow(
            self,
            n.iter_var,
            mode="write",
            placeholder=iv_placeholder,
        )
        vp_iv.edit.setObjectName("loop_iter_var_edit")
        vp_iv.edit.setToolTip(
            "固定次数/条件模式下写入当前第几次（从 1 开始）；遍历模式下写入当前元素。\n"
            "内置 {_i}（当前第几次）和 {_n}（总次数/上限/长度）始终自动生成。"
        )
        vp_iv.committed.connect(lambda txt: self._set("iter_var", txt))
        form.addRow("循环变量名", vp_iv)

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
            "返回失败时，上方「备注」会自动作为失败原因传给父流并写入 {_last_error}。\n"
            "在顶层流中执行时，结束整个流程。"
        ))

    def _build_print(self, n: Node, form: QFormLayout) -> None:
        """打印节点：支持安全 f-string 模板，输出到独立运行标签页。"""
        vp_msg = _VarPickerRow(
            self,
            n.message,
            mode="fstring",
            placeholder="如：第 {_i}/{_n} 次，鼠标={_mouse}，首项={pts[0]}",
            strip=False,
        )
        vp_msg.committed.connect(lambda txt: self._set("message", txt))
        form.addRow("打印内容", vp_msg)
        tip = QLabel(
            "支持 Python f-string 风格插值（点右侧 ▾ 可直接插入变量）：\n"
            "• {变量}（局部）/ {g.变量}（全局）/ {pts[0]}（下标取元素）/ {len(pts)}\n"
            "• 坐标与窗口：{_mouse} {_mouse_x} {_mouse_y} {_screen_mouse} {_hit} {_win_size}\n"
            "• 循环与时间：{_i} {_n} {now} {_ts}；{{ }} 表示字面大括号"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666; font-size:11px;")
        form.addRow("", tip)

    def _build_python(self, n: Node, form: QFormLayout) -> None:
        """Python 代码块节点：语法高亮 + 实时语法检查 + 放大编辑弹窗。"""
        px = self._font_size
        ed = _PythonCodeEdit(n.code, font_px=px)
        ed.setMinimumHeight(160)
        ed.setMaximumHeight(280)

        status = QLabel()
        hpx = max(9, px - 1)

        def _sync_code() -> None:
            txt = ed.toPlainText()
            ok, msg = _check_python_syntax(txt)
            status.setText(msg)
            status.setStyleSheet(
                f"color: {'#059669' if ok else '#dc2626'}; font-size: {hpx}px; background: transparent;"
            )
            if txt != n.code:
                self._set("code", txt)

        ed.textChanged.connect(_sync_code)
        ok0, msg0 = _check_python_syntax(n.code)
        status.setText(msg0)
        status.setStyleSheet(
            f"color: {'#059669' if ok0 else '#dc2626'}; font-size: {hpx}px; background: transparent;"
        )
        form.addRow(ed)

        srow = QHBoxLayout()
        srow.setContentsMargins(0, 0, 0, 0)
        srow.addWidget(status, 1)
        b_pop = _make_tool_chip("⛶ 放大编辑", "在独立大窗口中编辑代码", font_px=px)

        def _open_big() -> None:
            dlg = _PythonEditorDialog(ed.toPlainText(), font_px=px, parent=self)
            if dlg.exec() == QDialog.Accepted:
                new_code = dlg.code_text()
                ed.setPlainText(new_code)

        b_pop.clicked.connect(_open_big)
        srow.addWidget(b_pop)
        form.addRow(srow)

        tip = QLabel(
            "• 局部变量直接读写，执行完自动写回流程；全局变量用 g.变量\n"
            "• 内置：print() / click(x,y) / long_press(x,y,hold) / wait(s) / grab()\n"
            "• 流程控制：fail('原因') / break_loop(1) / return_flow(True/False)\n"
            "• 只读上下文：_hit_x _hit_y _i _n _mouse；支持任意 import"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color: #64748b; font-size: {hpx}px; background: transparent;")
        form.addRow(tip)

    def _build_read(self, n: Node, form: QFormLayout) -> None:
        import cv2
        import numpy as np
        from ..core.recognize.ocr import DigitReader, OcrError, crop_region, rotate_image

        vp = _VarPickerRow(
            self,
            n.var,
            mode="write",
            placeholder="变量名，如 gems（局部）或 g.gems（全局）",
        )
        vp.committed.connect(lambda txt: self._set("var", txt))
        form.addRow("变量名", vp)

        form.addRow("区域", QLabel(str(tuple(n.region)) if n.region else "未设置"))
        b = QPushButton("在画面上框选数字区域")
        b.clicked.connect(lambda: self.pick_rect_requested.emit(n))
        form.addRow("", b)

        # ---- 旋转角度：4 个常用 90° 快捷按钮 + 自定义角度 (-180° ~ 180°) ----
        px = self._font_size
        rot_wrap = QWidget()
        rot_wrap.setStyleSheet("background: transparent;")
        rot_v = QVBoxLayout(rot_wrap)
        rot_v.setContentsMargins(0, 0, 0, 0)
        rot_v.setSpacing(6)

        presets = [
            (0, "0°", "不旋转"),
            (-90, "↺90°", "逆时针旋转 90°（常用于竖屏镜像中的横屏游戏）"),
            (90, "↻90°", "顺时针旋转 90°"),
            (180, "180°", "上下颠倒旋转 180°"),
        ]
        preset_row = QWidget()
        preset_row.setStyleSheet("background: transparent;")
        pfl = _FlowLayout(preset_row, margin=0, hspacing=5, vspacing=4)
        preset_btns: list[tuple[int, QPushButton]] = []

        sp_rot = QSpinBox()
        sp_rot.setRange(-180, 180)
        sp_rot.setSuffix("°")
        sp_rot.setValue(int(n.rotate))
        sp_rot.setToolTip("自定义旋转角度：正数 = 顺时针，负数 = 逆时针，0° = 不旋转")
        sp_rot.setFixedWidth(max(78, int(px * 6.5)))

        def _sync_preset_styles(deg: int) -> None:
            for p_deg, btn in preset_btns:
                active = (deg == p_deg)
                if active:
                    btn.setStyleSheet(
                        f"QPushButton {{ background: #059669; color: #ffffff; "
                        f"border: 1.5px solid #059669; border-radius: 11px; "
                        f"padding: 2px 9px; font-weight: 600; font-size: {px}px; }}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{ background: #ffffff; color: #334155; "
                        f"border: 1px solid #cbd5e1; border-radius: 11px; "
                        f"padding: 2px 9px; font-weight: 500; font-size: {px}px; }}"
                        f"QPushButton:hover {{ background: #d1fae5; border-color: #059669; color: #0f172a; }}"
                    )

        # ---- 实时旋转裁切预览 ----
        preview_lbl = QLabel()
        preview_lbl.setAlignment(Qt.AlignCenter)
        preview_lbl.setMinimumHeight(76)
        preview_lbl.setMaximumHeight(140)
        preview_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        preview_lbl.setStyleSheet(
            "QLabel { background: #1e293b; color: #94a3b8; "
            "border: 1px solid #cbd5e1; border-radius: 6px; padding: 6px; }"
        )

        result_lbl = QLabel("")
        result_lbl.setWordWrap(True)
        result_lbl.setStyleSheet(f"color: #64748b; font-size: {max(10, px - 1)}px; background: transparent;")

        def _update_preview() -> None:
            frame = self._frame_provider() if self._frame_provider is not None else None
            if frame is None or not n.region:
                preview_lbl.setPixmap(QPixmap())
                preview_lbl.setText(
                    "请先在画面区框选数字区域" if not n.region else "抓取当前画面后可实时预览旋转效果"
                )
                return
            crop = crop_region(frame, tuple(n.region))
            if crop is None or crop.size == 0:
                preview_lbl.setPixmap(QPixmap())
                preview_lbl.setText("区域超出当前画面范围")
                return
            rotated = rotate_image(crop, n.rotate)
            rgb = np.ascontiguousarray(cv2.cvtColor(rotated, cv2.COLOR_BGR2RGB))
            h, w = rgb.shape[:2]
            qimg = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888)
            pm = QPixmap.fromImage(qimg)
            # 适当放大过小的数字切片，便于肉眼确认是否摆正
            target_w = max(140, min(260, preview_lbl.width() - 12))
            target_h = 116
            scaled = pm.scaled(target_w, target_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            preview_lbl.setText("")
            preview_lbl.setPixmap(scaled)

        self._read_preview_updater = _update_preview

        def _apply_rotate(deg: int, *, coalesce: bool = False) -> None:
            deg = int(deg)
            if deg == -180:
                deg = 180
            n.rotate = deg
            if sp_rot.value() != deg:
                sp_rot.blockSignals(True)
                sp_rot.setValue(deg)
                sp_rot.blockSignals(False)
            _sync_preset_styles(deg)
            _update_preview()
            result_lbl.setText("")
            self._emit_changed("rotate" if coalesce else None)

        for p_deg, p_label, p_tip in presets:
            bp = _make_pill(
                p_label,
                active=(int(n.rotate) == p_deg),
                accent_hex="#059669",
                fill_hex="#d1fae5",
                tooltip=p_tip,
                font_px=px,
            )
            bp.clicked.connect(lambda _=0, d=p_deg: _apply_rotate(d, coalesce=False))
            preset_btns.append((p_deg, bp))
            pfl.addWidget(bp)

        custom_row = QHBoxLayout()
        custom_row.setContentsMargins(0, 0, 0, 0)
        custom_row.setSpacing(6)
        lbl_custom = QLabel("自定义：")
        lbl_custom.setStyleSheet("color: #475569; background: transparent;")
        lbl_hint = QLabel("负=逆时针 / 正=顺时针")
        lbl_hint.setStyleSheet(f"color: #94a3b8; font-size: {max(10, px - 1)}px; background: transparent;")
        custom_row.addWidget(lbl_custom)
        custom_row.addWidget(sp_rot)
        custom_row.addWidget(lbl_hint, 1)

        sp_rot.valueChanged.connect(lambda v: _apply_rotate(v, coalesce=True))

        rot_v.addWidget(preset_row)
        rot_v.addLayout(custom_row)
        form.addRow("旋转角度", rot_wrap)
        form.addRow("旋转预览", preview_lbl)

        # ---- 一键测试识别 ----
        test_row = QHBoxLayout()
        test_row.setContentsMargins(0, 0, 0, 0)
        test_row.setSpacing(8)
        btn_test = QPushButton("🔍 测试识别")
        btn_test.setStyleSheet(
            f"QPushButton {{ background: #ecfdf5; color: #047857; "
            f"border: 1px solid #10b981; border-radius: 5px; "
            f"padding: 4px 10px; font-weight: 600; font-size: {px}px; }}"
            f"QPushButton:hover {{ background: #d1fae5; }}"
        )

        def _run_ocr_test() -> None:
            frame = self._frame_provider() if self._frame_provider is not None else None
            if frame is None:
                result_lbl.setStyleSheet(f"color: #d97706; font-size: {px}px; background: transparent;")
                result_lbl.setText("⚠ 请先点「抓取当前画面」")
                return
            if not n.region:
                result_lbl.setStyleSheet(f"color: #d97706; font-size: {px}px; background: transparent;")
                result_lbl.setText("⚠ 请先框选数字区域")
                return
            _update_preview()
            try:
                if self._ocr_reader is None:
                    self._ocr_reader = DigitReader()
                val = self._ocr_reader.read_digits(frame, tuple(n.region), rotate=n.rotate)
            except OcrError as e:
                result_lbl.setStyleSheet(f"color: #dc2626; font-size: {px}px; background: transparent;")
                result_lbl.setText(f"❌ {e}")
                return
            except Exception as e:
                result_lbl.setStyleSheet(f"color: #dc2626; font-size: {px}px; background: transparent;")
                result_lbl.setText(f"❌ 识别出错：{e}")
                return
            if val is None:
                result_lbl.setStyleSheet(f"color: #d97706; font-size: {px}px; background: transparent;")
                result_lbl.setText("⚠ 未识别到数字（试试调旋转角度或放大框选区）")
            else:
                result_lbl.setStyleSheet(
                    f"color: #059669; font-weight: 600; font-size: {px}px; background: transparent;"
                )
                result_lbl.setText(f"✅ 识别结果：{val}")

        btn_test.clicked.connect(_run_ocr_test)
        test_row.addWidget(btn_test, 0)
        test_row.addWidget(result_lbl, 1)
        form.addRow("", test_row)

        _update_preview()

    def _build_set(self, n: Node, form: QFormLayout) -> None:
        vp_var = _VarPickerRow(
            self,
            n.var,
            mode="lvalue",
            placeholder="如 count、pts、pts[0]（存元素）、x, y（解包）、g.total",
        )
        vp_var.committed.connect(lambda txt: self._set("var", txt))
        form.addRow("变量 / 目标", vp_var)

        cb = QComboBox()
        for op_val, op_label in SET_OPS:
            cb.addItem(op_label, op_val)
        cb.setCurrentIndex(max(0, cb.findData(n.op)))

        if n.op == "pop" and not n.value_expr.strip():
            init_rhs = ""
        else:
            init_rhs = n.value_expr if n.value_expr.strip() else str(n.value)

        def _rhs_placeholder(op_code: str) -> str:
            if op_code == "pop":
                return "留空默认弹出末尾 (-1)，也可填索引如 0"
            if op_code == "append":
                return "要追加进列表的元素，如 _mouse、(100, 200)、'ok'"
            if op_code == "remove":
                return "要从列表移除的值，如 (100, 200)、'ok'"
            return "Python 表达式，如 1、[10, 20]、(100, 200)、_mouse、pts[0]"

        vp_rhs = _VarPickerRow(
            self,
            init_rhs,
            mode="expr",
            placeholder=_rhs_placeholder(n.op),
        )

        def _on_op_changed(_=0) -> None:
            new_op = cb.currentData()
            self._set("op", new_op)
            vp_rhs.edit.setPlaceholderText(_rhs_placeholder(new_op))

        cb.currentIndexChanged.connect(_on_op_changed)
        form.addRow("运算", cb)

        def _on_set_rhs(txt: str) -> None:
            n.value_expr = txt
            try:
                n.value = float(txt)
            except ValueError:
                if not txt:
                    n.value = 0.0
            self._emit_changed("value")

        vp_rhs.committed.connect(_on_set_rhs)
        form.addRow("值 / 表达式", vp_rhs)

        tip = QLabel(
            "支持数字、字符串 'abc'、布尔 True/False、列表 [1, 2]、元组 (100, 200)：\n"
            "• 存元素：目标填 pts[0]，运算选 =，值填 (300, 400)\n"
            "• 追加元素：目标填 pts，运算选 append，值填 _mouse（未定义自动建 []）\n"
            "• 取元素 / 解包：目标填 x, y，运算选 =，值填 _mouse 或 pts[0]"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666; font-size:11px;")
        form.addRow("", tip)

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
