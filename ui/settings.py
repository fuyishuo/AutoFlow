"""窗口配置：标题 + 完整位置信息，作为一条历史记录。

一条记录包含：
    客户区：client_x / client_y / width / height   （width/height 即设定尺寸）
    外框：  frame_x / frame_y / frame_w / frame_h  （可选，用于完整还原）

历史里存完整快照，这样「保存窗口」能一次性记录位置与大小，
启动时也能把窗口还原到上次的样子。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Optional

from PySide6.QtCore import QSettings


SETTINGS_ORG = "AutoProject"
SETTINGS_APP = "AutoProject"


@dataclass(frozen=True)
class WindowProfile:
    """一条窗口配置（完整位置快照）。"""

    title: str
    width: int                 # 客户区宽
    height: int                # 客户区高
    client_x: int = 0          # 客户区左上角（屏幕坐标）
    client_y: int = 0
    frame_x: int = 0           # 外框左上角
    frame_y: int = 0
    frame_w: int = 0           # 外框尺寸
    frame_h: int = 0
    has_frame: bool = False    # 是否记录过外框信息

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def client_pos(self) -> tuple[int, int]:
        return self.client_x, self.client_y

    @property
    def frame_pos(self) -> tuple[int, int]:
        return self.frame_x, self.frame_y

    @property
    def frame_size(self) -> tuple[int, int]:
        return self.frame_w, self.frame_h

    def label(self) -> str:
        # 界面上只显示标题与尺寸，位置信息保存在后台
        return f"{self.title}   [{self.width}×{self.height}]"

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "width": self.width,
            "height": self.height,
            "client_x": self.client_x,
            "client_y": self.client_y,
            "frame_x": self.frame_x,
            "frame_y": self.frame_y,
            "frame_w": self.frame_w,
            "frame_h": self.frame_h,
            "has_frame": self.has_frame,
        }

    @staticmethod
    def from_dict(d: dict) -> "WindowProfile":
        return WindowProfile(
            title=str(d.get("title", "")),
            width=int(d.get("width", 0)),
            height=int(d.get("height", 0)),
            client_x=int(d.get("client_x", 0)),
            client_y=int(d.get("client_y", 0)),
            frame_x=int(d.get("frame_x", 0)),
            frame_y=int(d.get("frame_y", 0)),
            frame_w=int(d.get("frame_w", 0)),
            frame_h=int(d.get("frame_h", 0)),
            has_frame=bool(d.get("has_frame", False)),
        )

    def same_geometry(self, other: "WindowProfile") -> bool:
        """只比几何，不比标题。"""
        return (self.width == other.width and self.height == other.height
                and self.client_x == other.client_x and self.client_y == other.client_y
                and self.frame_x == other.frame_x and self.frame_y == other.frame_y
                and self.frame_w == other.frame_w and self.frame_h == other.frame_h)


class WindowProfileStore:
    """窗口配置历史，存 QSettings。"""

    KEY = "window_profiles"
    UI_LAYOUT_KEY = "main_window_layout"
    LIMIT = 30

    def __init__(self, settings: Optional[QSettings] = None) -> None:
        self._s = settings if settings is not None else QSettings(SETTINGS_ORG, SETTINGS_APP)

    def items(self) -> list[WindowProfile]:
        raw = self._s.value(self.KEY, "")
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
        out = []
        for d in data if isinstance(data, list) else []:
            try:
                p = WindowProfile.from_dict(d)
            except (TypeError, ValueError):
                continue
            if p.title:
                out.append(p)
        return out

    def _save(self, items: list[WindowProfile]) -> None:
        self._s.setValue(self.KEY, json.dumps([i.to_dict() for i in items], ensure_ascii=False))

    def add(self, p: WindowProfile) -> None:
        if not p.title.strip():
            return
        rest = [
            x for x in self.items()
            if not (x.title == p.title and x.width == p.width and x.height == p.height)
        ]
        rest.insert(0, p)
        self._save(rest[: self.LIMIT])

    def remove(self, p: WindowProfile) -> None:
        self._save([
            x for x in self.items()
            if not (x.title == p.title and x.width == p.width and x.height == p.height)
        ])

    def clear(self) -> None:
        self._save([])

    # ---- 单字段历史（工作区） ----
    def recent_workspaces(self, limit: int = 10) -> list[str]:
        raw = self._s.value("recent_workspaces", [])
        if isinstance(raw, str):
            raw = [raw] if raw else []
        return list(raw or [])[:limit]

    def add_workspace(self, path: str, limit: int = 10) -> None:
        path = (path or "").strip()
        if not path:
            return
        items = [x for x in self.recent_workspaces(limit) if x != path]
        items.insert(0, path)
        self._s.setValue("recent_workspaces", items[:limit])

    def remove_workspace(self, path: str) -> None:
        self._s.setValue(
            "recent_workspaces",
            [x for x in self.recent_workspaces() if x != path],
        )

    # ---- 上次使用的窗口配置 ----
    def last_profile(self) -> Optional[WindowProfile]:
        raw = self._s.value("last_profile", "")
        if not raw:
            return None
        try:
            return WindowProfile.from_dict(json.loads(raw))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None

    def set_last_profile(self, p: WindowProfile) -> None:
        self._s.setValue("last_profile", json.dumps(p.to_dict(), ensure_ascii=False))

    def last_workspace(self) -> str:
        return str(self._s.value("last_workspace", "") or "")

    def set_last_workspace(self, path: str) -> None:
        self._s.setValue("last_workspace", (path or "").strip())

    # ---- 主窗口位置、大小与内部布局 ----
    def ui_layout(self) -> dict:
        raw = self._s.value(self.UI_LAYOUT_KEY, "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    def set_ui_layout(self, data: dict) -> None:
        self._s.setValue(self.UI_LAYOUT_KEY, json.dumps(data, ensure_ascii=False))
        self._s.sync()

    # ---- 编辑区字体大小 ----
    def editor_font_size(self, default: int = 13) -> int:
        try:
            v = int(self._s.value("editor_font_size", default))
            return max(9, min(26, v))
        except (TypeError, ValueError):
            return default

    def set_editor_font_size(self, size: int) -> None:
        self._s.setValue("editor_font_size", max(9, min(26, int(size))))
        self._s.sync()

    # ---- 全局界面字体大小（Alt+Shift++/-，不影响编辑区字号） ----
    def ui_font_size(self, default: int = 12) -> int:
        try:
            v = int(self._s.value("ui_font_size", default))
            return max(9, min(22, v))
        except (TypeError, ValueError):
            return default

    def set_ui_font_size(self, size: int) -> None:
        self._s.setValue("ui_font_size", max(9, min(22, int(size))))
        self._s.sync()
