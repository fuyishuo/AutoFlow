"""集中式热键管理：默认绑定、QSettings 持久化、输入框焦点让渡、自定义弹窗。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QKeyCombination, QObject, QSettings, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .settings import SETTINGS_APP, SETTINGS_ORG


@dataclass(frozen=True)
class HotkeySpec:
    """一条可注册的热键动作定义。"""

    action_id: str
    label: str
    default_keys: tuple[str, ...]
    input_aware: bool = False  # True 时，若焦点在可编辑输入框且输入框自身可撤销/重做，则让给输入框


def normalize_key_str(raw: str) -> str:
    """把快捷键字符串归一化为 PortableText（如 'Ctrl+Shift+Z'）；无效返回空串。"""
    raw = (raw or "").strip()
    if not raw:
        return ""
    seq = QKeySequence(raw)
    if seq.isEmpty():
        return ""
    return seq.toString(QKeySequence.PortableText)


def event_to_key_str(ev) -> str:
    """把 QKeyEvent 转成 PortableText，忽略纯修饰键。"""
    key = ev.key()
    if key in (
        Qt.Key_unknown,
        Qt.Key_Control,
        Qt.Key_Shift,
        Qt.Key_Alt,
        Qt.Key_Meta,
        Qt.Key_AltGr,
    ):
        return ""
    mods = ev.modifiers() & (
        Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier | Qt.MetaModifier
    )
    combo = QKeyCombination(mods, Qt.Key(key))
    seq = QKeySequence(combo)
    return seq.toString(QKeySequence.PortableText)


def _is_editable_input(w: Optional[QWidget]) -> bool:
    if w is None:
        return False
    if isinstance(w, QLineEdit):
        return not w.isReadOnly()
    if isinstance(w, QAbstractSpinBox):
        return not w.isReadOnly()
    if isinstance(w, (QPlainTextEdit, QTextEdit)):
        return not w.isReadOnly()
    return False


def _input_can_handle(w: Optional[QWidget], action_id: str) -> bool:
    """输入框是否有自己可执行的 undo/redo（标准 PyCharm / 桌面行为）。"""
    if w is None:
        return False
    if isinstance(w, QAbstractSpinBox):
        w = w.lineEdit()
    if isinstance(w, QLineEdit):
        if w.isReadOnly():
            return False
        if action_id == "undo":
            return w.isUndoAvailable()
        if action_id == "redo":
            return w.isRedoAvailable()
    if isinstance(w, (QPlainTextEdit, QTextEdit)):
        if w.isReadOnly():
            return False
        doc = w.document()
        if action_id == "undo":
            return doc.isUndoAvailable()
        if action_id == "redo":
            return doc.isRedoAvailable()
    return False


class HotkeyStore:
    """快捷键覆盖表持久化（存 QSettings）。"""

    KEY = "hotkeys"

    def __init__(self, settings: Optional[QSettings] = None) -> None:
        self._s = settings if settings is not None else QSettings(SETTINGS_ORG, SETTINGS_APP)

    def load(self) -> dict[str, list[str]]:
        raw = self._s.value(self.KEY, "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
        if not isinstance(data, dict):
            return {}
        out: dict[str, list[str]] = {}
        for k, v in data.items():
            if isinstance(v, list):
                out[str(k)] = [s for s in (normalize_key_str(str(x)) for x in v) if s]
            elif isinstance(v, str):
                nk = normalize_key_str(v)
                out[str(k)] = [nk] if nk else []
        return out

    def save(self, overrides: dict[str, list[str]]) -> None:
        self._s.setValue(self.KEY, json.dumps(overrides, ensure_ascii=False))

    def clear(self) -> None:
        self._s.remove(self.KEY)


class HotkeyManager(QObject):
    """主窗口级集中热键管理器。"""

    bindings_changed = Signal()

    def __init__(
        self,
        window: QWidget,
        store: Optional[HotkeyStore] = None,
    ) -> None:
        super().__init__(window)
        self._window = window
        self._store = store if store is not None else HotkeyStore()
        self._specs: dict[str, HotkeySpec] = {}
        self._order: list[str] = []
        self._callbacks: dict[str, Callable[[], None]] = {}
        self._overrides: dict[str, list[str]] = self._store.load()
        self._suspended: bool = False
        self._installed: bool = False

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._installed = True

    def dispose(self) -> None:
        if self._installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._installed = False

    def set_suspended(self, on: bool) -> None:
        self._suspended = bool(on)

    def register(self, spec: HotkeySpec, callback: Callable[[], None]) -> None:
        if spec.action_id not in self._specs:
            self._order.append(spec.action_id)
        self._specs[spec.action_id] = spec
        self._callbacks[spec.action_id] = callback

    def specs(self) -> list[HotkeySpec]:
        return [self._specs[aid] for aid in self._order]

    def keys_for(self, action_id: str) -> list[str]:
        if action_id in self._overrides:
            return list(self._overrides[action_id])
        spec = self._specs.get(action_id)
        if spec is None:
            return []
        return [k for k in (normalize_key_str(x) for x in spec.default_keys) if k]

    def primary_key(self, action_id: str) -> str:
        ks = self.keys_for(action_id)
        return ks[0] if ks else ""

    def display_text(self, action_id: str) -> str:
        ks = self.keys_for(action_id)
        return " / ".join(ks) if ks else "未设置"

    def set_keys(self, action_id: str, keys: list[str], *, emit: bool = True) -> None:
        if action_id not in self._specs:
            return
        cleaned: list[str] = []
        for k in keys:
            nk = normalize_key_str(k)
            if nk and nk not in cleaned:
                cleaned.append(nk)
        spec = self._specs[action_id]
        defaults = [k for k in (normalize_key_str(x) for x in spec.default_keys) if k]
        if cleaned == defaults:
            self._overrides.pop(action_id, None)
        else:
            self._overrides[action_id] = cleaned
        self._store.save(self._overrides)
        if emit:
            self.bindings_changed.emit()

    def apply_primary_map(self, primary_map: dict[str, str]) -> None:
        """批量保存每个动作的主快捷键（保留未改动的副快捷键）。"""
        for aid, raw in primary_map.items():
            if aid not in self._specs:
                continue
            nk = normalize_key_str(raw)
            spec = self._specs[aid]
            defaults = [k for k in (normalize_key_str(x) for x in spec.default_keys) if k]
            if not nk:
                self.set_keys(aid, [], emit=False)
            elif defaults and nk == defaults[0]:
                # 恢复为主默认键时，连同默认副键（如 Ctrl+Shift+Z）一起保留
                self.set_keys(aid, defaults, emit=False)
            else:
                self.set_keys(aid, [nk], emit=False)
        self.bindings_changed.emit()

    def reset_defaults(self) -> None:
        self._overrides.clear()
        self._store.save(self._overrides)
        self.bindings_changed.emit()

    def find_conflict(
        self,
        key: str,
        *,
        exclude_action: str = "",
        candidate_map: Optional[dict[str, str]] = None,
    ) -> Optional[HotkeySpec]:
        nk = normalize_key_str(key)
        if not nk:
            return None
        for aid in self._order:
            if aid == exclude_action:
                continue
            if candidate_map is not None and aid in candidate_map:
                ks = [normalize_key_str(candidate_map[aid])]
            else:
                ks = self.keys_for(aid)
            if nk in ks:
                return self._specs[aid]
        return None

    def _match_action(self, key_str: str) -> Optional[HotkeySpec]:
        if not key_str:
            return None
        for aid in self._order:
            if key_str in self.keys_for(aid):
                return self._specs[aid]
        return None

    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:
        if self._suspended or ev.type() != QEvent.KeyPress:
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self._window:
            return False

        key_str = event_to_key_str(ev)
        spec = self._match_action(key_str)
        if spec is None:
            return False

        focus = QApplication.focusWidget() or obj
        if spec.input_aware:
            if _input_can_handle(focus, spec.action_id):
                return False
        else:
            # 非 input_aware 动作：如果焦点在可编辑输入框，且快捷键是无修饰的普通字符，不抢打字
            has_mod = bool(
                ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
            )
            is_fn = Qt.Key_F1 <= ev.key() <= Qt.Key_F35
            if _is_editable_input(focus) and not has_mod and not is_fn:
                return False

        cb = self._callbacks.get(spec.action_id)
        if cb is not None:
            cb()
            ev.accept()
            return True
        return False


class HotkeyDialog(QDialog):
    """自定义快捷键弹窗。"""

    def __init__(self, manager: HotkeyManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mgr = manager
        self.setWindowTitle("快捷键设置")
        self.setMinimumWidth(440)
        self._edits: dict[str, QKeySequenceEdit] = {}

        root = QVBoxLayout(self)
        tip = QLabel("点击输入框后直接按下组合键即可修改。重做默认同时支持 Ctrl+Y 与 Ctrl+Shift+Z。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#666; font-size:12px;")
        root.addWidget(tip)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for row, spec in enumerate(self._mgr.specs()):
            lbl = QLabel(spec.label)
            ed = QKeySequenceEdit()
            ed.setMaximumSequenceLength(1)
            pk = self._mgr.primary_key(spec.action_id)
            if pk:
                ed.setKeySequence(QKeySequence(pk))
            ed.keySequenceChanged.connect(self._validate)
            self._edits[spec.action_id] = ed

            b_clear = QPushButton("清除")
            b_clear.setFixedWidth(48)
            b_clear.clicked.connect(lambda _=0, e=ed: e.clear())

            b_def = QPushButton("默认")
            b_def.setFixedWidth(48)
            def_key = spec.default_keys[0] if spec.default_keys else ""
            b_def.clicked.connect(
                lambda _=0, e=ed, dk=def_key: e.setKeySequence(QKeySequence(dk)) if dk else e.clear()
            )

            grid.addWidget(lbl, row, 0)
            grid.addWidget(ed, row, 1)
            grid.addWidget(b_clear, row, 2)
            grid.addWidget(b_def, row, 3)

        root.addLayout(grid)

        self._warn = QLabel("")
        self._warn.setStyleSheet("color:#c62828; font-size:12px;")
        self._warn.setWordWrap(True)
        root.addWidget(self._warn)

        bar = QHBoxLayout()
        b_reset = QPushButton("恢复全部默认")
        b_reset.clicked.connect(self._reset_all_ui)
        bar.addWidget(b_reset)
        bar.addStretch(1)

        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        self._b_ok = QPushButton("确定")
        self._b_ok.setDefault(True)
        self._b_ok.clicked.connect(self._on_accept)
        bar.addWidget(b_cancel)
        bar.addWidget(self._b_ok)
        root.addLayout(bar)

        self._validate()

    def _current_map(self) -> dict[str, str]:
        return {
            aid: ed.keySequence().toString(QKeySequence.PortableText)
            for aid, ed in self._edits.items()
        }

    def _validate(self) -> bool:
        cmap = self._current_map()
        conflicts: list[str] = []
        seen: dict[str, str] = {}
        for spec in self._mgr.specs():
            k = normalize_key_str(cmap.get(spec.action_id, ""))
            if not k:
                continue
            if k in seen:
                conflicts.append(f"「{seen[k]}」与「{spec.label}」冲突（{k}）")
            else:
                seen[k] = spec.label
        if conflicts:
            self._warn.setText("快捷键冲突：" + "；".join(conflicts))
            self._b_ok.setEnabled(False)
            return False
        self._warn.setText("")
        self._b_ok.setEnabled(True)
        return True

    def _reset_all_ui(self) -> None:
        for spec in self._mgr.specs():
            ed = self._edits[spec.action_id]
            dk = spec.default_keys[0] if spec.default_keys else ""
            if dk:
                ed.setKeySequence(QKeySequence(dk))
            else:
                ed.clear()
        self._validate()

    def _on_accept(self) -> None:
        if not self._validate():
            return
        self._mgr.apply_primary_map(self._current_map())
        self.accept()

    def exec(self) -> int:
        self._mgr.set_suspended(True)
        try:
            return super().exec()
        finally:
            self._mgr.set_suspended(False)
