"""每个 .flow 文件独立的快照历史栈（不含 Qt，可独立单测）。

基于 FlowFile.to_dict() 深拷贝做快照：
- 自动去重：未产生实质数据变化时不压栈、不触发落盘。
- 短窗口合并：同一 coalesce_key 在合并窗口内的连续微调（如连续点 SpinBox）合并为一步。
- 不破坏初始基线：合并只更新栈顶历史点，绝不覆盖索引 0 的初始快照。
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Optional

from .nodes import FlowFile


@dataclass
class _HistoryEntry:
    data: dict
    selected_id: Optional[str] = None
    coalesce_key: Optional[str] = None
    timestamp: float = 0.0


@dataclass
class HistorySnapshot:
    """撤销/重做还原出的状态快照。"""

    flow: FlowFile
    selected_id: Optional[str] = None


class FlowHistory:
    """单个 .flow 标签页的撤销/重做历史栈。"""

    def __init__(self, max_steps: int = 200, coalesce_window: float = 0.6) -> None:
        self.max_steps = max(2, int(max_steps))
        self.coalesce_window = max(0.0, float(coalesce_window))
        self._entries: list[_HistoryEntry] = []
        self._index: int = -1

    def reset(
        self,
        flow: FlowFile,
        selected_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> None:
        """清空历史，以当前 flow 作为初始基线。"""
        ts = time.monotonic() if now is None else float(now)
        self._entries = [
            _HistoryEntry(
                data=copy.deepcopy(flow.to_dict()),
                selected_id=selected_id,
                coalesce_key=None,
                timestamp=ts,
            )
        ]
        self._index = 0

    def record(
        self,
        flow: FlowFile,
        selected_id: Optional[str] = None,
        coalesce_key: Optional[str] = None,
        now: Optional[float] = None,
    ) -> bool:
        """记录一次新状态。有实质数据变化返回 True，无变化返回 False。"""
        ts = time.monotonic() if now is None else float(now)
        data = copy.deepcopy(flow.to_dict())

        if self._index < 0 or not self._entries:
            self._entries = [
                _HistoryEntry(
                    data=data,
                    selected_id=selected_id,
                    coalesce_key=None,
                    timestamp=ts,
                )
            ]
            self._index = 0
            return True

        cur = self._entries[self._index]
        if data == cur.data:
            return False

        # 撤销后再做新修改，清掉重做分支
        if self._index + 1 < len(self._entries):
            del self._entries[self._index + 1 :]

        # 同一 coalesce_key 在时间窗口内连续微调，合并到当前栈顶（不覆盖索引 0）
        if (
            coalesce_key is not None
            and self._index > 0
            and cur.coalesce_key == coalesce_key
            and (ts - cur.timestamp) <= self.coalesce_window
        ):
            self._entries[self._index] = _HistoryEntry(
                data=data,
                selected_id=selected_id,
                coalesce_key=coalesce_key,
                timestamp=ts,
            )
            return True

        self._entries.append(
            _HistoryEntry(
                data=data,
                selected_id=selected_id,
                coalesce_key=coalesce_key,
                timestamp=ts,
            )
        )
        self._index = len(self._entries) - 1

        if len(self._entries) > self.max_steps:
            overflow = len(self._entries) - self.max_steps
            del self._entries[:overflow]
            self._index = max(0, self._index - overflow)

        return True

    @property
    def can_undo(self) -> bool:
        return self._index > 0

    @property
    def can_redo(self) -> bool:
        return 0 <= self._index < len(self._entries) - 1

    @property
    def depth(self) -> int:
        return len(self._entries)

    @property
    def index(self) -> int:
        return self._index

    def _snapshot_at(self, idx: int) -> HistorySnapshot:
        entry = self._entries[idx]
        return HistorySnapshot(
            flow=FlowFile.from_dict(copy.deepcopy(entry.data)),
            selected_id=entry.selected_id,
        )

    def undo(self) -> Optional[HistorySnapshot]:
        if not self.can_undo:
            return None
        self._index -= 1
        return self._snapshot_at(self._index)

    def redo(self) -> Optional[HistorySnapshot]:
        if not self.can_redo:
            return None
        self._index += 1
        return self._snapshot_at(self._index)
