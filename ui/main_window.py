"""主窗口：左文件树 / 中标签页 / 右属性 / 底日志 + 画面区。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import Engine, Event
from ..core.winenv.window import WindowError, get_frame_pos, is_screen_mode, resolve_window
from ..model.history import FlowHistory, HistorySnapshot
from ..model.nodes import (
    A_RANDOM_CLICK,
    C_COLOR,
    C_TEMPLATE,
    L_UNTIL,
    N_ACTION,
    N_CALL,
    N_CHECK,
    N_IF,
    N_LOOP,
    N_READ,
    Node,
    new_id,
)
from ..model.workspace import FLOW_EXT, Workspace, WorkspaceError
from .file_tree import AssetUsageDialog, FileTree
from .history_field import WindowProfileBar
from .hotkeys import HotkeyDialog, HotkeyManager, HotkeySpec
from .node_list import NodeList
from .output_panel import OutputPanel, OutputTab
from .props_panel import PropsPanel
from .screen_view import ScreenPanel
from .settings import WindowProfile, WindowProfileStore


class FlowTab(QWidget):
    """一个打开的 .flow 标签页：上方缩进列表，下方画面区。"""

    def __init__(self, path: Path, parent=None) -> None:
        super().__init__(parent)
        self.path = path
        self.nodes = NodeList()
        self.nodes.flow_path = path
        self.screen = ScreenPanel()
        self.screen.view.flow_path = path
        self.history = FlowHistory()
        self._pending_save = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        # 小非零最小尺寸：覆盖 minimumSizeHint，又能让窗口压到 ~700x500
        self.nodes.setMinimumSize(200, 120)
        self.screen.setMinimumSize(200, 120)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(True)
        split.addWidget(self.nodes)
        split.addWidget(self.screen)
        split.setSizes([420, 300])
        self.vsplit = split
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)


class MainWindow(QMainWindow):
    AUTO_SAVE_DELAY_MS = 300
    engine_event = Signal(object)
    history_changed = Signal()

    def __init__(self, dpi_mode: str = "unknown", store: Optional[WindowProfileStore] = None) -> None:
        super().__init__()
        self.setWindowTitle("AutoFlow")
        # 仅当没有已保存几何时使用：不超过屏幕可用区域
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:
            w = min(int(screen.width() * 0.9), 1500)
            h = min(int(screen.height() * 0.9), 950)
            self.resize(w, h)
        else:
            self.resize(1280, 860)

        self.ws: Optional[Workspace] = None
        self.engine: Optional[Engine] = None
        self.current_tab: Optional[FlowTab] = None
        self.store = store if store is not None else WindowProfileStore()
        self._persist_ui_layout = (
            store is not None
            or os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen"
        )
        self._tab_vsplit_sizes: list[int] = [420, 300]
        self._last_main_vsplit_sizes: list[int] = [660, 180]
        self._editor_font_size: int = self.store.editor_font_size(13)
        self._ui_font_size: int = self.store.ui_font_size(12)

        self._build_ui()
        self.set_ui_font_size(self._ui_font_size, persist=False)
        if self._persist_ui_layout:
            self._restore_ui_layout()
        self._init_hotkeys()
        self.history_changed.connect(self._sync_history_buttons)
        self._sync_history_buttons()
        self.engine_event.connect(self._on_engine_event)
        self._restore_defaults()
        self.log(f"DPI 模式：{dpi_mode}")
        if dpi_mode in ("failed", "non-windows"):
            self.log("警告：DPI 感知未生效，截图与点击坐标可能不一致")

    def _restore_defaults(self) -> None:
        """启动时恢复初值：上次的工作区、上次的窗口配置。"""
        # 工作区：先恢复上次，若无效则找一个存在的最近工作区
        self._reload_ws_combo()
        last_ws = self.store.last_workspace()
        candidates = [last_ws] + self.store.recent_workspaces()
        for p in candidates:
            if p and Path(p).is_dir():
                self.set_workspace(Path(p))
                break
        else:
            # 都没有就指向 exe 同级的 AutoData（若存在）
            default_ws = Path(__file__).resolve().parent.parent / "AutoData"
            self.cb_ws.setCurrentText(str(default_ws))
            if default_ws.is_dir():
                self.set_workspace(default_ws)

        # 窗口配置：恢复上次，或最近一条历史，或内置默认
        p = self.store.last_profile()
        if p is None:
            hist = self.profile_bar.store.items()
            p = hist[0] if hist else None
        if p is None:
            p = WindowProfile(title="Phone-3802c8f6", width=443, height=981)
        self.profile_bar.load_profile(p)
        self._update_window_pill()
        self.log(f"初始窗口配置：{p.title}  [{p.width}×{p.height}]")
        self._restore_saved_window(p)

    def _restore_saved_window(self, prof) -> None:
        """启动时把上次保存的窗口位置与大小还原。找不到窗口就静默跳过。"""
        if not getattr(prof, "has_frame", False) or not prof.title:
            return
        from ..core.winenv.window import move_frame_to, fit_client_size

        snap = self._current_snapshot(prof.title)
        if snap is None:
            self.log(f"未找到窗口「{prof.title}」，跳过位置还原")
            return
        try:
            # 先挪位置再改尺寸，避免目标位置被尺寸吸附影响
            move_frame_to(snap.hwnd, prof.frame_x, prof.frame_y)
            box = fit_client_size(snap.hwnd, prof.width, prof.height)
            got = (box.width, box.height)
            if got == prof.size:
                self.log(
                    f"已还原窗口位置与大小：客户区 {got[0]}×{got[1]}，"
                    f"外框 ({prof.frame_x},{prof.frame_y})"
                )
            else:
                self.log(f"窗口已还原位置，但尺寸为 {got[0]}×{got[1]}（目标 {prof.width}×{prof.height}）")
        except Exception as e:
            self.log(f"还原窗口失败：{e!r}")

    # ---------------- 界面 ----------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 兼容保留的隐藏工作区 ComboBox（供旧测试/脚本读写） ----
        self.cb_ws = QComboBox(self)
        self.cb_ws.setEditable(True)
        self.cb_ws.activated.connect(self._on_ws_combo_activated)
        self.cb_ws.currentTextChanged.connect(lambda _t: self._update_ws_header())
        self.cb_ws.hide()

        # ---- 紧凑单行顶栏：左 Window 胶囊 | 右 撤销/重做/快捷键 + 运行/停止 ----
        self.top_bar = QFrame()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(40)
        self.top_bar.setStyleSheet("""
            QFrame#TopBar {
                background: #f6f7f9;
                border-bottom: 1px solid #e1e4e8;
            }
            QPushButton#WindowPill {
                background: #ffffff;
                border: 1px solid #d0d7de;
                border-radius: 6px;
                padding: 4px 10px;
                color: #24292f;
                font-size: 12px;
                text-align: left;
            }
            QPushButton#WindowPill:hover {
                background: #eef2f7;
                border-color: #9fb3c8;
            }
            QPushButton#TopIconBtn {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 5px;
                color: #374151;
                font-size: 13px;
            }
            QPushButton#TopIconBtn:hover:enabled {
                background: #e5e9f0;
                border-color: #d0d7de;
            }
            QPushButton#TopIconBtn:disabled {
                color: #b0b7c3;
            }
            QPushButton#RunBtn {
                background: #2563eb;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 4px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#RunBtn:hover:enabled {
                background: #1d4ed8;
            }
            QPushButton#RunBtn:disabled {
                background: #93c5fd;
            }
            QPushButton#StopBtn {
                background: #ffffff;
                color: #dc2626;
                border: 1px solid #fca5a5;
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 12px;
            }
            QPushButton#StopBtn:hover:enabled {
                background: #fef2f2;
                border-color: #ef4444;
            }
            QPushButton#StopBtn:disabled {
                color: #9ca3af;
                border-color: #e5e7eb;
                background: #f9fafb;
            }
        """)
        top_lay = QHBoxLayout(self.top_bar)
        top_lay.setContentsMargins(10, 4, 10, 4)
        top_lay.setSpacing(6)

        # Window 胶囊按钮（点击弹出悬浮配置面板）
        self.b_window_pill = QPushButton("Window: 全屏  ▾")
        self.b_window_pill.setObjectName("WindowPill")
        self.b_window_pill.setFocusPolicy(Qt.NoFocus)
        self.b_window_pill.setToolTip("点击展开目标窗口配置（标题、尺寸、移动/保存窗口）")
        self.b_window_pill.clicked.connect(self._toggle_window_popover)

        # 构建 Window 悬浮面板（Popup，点击外部自动收起）
        self._build_window_popover()

        self.b_undo = QPushButton("↩")
        self.b_undo.setObjectName("TopIconBtn")
        self.b_undo.setFixedSize(28, 28)
        self.b_undo.setFocusPolicy(Qt.NoFocus)
        self.b_undo.setEnabled(False)
        self.b_undo.clicked.connect(self.undo_current)

        self.b_redo = QPushButton("↪")
        self.b_redo.setObjectName("TopIconBtn")
        self.b_redo.setFixedSize(28, 28)
        self.b_redo.setFocusPolicy(Qt.NoFocus)
        self.b_redo.setEnabled(False)
        self.b_redo.clicked.connect(self.redo_current)

        self.b_hotkeys = QPushButton("⌨")
        self.b_hotkeys.setObjectName("TopIconBtn")
        self.b_hotkeys.setFixedSize(28, 28)
        self.b_hotkeys.setFocusPolicy(Qt.NoFocus)
        self.b_hotkeys.setToolTip("快捷键设置")
        self.b_hotkeys.clicked.connect(self._open_hotkey_dialog)

        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        sep.setFixedHeight(18)
        sep.setStyleSheet("color: #d0d7de;")

        self.b_run = QPushButton("▶ 运行")
        self.b_run.setObjectName("RunBtn")
        self.b_run.setFixedHeight(28)
        self.b_run.setFocusPolicy(Qt.NoFocus)
        self.b_run.clicked.connect(self._run)

        self.b_stop = QPushButton("⏹ 停止")
        self.b_stop.setObjectName("StopBtn")
        self.b_stop.setFixedHeight(28)
        self.b_stop.setFocusPolicy(Qt.NoFocus)
        self.b_stop.clicked.connect(self._stop)
        self.b_stop.setEnabled(False)

        top_lay.addWidget(self.b_window_pill)
        top_lay.addStretch(1)
        top_lay.addWidget(self.b_undo)
        top_lay.addWidget(self.b_redo)
        top_lay.addWidget(self.b_hotkeys)
        top_lay.addWidget(sep)
        top_lay.addWidget(self.b_run)
        top_lay.addWidget(self.b_stop)
        root.addWidget(self.top_bar)

        # 主体容器（保留轻微边距，与顶栏自然分层）
        body_wrap = QWidget()
        body_lay = QVBoxLayout(body_wrap)
        body_lay.setContentsMargins(6, 6, 6, 4)
        body_lay.setSpacing(4)

        # 主体三栏
        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(True)

        # ---- 左栏：最上方工作区栏（最左「打开」）+ 下方文件树 ----
        self.left_pane = QWidget()
        self.left_pane.setMinimumWidth(140)
        left_lay = QVBoxLayout(self.left_pane)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(4)

        self._ws_bar = QFrame()
        self._ws_bar.setObjectName("WorkspaceBar")
        self._ws_bar.setFixedHeight(32)
        self._ws_bar.setStyleSheet("""
            QFrame#WorkspaceBar {
                background: #f6f7f9;
                border: 1px solid #e1e4e8;
                border-radius: 6px;
            }
            QPushButton#OpenWsBtn {
                background: #ffffff;
                border: 1px solid #d0d7de;
                border-radius: 4px;
                padding: 2px 7px;
                color: #24292f;
                font-size: 12px;
            }
            QPushButton#OpenWsBtn:hover {
                background: #eef2f7;
                border-color: #9fb3c8;
            }
            QPushButton#WsNameBtn {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 4px;
                padding: 2px 6px;
                color: #1f2328;
                font-size: 12px;
                font-weight: 600;
                text-align: left;
            }
            QPushButton#WsNameBtn:hover {
                background: #e5e9f0;
            }
        """)
        ws_lay = QHBoxLayout(self._ws_bar)
        ws_lay.setContentsMargins(4, 3, 4, 3)
        ws_lay.setSpacing(4)

        self.b_open_ws = QPushButton("📂 打开")
        self.b_open_ws.setObjectName("OpenWsBtn")
        self.b_open_ws.setFocusPolicy(Qt.NoFocus)
        self.b_open_ws.setToolTip("打开工作区文件夹")
        self.b_open_ws.clicked.connect(self._open_workspace)

        self.b_ws_name = QPushButton("未选择工作区 ▾")
        self.b_ws_name.setObjectName("WsNameBtn")
        self.b_ws_name.setFocusPolicy(Qt.NoFocus)
        self.b_ws_name.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.b_ws_name.setToolTip("点击切换或管理最近工作区")
        self.b_ws_name.clicked.connect(lambda: self._show_ws_menu(self.b_ws_name))

        self.b_clean_assets = QPushButton("🧹")
        self.b_clean_assets.setObjectName("OpenWsBtn")
        self.b_clean_assets.setFixedWidth(28)
        self.b_clean_assets.setFocusPolicy(Qt.NoFocus)
        self.b_clean_assets.setToolTip("一键删除 assets 中无引用的图片")
        self.b_clean_assets.clicked.connect(self._clean_unused_assets)

        ws_lay.addWidget(self.b_open_ws)
        ws_lay.addWidget(self.b_ws_name, 1)
        ws_lay.addWidget(self.b_clean_assets)
        left_lay.addWidget(self._ws_bar)

        self.tree = FileTree()
        self.tree.open_requested.connect(self.open_flow)
        self.tree.asset_clicked.connect(self._show_asset_usage)
        self.tree.asset_rename_requested.connect(self._rename_asset_prompt)
        self.tree.organize_assets_requested.connect(self._organize_root_assets)
        self.tree.clean_unused_assets_requested.connect(self._clean_unused_assets)
        self.tree.before_mutate.connect(self.flush_all)
        self.tree.path_moved.connect(self._on_path_moved)
        self.tree.path_deleted.connect(self._on_path_deleted)
        self.tree.refactor_applied.connect(self._on_refactor_applied)
        self.tree.setMinimumWidth(120)
        left_lay.addWidget(self.tree, 1)
        hsplit.addWidget(self.left_pane)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.setMinimumWidth(240)
        hsplit.addWidget(self.tabs)

        self.props = PropsPanel()
        self.props.set_flow_provider(self._get_var_scan_context)
        self.props.set_frame_provider(
            lambda: self.current_tab.screen.view._frame if self.current_tab is not None else None
        )
        self.props.changed.connect(self._on_props_changed)
        self.props.item_selected.connect(self._sync_current_marks)
        self.props.pick_point_requested.connect(self._pick_point)
        self.props.pick_rect_requested.connect(self._pick_rect)
        self.props.pick_rect_for.connect(self._pick_rect_for)
        self.props.pick_search_for.connect(self._pick_search_for)
        self.props.browse_ref_requested.connect(self._browse_ref)
        self.props.setMinimumWidth(180)
        hsplit.addWidget(self.props)
        hsplit.setSizes([260, 780, 340])
        self.hsplit = hsplit

        # 底部 PyCharm 风格多标签输出面板（可关闭标签页、可收起、可拖拽高度）
        self.output = OutputPanel()
        self.output.before_collapse.connect(self._remember_main_vsplit)
        self.log_view = self.output.system_view  # 兼容旧引用（指向系统日志）
        self._active_run_tab: Optional[OutputTab] = None

        main_vsplit = QSplitter(Qt.Vertical)
        main_vsplit.setChildrenCollapsible(False)
        main_vsplit.addWidget(hsplit)
        main_vsplit.addWidget(self.output)
        main_vsplit.setStretchFactor(0, 1)
        main_vsplit.setStretchFactor(1, 0)
        main_vsplit.setSizes(list(self._last_main_vsplit_sizes))
        main_vsplit.splitterMoved.connect(self._remember_main_vsplit)
        self.main_vsplit = main_vsplit
        body_lay.addWidget(main_vsplit, 1)

        # 输出面板收起时在最底部显示一条极简展开栏
        self._output_bar = QWidget()
        obar = QHBoxLayout(self._output_bar)
        obar.setContentsMargins(2, 0, 2, 0)
        b_show_out = QPushButton("▴ 输出")
        b_show_out.setFixedHeight(22)
        b_show_out.setFocusPolicy(Qt.NoFocus)
        b_show_out.clicked.connect(self._reopen_output_panel)
        obar.addWidget(b_show_out)
        obar.addStretch(1)
        self._output_bar.hide()
        body_lay.addWidget(self._output_bar)
        root.addWidget(body_wrap, 1)
        self.output.visibility_changed.connect(self._on_output_visibility_changed)

        # ---- 放大模式状态 ----
        self._screen_max_mode = False
        self._saved_split_sizes: list[int] | None = None
        self._saved_main_vsplit_sizes: list[int] | None = None
        self._saved_screen_mode: str | None = None
        self._saved_log_visible = True
        self._rect_target: tuple[int, str, str] | None = None

        # 画面区“放大画面”按钮：由主窗口接管布局切换
        self._wire_screen_max_buttons()

    # ---------------- Window 悬浮配置面板 ----------------
    def _build_window_popover(self) -> None:
        pop = QFrame(self, Qt.Popup | Qt.FramelessWindowHint)
        pop.setObjectName("WindowPopover")
        pop.setMinimumWidth(470)
        pop.setStyleSheet("""
            QFrame#WindowPopover {
                background: #ffffff;
                border: 1px solid #d0d7de;
                border-radius: 8px;
            }
            QLabel#PopTitle {
                font-size: 12px;
                font-weight: 600;
                color: #1f2328;
            }
            QLabel#PopTip {
                font-size: 11px;
                color: #656d76;
            }
            QPushButton#PopActionBtn {
                background: #f6f8fa;
                border: 1px solid #d0d7de;
                border-radius: 5px;
                padding: 4px 10px;
                color: #24292f;
                font-size: 12px;
            }
            QPushButton#PopActionBtn:hover {
                background: #eaeef2;
                border-color: #9fb3c8;
            }
        """)
        lay = QVBoxLayout(pop)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        title_lbl = QLabel("目标窗口设置")
        title_lbl.setObjectName("PopTitle")
        lay.addWidget(title_lbl)

        self.profile_bar = WindowProfileBar()
        self.profile_bar.size_changed.connect(lambda _w, _h: self._update_window_pill())
        self.profile_bar.profile_chosen.connect(lambda _p: self._update_window_pill())
        lay.addWidget(self.profile_bar)

        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        tip = QLabel("留空或 None 为全屏模式")
        tip.setObjectName("PopTip")

        b_move = QPushButton("移动窗口")
        b_move.setObjectName("PopActionBtn")
        b_move.setToolTip("按长宽数据与后台保存的坐标位置，调整窗口大小并移动窗口")
        b_move.clicked.connect(self._test_window)

        b_save_win = QPushButton("保存窗口")
        b_save_win.setObjectName("PopActionBtn")
        b_save_win.setToolTip("把当前窗口的长宽写入尺寸框，并在后台保存位置信息")
        b_save_win.clicked.connect(self._save_window)

        act_row.addWidget(tip)
        act_row.addStretch(1)
        act_row.addWidget(b_move)
        act_row.addWidget(b_save_win)
        lay.addLayout(act_row)

        self._window_popover = pop

    def _toggle_window_popover(self) -> None:
        if self._window_popover.isVisible():
            self._window_popover.hide()
            return
        pos = self.b_window_pill.mapToGlobal(self.b_window_pill.rect().bottomLeft())
        self._window_popover.move(pos.x(), pos.y() + 4)
        self._window_popover.show()

    def _update_window_pill(self) -> None:
        title = self.profile_bar.title()
        w, h = self.profile_bar.size()
        if is_screen_mode(title):
            label = "Window: 全屏  ▾"
        else:
            shown = title if len(title) <= 24 else title[:23] + "…"
            size_part = f"  {w}×{h}" if (w > 0 and h > 0) else ""
            label = f"Window: {shown}{size_part}  ▾"
        self.b_window_pill.setText(label)

    # ---------------- 工作区 ----------------
    def _update_ws_header(self) -> None:
        raw = self.cb_ws.currentText().strip()
        if raw:
            p = Path(raw)
            name = p.name or raw
            self.b_ws_name.setText(f"{name} ▾")
            self.b_ws_name.setToolTip(f"{raw}\n（点击切换或管理最近工作区）")
        else:
            self.b_ws_name.setText("未选择工作区 ▾")
            self.b_ws_name.setToolTip("点击切换或管理最近工作区")

    def _open_workspace(self) -> None:
        start = self.cb_ws.currentText().strip() or str(Path.cwd())
        d = QFileDialog.getExistingDirectory(self, "选择工作区文件夹", start)
        if not d:
            return
        self.set_workspace(Path(d))

    def _rename_asset(self, old_path: Path, new_name: str) -> Optional[Path]:
        if not self.ws:
            return None
        self.flush_all()
        old_rel = self.ws.asset_rel(old_path)
        try:
            new_path, hits = self.ws.rename_asset(old_path, new_name)
        except WorkspaceError as e:
            QMessageBox.warning(self, "重命名图片失败", str(e))
            return None
        if new_path == old_path:
            return new_path
        new_rel = self.ws.asset_rel(new_path)
        # 同步更新所有已打开标签页内存中的模板引用
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab) and t.nodes.flow is not None:
                if Workspace.rewrite_flow_asset_refs(t.nodes.flow, old_rel, new_rel) > 0:
                    t.nodes.reload()
        if self.current_tab is not None:
            self.props.show_node(self.current_tab.nodes.selected_node())
        self.tree.reload()
        self.log(f"已重命名图片：{old_rel} → {new_rel}（重构 {hits} 处引用）")
        return new_path

    def _organize_root_assets(self) -> None:
        if not self.ws:
            return
        self.flush_all()
        moved = self.ws.organize_root_assets()
        if not moved:
            QMessageBox.information(
                self,
                "归类旧图片",
                "assets 根目录下没有可唯一归类到某个项目的旧图片（无引用或被多个项目共用的图片会保留在根目录）。",
            )
            return
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab) and t.nodes.flow is not None:
                dirty = False
                for old_rel, new_rel, _cnt in moved:
                    if Workspace.rewrite_flow_asset_refs(t.nodes.flow, old_rel, new_rel) > 0:
                        dirty = True
                if dirty:
                    t.nodes.reload()
        if self.current_tab is not None:
            self.props.show_node(self.current_tab.nodes.selected_node())
        self.tree.reload()
        total_refs = sum(c for _, _, c in moved)
        self.log(f"已按所属项目归类 {len(moved)} 张旧图片，同步重构 {total_refs} 处引用")
        QMessageBox.information(
            self,
            "归类完成",
            f"已将 {len(moved)} 张旧图片归类到对应项目子文件夹，并同步重构了 {total_refs} 处引用。",
        )

    def _rename_asset_prompt(self, old_path: Path) -> None:
        from PySide6.QtWidgets import QInputDialog

        new_name, ok = QInputDialog.getText(
            self, "重命名图片（同步重构全部引用）", "新文件名（可省略后缀）：", text=old_path.stem
        )
        if not ok or not new_name.strip():
            return
        self._rename_asset(old_path, new_name.strip())

    def _show_asset_usage(self, img_path: Path) -> None:
        if not self.ws or not img_path.is_file():
            return
        self.flush_all()
        assets = self.ws.list_assets()
        if not assets:
            return
        try:
            start_idx = assets.index(img_path)
        except ValueError:
            start_idx = 0

        def _jump(fp: Path, node_id: str) -> None:
            self.open_flow(fp)
            if self.current_tab is not None:
                self.current_tab.nodes.select_node(node_id)

        def _delete(p: Path) -> None:
            try:
                p.unlink()
            except OSError:
                return
            self.tree.reload()
            self.log(f"已删除图片素材：{p.name}")

        dlg = AssetUsageDialog(
            self.ws,
            assets,
            start_index=start_idx,
            on_jump=_jump,
            on_rename=self._rename_asset,
            on_delete=_delete,
            parent=self,
        )
        dlg.exec()

    def _clean_unused_assets(self) -> None:
        if not self.ws:
            return
        self.flush_all()
        unused = self.ws.find_unused_assets()
        if not unused:
            QMessageBox.information(self, "清理无引用图片", "assets 中没有发现未被引用的图片。")
            return
        total_kb = sum(p.stat().st_size for p in unused if p.is_file()) / 1024.0
        preview = "\n".join(f"• {p.name}" for p in unused[:12])
        if len(unused) > 12:
            preview += f"\n… 等共 {len(unused)} 张图片"
        ans = QMessageBox.question(
            self,
            "一键删除无引用图片",
            f"共发现 {len(unused)} 张未被任何 .flow 引用的图片（约 {total_kb:.1f} KB）：\n\n"
            f"{preview}\n\n确定一键删除这些图片吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        removed = self.ws.delete_unused_assets()
        self.tree.reload()
        self.log(f"已一键清理 {len(removed)} 张无引用图片（约 {total_kb:.1f} KB）")

    def set_workspace(self, root: Path) -> None:
        self.flush_all()
        ws = Workspace(root=Path(root))
        ws.ensure()
        self.ws = ws
        self.cb_ws.setCurrentText(str(ws.root))
        self.store.add_workspace(str(ws.root))
        self.store.set_last_workspace(str(ws.root))
        self._reload_ws_combo()
        self.tree.set_workspace(ws)
        self.props.set_workspace(ws)
        self.log(f"工作区：{ws.root}")

    def _reload_ws_combo(self) -> None:
        cur = self.cb_ws.currentText()
        self.cb_ws.blockSignals(True)
        self.cb_ws.clear()
        for p in self.store.recent_workspaces():
            self.cb_ws.addItem(p)
        self.cb_ws.setCurrentText(cur)
        self.cb_ws.blockSignals(False)

    def _on_ws_combo_activated(self, _idx: int) -> None:
        p = self.cb_ws.currentText().strip()
        if p and Path(p).is_dir():
            self.set_workspace(Path(p))
        else:
            self.log(f"工作区路径不存在：{p}")

    def _show_ws_menu(self, anchor) -> None:
        items = self.store.recent_workspaces()
        menu = QMenu(self)
        if not items:
            a = menu.addAction("（还没有历史）")
            a.setEnabled(False)
        else:
            for p in items:
                act = menu.addAction(p)
                act.triggered.connect(lambda _=0, q=p: self._open_recent_ws(q))
            menu.addSeparator()
            del_menu = menu.addMenu("删除历史项…")
            for p in items:
                a = del_menu.addAction(p)
                a.triggered.connect(lambda _=0, q=p: self._forget_ws(q))
            c = menu.addAction("清空全部历史")
            c.triggered.connect(self._clear_ws)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _open_recent_ws(self, path: str) -> None:
        if Path(path).is_dir():
            self.set_workspace(Path(path))
        else:
            QMessageBox.warning(self, "工作区不存在", f"{path}\n\n请重新选择。")
            self._forget_ws(path)

    def _forget_ws(self, path: str) -> None:
        self.store.remove_workspace(path)
        self._reload_ws_combo()

    def _clear_ws(self) -> None:
        for p in self.store.recent_workspaces():
            self.store.remove_workspace(p)
        self._reload_ws_combo()

    def log(self, text: str) -> None:
        self.output.append_system(text)

    def _reopen_output_panel(self) -> None:
        if self.output.tabs.count() == 0:
            self.output.open_system_tab()
        else:
            self.output.expand()

    def _on_output_visibility_changed(self, vis: bool) -> None:
        self._output_bar.setVisible((not vis) and (not self._screen_max_mode))
        if vis and not self._screen_max_mode and len(self._last_main_vsplit_sizes) == 2:
            if sum(self._last_main_vsplit_sizes) > 0 and self._last_main_vsplit_sizes[1] > 0:
                self.main_vsplit.setSizes(list(self._last_main_vsplit_sizes))

    def _remember_main_vsplit(self, *_args) -> None:
        if self._screen_max_mode or not self.output.isVisible():
            return
        sizes = list(self.main_vsplit.sizes())
        if len(sizes) == 2 and sizes[0] > 0 and sizes[1] > 0:
            self._last_main_vsplit_sizes = sizes

    def _remember_tab_vsplit(self, tab: FlowTab) -> None:
        if self._screen_max_mode or not tab.nodes.isVisible():
            return
        sizes = list(tab.vsplit.sizes())
        if len(sizes) == 2 and sum(sizes) > 0:
            self._tab_vsplit_sizes = sizes

    # ---------------- 主窗口几何与布局持久化 ----------------
    def _ensure_window_on_screen(self) -> None:
        """防止外接显示器拔掉后窗口恢复在屏幕外不可见。"""
        if self.isMaximized() or self.isFullScreen():
            return
        screens = QGuiApplication.screens()
        if not screens:
            return
        fg = self.frameGeometry()
        need_w = min(80, max(1, fg.width()))
        need_h = min(40, max(1, fg.height()))
        for scr in screens:
            inter = scr.availableGeometry().intersected(fg)
            if inter.width() >= need_w and inter.height() >= need_h:
                return
        avail = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        w = min(self.width(), avail.width())
        h = min(self.height(), avail.height())
        self.resize(w, h)
        self.move(
            avail.x() + max(0, (avail.width() - w) // 2),
            avail.y() + max(0, (avail.height() - h) // 2),
        )

    def _restore_ui_layout(self) -> None:
        """启动时恢复上次保存的主窗口位置、大小、最大化状态与面板分割比例。"""
        data = self.store.ui_layout()
        if not data:
            return
        geo_b64 = data.get("geometry")
        if isinstance(geo_b64, str) and geo_b64:
            ba = QByteArray.fromBase64(geo_b64.encode("ascii"))
            if not ba.isEmpty():
                self.restoreGeometry(ba)
                self._ensure_window_on_screen()

        hs = data.get("hsplit")
        if isinstance(hs, list) and len(hs) == 3 and all(isinstance(v, int) and v >= 0 for v in hs) and sum(hs) > 0:
            self.hsplit.setSizes(hs)

        vs = data.get("vsplit")
        if isinstance(vs, list) and len(vs) == 2 and all(isinstance(v, int) and v > 0 for v in vs):
            self._last_main_vsplit_sizes = list(vs)
            self.main_vsplit.setSizes(vs)

        tvs = data.get("tab_vsplit")
        if isinstance(tvs, list) and len(tvs) == 2 and all(isinstance(v, int) and v >= 0 for v in tvs) and sum(tvs) > 0:
            self._tab_vsplit_sizes = list(tvs)

        if "output_detail" in data:
            self.output.chk_detail.setChecked(bool(data.get("output_detail", False)))

        if data.get("output_visible", True) is False:
            self.output.collapse()

    def save_ui_layout(self) -> None:
        """保存当前主窗口位置、大小、最大化状态与面板分割比例。"""
        if self._screen_max_mode:
            hsplit_sizes = list(self._saved_split_sizes or self.hsplit.sizes())
            vsplit_sizes = list(self._saved_main_vsplit_sizes or self._last_main_vsplit_sizes)
            output_visible = bool(self._saved_log_visible)
            saved_tab_v = getattr(self, "_saved_tab_vsplit", {})
            cur_v = saved_tab_v.get(id(self.current_tab)) if self.current_tab is not None else None
            tab_vsplit_sizes = list(cur_v) if cur_v else list(self._tab_vsplit_sizes)
        else:
            hsplit_sizes = list(self.hsplit.sizes())
            output_visible = self.output.isVisible()
            if output_visible:
                cur_vs = list(self.main_vsplit.sizes())
                vsplit_sizes = (
                    cur_vs if (len(cur_vs) == 2 and cur_vs[0] > 0 and cur_vs[1] > 0)
                    else list(self._last_main_vsplit_sizes)
                )
            else:
                vsplit_sizes = list(self._last_main_vsplit_sizes)
            if self.current_tab is not None and self.current_tab.nodes.isVisible():
                cur_tv = list(self.current_tab.vsplit.sizes())
                if len(cur_tv) == 2 and sum(cur_tv) > 0:
                    self._tab_vsplit_sizes = cur_tv
            tab_vsplit_sizes = list(self._tab_vsplit_sizes)

        payload = {
            "geometry": self.saveGeometry().toBase64().data().decode("ascii"),
            "hsplit": hsplit_sizes,
            "vsplit": vsplit_sizes,
            "tab_vsplit": tab_vsplit_sizes,
            "output_visible": output_visible,
            "output_detail": self.output.chk_detail.isChecked(),
        }
        self.store.set_ui_layout(payload)

    # ---------------- 标签页 ----------------
    def open_flow(self, path: Path) -> None:
        if not self.ws:
            return
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab) and t.path == path:
                self.tabs.setCurrentIndex(i)
                return
        try:
            flow = self.ws.read_flow(path)
        except WorkspaceError as e:
            QMessageBox.warning(self, "打开失败", str(e))
            return

        tab = FlowTab(path)
        if len(self._tab_vsplit_sizes) == 2 and sum(self._tab_vsplit_sizes) > 0:
            tab.vsplit.setSizes(list(self._tab_vsplit_sizes))
        tab.vsplit.splitterMoved.connect(lambda _p, _i, t=tab: self._remember_tab_vsplit(t))
        tab.nodes.set_font_size(self._editor_font_size, emit=False)
        tab.nodes.font_size_changed.connect(self._on_editor_font_size_changed)
        tab.nodes.set_flow(flow)
        tab.history.reset(flow)
        tab._save_timer.timeout.connect(lambda t=tab: self.flush_tab(t))
        tab.nodes.changed.connect(lambda t=tab: self._on_nodes_changed(t))
        tab.nodes.selection_changed.connect(self.props.show_node)
        tab.nodes.selection_changed.connect(lambda nd, t=tab: self._sync_auto_rect(t, nd))
        tab.nodes.selection_changed.connect(lambda nd, t=tab: self._sync_tab_marks(t, nd))
        tab.screen.btn_grab.clicked.connect(lambda: self._grab_frame(tab))
        tab.screen.view.point_picked.connect(lambda x, y: self._on_point(tab, x, y))
        tab.screen.view.rect_picked.connect(lambda x, y, w, h: self._on_rect(tab, x, y, w, h))
        tab.screen.view.image_dropped.connect(lambda p: self._on_drop_image(tab, p))
        tab.screen.view.flow_dropped.connect(lambda p, t=tab: self._on_drop_flow_end(t, p))
        tab.nodes.flow_dropped.connect(lambda p, lst, idx, t=tab: self._on_drop_flow_at(t, p, lst, idx))
        tab.screen.view.request_escape.connect(self._on_screen_escape)
        self._connect_tab_max_button(tab)
        self._sync_tab_hotkey_tooltips(tab)
        # 放大模式下新开的标签页也要按当前模式布置
        if self._screen_max_mode:
            tab.nodes.hide()
            tab.screen.btn_max.blockSignals(True)
            tab.screen.btn_max.setChecked(True)
            tab.screen.btn_max.blockSignals(False)

        self.tabs.addTab(tab, path.stem)
        self.tabs.setCurrentWidget(tab)

    def _close_tab(self, idx: int) -> None:
        t = self.tabs.widget(idx)
        if isinstance(t, FlowTab):
            self.flush_tab(t)
        self.tabs.removeTab(idx)

    def _on_path_moved(self, old_path: Path, new_path: Path) -> None:
        """文件树移动或重命名文件/文件夹后，同步更新已打开标签页的路径、标题与内存中的 call 引用。"""
        old_r = old_path.resolve()
        new_r = new_path.resolve()
        is_dir = new_r.is_dir()
        is_top_rename = (
            is_dir
            and self.ws is not None
            and old_path.parent.resolve() == self.ws.root.resolve()
            and new_path.parent.resolve() == self.ws.root.resolve()
            and old_path.name != new_path.name
        )
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if not isinstance(t, FlowTab):
                continue
            if is_top_rename and t.nodes.flow is not None:
                Workspace.rewrite_flow_asset_prefix(t.nodes.flow, old_path.name, new_path.name)
            tp = t.path.resolve()
            if tp == old_r:
                updated = new_r
            elif old_r in tp.parents:
                updated = new_r / tp.relative_to(old_r)
            else:
                updated = None
            if updated is not None:
                t.path = updated
                t.nodes.flow_path = updated
                t.screen.view.flow_path = updated
                self.tabs.setTabText(i, updated.stem)

            # 同步重写已打开标签页内存中的 call 引用，防止下次自动保存把磁盘改回旧路径
            if self.ws and t.nodes.flow is not None:
                rewritten = self.ws.rewrite_flow_refs(t.nodes.flow, old_r, new_r, is_dir=is_dir)
                if rewritten > 0:
                    t.nodes.reload()
                    t.history.reset(t.nodes.flow)
                    if t is self.current_tab:
                        self.props.show_node(t.nodes.selected_node())
                        self.history_changed.emit()

        if self.ws:
            self.log(f"已移动：{old_path.name} → {self.ws.rel(new_path)}")

    def _on_refactor_applied(self, hits: list) -> None:
        if not hits:
            return
        files = {h.file_rel for h in hits}
        self.log(f"已同步重构 {len(files)} 个文件中的 {len(hits)} 处引用")

    def _on_path_deleted(self, deleted_path: Path) -> None:
        """文件树删除文件或文件夹后，自动关闭指向它的孤儿标签页（不再写盘）。"""
        del_r = deleted_path.resolve()
        for i in range(self.tabs.count() - 1, -1, -1):
            t = self.tabs.widget(i)
            if not isinstance(t, FlowTab):
                continue
            tp = t.path.resolve()
            if tp == del_r or del_r in tp.parents:
                t._save_timer.stop()
                t._pending_save = False
                self.tabs.removeTab(i)
        self.log(f"已删除：{deleted_path.name}")

    def _on_tab_changed(self, _idx: int) -> None:
        if self.current_tab is not None:
            self.flush_tab(self.current_tab)
        t = self.tabs.currentWidget()
        self.current_tab = t if isinstance(t, FlowTab) else None
        if self.current_tab is not None:
            self.props.show_node(self.current_tab.nodes.selected_node())
        else:
            self.props.clear()
        self.history_changed.emit()

    # ---------------- 统一编辑管道 / 自动保存 / 撤销重做接口 ----------------
    def commit_edit(
        self,
        tab: Optional[FlowTab],
        *,
        coalesce_key: Optional[str] = None,
        rebuild_tree: bool = False,
        selected_id: Optional[str] = None,
    ) -> bool:
        """所有 .flow 编辑入口统一走这里：记录历史快照 + 刷新节点树 + 触发防抖自动保存。"""
        if tab is None or tab.nodes.flow is None:
            return False
        sel_id = selected_id
        if sel_id is None:
            cur = tab.nodes.selected_node()
            sel_id = cur.id if cur else None
        recorded = tab.history.record(
            tab.nodes.flow,
            selected_id=sel_id,
            coalesce_key=coalesce_key,
        )
        if not recorded:
            return False
        if rebuild_tree:
            tab.nodes.set_flow(tab.nodes.flow)
            if selected_id:
                tab.nodes.select_node(selected_id)
        self._sync_auto_rect(tab, tab.nodes.selected_node())
        self._sync_tab_marks(tab, tab.nodes.selected_node())
        self._schedule_save(tab)
        self.history_changed.emit()
        return True

    def _schedule_save(self, tab: FlowTab) -> None:
        """标记待落盘并重置防抖计时器。"""
        tab._pending_save = True
        tab._save_timer.start(self.AUTO_SAVE_DELAY_MS)

    def flush_tab(self, tab: Optional[FlowTab]) -> bool:
        """若该标签页有未落盘修改，立即原子写盘（成功静默，失败记录日志并弹窗）。"""
        if tab is None or not tab._pending_save:
            return True
        tab._save_timer.stop()
        if not self.ws or not tab.nodes.flow:
            tab._pending_save = False
            return False
        try:
            self.ws.write_flow(tab.path, tab.nodes.flow)
        except Exception as e:
            self.log(f"自动保存失败（{tab.path.name}）：{e!r}")
            QMessageBox.warning(self, "自动保存失败", f"{tab.path.name}\n\n{e!r}")
            return False
        tab._pending_save = False
        return True

    def flush_all(self) -> None:
        """把所有已打开标签页的待保存修改立即落盘。"""
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                self.flush_tab(t)

    def can_undo(self) -> bool:
        return bool(self.current_tab and self.current_tab.history.can_undo)

    def can_redo(self) -> bool:
        return bool(self.current_tab and self.current_tab.history.can_redo)

    def _apply_snapshot(self, tab: FlowTab, snap: HistorySnapshot) -> None:
        tab.nodes.set_flow(snap.flow)
        if snap.selected_id:
            tab.nodes.select_node(snap.selected_id)
        cur_nd = tab.nodes.selected_node()
        if tab is self.current_tab:
            self.props.show_node(cur_nd)
        self._sync_auto_rect(tab, cur_nd)
        self._sync_tab_marks(tab, cur_nd)
        self._schedule_save(tab)
        self.history_changed.emit()

    def undo_current(self) -> bool:
        """撤销当前标签页上一步修改（供后续快捷键/菜单绑定）。"""
        tab = self.current_tab
        if tab is None:
            return False
        snap = tab.history.undo()
        if snap is None:
            return False
        self._apply_snapshot(tab, snap)
        return True

    def redo_current(self) -> bool:
        """重做当前标签页下一步修改（供后续快捷键/菜单绑定）。"""
        tab = self.current_tab
        if tab is None:
            return False
        snap = tab.history.redo()
        if snap is None:
            return False
        self._apply_snapshot(tab, snap)
        return True

    def _on_editor_font_size_changed(self, size: int) -> None:
        size = max(9, min(26, int(size)))
        self._editor_font_size = size
        if self._persist_ui_layout:
            self.store.set_editor_font_size(size)
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                t.nodes.set_font_size(size, emit=False)

    def ui_font_size(self) -> int:
        return self._ui_font_size

    def set_ui_font_size(self, size: int, *, persist: bool = True) -> None:
        """调节整个窗口的界面字号与栏高，不改变编辑区 NodeList 的独立字号。"""
        clamped = max(9, min(22, int(size)))
        self._ui_font_size = clamped

        # 全局基础字号（应用到主窗口、文件树、标签栏、属性面板、输出面板、悬浮框）
        f = self.font()
        f.setPixelSize(clamped)
        self.setFont(f)
        if hasattr(self, "_window_popover"):
            self._window_popover.setFont(f)

        # 顶栏与左栏工作区栏按字号等比缩放
        top_h = max(34, int(clamped * 3.25))
        btn_h = max(24, int(clamped * 2.25))
        ws_h = max(28, int(clamped * 2.65))
        self.top_bar.setFixedHeight(top_h)
        self.top_bar.setStyleSheet(f"""
            QFrame#TopBar {{
                background: #f6f7f9;
                border-bottom: 1px solid #e1e4e8;
            }}
            QPushButton#WindowPill {{
                background: #ffffff;
                border: 1px solid #d0d7de;
                border-radius: 6px;
                padding: 3px 10px;
                color: #24292f;
                font-size: {clamped}px;
                text-align: left;
            }}
            QPushButton#WindowPill:hover {{
                background: #eef2f7;
                border-color: #9fb3c8;
            }}
            QPushButton#TopIconBtn {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 5px;
                color: #374151;
                font-size: {clamped + 1}px;
            }}
            QPushButton#TopIconBtn:hover:enabled {{
                background: #e5e9f0;
                border-color: #d0d7de;
            }}
            QPushButton#TopIconBtn:disabled {{
                color: #b0b7c3;
            }}
            QPushButton#RunBtn {{
                background: #2563eb;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 3px 12px;
                font-size: {clamped}px;
                font-weight: 600;
            }}
            QPushButton#RunBtn:hover:enabled {{
                background: #1d4ed8;
            }}
            QPushButton#RunBtn:disabled {{
                background: #93c5fd;
            }}
            QPushButton#StopBtn {{
                background: #ffffff;
                color: #dc2626;
                border: 1px solid #fca5a5;
                border-radius: 6px;
                padding: 3px 10px;
                font-size: {clamped}px;
            }}
            QPushButton#StopBtn:hover:enabled {{
                background: #fef2f2;
                border-color: #ef4444;
            }}
            QPushButton#StopBtn:disabled {{
                color: #9ca3af;
                border-color: #e5e7eb;
                background: #f9fafb;
            }}
        """)
        for b in (self.b_undo, self.b_redo, self.b_hotkeys):
            b.setFixedSize(btn_h, btn_h)
        self.b_run.setFixedHeight(btn_h)
        self.b_stop.setFixedHeight(btn_h)

        self._ws_bar.setFixedHeight(ws_h)
        self._ws_bar.setStyleSheet(f"""
            QFrame#WorkspaceBar {{
                background: #f6f7f9;
                border: 1px solid #e1e4e8;
                border-radius: 6px;
            }}
            QPushButton#OpenWsBtn {{
                background: #ffffff;
                border: 1px solid #d0d7de;
                border-radius: 4px;
                padding: 2px 7px;
                color: #24292f;
                font-size: {clamped}px;
            }}
            QPushButton#OpenWsBtn:hover {{
                background: #eef2f7;
                border-color: #9fb3c8;
            }}
            QPushButton#WsNameBtn {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 4px;
                padding: 2px 6px;
                color: #1f2328;
                font-size: {clamped}px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton#WsNameBtn:hover {{
                background: #e5e9f0;
            }}
        """)

        # 文件树、标签栏、属性面板、输出面板同步新字号
        self.tree.set_font_size(clamped)
        self.tabs.tabBar().setFont(f)
        self.props.set_font_size(clamped)
        self.output.setFont(f)
        for i in range(self.output.tabs.count()):
            ot = self.output.tabs.widget(i)
            if isinstance(ot, OutputTab):
                ot.set_font_size(clamped)

        # 严格保持所有编辑区 NodeList 的独立字号不变
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                t.nodes.set_font_size(self._editor_font_size, emit=False)

        if persist and self._persist_ui_layout:
            self.store.set_ui_font_size(clamped)

    def zoom_ui(self, delta: int) -> None:
        prev = self._ui_font_size
        self.set_ui_font_size(prev + delta, persist=True)
        if self._ui_font_size != prev:
            self.log(f"界面字号：{self._ui_font_size}px（Alt+Shift+0 还原）")

    def reset_ui_zoom(self) -> None:
        self.set_ui_font_size(12, persist=True)
        self.log("界面字号已还原为默认 12px")

    def _on_nodes_changed(self, tab: Optional[FlowTab] = None) -> None:
        t = tab or self.current_tab
        self.commit_edit(t)
        if t is not None and t is self.current_tab:
            self.props.sync_note(t.nodes.selected_node())

    def _active_condition(self, node: Optional[Node], create: bool = False):
        """取出节点当前对应的 Condition（if -> cond，check -> 当前选中情况的 cond，loop until -> until）。"""
        if node is None:
            return None
        from ..model.nodes import Condition

        if node.type == N_IF:
            ei = int(getattr(node, "_ap2_cur_elif", -1) if getattr(node, "_ap2_cur_elif", None) is not None else -1)
            if 0 <= ei < len(node.elifs):
                br = node.elifs[ei]
                if create and (br.cond is None or not isinstance(br.cond, Condition)):
                    br.cond = Condition(items=[], expr="")
                return br.cond
            if create and (node.cond is None or not isinstance(node.cond, Condition)):
                node.cond = Condition(items=[], expr="")
            return node.cond
        if node.type == N_CHECK:
            if create or node.cases:
                cases = node.ensure_check_cases()
                ci = max(0, min(int(getattr(node, "_ap2_cur_case", 0) or 0), len(cases) - 1))
                if cases[ci].cond is None or not isinstance(cases[ci].cond, Condition):
                    cases[ci].cond = Condition(items=[], expr="")
                    if ci == 0:
                        node.cond = cases[0].cond
                return cases[ci].cond
            return node.cond
        if node.type == N_LOOP and node.loop_mode == L_UNTIL:
            if create and (node.until is None or not isinstance(node.until, Condition)):
                node.until = Condition(items=[], expr="")
            return node.until
        return None

    def _sync_auto_rect(self, tab: FlowTab, node) -> None:
        """按选中节点类型决定画面区左键是「点选」还是「框选」。

        动作/调用类 -> 点选（写坐标）
        如果/检测/读数字/循环直到条件 -> 框选（写条件项或 OCR 区域）
        """
        if node is None:
            tab.screen.view.auto_rect = False
            return
        tab.screen.view.auto_rect = (
            node.type in (N_IF, N_CHECK, N_READ)
            or (node.type == N_LOOP and node.loop_mode == L_UNTIL)
        )
        tab.screen.view.refresh_cursor()

    def _sync_current_marks(self) -> None:
        if self.current_tab is not None:
            self._sync_tab_marks(self.current_tab, self.current_tab.nodes.selected_node())

    def _sync_tab_marks(self, tab: FlowTab, node: Optional[Node]) -> None:
        """在画面区叠加当前选中节点的视觉标注（颜色采样点/模板搜索区/点击点/OCR区）。"""
        view = tab.screen.view
        if node is None:
            view.set_marks()
            return
        if node.type == N_ACTION and node.action == A_RANDOM_CLICK and node.points:
            view.set_marks(points=[tuple(p) for p in node.points if len(p) >= 2])
            return
        if node.type == N_ACTION and node.point:
            view.set_marks(points=[tuple(node.point)])
            return
        if node.type == N_READ and node.region:
            view.set_marks(rect=tuple(node.region))
            return
        cond = self._active_condition(node)
        if cond is not None and cond.items:
            cur_name = getattr(node, "_ap2_cur_item", "") or ""
            item = cond.item(cur_name) if cur_name else None
            if item is None:
                item = cond.items[0]
            if item.kind == C_COLOR and item.samples:
                view.set_marks(color_samples=[(s.x, s.y, s.rgb) for s in item.samples])
                return
            if item.kind == C_TEMPLATE and (item.search or item.template_rect):
                view.set_marks(
                    rect=tuple(item.search) if item.search else None,
                    rect_dashed=True,
                    template_rect=tuple(item.template_rect) if item.template_rect else None,
                )
                return
        view.set_marks()

    def _get_var_scan_context(self) -> tuple[object, tuple[object, ...]]:
        """提供 (当前标签页 FlowFile, 所有已打开标签页 FlowFile 元组) 供属性面板候选变量扫描。"""
        cur = self.current_tab.nodes.flow if self.current_tab is not None else None
        opened = []
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab) and t.nodes.flow is not None:
                opened.append(t.nodes.flow)
        return cur, tuple(opened)

    def _on_props_changed(self) -> None:
        t = self.current_tab
        self.commit_edit(
            t,
            coalesce_key=self.props.last_coalesce_key,
            rebuild_tree=True,
        )

    def _grab_current_frame(self) -> None:
        if self.current_tab is not None:
            self._grab_frame(self.current_tab)

    # ---------------- 热键管理 ----------------
    def _init_hotkeys(self) -> None:
        self.hotkeys = HotkeyManager(self)
        self.hotkeys.register(
            HotkeySpec("undo", "撤销", ("Ctrl+Z",), input_aware=True),
            self.undo_current,
        )
        self.hotkeys.register(
            HotkeySpec("redo", "重做", ("Ctrl+Y", "Ctrl+Shift+Z"), input_aware=True),
            self.redo_current,
        )
        self.hotkeys.register(
            HotkeySpec("run", "运行", ("F5",)),
            self._run,
        )
        self.hotkeys.register(
            HotkeySpec("stop", "停止", ("Shift+F5",)),
            self._stop,
        )
        self.hotkeys.register(
            HotkeySpec("grab_frame", "抓取当前画面", ("F6",)),
            self._grab_current_frame,
        )
        self.hotkeys.register(
            HotkeySpec("toggle_max", "放大画面", ("F11",)),
            self.toggle_screen_max,
        )
        self.hotkeys.register(
            HotkeySpec("ui_zoom_in", "放大界面", ("Alt+Shift++", "Alt+Shift+=")),
            lambda: self.zoom_ui(1),
        )
        self.hotkeys.register(
            HotkeySpec("ui_zoom_out", "缩小界面", ("Alt+Shift+-", "Alt+Shift+_")),
            lambda: self.zoom_ui(-1),
        )
        self.hotkeys.register(
            HotkeySpec("ui_zoom_reset", "还原界面大小", ("Alt+Shift+0", "Alt+Shift+)")),
            self.reset_ui_zoom,
        )
        self.hotkeys.bindings_changed.connect(self._sync_hotkey_tooltips)
        self._sync_hotkey_tooltips()

    def _open_hotkey_dialog(self) -> None:
        dlg = HotkeyDialog(self.hotkeys, self)
        dlg.exec()

    def _sync_history_buttons(self) -> None:
        self.b_undo.setEnabled(self.can_undo())
        self.b_redo.setEnabled(self.can_redo())

    def _sync_tab_hotkey_tooltips(self, tab: FlowTab) -> None:
        if not hasattr(self, "hotkeys"):
            return
        tab.screen.btn_grab.setToolTip(
            f"抓取当前画面（{self.hotkeys.display_text('grab_frame')}）"
        )
        tab.screen.btn_max.setToolTip(
            f"放大画面（{self.hotkeys.display_text('toggle_max')} / Esc 退出）"
        )

    def _sync_hotkey_tooltips(self) -> None:
        self.b_undo.setToolTip(f"撤销（{self.hotkeys.display_text('undo')}）")
        self.b_redo.setToolTip(f"重做（{self.hotkeys.display_text('redo')}）")
        self.b_run.setToolTip(f"运行（{self.hotkeys.display_text('run')}）")
        self.b_stop.setToolTip(f"停止（{self.hotkeys.display_text('stop')}）")
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                self._sync_tab_hotkey_tooltips(t)

    # ---------------- 画面 ----------------
    def _grab_frame(self, tab: FlowTab) -> None:
        from ..core.capture import Grabber
        from ..core.winenv.window import focus_window

        profile = self.profile_bar.current()
        origin = None
        origin_desc = "屏幕左上角"
        if not is_screen_mode(profile.title):
            try:
                win = resolve_window(profile.title, None)
                focus_window(win.hwnd)
                origin = get_frame_pos(win.hwnd)
                origin_desc = f"窗口左上角 {origin}"
                if profile.size[0] and win.size != profile.size:
                    self.log(
                        f"提示：客户区 {win.size[0]}x{win.size[1]}，"
                        f"与设定 {profile.size[0]}x{profile.size[1]} 不同"
                    )
            except WindowError as e:
                self.log(f"未找到窗口（暂用屏幕左上角原点）：{e}")

        g = Grabber()
        try:
            frame = g.grab(origin=origin)
        finally:
            g.close()
        tab.screen.view.set_frame(frame)
        self.props.refresh_frame_preview()
        self.log(f"抓取全屏 {frame.width}x{frame.height}（原点 = {origin_desc}）")

    def _confirm_screen_change(self, title: str, message: str) -> bool:
        """在画面区覆盖已有图片/点选/搜索区域前弹窗确认。"""
        ans = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        return ans == QMessageBox.Yes

    def _on_point(self, tab: FlowTab, x: int, y: int) -> None:
        n = tab.nodes.selected_node()
        if n is None:
            self.log(f"点选 ({x},{y})，但没有选中节点")
            return
        if n.type != N_ACTION:
            self.log(f"点选 ({x},{y})：当前节点类型不支持点选坐标")
            return
        if n.action == A_RANDOM_CLICK:
            n.points.append([x, y])
            self.commit_edit(tab, rebuild_tree=True, selected_id=n.id)
            self.props.show_node(n)
            self._sync_tab_marks(tab, n)
            self.log(f"已添加随机点击位置 #{len(n.points)}：({x},{y})")
            return
        if n.point is not None and list(n.point) != [x, y]:
            if not self._confirm_screen_change(
                "确认更改位置",
                f"当前位置：{tuple(n.point)}\n新位置：({x}, {y})\n\n确定要更改吗？",
            ):
                self.log("已取消更改位置")
                return
        n.point = [x, y]
        self.commit_edit(tab, rebuild_tree=True, selected_id=n.id)
        self.props.show_node(n)
        self.log(f"已设位置 {n.type} ({x},{y})")

    # ---------------- 框选 / 点选：写入指定的「项」 ----------------
    def _pick_rect_for(self, n: Node, item_name: str) -> None:
        """属性面板点了「框选 → 写入 项N」：记下目标项，切到框选模式。"""
        self._rect_target = (id(n), item_name, "item")
        if self.current_tab:
            self.current_tab.screen.view.set_drag_style("#f59e0b", dashed=False)
            self.current_tab.screen.set_mode_silent("rect")
        cond = self._active_condition(n)
        label = cond.item(item_name).name if (cond and cond.item(item_name)) else item_name
        self.log(f"切到框选：结果将写入 {label}")

    def _pick_search_for(self, n: Node, item_name: str) -> None:
        """属性面板点了「在画面上框选搜索范围」：仅更新该项的搜索区域，不替换模板图。"""
        self._rect_target = (id(n), item_name, "search")
        if self.current_tab:
            self.current_tab.screen.view.set_drag_style("#06b6d4", dashed=True)
            self.current_tab.screen.set_mode_silent("rect")
        cond = self._active_condition(n)
        label = cond.item(item_name).name if (cond and cond.item(item_name)) else item_name
        self.log(f"切到框选搜索范围：在画面上拖框以设置 {label} 的搜索区域")

    def _take_rect_target(self, n: Node) -> tuple[str, str]:
        """取出并清空待写入的 (项名, 用途)。"""
        tgt = getattr(self, "_rect_target", None)
        self._rect_target = None
        if tgt and tgt[0] == id(n):
            purpose = tgt[2] if len(tgt) >= 3 else "item"
            return tgt[1], purpose
        return "", "item"

    def _on_rect(self, tab: FlowTab, x: int, y: int, w: int, h: int) -> None:
        n = tab.nodes.selected_node()
        if n is None:
            self.log(f"框选 ({x},{y},{w},{h})，但没有选中节点")
            return

        # 读节点：区域直接写入
        if n.type == N_READ:
            if n.region is not None and list(n.region) != [x, y, w, h]:
                if not self._confirm_screen_change(
                    "确认更改 OCR 区域",
                    f"当前区域：{tuple(n.region)}\n新区域：({x}, {y}, {w}, {h})\n\n确定要更改吗？",
                ):
                    self.log("已取消更改 OCR 区域")
                    return
            n.region = [x, y, w, h]
            self.log(f"已设 OCR 区域 {n.region}")
            self._after_rect(tab, n)
            return

        cond = self._active_condition(n, create=True)
        if cond is None:
            self.log(f"框选 ({x},{y},{w},{h})：当前节点类型不支持框选")
            return

        # 目标项：优先用面板指定的，否则用当前选中项/第一项（默认看图片）
        name, purpose = self._take_rect_target(n)
        if not name:
            name = getattr(n, "_ap2_cur_item", "") or ""
        item = cond.item(name) if name else None
        if item is None:
            item = cond.items[0] if cond.items else cond.add_item(C_TEMPLATE)
            name = item.name

        # 仅框选搜索范围：不替换模板图，只改 search
        if purpose == "search":
            tab.screen.set_mode_silent("auto")
            new_search = [x, y, max(1, w), max(1, h)]
            if item.search is not None and list(item.search) != new_search:
                if not self._confirm_screen_change(
                    "确认更改搜索范围",
                    f"当前搜索范围：{tuple(item.search)}\n新搜索范围：{tuple(new_search)}\n\n确定要更改吗？",
                ):
                    self.log("已取消更改搜索范围")
                    return
            item.search = new_search
            item._saved_search = list(new_search)
            self.log(f"已设搜索范围：{item.name} → {tuple(new_search)}")
            self._after_rect(tab, n)
            return

        # 该项还没定类型（例如原为比较变量）时，默认切到看图片
        if item.kind not in (C_COLOR, C_TEMPLATE):
            item.kind = C_TEMPLATE

        if item.kind == C_TEMPLATE:
            if item.template:
                if not self._confirm_screen_change(
                    "确认更改模板图片",
                    f"{item.name} 已有模板图片：{item.template}\n"
                    f"新框选区域：({x}, {y}, {w}, {h})\n\n确定替换为新截取的模板图片吗？",
                ):
                    self.log("已取消更改模板图片")
                    return
            if not self._save_rect_as_template(tab, n, item, x, y, w, h):
                return
            desc = f"{item.name} = 看图片（模板）"
        else:
            from ..model.nodes import Sample

            if item.samples:
                if not self._confirm_screen_change(
                    "确认更改颜色采样点",
                    f"{item.name} 已有 {len(item.samples)} 个颜色采样点。\n"
                    f"新框选区域：({x}, {y}, {w}, {h})\n\n确定替换吗？",
                ):
                    self.log("已取消更改颜色采样点")
                    return
            pts = [(x, y), (x + w - 1, y), (x, y + h - 1),
                   (x + w - 1, y + h - 1), (x + w // 2, y + h // 2)]
            frame = tab.screen.view._frame
            samples = []
            for (lx, ly) in pts:
                if frame and frame.contains(lx, ly):
                    px, py = frame.to_pixel(lx, ly)
                    b, g, r = (int(v) for v in frame.image[py, px])
                    samples.append(Sample(lx, ly, (r, g, b)))
            item.samples = samples
            desc = f"{item.name} = 看颜色（{len(samples)} 点）"

        cond.expr = cond.expr  # 保持不变：绝不改写表达式
        self.log(f"已写入 {desc}；表达式：{cond.effective_expr()}")
        self._after_rect(tab, n)

    def _after_rect(self, tab: FlowTab, n) -> None:
        self.commit_edit(tab, rebuild_tree=True, selected_id=n.id)
        self.props.show_node(n)

    def _save_rect_as_template(self, tab: FlowTab, n, item, x: int, y: int,
                               w: int, h: int) -> bool:
        """把框选区域裁下来存成模板图，写入**该项**（不动其它项与表达式）。"""
        import cv2

        frame = tab.screen.view._frame
        if frame is None:
            self.log("还没有画面，无法生成模板")
            return False
        if not self.ws:
            self.log("没有工作区，无法保存模板")
            return False

        px, py = frame.to_pixel(x, y)
        x0 = max(0, px)
        y0 = max(0, py)
        x1 = min(frame.width, px + w)
        y1 = min(frame.height, py + h)
        if x1 - x0 < 2 or y1 - y0 < 2:
            self.log("框选区域太小或超出画面，未生成模板")
            return False

        crop = frame.image[y0:y1, x0:x1]
        self.ws.ensure()
        group = self.ws.project_group_for(tab.path)
        fname = f"{new_id()}.png"
        asset_name = f"{group}/{fname}" if group else fname
        dest = self.ws.asset_path(asset_name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            ok, buf = cv2.imencode(".png", crop)
            if ok:
                dest.write_bytes(buf.tobytes())
        except Exception as e:
            self.log(f"写模板失败：{e!r}")
            return False
        if not ok or not dest.exists():
            self.log(f"写模板失败：{dest} 未生成")
            return False

        pad = 20
        sx_px = max(0, x0 - pad)
        sy_px = max(0, y0 - pad)
        sw = min(frame.width - sx_px, (x1 - x0) + pad * 2)
        sh = min(frame.height - sy_px, (y1 - y0) + pad * 2)
        sx, sy = frame.from_pixel(sx_px, sy_px)

        item.template = asset_name
        item.template_rect = [x, y, x1 - x0, y1 - y0]
        item.search = [sx, sy, sw, sh]
        self.tree.reload()
        self.log(
            f"已设图片条件：{item.name} 模板 {asset_name}（{x1 - x0}x{y1 - y0}），"
            f"搜索区 {sw}x{sh}，阈值 {item.threshold}"
        )
        return True

    def _on_drop_image(self, tab: FlowTab, path: str) -> None:
        """拖入图片 → 复制进 assets/ → 设为选中「如果」或「检测」节点的模板。"""
        if not self.ws:
            return
        n = tab.nodes.selected_node()
        cond = self._active_condition(n, create=True)
        if n is None or cond is None:
            QMessageBox.information(
                self, "拖入图片",
                "请先选中一个「如果」、「检测」或「循环直到条件」节点，再把图片拖进画面区；\n"
                "图片会被复制到 assets/ 并设为该节点的模板。",
            )
            return
        item_name = getattr(n, "_ap2_cur_item", "") or ""
        item = cond.item(item_name) if item_name else None
        if item is None:
            item = cond.items[0] if cond.items else cond.add_item(C_TEMPLATE)
        if item.template:
            if not self._confirm_screen_change(
                "确认更改模板图片",
                f"{item.name} 已有模板图片：{item.template}\n"
                f"新图片：{Path(path).name}\n\n确定替换吗？",
            ):
                self.log("已取消替换模板图片")
                return
        try:
            name = self.ws.import_asset(Path(path), flow_path=tab.path)
        except Exception as e:
            QMessageBox.warning(self, "导入失败", repr(e))
            return

        item.kind = C_TEMPLATE
        item.template = name
        item.search = None
        self.tree.reload()
        self.commit_edit(tab, rebuild_tree=True, selected_id=n.id)
        self.props.show_node(n)
        self.log(f"模板已导入 assets/{name} → {item.name}")

    def _on_drop_flow_at(
        self, tab: FlowTab, path_str: str, target_list: list[Node], index: int
    ) -> None:
        self._insert_dropped_flow(tab, path_str, target_list, index)

    def _on_drop_flow_end(self, tab: FlowTab, path_str: str) -> None:
        if tab.nodes.flow is None:
            return
        self._insert_dropped_flow(tab, path_str, tab.nodes.flow.nodes, len(tab.nodes.flow.nodes))

    def _insert_dropped_flow(
        self, tab: FlowTab, path_str: str, target_list: list[Node], index: int
    ) -> None:
        if not self.ws or tab.nodes.flow is None:
            return
        ref = self.ws.normalize_ref(self.ws.rel(Path(path_str)))
        node = Node(type=N_CALL, ref=ref, on_fail="return_false", fail_on_false=True)
        tab.nodes.insert_node_at(node, target_list, index)
        self.log(f"已引用流：{ref}")

    def _pick_point(self, n: Node) -> None:
        self.log("在下方画面区点选位置")

    def _pick_rect(self, n: Node) -> None:
        if self.current_tab:
            self.current_tab.screen.set_mode_silent("rect")
        self.log("切到框选：在画面区拖一个框")

    def _browse_ref(self, n: Node) -> None:
        if not self.ws:
            return
        p, _ = QFileDialog.getOpenFileName(
            self, "选择被调用的 .flow", str(self.ws.root), f"Flow (*{FLOW_EXT})"
        )
        if not p:
            return
        n.ref = self.ws.normalize_ref(self.ws.rel(Path(p)))
        self.commit_edit(self.current_tab, rebuild_tree=True, selected_id=n.id)
        self.props.show_node(n)
        self.log(f"引用设为 {n.ref}")

    # ---------------- 运行 ----------------
    # ---------------- 窗口操作 ----------------
    def _current_snapshot(self, title: str):
        """按标题取当前窗口快照。找不到返回 None。"""
        from ..core.winenv.window import find_window, snapshot

        hwnd = find_window(title) if title else None
        if not hwnd:
            return None
        return snapshot(hwnd)

    def _profile_from_snapshot(self, snap, title: str):
        """把窗口快照转成 WindowProfile。"""
        from .settings import WindowProfile

        fw, fh = snap.frame_size
        cw, ch = snap.client_size
        cx, cy = snap.client_pos
        fx, fy = snap.frame_pos
        return WindowProfile(
            title=title, width=cw, height=ch,
            client_x=cx, client_y=cy,
            frame_x=fx, frame_y=fy, frame_w=fw, frame_h=fh,
            has_frame=True,
        )

    def _save_window(self) -> None:
        """保存当前窗口的长宽到尺寸框，并在后台保存位置信息（界面不显示位置）。"""
        title = self.profile_bar.title()
        if is_screen_mode(title):
            QMessageBox.warning(self, "保存窗口失败", "窗口名为 None（全屏模式），请先填写具体窗口标题")
            return

        snap = self._current_snapshot(title)
        if snap is None:
            QMessageBox.warning(self, "保存窗口失败",
                                f"找不到标题包含 {title!r} 的窗口")
            return

        prof = self._profile_from_snapshot(snap, title)
        self.profile_bar.load_profile(prof)
        self.profile_bar.remember(prof)
        self.store.set_last_profile(prof)
        self.log(f"已保存窗口尺寸：{prof.width}×{prof.height}（位置信息已保存到后台）")

    def _test_window(self) -> None:
        """移动窗口：按长宽数据与后台保存的位置修改窗口大小和坐标。"""
        from ..core.winenv.window import fit_client_size, move_frame_to

        prof = self.profile_bar.current()
        if is_screen_mode(prof.title):
            QMessageBox.warning(self, "移动窗口失败", "窗口名为 None（全屏模式），无需移动窗口")
            return
        if not (prof.width and prof.height):
            QMessageBox.warning(self, "移动窗口失败", "请先填写客户区尺寸")
            return

        snap = self._current_snapshot(prof.title)
        if snap is None:
            self.log(f"移动窗口失败：找不到标题包含 {prof.title!r} 的可见窗口")
            QMessageBox.warning(self, "移动窗口失败",
                                f"找不到标题包含 {prof.title!r} 的可见窗口")
            return

        cw, ch = snap.client_size
        want = prof.size
        size_ok = (cw, ch) == want
        pos_ok = (not prof.has_frame) or (snap.frame_pos == prof.frame_pos)

        # ---- 尺寸与保存过的位置都已匹配：通过 ----
        if size_ok and pos_ok:
            self.log(f"窗口已在目标位置与尺寸：客户区 {cw}×{ch}")
            QMessageBox.information(
                self, "移动窗口通过",
                f"{snap.title}\n客户区 {cw}x{ch}",
            )
            return

        # ---- 不匹配：按长宽数据 + 后台保存的位置移动并调整窗口 ----
        self.log(f"按配置移动并调整窗口：目标客户区 {want[0]}×{want[1]}…")
        try:
            if prof.has_frame:
                move_frame_to(snap.hwnd, prof.frame_x, prof.frame_y)
            box = fit_client_size(snap.hwnd, want[0], want[1])
        except Exception as e:
            QMessageBox.warning(self, "移动窗口失败", f"{e!r}")
            return

        got = (box.width, box.height)
        if got != want:
            self.log(f"窗口只改到 {got[0]}×{got[1]}（目标 {want[0]}×{want[1]}）")
            QMessageBox.warning(
                self, "窗口修改不到位",
                f"数据框要求 {want[0]}×{want[1]}\n"
                f"窗口实际   {got[0]}×{got[1]}\n\n"
                f"该窗口可能有最小尺寸限制或被系统固定，请手动调整。",
            )
            return

        self.log(f"窗口已移动并调整为：客户区 {want[0]}×{want[1]}")
        QMessageBox.information(
            self, "移动窗口通过",
            f"已将窗口调整为客户区 {want[0]}x{want[1]}",
        )

    _move_window = _test_window

    def _detect_client_size(self, title: str) -> Optional[tuple[int, int]]:
        """只量客户区尺寸，不校验。找不到窗口返回 None。"""
        try:
            win = resolve_window(title, None)
        except WindowError:
            return None
        return win.size

    def _run(self) -> None:
        t = self.current_tab
        if not t or not self.ws:
            QMessageBox.information(self, "提示", "先打开一个流")
            return
        if self.engine and self.engine.is_running():
            return
        # 运行前立即把所有已打开标签页的待保存修改落盘（含子流）
        self.flush_all()

        profile = self.profile_bar.current()
        self.profile_bar.remember()
        self.store.set_last_profile(profile)

        self.b_run.setEnabled(False)
        self.b_stop.setEnabled(True)
        self._active_run_tab = self.output.open_run_tab(t.path.stem)
        self.output.append_run(self._active_run_tab, f"▶ 开始运行：{self.ws.rel(t.path)}", is_detail=False)
        self.engine = Engine(self.ws, hook=lambda ev: self.engine_event.emit(ev))
        self.engine.start(t.path, profile.title, profile.size)

    def _stop(self) -> None:
        if self.engine:
            self.engine.stop()
            if self._active_run_tab is not None:
                self.output.append_run(self._active_run_tab, "已请求停止…", is_detail=False)
            else:
                self.log("已请求停止…")

    def _on_engine_event(self, ev: Event) -> None:
        indent = "  " * max(0, ev.depth)
        run_tab = self._active_run_tab
        if ev.kind == "print":
            if run_tab is not None:
                self.output.append_run(run_tab, ev.text, is_detail=False)
            else:
                self.log(ev.text)
        elif ev.kind == "node":
            if run_tab is not None:
                self.output.append_run(run_tab, f"{indent}▶ {ev.text}", is_detail=True)
        elif ev.kind == "matched":
            if run_tab is not None:
                self.output.append_run(run_tab, f"{indent}   {ev.text}  score={ev.score}", is_detail=True)
        elif ev.kind == "log":
            if run_tab is not None:
                self.output.append_run(run_tab, f"{indent}{ev.text}", is_detail=True)
        else:
            if run_tab is not None:
                self.output.append_run(run_tab, ev.text, is_detail=False)
            else:
                self.log(ev.text)
            if ev.kind in ("done", "stopped", "error"):
                self.b_run.setEnabled(True)
                self.b_stop.setEnabled(False)

    def changeEvent(self, ev) -> None:
        if ev.type() == QEvent.WindowDeactivate:
            self.flush_all()
        super().changeEvent(ev)

    def closeEvent(self, ev) -> None:
        self.flush_all()
        if self._persist_ui_layout:
            self.save_ui_layout()
        if hasattr(self, "hotkeys"):
            self.hotkeys.dispose()
        if self.engine and self.engine.is_running():
            self.engine.stop()
        super().closeEvent(ev)

    # ---------------- 放大画面模式 ----------------
    def _wire_screen_max_buttons(self) -> None:
        """给每个已打开/将打开的标签页的“放大画面”按钮接上开关。"""
        # 已存在的标签页
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                self._connect_tab_max_button(t)

    def _connect_tab_max_button(self, tab: FlowTab) -> None:
        btn = tab.screen.btn_max
        if getattr(btn, "_ap2_wired", False):
            return
        btn._ap2_wired = True
        btn.toggled.connect(self._on_max_toggled)

    def _on_max_toggled(self, on: bool) -> None:
        # 多标签时，按钮状态以当前标签为准
        tab = self.current_tab
        if tab is None:
            return
        if tab.screen.btn_max.isChecked() != on:
            tab.screen.btn_max.blockSignals(True)
            tab.screen.btn_max.setChecked(on)
            tab.screen.btn_max.blockSignals(False)
        self.set_screen_max_mode(on)

    def set_screen_max_mode(self, on: bool) -> None:
        """进入/退出“画面区占满窗口”。重复调用是安全的。"""
        if on == self._screen_max_mode:
            self._sync_max_buttons(on)
            return

        if on:
            # 记下当前布局
            self._saved_split_sizes = list(self.hsplit.sizes())
            self._saved_log_visible = self.output.isVisible()
            if self._saved_log_visible:
                cur_vs = list(self.main_vsplit.sizes())
                self._saved_main_vsplit_sizes = (
                    cur_vs if (len(cur_vs) == 2 and cur_vs[0] > 0 and cur_vs[1] > 0)
                    else list(self._last_main_vsplit_sizes)
                )
            else:
                self._saved_main_vsplit_sizes = list(self._last_main_vsplit_sizes)
            self._saved_tab_vsplit = {}
            for i in range(self.tabs.count()):
                t = self.tabs.widget(i)
                if isinstance(t, FlowTab):
                    self._saved_tab_vsplit[id(t)] = list(t.vsplit.sizes())

            self.left_pane.hide()
            self.props.hide()
            self.output.hide()
            self._output_bar.hide()
            t = self.current_tab
            if t is not None:
                t.nodes.hide()
            self._screen_max_mode = True
            self._sync_max_buttons(True)

            # 放大状态下左键直接拖动画面；退出时恢复原模式
            self._saved_screen_mode = None
            if t is not None:
                self._saved_screen_mode = t.screen.view.mode
                t.screen.set_mode_silent("pan")

            self.log("进入放大画面模式：左键拖动、滚轮缩放（F11 / Esc 退出）")
            # 布局稳定后再适应窗口
            QTimer.singleShot(0, self._fit_current_screen)
        else:
            self.left_pane.show()
            self.props.show()
            if self._saved_log_visible:
                self.output.show()
                self._output_bar.hide()
            else:
                self._output_bar.show()
            t = self.current_tab
            if t is not None:
                t.nodes.show()
                saved_mode = getattr(self, "_saved_screen_mode", None)
                t.screen.set_mode_silent(saved_mode or "auto")

            if self._saved_split_sizes:
                self.hsplit.setSizes(self._saved_split_sizes)
            if self._saved_log_visible and self._saved_main_vsplit_sizes:
                self.main_vsplit.setSizes(self._saved_main_vsplit_sizes)
            saved_v = getattr(self, "_saved_tab_vsplit", {})
            for i in range(self.tabs.count()):
                tt = self.tabs.widget(i)
                if isinstance(tt, FlowTab) and id(tt) in saved_v:
                    tt.vsplit.setSizes(saved_v[id(tt)])

            self._screen_max_mode = False
            self._sync_max_buttons(False)
            self.log("已退出放大画面模式")
            t = self.current_tab
            if t is not None:
                t.screen.view.update()

    def _sync_max_buttons(self, on: bool) -> None:
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if isinstance(t, FlowTab):
                btn = t.screen.btn_max
                btn.blockSignals(True)
                btn.setChecked(on)
                btn.blockSignals(False)

    def _fit_current_screen(self) -> None:
        t = self.current_tab
        if t is not None:
            t.screen.view.fit_to_window()

    def toggle_screen_max(self) -> None:
        self.set_screen_max_mode(not self._screen_max_mode)

    def _on_screen_escape(self) -> None:
        if self._screen_max_mode:
            self.set_screen_max_mode(False)

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Escape and self._screen_max_mode:
            self.set_screen_max_mode(False)
            ev.accept()
            return
        super().keyPressEvent(ev)
