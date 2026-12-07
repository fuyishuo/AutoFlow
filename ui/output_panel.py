"""底部 PyCharm 风格多标签输出面板：运行输出标签页（可关闭）+ 系统日志。

特性：
  - 每次点击「运行」打开/复用到对应的运行标签页（如 `▶ 宝箱翻牌`），可点 × 关闭。
  - 默认只显示用户「打印」节点输出与开始/结束/报错信息，画面清爽不刷屏。
  - 右上角提供「详细日志」开关，勾选后立即重绘显示引擎每步执行与 score 调试信息。
  - 另有「系统日志」标签页记录启动 DPI、抓帧、文件移动重构等操作日志。
  - 关闭全部标签页或点击收起按钮时自动收起，再次运行或点底部栏可重新展开。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class OutputTab(QWidget):
    """单个输出标签页：保留完整记录，支持「详细日志」开关即时过滤重绘。"""

    def __init__(self, *, is_system: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.is_system = is_system
        self._records: list[tuple[bool, str]] = []  # (is_detail, text)
        self._show_detail = False

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(5000)
        self.set_font_size(12)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.view)

    def set_font_size(self, px: int) -> None:
        px = max(9, min(22, int(px)))
        self.view.setStyleSheet(
            f"QPlainTextEdit {{ font-family: Consolas, 'Microsoft YaHei UI', monospace; font-size: {px}px; }}"
        )

    def append_line(self, text: str, *, is_detail: bool = False) -> None:
        self._records.append((is_detail, text))
        if len(self._records) > 5000:
            self._records = self._records[-5000:]
        if self.is_system or not is_detail or self._show_detail:
            self.view.appendPlainText(text)

    def set_show_detail(self, on: bool) -> None:
        on = bool(on)
        if self.is_system or on == self._show_detail:
            self._show_detail = on
            return
        self._show_detail = on
        self.view.clear()
        lines = [txt for is_det, txt in self._records if (not is_det or on)]
        if lines:
            self.view.setPlainText("\n".join(lines))
            sb = self.view.verticalScrollBar()
            sb.setValue(sb.maximum())

    def clear_output(self) -> None:
        self._records.clear()
        self.view.clear()


class OutputPanel(QWidget):
    """底部可关闭、可收起的 PyCharm 风格多标签输出面板。"""

    before_collapse = Signal()
    visibility_changed = Signal(bool)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(80)

        self._run_tabs: dict[str, OutputTab] = {}
        self._system_tab: Optional[OutputTab] = None

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)

        # 右上角工具条：详细日志 / 清空 / 系统日志 / 收起
        corner = QWidget()
        clay = QHBoxLayout(corner)
        clay.setContentsMargins(4, 0, 4, 2)
        clay.setSpacing(6)

        self.chk_detail = QCheckBox("详细日志")
        self.chk_detail.setToolTip("显示每个节点的执行轨迹与模板匹配分数（score）")
        self.chk_detail.toggled.connect(self._on_detail_toggled)

        self.b_clear = QPushButton("清空")
        self.b_clear.setFixedHeight(22)
        self.b_clear.setFocusPolicy(Qt.NoFocus)
        self.b_clear.clicked.connect(self._clear_current)

        self.b_sys = QPushButton("系统日志")
        self.b_sys.setFixedHeight(22)
        self.b_sys.setFocusPolicy(Qt.NoFocus)
        self.b_sys.setToolTip("打开/切换到系统日志标签页")
        self.b_sys.clicked.connect(self.open_system_tab)

        self.b_hide = QPushButton("▾ 收起")
        self.b_hide.setFixedHeight(22)
        self.b_hide.setFocusPolicy(Qt.NoFocus)
        self.b_hide.clicked.connect(self.collapse)

        clay.addWidget(self.chk_detail)
        clay.addWidget(self.b_clear)
        clay.addWidget(self.b_sys)
        clay.addWidget(self.b_hide)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.tabs)

        # 默认创建「系统日志」标签页（保留 system_view 供外部读取兼容）
        self._ensure_system_tab(switch=True)

    @property
    def system_view(self) -> QPlainTextEdit:
        tab = self._ensure_system_tab(switch=False)
        return tab.view

    def _ensure_system_tab(self, *, switch: bool = False) -> OutputTab:
        if self._system_tab is None:
            self._system_tab = OutputTab(is_system=True)
        idx = self.tabs.indexOf(self._system_tab)
        if idx < 0:
            idx = self.tabs.addTab(self._system_tab, "系统日志")
        if switch:
            self.tabs.setCurrentIndex(idx)
        return self._system_tab

    def open_system_tab(self) -> OutputTab:
        tab = self._ensure_system_tab(switch=True)
        self.expand()
        return tab

    def open_run_tab(self, flow_name: str, *, clear_existing: bool = True) -> OutputTab:
        """打开或复用某条流的运行输出标签页，并自动展开面板。"""
        key = flow_name or "运行"
        tab = self._run_tabs.get(key)
        if tab is None or self.tabs.indexOf(tab) < 0:
            tab = OutputTab(is_system=False)
            tab.set_show_detail(self.chk_detail.isChecked())
            self._run_tabs[key] = tab
            self.tabs.addTab(tab, f"▶ {key}")
        elif clear_existing:
            tab.clear_output()
        self.tabs.setCurrentWidget(tab)
        self.expand()
        return tab

    def append_system(self, text: str) -> None:
        tab = self._system_tab
        if tab is None:
            tab = self._ensure_system_tab(switch=False)
        tab.append_line(text, is_detail=False)

    def append_run(self, tab: Optional[OutputTab], text: str, *, is_detail: bool = False) -> None:
        if tab is None:
            return
        tab.append_line(text, is_detail=is_detail)

    def _on_detail_toggled(self, on: bool) -> None:
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, OutputTab):
                w.set_show_detail(on)

    def _clear_current(self) -> None:
        w = self.tabs.currentWidget()
        if isinstance(w, OutputTab):
            w.clear_output()

    def _close_tab(self, idx: int) -> None:
        w = self.tabs.widget(idx)
        self.tabs.removeTab(idx)
        for k, v in list(self._run_tabs.items()):
            if v is w:
                self._run_tabs.pop(k, None)
        # 全部标签关闭时自动收起，释放编辑区空间
        if self.tabs.count() == 0:
            self.collapse()

    def collapse(self) -> None:
        if self.isVisible():
            self.before_collapse.emit()
        self.hide()
        self.visibility_changed.emit(False)

    def expand(self) -> None:
        if not self.isVisible():
            self.show()
        self.visibility_changed.emit(True)
