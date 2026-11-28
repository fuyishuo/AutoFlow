"""窗口历史控件：标题 + 客户区尺寸 绑定成一条记录。

交互：
    标题框右侧「▾」→ 弹出历史
        每条显示   Phone-3802c8f6  [443×981]
        点一条 → 同时填入标题和尺寸
        「删除历史项…」→ 删单条
        「清空全部历史」→ 全删
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from .settings import WindowProfile, WindowProfileStore


class WindowProfileBar(QWidget):
    """标题 + 尺寸 + 历史下拉，作为顶栏的一组控件。"""

    profile_chosen = Signal(object)   # WindowProfile
    size_changed = Signal(int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.store = WindowProfileStore()
        # 整条可被压窄，不撑大父布局
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self.cb = QComboBox()
        self.cb.setEditable(True)
        # 允许被压窄：不设最小宽度，用内容长度策略控制提示宽度
        self.cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb.setMinimumContentsLength(6)
        self.cb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.cb.lineEdit().setPlaceholderText("窗口标题关键字，如 Phone-3802c8f6")

        self.sp_w = QComboBox()
        self.sp_w.setEditable(True)
        self.sp_w.setMinimumWidth(48)
        self.sp_h = QComboBox()
        self.sp_h.setEditable(True)
        self.sp_h.setMinimumWidth(48)

        self.btn_hist = QPushButton("▾")
        self.btn_hist.setFixedWidth(26)
        self.btn_hist.setToolTip("窗口历史（标题 + 尺寸 一起切换）")
        self.btn_hist.setFocusPolicy(Qt.NoFocus)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self.cb, 1)
        lay.addSpacing(6)
        lay.addWidget(QLabel("尺寸"))
        lay.addWidget(self.sp_w)
        lay.addWidget(QLabel("×"))
        lay.addWidget(self.sp_h)
        lay.addWidget(self.btn_hist)

        self.btn_hist.clicked.connect(self._show_menu)
        self.sp_w.currentTextChanged.connect(self._emit_size)
        self.sp_h.currentTextChanged.connect(self._emit_size)
        self.cb.currentTextChanged.connect(lambda _t: self._emit_size())

        self._reload_combo()

    # ---------------- 读写 ----------------
    def title(self) -> str:
        return self.cb.currentText().strip()

    def size(self) -> tuple[int, int]:
        try:
            w = int(self.sp_w.currentText())
        except (ValueError, TypeError):
            w = 0
        try:
            h = int(self.sp_h.currentText())
        except (ValueError, TypeError):
            h = 0
        return w, h

    def current(self) -> WindowProfile:
        """当前设定。只要标题没变，就保留后台保存的位置信息（哪怕手动改了长宽）。"""
        w, h = self.size()
        title = self.title()
        prev = getattr(self, "_loaded", None)
        if prev is not None and prev.title == title:
            if prev.width == w and prev.height == h:
                return prev
            if prev.has_frame:
                return WindowProfile(
                    title=title, width=w, height=h,
                    client_x=prev.client_x, client_y=prev.client_y,
                    frame_x=prev.frame_x, frame_y=prev.frame_y,
                    frame_w=prev.frame_w, frame_h=prev.frame_h,
                    has_frame=True,
                )
        return WindowProfile(title=title, width=w, height=h)

    def load_profile(self, p: WindowProfile) -> None:
        self._loaded = p
        self.cb.setCurrentText(p.title)
        self.sp_w.setEditText(str(p.width))
        self.sp_h.setEditText(str(p.height))

    def apply_size(self, w: int, h: int) -> None:
        self.sp_w.setEditText(str(w))
        self.sp_h.setEditText(str(h))
        self._emit_size()

    def suggested_sizes(self) -> list[tuple[int, int]]:
        seen: list[tuple[int, int]] = []
        for p in self.store.items():
            key = (p.width, p.height)
            if key not in seen:
                seen.append(key)
        return seen

    # ---------------- 历史 ----------------
    def remember(self, profile: WindowProfile | None = None) -> None:
        p = profile or self.current()
        if p.title:
            self.store.add(p)
            self._reload_combo()

    def _reload_combo(self) -> None:
        cur_title = self.cb.currentText()
        cur_w = self.sp_w.currentText()
        cur_h = self.sp_h.currentText()

        self.cb.blockSignals(True)
        self.cb.clear()
        for p in self.store.items():
            self.cb.addItem(p.title)
        if cur_title:
            self.cb.setCurrentText(cur_title)
        self.cb.blockSignals(False)

        # 尺寸下拉带上历史出现过的值，仍然可手动输入
        sizes = self.suggested_sizes()
        self.sp_w.blockSignals(True)
        self.sp_h.blockSignals(True)
        self.sp_w.clear()
        self.sp_h.clear()
        seen_w, seen_h = [], []
        for (pw, ph) in sizes:
            if pw not in seen_w:
                seen_w.append(pw)
            if ph not in seen_h:
                seen_h.append(ph)
        for v in seen_w:
            self.sp_w.addItem(str(v))
        for v in seen_h:
            self.sp_h.addItem(str(v))
        self.sp_w.setEditText(cur_w)
        self.sp_h.setEditText(cur_h)
        self.sp_w.blockSignals(False)
        self.sp_h.blockSignals(False)

    def _show_menu(self) -> None:
        items = self.store.items()
        menu = QMenu(self)

        if not items:
            a = menu.addAction("（还没有历史）")
            a.setEnabled(False)
        else:
            for p in items:
                act = menu.addAction(p.label())
                act.triggered.connect(lambda _=0, q=p: self._choose(q))
            menu.addSeparator()
            del_menu = menu.addMenu("删除历史项…")
            for p in items:
                a = del_menu.addAction(p.label())
                a.triggered.connect(lambda _=0, q=p: self._delete(q))
            c = menu.addAction("清空全部历史")
            c.triggered.connect(self._clear)

        menu.exec(self.btn_hist.mapToGlobal(self.btn_hist.rect().bottomLeft()))

    def _choose(self, p: WindowProfile) -> None:
        self.load_profile(p)
        self.profile_chosen.emit(p)
        self.size_changed.emit(p.width, p.height)

    def _delete(self, p: WindowProfile) -> None:
        self.store.remove(p)
        self._reload_combo()

    def _clear(self) -> None:
        self.store.clear()
        self._reload_combo()

    def _emit_size(self) -> None:
        w, h = self.size()
        if w > 0 and h > 0:
            self.size_changed.emit(w, h)
