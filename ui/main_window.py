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
from .file_tree import FileTree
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
        self.setWindowTitle("AutoProject")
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

        self._build_ui()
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

        # 顶栏（两行，避免单行控件总宽撑大窗口）
        top = QVBoxLayout()
        top.setSpacing(4)

        # ---- 第一行：工作区 ----
        row1 = QHBoxLayout()
        self.cb_ws = QComboBox()
        self.cb_ws.setEditable(True)
        self.cb_ws.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb_ws.setMinimumContentsLength(8)
        self.cb_ws.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.cb_ws.lineEdit().setPlaceholderText("工作区文件夹路径")
        self.cb_ws.activated.connect(self._on_ws_combo_activated)
        b_open = QPushButton("打开工作区")
        b_open.clicked.connect(self._open_workspace)
        b_ws_hist = QPushButton("▾")
        b_ws_hist.setFixedWidth(26)
        b_ws_hist.setToolTip("最近工作区（可删除）")
        b_ws_hist.setFocusPolicy(Qt.NoFocus)
        b_ws_hist.clicked.connect(lambda: self._show_ws_menu(b_ws_hist))

        row1.addWidget(QLabel("工作区:"))
        row1.addWidget(self.cb_ws, 1)
        row1.addWidget(b_ws_hist)
        row1.addWidget(b_open)
        top.addLayout(row1)

        # ---- 第二行：窗口配置 + 操作按钮 ----
        row2 = QHBoxLayout()

        # 窗口标题 + 尺寸 + 历史，捆绑成一体
        self.profile_bar = WindowProfileBar()
        self.profile_bar.size_changed.connect(lambda _w, _h: None)

        b_move = QPushButton("移动窗口")
        b_move.setToolTip("按长宽数据与后台保存的坐标位置，调整窗口大小并移动窗口")
        b_move.clicked.connect(self._test_window)
        b_save_win = QPushButton("保存窗口")
        b_save_win.setToolTip("把当前窗口的长宽写入尺寸框，并在后台保存位置信息")
        b_save_win.clicked.connect(self._save_window)

        self.b_undo = QPushButton("↩")
        self.b_undo.setFixedWidth(30)
        self.b_undo.setFocusPolicy(Qt.NoFocus)
        self.b_undo.setEnabled(False)
        self.b_undo.clicked.connect(self.undo_current)

        self.b_redo = QPushButton("↪")
        self.b_redo.setFixedWidth(30)
        self.b_redo.setFocusPolicy(Qt.NoFocus)
        self.b_redo.setEnabled(False)
        self.b_redo.clicked.connect(self.redo_current)

        self.b_hotkeys = QPushButton("⌨")
        self.b_hotkeys.setFixedWidth(30)
        self.b_hotkeys.setFocusPolicy(Qt.NoFocus)
        self.b_hotkeys.setToolTip("快捷键设置")
        self.b_hotkeys.clicked.connect(self._open_hotkey_dialog)

        self.b_run = QPushButton("运行")
        self.b_run.clicked.connect(self._run)
        self.b_stop = QPushButton("停止")
        self.b_stop.clicked.connect(self._stop)
        self.b_stop.setEnabled(False)

        row2.addWidget(QLabel("窗口:"))
        row2.addWidget(self.profile_bar, 1)
        row2.addWidget(b_move)
        row2.addWidget(b_save_win)
        row2.addWidget(self.b_undo)
        row2.addWidget(self.b_redo)
        row2.addWidget(self.b_hotkeys)
        row2.addWidget(self.b_run)
        row2.addWidget(self.b_stop)
        top.addLayout(row2)
        root.addLayout(top)

        # 主体三栏
        hsplit = QSplitter(Qt.Horizontal)
        hsplit.setChildrenCollapsible(True)
        self.tree = FileTree()
        self.tree.open_requested.connect(self.open_flow)
        self.tree.before_mutate.connect(self.flush_all)
        self.tree.path_moved.connect(self._on_path_moved)
        self.tree.path_deleted.connect(self._on_path_deleted)
        self.tree.refactor_applied.connect(self._on_refactor_applied)
        self.tree.setMinimumWidth(120)
        hsplit.addWidget(self.tree)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.setMinimumWidth(240)
        hsplit.addWidget(self.tabs)

        self.props = PropsPanel()
        self.props.set_flow_provider(self._get_var_scan_context)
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
        root.addWidget(main_vsplit, 1)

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
        root.addWidget(self._output_bar)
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

    # ---------------- 工作区 ----------------
    def _open_workspace(self) -> None:
        start = self.cb_ws.currentText().strip() or str(Path.cwd())
        d = QFileDialog.getExistingDirectory(self, "选择工作区文件夹", start)
        if not d:
            return
        self.set_workspace(Path(d))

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
        for i in range(self.tabs.count()):
            t = self.tabs.widget(i)
            if not isinstance(t, FlowTab):
                continue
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
            if item.kind == C_TEMPLATE and item.search:
                view.set_marks(rect=tuple(item.search), rect_dashed=True)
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
            self.current_tab.screen.set_mode_silent("rect")
        cond = self._active_condition(n)
        label = cond.item(item_name).name if (cond and cond.item(item_name)) else item_name
        self.log(f"切到框选：结果将写入 {label}")

    def _pick_search_for(self, n: Node, item_name: str) -> None:
        """属性面板点了「在画面上框选搜索范围」：仅更新该项的搜索区域，不替换模板图。"""
        self._rect_target = (id(n), item_name, "search")
        if self.current_tab:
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
        asset_name = f"{new_id()}.png"
        dest = self.ws.asset_path(asset_name)
        try:
            ok = cv2.imwrite(str(dest), crop)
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
        item.search = [sx, sy, sw, sh]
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
            name = self.ws.import_asset(Path(path))
        except Exception as e:
            QMessageBox.warning(self, "导入失败", repr(e))
            return

        item.kind = C_TEMPLATE
        item.template = name
        item.search = None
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

            self.tree.hide()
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
            self.tree.show()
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
