"""左侧文件树（仿 Obsidian）。

行为：
    单击文件夹三角 → 展开折叠
    单击 .flow 文件 → 发信号让主窗口打开标签页
    右键文件夹     → 新建文件夹 / 新建流 / 重命名 / 删除 / 复制路径 / 在资源管理器中显示
    右键 .flow     → 打开 / 重命名 / 创建副本 / 删除 / 复制引用路径 / 在资源管理器中显示
    拖拽           → 在文件夹之间移动
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..model.workspace import AssetRefHit, FLOW_EXT, RefHit, Workspace, WorkspaceError

ROLE_PATH = Qt.UserRole + 1
ROLE_ISDIR = Qt.UserRole + 2
ROLE_IS_ASSET = Qt.UserRole + 3
ROLE_IS_ASSET_DIR = Qt.UserRole + 4
MIME_TYPE = "application/x-ap2-flow"


def _reveal_in_explorer(path: Path) -> None:
    import subprocess

    target = path if path.is_dir() else path.parent
    try:
        subprocess.Popen(["explorer", str(target)])
    except Exception:
        pass


class _RefactorPreviewDialog(QDialog):
    """移动或重命名前的引用重构预览弹窗。"""

    def __init__(
        self,
        title: str,
        old_rel: str,
        new_rel: str,
        hits: list[RefHit],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{title} — 引用重构预览")
        self.setMinimumSize(520, 320)

        files = sorted({h.file_rel for h in hits})
        root = QVBoxLayout(self)
        head = QLabel(
            f"将把「{old_rel}」更改为「{new_rel}」，\n"
            f"会同步重构 {len(files)} 个文件中的 {len(hits)} 处引用："
        )
        head.setWordWrap(True)
        root.addWidget(head)

        lb = QListWidget()
        for h in hits:
            lb.addItem(f"{h.file_rel}   :   {h.old_ref}  →  {h.new_ref}")
        root.addWidget(lb, 1)

        bar = QHBoxLayout()
        bar.addStretch(1)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("确认并重构")
        b_ok.setDefault(True)
        b_ok.clicked.connect(self.accept)
        bar.addWidget(b_cancel)
        bar.addWidget(b_ok)
        root.addLayout(bar)


class _DanglingRefsDialog(QDialog):
    """全工作区失效引用扫描结果弹窗，双击可打开对应流。"""

    def __init__(
        self,
        ws: Workspace,
        bad: list[tuple[Path, str]],
        on_open,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("检查失效引用")
        self.setMinimumSize(520, 320)
        self._on_open = on_open

        root = QVBoxLayout(self)
        tip = QLabel(f"共发现 {len(bad)} 处失效引用（双击条目可打开对应流修复）：")
        tip.setWordWrap(True)
        root.addWidget(tip)

        lb = QListWidget()
        for fp, ref in bad:
            it = QListWidgetItem(f"{ws.rel(fp)}   →   {ref}（文件不存在）")
            it.setData(Qt.UserRole, fp)
            lb.addItem(it)
        lb.itemDoubleClicked.connect(self._open_item)
        root.addWidget(lb, 1)

        bar = QHBoxLayout()
        bar.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.accept)
        bar.addWidget(b_close)
        root.addLayout(bar)

    def _open_item(self, it: QListWidgetItem) -> None:
        fp = it.data(Qt.UserRole)
        if fp is not None and self._on_open is not None:
            self._on_open(fp)


class AssetUsageDialog(QDialog):
    """查看 assets 图片的缩略图预览与全部引用列表：支持滚轮/按键切图、重命名重构、双击跳转与删除。"""

    def __init__(
        self,
        ws: Workspace,
        assets: list[Path],
        start_index: int = 0,
        on_jump=None,
        on_rename=None,
        on_delete=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setMinimumSize(540, 420)
        self._ws = ws
        self._assets = list(assets)
        self._idx = max(0, min(start_index, len(self._assets) - 1)) if self._assets else 0
        self._on_jump = on_jump
        self._on_rename = on_rename
        self._on_delete = on_delete
        self._cur_refs: list[AssetRefHit] = []

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # 顶部导航栏（上一张 / 计数 / 下一张）
        nav = QHBoxLayout()
        self._b_prev = QPushButton("◀ 上一张")
        self._b_prev.setFocusPolicy(Qt.NoFocus)
        self._b_prev.clicked.connect(lambda: self.step(-1))
        self._lbl_pos = QLabel()
        self._lbl_pos.setAlignment(Qt.AlignCenter)
        self._lbl_pos.setStyleSheet("color: #64748b; font-size: 12px;")
        self._b_next = QPushButton("下一张 ▶")
        self._b_next.setFocusPolicy(Qt.NoFocus)
        self._b_next.clicked.connect(lambda: self.step(1))
        nav.addWidget(self._b_prev)
        nav.addWidget(self._lbl_pos, 1)
        nav.addWidget(self._b_next)
        root.addLayout(nav)

        # 上方：缩略图预览 + 元信息
        top = QHBoxLayout()
        self._preview = QLabel()
        self._preview.setAlignment(Qt.AlignCenter)
        self._preview.setFixedSize(200, 130)
        self._preview.setStyleSheet("background: #1e1e1e; border: 1px solid #cbd5e1; border-radius: 5px;")

        info_box = QVBoxLayout()
        self._lbl_name = QLabel()
        self._lbl_meta = QLabel()
        self._lbl_meta.setStyleSheet("color: #64748b; font-size: 12px;")
        self._lbl_ref = QLabel()
        info_box.addWidget(self._lbl_name)
        info_box.addWidget(self._lbl_meta)
        info_box.addWidget(self._lbl_ref)
        info_box.addStretch(1)

        top.addWidget(self._preview)
        top.addLayout(info_box, 1)
        root.addLayout(top)

        # 中间：引用列表
        self._lb = QListWidget()
        self._lb.itemDoubleClicked.connect(self._jump)
        root.addWidget(self._lb, 1)

        # 底部操作栏
        bar = QHBoxLayout()
        self._b_reveal = QPushButton("在资源管理器中显示")
        self._b_reveal.clicked.connect(self._reveal_cur)
        bar.addWidget(self._b_reveal)

        if self._on_rename is not None:
            self._b_rename = QPushButton("重命名…")
            self._b_rename.clicked.connect(self._do_rename)
            bar.addWidget(self._b_rename)

        if self._on_delete is not None:
            self._b_del = QPushButton("删除此图片")
            self._b_del.setStyleSheet("color: #dc2626;")
            self._b_del.clicked.connect(self._do_delete)
            bar.addWidget(self._b_del)

        bar.addStretch(1)
        b_close = QPushButton("关闭")
        b_close.setDefault(True)
        b_close.clicked.connect(self.accept)
        bar.addWidget(b_close)
        root.addLayout(bar)

        self._refresh_view()

    def current_path(self) -> Path | None:
        if 0 <= self._idx < len(self._assets):
            return self._assets[self._idx]
        return None

    def step(self, delta: int) -> bool:
        """切换到上一张 (-1) 或下一张 (+1)，循环首尾。"""
        if len(self._assets) <= 1:
            return False
        self._idx = (self._idx + delta) % len(self._assets)
        self._refresh_view()
        return True

    def wheelEvent(self, ev) -> None:
        dy = ev.angleDelta().y()
        if dy != 0 and len(self._assets) > 1:
            self.step(1 if dy < 0 else -1)
            ev.accept()
            return
        super().wheelEvent(ev)

    def keyPressEvent(self, ev) -> None:
        if ev.key() in (Qt.Key_Right, Qt.Key_Down):
            if self.step(1):
                ev.accept()
                return
        elif ev.key() in (Qt.Key_Left, Qt.Key_Up):
            if self.step(-1):
                ev.accept()
                return
        super().keyPressEvent(ev)

    def _refresh_view(self) -> None:
        img_path = self.current_path()
        if img_path is None:
            self.accept()
            return
        rel_name = self._ws.asset_rel(img_path)
        self.setWindowTitle(f"图片素材：{rel_name}")
        total = len(self._assets)
        self._lbl_pos.setText(f"{self._idx + 1} / {total}（滚轮或方向键切换图片）")
        self._b_prev.setEnabled(total > 1)
        self._b_next.setEnabled(total > 1)

        pix = QPixmap(str(img_path))
        if not pix.isNull():
            self._preview.setPixmap(pix.scaled(192, 122, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            dim_s = f"{pix.width()} × {pix.height()}"
        else:
            self._preview.setPixmap(QPixmap())
            self._preview.setText("无法预览")
            dim_s = "未知尺寸"

        try:
            size_kb = img_path.stat().st_size / 1024.0
            size_s = f"{size_kb:.1f} KB"
        except OSError:
            size_s = ""

        self._cur_refs = self._ws.find_asset_references(img_path)
        self._lbl_name.setText(f"<b>{rel_name}</b>")
        self._lbl_meta.setText(f"尺寸：{dim_s}　大小：{size_s}")
        if self._cur_refs:
            self._lbl_ref.setText(f"被引用：<b>{len(self._cur_refs)}</b> 处（双击下方条目可跳转）")
            self._lbl_ref.setStyleSheet("color: #0369a1;")
        else:
            self._lbl_ref.setText("⚠ 当前没有任何 .flow 引用此图片")
            self._lbl_ref.setStyleSheet("color: #d97706; font-weight: 600;")

        self._lb.clear()
        if not self._cur_refs:
            it = QListWidgetItem("（无引用）")
            it.setFlags(Qt.NoItemFlags)
            self._lb.addItem(it)
        else:
            for r in self._cur_refs:
                note_s = f"  # {r.note}" if r.note else ""
                it = QListWidgetItem(f"{r.flow_rel}   →   [{r.node_type}] {r.item_name}{note_s}")
                it.setData(Qt.UserRole, (r.flow_path, r.node_id))
                self._lb.addItem(it)

    def _reveal_cur(self) -> None:
        p = self.current_path()
        if p is not None:
            _reveal_in_explorer(p)

    def _do_rename(self) -> None:
        p = self.current_path()
        if p is None or self._on_rename is None:
            return
        new_name, ok = QInputDialog.getText(
            self, "重命名图片（同步重构全部引用）", "新文件名（可省略后缀）：", text=p.stem
        )
        if not ok or not new_name.strip():
            return
        new_path = self._on_rename(p, new_name.strip())
        if new_path is not None:
            self._assets = self._ws.list_assets()
            try:
                self._idx = self._assets.index(new_path)
            except ValueError:
                self._idx = min(self._idx, max(0, len(self._assets) - 1))
            self._refresh_view()

    def _do_delete(self) -> None:
        p = self.current_path()
        if p is None or self._on_delete is None:
            return
        if self._cur_refs:
            ans = QMessageBox.warning(
                self,
                "图片仍被引用",
                f"「{p.name}」仍被 {len(self._cur_refs)} 处引用，删除后相关条件将无法匹配。\n\n确定仍要删除吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
        self._on_delete(p)
        self._assets.pop(self._idx)
        if not self._assets:
            self.accept()
            return
        self._idx = min(self._idx, len(self._assets) - 1)
        self._refresh_view()

    def _jump(self, it: QListWidgetItem) -> None:
        data = it.data(Qt.UserRole)
        if data and self._on_jump is not None:
            self._on_jump(data[0], data[1])
            self.accept()


class FileTree(QTreeWidget):
    open_requested = Signal(Path)      # 用户要打开某个 .flow
    asset_clicked = Signal(Path)       # 用户点击了 assets 里的某张图片
    asset_rename_requested = Signal(Path)
    organize_assets_requested = Signal()
    clean_unused_assets_requested = Signal()
    workspace_changed = Signal()       # 结构变化，需要刷新
    before_mutate = Signal()           # 移动/重命名/删除/扫描前发出，让主窗口先刷盘
    path_moved = Signal(Path, Path)    # (old_path, new_path) 移动或重命名后通知主窗口
    path_deleted = Signal(Path)        # 删除文件/文件夹后通知主窗口关闭孤儿标签页
    refactor_applied = Signal(list)    # list[RefHit] 重构完成后通知主窗口记日志

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.ws: Workspace | None = None
        self._drag_path: Path | None = None
        self.setHeaderHidden(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_menu)
        self.itemClicked.connect(self._on_click)
        self.itemDoubleClicked.connect(self._on_double_click)
        # 支持拖动文件/文件夹换目录：由 dropEvent 真正移动磁盘文件并重写引用
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setUniformRowHeights(True)
        self.set_font_size(13)

    def set_font_size(self, px: int) -> None:
        px = max(9, min(22, int(px)))
        row_h = max(22, int(px * 1.95))
        icon_sz = max(16, row_h - 4)
        self.setIconSize(QSize(icon_sz, icon_sz))
        self.setStyleSheet(
            f"QTreeWidget {{ font-size: {px}px; }}"
            f"QTreeWidget::item {{ height: {row_h}px; }}"
        )
        self.doItemsLayout()

    # ---------------- 载入 ----------------
    def set_workspace(self, ws: Workspace) -> None:
        self.ws = ws
        self.reload()

    def reload(self) -> None:
        if not self.ws:
            self.clear()
            return
        self.blockSignals(True)
        self.clear()
        root_item = QTreeWidgetItem([self.ws.root.name])
        root_item.setData(0, ROLE_PATH, str(self.ws.root))
        root_item.setData(0, ROLE_ISDIR, True)
        # 根目录可接收拖入，但不可被拖动
        root_item.setFlags((root_item.flags() & ~Qt.ItemIsDragEnabled) | Qt.ItemIsDropEnabled)
        self.addTopLevelItem(root_item)
        self._fill(root_item, self.ws.root)
        assets_item = self._fill_assets(root_item)
        self.blockSignals(False)
        # 默认全展开，但 assets 目录保持折叠避免图片多时刷屏
        self.expandAll()
        if assets_item is not None:
            assets_item.setExpanded(False)

    def _make_asset_item(self, img_p: Path, used: set[str]) -> QTreeWidgetItem:
        assert self.ws
        rel = self.ws.asset_rel(img_p)
        is_used = rel in used
        label = img_p.name if is_used else f"{img_p.name} (未引用)"
        it = QTreeWidgetItem([label])
        pix = QPixmap(str(img_p))
        if not pix.isNull():
            thumb = pix.scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            it.setIcon(0, QIcon(thumb))
        else:
            it.setText(0, f"🖼 {label}")
        it.setData(0, ROLE_PATH, str(img_p))
        it.setData(0, ROLE_ISDIR, False)
        it.setData(0, ROLE_IS_ASSET, True)
        it.setFlags(it.flags() & ~Qt.ItemIsDragEnabled & ~Qt.ItemIsDropEnabled)
        if not is_used:
            it.setForeground(0, QColor("#94a3b8"))
        return it

    def _fill_assets(self, root_item: QTreeWidgetItem) -> QTreeWidgetItem | None:
        assert self.ws
        all_imgs = self.ws.list_assets()
        used = set(self.ws.collect_all_asset_references().keys()) if all_imgs else set()
        unused_cnt = sum(1 for p in all_imgs if self.ws.asset_rel(p) not in used)
        suffix = f" · {unused_cnt} 未引用" if unused_cnt else ""
        folder_item = QTreeWidgetItem([f"🖼 assets ({len(all_imgs)}{suffix})"])
        folder_item.setData(0, ROLE_PATH, str(self.ws.assets_dir))
        folder_item.setData(0, ROLE_ISDIR, True)
        folder_item.setData(0, ROLE_IS_ASSET_DIR, True)
        folder_item.setFlags(folder_item.flags() & ~Qt.ItemIsDragEnabled & ~Qt.ItemIsDropEnabled)
        root_item.addChild(folder_item)

        # 1) 项目图片子文件夹（如 assets/ab2/、assets/demo/）
        for sub_dir in self.ws.list_asset_folders():
            sub_imgs = self.ws.list_assets(sub_dir)
            sub_item = QTreeWidgetItem([f"📁 {sub_dir.name} ({len(sub_imgs)})"])
            sub_item.setData(0, ROLE_PATH, str(sub_dir))
            sub_item.setData(0, ROLE_ISDIR, True)
            sub_item.setData(0, ROLE_IS_ASSET_DIR, True)
            sub_item.setFlags(sub_item.flags() & ~Qt.ItemIsDragEnabled & ~Qt.ItemIsDropEnabled)
            folder_item.addChild(sub_item)
            for img_p in sub_imgs:
                sub_item.addChild(self._make_asset_item(img_p, used))

        # 2) 平铺在 assets/ 根目录下的图片
        if self.ws.assets_dir.is_dir():
            root_imgs = sorted(
                [p for p in self.ws.assets_dir.iterdir() if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}],
                key=lambda p: p.name.lower(),
            )
            for img_p in root_imgs:
                folder_item.addChild(self._make_asset_item(img_p, used))
        return folder_item

    def _fill(self, parent_item: QTreeWidgetItem, folder: Path) -> None:
        assert self.ws
        for entry in self.ws.tree(folder):
            if entry.is_dir:
                item = QTreeWidgetItem([f"📁 {entry.name}"])
            else:
                item = QTreeWidgetItem([f"📄 {entry.name_no_ext}"])
            item.setData(0, ROLE_PATH, str(entry.path))
            item.setData(0, ROLE_ISDIR, entry.is_dir)
            parent_item.addChild(item)
            if entry.is_dir:
                self._fill(item, entry.path)

    # ---------------- 交互 ----------------
    def _on_click(self, item: QTreeWidgetItem, _col: int) -> None:
        if item and item.data(0, ROLE_IS_ASSET):
            self.asset_clicked.emit(Path(item.data(0, ROLE_PATH)))

    def _on_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        if not item or item.data(0, ROLE_ISDIR):
            return
        if item.data(0, ROLE_IS_ASSET):
            self.asset_clicked.emit(Path(item.data(0, ROLE_PATH)))
            return
        self.open_requested.emit(Path(item.data(0, ROLE_PATH)))

    def _item_at(self, pos):
        return self.itemAt(pos)

    # ---------------- 鼠标拖动：同级换位 + 跨目录移动 ----------------
    def _resolve_drop(
        self,
        target_item: QTreeWidgetItem | None,
        pos_hint: QAbstractItemView.DropIndicatorPosition,
    ) -> tuple[Path, int | None] | None:
        """把拖拽落点解析成 (目标文件夹, 在目标文件夹内的插入索引或 None)。"""
        if not self.ws:
            return None

        if target_item is None or pos_hint == QAbstractItemView.OnViewport:
            return self.ws.root, len(self.ws.tree(self.ws.root))

        target_path = Path(target_item.data(0, ROLE_PATH))
        target_is_dir = bool(target_item.data(0, ROLE_ISDIR))
        is_root = target_path.resolve() == self.ws.root.resolve()

        # 拖到文件夹本体上（或根目录上） -> 移入该文件夹末尾
        if is_root or (target_is_dir and pos_hint == QAbstractItemView.OnItem):
            return target_path, None

        # 拖到某一项的上方/下方（或文件本体上） -> 落到该项所在的同级文件夹并指定索引
        dst_dir = target_path.parent
        names = [e.name for e in self.ws.tree(dst_dir)]
        if target_path.name not in names:
            return dst_dir, None
        idx = names.index(target_path.name)
        if pos_hint == QAbstractItemView.AboveItem:
            return dst_dir, idx
        return dst_dir, idx + 1

    def _can_drop(self, src: Path | None, dst_dir: Path | None) -> bool:
        if not self.ws or src is None or dst_dir is None:
            return False
        src_r = src.resolve()
        dst_r = dst_dir.resolve()
        if src_r == self.ws.root.resolve():
            return False
        if src_r.is_dir() and (dst_r == src_r or src_r in dst_r.parents):
            return False
        return True

    def mimeTypes(self) -> list[str]:
        types = list(super().mimeTypes())
        if MIME_TYPE not in types:
            types.append(MIME_TYPE)
        return types

    def mimeData(self, items: list[QTreeWidgetItem]) -> QMimeData:
        mime = super().mimeData(items)
        if len(items) == 1:
            it = items[0]
            raw = it.data(0, ROLE_PATH)
            is_dir = bool(it.data(0, ROLE_ISDIR))
            if raw and not is_dir and str(raw).lower().endswith(FLOW_EXT):
                mime.setData(MIME_TYPE, str(raw).encode("utf-8"))
        return mime

    def startDrag(self, supportedActions) -> None:
        it = self.currentItem()
        if it is None or not self.ws:
            return
        p = Path(it.data(0, ROLE_PATH))
        if p.resolve() == self.ws.root.resolve():
            return
        self._drag_path = p
        actions = supportedActions
        if not bool(it.data(0, ROLE_ISDIR)) and p.suffix.lower() == FLOW_EXT:
            actions = supportedActions | Qt.CopyAction
        try:
            super().startDrag(actions)
        finally:
            self._drag_path = None

    def dragMoveEvent(self, ev) -> None:
        if ev.source() is not self or not self.ws or self._drag_path is None:
            ev.ignore()
            return
        super().dragMoveEvent(ev)
        target_item = self.itemAt(ev.position().toPoint())
        resolved = self._resolve_drop(target_item, self.dropIndicatorPosition())
        if resolved is None or not self._can_drop(self._drag_path, resolved[0]):
            ev.ignore()

    def dropEvent(self, ev) -> None:
        if ev.source() is not self or not self.ws or self._drag_path is None:
            ev.ignore()
            return
        src = self._drag_path
        target_item = self.itemAt(ev.position().toPoint())
        resolved = self._resolve_drop(target_item, self.dropIndicatorPosition())
        if resolved is None:
            ev.ignore()
            return

        dst_dir, insert_idx = resolved
        if not self._can_drop(src, dst_dir):
            ev.ignore()
            return

        src_r = src.resolve()
        dst_r = dst_dir.resolve()

        # 情况 1：同级目录内换顺序
        if src_r.parent == dst_r:
            if insert_idx is None:
                ev.ignore()
                return
            if not self.ws.reorder(dst_dir, src.name, insert_idx):
                ev.ignore()
                return
            self.reload()
            self.workspace_changed.emit()
            ev.setDropAction(Qt.IgnoreAction)
            ev.accept()
            return

        # 情况 2：跨目录移动（先刷盘 → 若影响其他文件则弹窗预览确认 → 再执行移动与重构）
        dst_path = dst_dir / src.name
        hits = self._confirm_refactor("移动", src, dst_path)
        if hits is None:
            ev.ignore()
            return
        try:
            new_path = self.ws.move(src, dst_dir)
        except WorkspaceError as e:
            QMessageBox.warning(self, "移动失败", str(e))
            ev.ignore()
            return
        if insert_idx is not None:
            self.ws.reorder(dst_dir, new_path.name, insert_idx)
        self.reload()
        self.path_moved.emit(src, new_path)
        if hits:
            self.refactor_applied.emit(hits)
        self.workspace_changed.emit()
        # 防止 Qt InternalMove 在 drop 后再删除项
        ev.setDropAction(Qt.IgnoreAction)
        ev.accept()

    def _confirm_refactor(self, title: str, src: Path, dst: Path) -> list[RefHit] | None:
        """移动/重命名前刷盘并预览受影响的引用；有引用时弹窗确认，用户取消返回 None。"""
        assert self.ws
        self.before_mutate.emit()
        hits = self.ws.preview_refactor(src, dst)
        if not hits:
            return []
        dlg = _RefactorPreviewDialog(
            title, self.ws.rel(src), self.ws.rel(dst), hits, parent=self
        )
        if dlg.exec() != QDialog.Accepted:
            return None
        return hits

    def check_dangling_refs(self) -> None:
        """扫描全工作区失效引用并弹窗展示。"""
        if not self.ws:
            return
        self.before_mutate.emit()
        bad = self.ws.find_dangling_refs()
        if not bad:
            QMessageBox.information(self, "检查失效引用", "工作区内没有发现失效引用。")
            return
        dlg = _DanglingRefsDialog(self.ws, bad, on_open=self.open_requested.emit, parent=self)
        dlg.exec()

    # ---------------- 右键菜单 ----------------
    def _on_menu(self, pos) -> None:
        if not self.ws:
            return
        item = self._item_at(pos)
        menu = QMenu(self)

        if item is None:
            # 空白处：根目录操作
            a_new_flow = menu.addAction("新建流")
            a_new_dir = menu.addAction("新建文件夹")
            menu.addSeparator()
            a_check_refs = menu.addAction("检查失效引用")
            a_reveal = menu.addAction("在资源管理器中显示")
            act = menu.exec(self.viewport().mapToGlobal(pos))
            if act == a_new_flow:
                self._new_flow(self.ws.root)
            elif act == a_new_dir:
                self._new_folder(self.ws.root)
            elif act == a_check_refs:
                self.check_dangling_refs()
            elif act == a_reveal:
                _reveal_in_explorer(self.ws.root)
            return

        p = Path(item.data(0, ROLE_PATH))
        is_dir = bool(item.data(0, ROLE_ISDIR))

        if item.data(0, ROLE_IS_ASSET_DIR):
            a_org = menu.addAction("📂 一键按所属项目归类旧图片…")
            a_clean = menu.addAction("🧹 一键删除无引用图片…")
            menu.addSeparator()
            a_reveal = menu.addAction("在资源管理器中显示")
            act = menu.exec(self.viewport().mapToGlobal(pos))
            if act == a_org:
                self.organize_assets_requested.emit()
            elif act == a_clean:
                self.clean_unused_assets_requested.emit()
            elif act == a_reveal:
                self.ws.ensure()
                _reveal_in_explorer(p if p.is_dir() else self.ws.assets_dir)
            return

        if item.data(0, ROLE_IS_ASSET):
            a_view = menu.addAction("查看预览与引用")
            a_ren = menu.addAction("重命名（同步重构引用）…")
            a_del = menu.addAction("删除图片")
            menu.addSeparator()
            a_reveal = menu.addAction("在资源管理器中显示")
            act = menu.exec(self.viewport().mapToGlobal(pos))
            if act == a_view:
                self.asset_clicked.emit(p)
            elif act == a_ren:
                self.asset_rename_requested.emit(p)
            elif act == a_del:
                self.before_mutate.emit()
                refs = self.ws.find_asset_references(p)
                if refs:
                    ans = QMessageBox.warning(
                        self,
                        "图片仍被引用",
                        f"「{p.name}」仍被 {len(refs)} 处引用，确定仍要删除吗？",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    if ans != QMessageBox.Yes:
                        return
                try:
                    p.unlink()
                except OSError:
                    pass
                self.reload()
                self.workspace_changed.emit()
            elif act == a_reveal:
                _reveal_in_explorer(p)
            return

        if is_dir:
            a_new_flow = menu.addAction("新建流")
            a_new_dir = menu.addAction("新建文件夹")
            menu.addSeparator()
            a_rename = menu.addAction("重命名")
            a_copy = menu.addAction("创建副本")
            a_del = menu.addAction("删除")
            menu.addSeparator()
            a_check_refs = menu.addAction("检查失效引用")
            a_copy_path = menu.addAction("复制路径")
            a_reveal = menu.addAction("在资源管理器中显示")

            act = menu.exec(self.viewport().mapToGlobal(pos))
            if act == a_new_flow:
                self._new_flow(p)
            elif act == a_new_dir:
                self._new_folder(p)
            elif act == a_rename:
                self._rename(p)
            elif act == a_copy:
                self._duplicate(p)
            elif act == a_del:
                self._delete(p)
            elif act == a_check_refs:
                self.check_dangling_refs()
            elif act == a_copy_path:
                self._copy_text(str(p))
            elif act == a_reveal:
                _reveal_in_explorer(p)
        else:
            a_open = menu.addAction("打开")
            menu.addSeparator()
            a_rename = menu.addAction("重命名")
            a_copy = menu.addAction("创建副本")
            a_del = menu.addAction("删除")
            menu.addSeparator()
            a_copy_ref = menu.addAction("复制引用路径")
            a_copy_path = menu.addAction("复制完整路径")
            a_reveal = menu.addAction("在资源管理器中显示")

            act = menu.exec(self.viewport().mapToGlobal(pos))
            if act == a_open:
                self.open_requested.emit(p)
            elif act == a_rename:
                self._rename(p)
            elif act == a_copy:
                self._duplicate(p)
            elif act == a_del:
                self._delete(p)
            elif act == a_copy_ref:
                assert self.ws
                self._copy_text(self.ws.normalize_ref(self.ws.rel(p)))
            elif act == a_copy_path:
                self._copy_text(str(p))
            elif act == a_reveal:
                _reveal_in_explorer(p)

    # ---------------- 具体操作 ----------------
    def _new_flow(self, parent: Path) -> None:
        assert self.ws
        name, ok = QInputDialog.getText(self, "新建流", "流名称：")
        if not ok or not name.strip():
            return
        try:
            self.ws.new_flow(parent, name.strip())
        except WorkspaceError as e:
            QMessageBox.warning(self, "新建失败", str(e))
            return
        self.reload()
        self.workspace_changed.emit()

    def _new_folder(self, parent: Path) -> None:
        assert self.ws
        name, ok = QInputDialog.getText(self, "新建文件夹", "文件夹名称：")
        if not ok or not name.strip():
            return
        try:
            self.ws.new_folder(parent, name.strip())
        except WorkspaceError as e:
            QMessageBox.warning(self, "新建失败", str(e))
            return
        self.reload()

    def _rename(self, p: Path) -> None:
        assert self.ws
        old = p.stem if p.suffix == FLOW_EXT else p.name
        name, ok = QInputDialog.getText(self, "重命名", "新名称：", text=old)
        if not ok or not name.strip() or name.strip() == old:
            return
        new_name = name.strip()
        dst = p.parent / (new_name if p.is_dir() else f"{new_name}{FLOW_EXT}")
        hits = self._confirm_refactor("重命名", p, dst)
        if hits is None:
            return
        try:
            new_path = self.ws.rename(p, new_name)
        except WorkspaceError as e:
            QMessageBox.warning(self, "重命名失败", str(e))
            return
        self.reload()
        self.path_moved.emit(p, new_path)
        if hits:
            self.refactor_applied.emit(hits)
        self.workspace_changed.emit()

    def _duplicate(self, p: Path) -> None:
        assert self.ws
        try:
            if p.is_dir():
                target = p.parent / f"{p.name} 副本"
                n = 1
                while target.exists():
                    target = p.parent / f"{p.name} 副本 {n}"
                    n += 1
                import shutil

                shutil.copytree(p, target)
            else:
                base = p.parent / f"{p.stem} 副本"
                target = base.with_suffix(FLOW_EXT)
                n = 1
                while target.exists():
                    target = (p.parent / f"{p.stem} 副本 {n}").with_suffix(FLOW_EXT)
                    n += 1
                import shutil

                shutil.copy2(p, target)
        except Exception as e:
            QMessageBox.warning(self, "创建副本失败", repr(e))
            return
        self.reload()

    def _delete(self, p: Path) -> None:
        assert self.ws
        self.before_mutate.emit()
        refs = self.ws.find_references(p)
        if refs:
            files = sorted({h.file_rel for h in refs})
            listed = "\n".join(f"  - {f}" for f in files[:10])
            if len(files) > 10:
                listed += f"\n  … 等共 {len(files)} 个文件"
            msg = (
                f"要删除 {p.name} 吗？\n\n"
                f"警告：以下 {len(files)} 个文件共 {len(refs)} 处引用了它，删除后这些调用将失效：\n"
                f"{listed}\n\n此操作不可撤销。"
            )
            r = QMessageBox.warning(
                self, "确认删除（存在引用）", msg,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
        else:
            r = QMessageBox.question(self, "确认删除", f"要删除 {p.name} 吗？此操作不可撤销。")
        if r != QMessageBox.Yes:
            return
        try:
            self.ws.delete(p)
        except Exception as e:
            QMessageBox.warning(self, "删除失败", repr(e))
            return
        self.reload()
        self.path_deleted.emit(p)
        self.workspace_changed.emit()

    def _copy_text(self, text: str) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(text)
