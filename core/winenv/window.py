"""窗口：按标题找窗口，取客户区，锁尺寸不锁位置。

所有坐标统一为客户区相对坐标（原点 = 客户区左上角）。
前提：进程已声明 DPI 感知（见 dpi.py），于是这里的尺寸都是物理像素。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import win32con
import win32gui


class WindowError(RuntimeError):
    """找不到窗口 / 尺寸不符 / 窗口被最小化。"""


@dataclass(frozen=True)
class ClientBox:
    """客户区在屏幕上的位置与尺寸（物理像素）。"""

    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        return self.left + x, self.top + y


@dataclass(frozen=True)
class WindowHandle:
    hwnd: int
    title: str
    client: ClientBox

    @property
    def size(self) -> tuple[int, int]:
        return self.client.width, self.client.height


def is_screen_mode(title_part: str) -> bool:
    """窗口名写为 None（大小写不敏感）或留空时，以屏幕左上角为原点。"""
    t = (title_part or "").strip().lower()
    return not t or t == "none"


def get_frame_pos(hwnd: int) -> tuple[int, int]:
    """读取窗口外框左上角在屏幕上的坐标（物理像素）。"""
    fl, ft, _, _ = win32gui.GetWindowRect(hwnd)
    return int(fl), int(ft)


def find_window(title_part: str) -> Optional[int]:
    """按标题子串找第一个可见窗口。"""
    hits: list[int] = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            if title_part.lower() in win32gui.GetWindowText(hwnd).lower():
                hits.append(hwnd)
        return True

    win32gui.EnumWindows(cb, hits)
    return hits[0] if hits else None


def get_client_box(hwnd: int) -> ClientBox:
    left, top = win32gui.ClientToScreen(hwnd, (0, 0))
    _, _, w, h = win32gui.GetClientRect(hwnd)
    return ClientBox(left=left, top=top, width=w, height=h)


def focus_window(hwnd: int) -> None:
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # 前台锁定偶发失败，不影响后续操作
        pass


def resolve_window(title_part: str, expect_size: Optional[tuple[int, int]] = None) -> WindowHandle:
    """按标题找窗口并校验客户区尺寸。不符直接抛 WindowError。"""
    if not title_part.strip():
        raise WindowError("没有填写窗口标题")

    hwnd = find_window(title_part)
    if not hwnd:
        raise WindowError(f"找不到标题包含 {title_part!r} 的可见窗口")

    if win32gui.IsIconic(hwnd):
        raise WindowError(f"窗口 {title_part!r} 被最小化，请先还原")

    client = get_client_box(hwnd)
    handle = WindowHandle(hwnd=hwnd, title=win32gui.GetWindowText(hwnd), client=client)

    if expect_size:
        ew, eh = expect_size
        if client.width != ew or client.height != eh:
            raise WindowError(
                f"客户区尺寸不符：当前 {client.width}x{client.height}，"
                f"要求 {ew}x{eh}（物理像素）。请调整窗口尺寸。"
            )
    return handle


def set_client_size(hwnd: int, width: int, height: int) -> ClientBox:
    """把窗口的**客户区**调整成 width x height，返回调整后的客户区。

    MoveWindow 设的是外框尺寸，所以要先把"客户区->外框"的差值算出来：
        delta_w = 外框宽 - 客户区宽
        delta_h = 外框高 - 客户区高
    这个差值就是边框 + 标题栏的厚度。
    """
    # 先记下当前外框位置，最后原样放回去（规范化会挪位置）
    fx, fy, fx2, fy2 = win32gui.GetWindowRect(hwnd)

    win32gui.MoveWindow(hwnd, 0, 0, 100, 100, True)  # 规范化一次，便于量取边框
    wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
    _, _, cw, ch = win32gui.GetClientRect(hwnd)
    dw = (wr - wl) - cw
    dh = (wb - wt) - ch

    win32gui.MoveWindow(hwnd, fx, fy, width + dw, height + dh, True)
    return get_client_box(hwnd)


def wait_client_size(hwnd: int, timeout: float = 0.6) -> ClientBox:
    """等窗口尺寸稳定下来再返回。

    某些窗口（模拟器 / 有宽高比约束的）会在 MoveWindow 之后异步修正尺寸，
    立刻读会被骗，所以要等到连续几次读数一致。
    """
    import time

    deadline = time.time() + max(0.0, timeout)
    last = get_client_box(hwnd)
    stable = 0
    while time.time() < deadline:
        time.sleep(0.05)
        cur = get_client_box(hwnd)
        if cur.width == last.width and cur.height == last.height:
            stable += 1
            if stable >= 2:
                return cur
        else:
            stable = 0
        last = cur
    return last


def fit_client_size(hwnd: int, width: int, height: int, tries: int = 3) -> ClientBox:
    """把客户区调到 width x height。

    某些窗口对外框有吸附/最小限制，一次调不准，所以按误差补偿重试。
    注意：原始目标 width/height 保持不变，补偿量单独累计。
    """
    target_w, target_h = int(width), int(height)
    # 实际下发给 MoveWindow 的尺寸（含补偿）
    ask_w, ask_h = target_w, target_h

    box = wait_client_size(hwnd)
    for _ in range(max(1, int(tries))):
        if box.width == target_w and box.height == target_h:
            return box
        set_client_size(hwnd, ask_w, ask_h)
        box = wait_client_size(hwnd)
        if box.width == target_w and box.height == target_h:
            return box
        # 差多少补多少：ask 再加上这次没达到的部分
        ask_w += (target_w - box.width)
        ask_h += (target_h - box.height)
    return box


@dataclass(frozen=True)
class WindowSnapshot:
    """窗口的完整位置快照（外框 + 客户区）。"""

    hwnd: int
    title: str
    frame: tuple[int, int, int, int]    # left, top, right, bottom
    client: tuple[int, int, int, int]   # left, top, right, bottom

    @property
    def frame_pos(self) -> tuple[int, int]:
        return self.frame[0], self.frame[1]

    @property
    def frame_size(self) -> tuple[int, int]:
        l, t, r, b = self.frame
        return r - l, b - t

    @property
    def client_pos(self) -> tuple[int, int]:
        return self.client[0], self.client[1]

    @property
    def client_size(self) -> tuple[int, int]:
        l, t, r, b = self.client
        return r - l, b - t


def snapshot(hwnd: int) -> WindowSnapshot:
    """读取窗口当前的外框与客户区位置。"""
    fl, ft, fr, fb = win32gui.GetWindowRect(hwnd)
    cl, ct = win32gui.ClientToScreen(hwnd, (0, 0))
    _, _, cw, ch = win32gui.GetClientRect(hwnd)
    return WindowSnapshot(
        hwnd=hwnd,
        title=win32gui.GetWindowText(hwnd),
        frame=(fl, ft, fr, fb),
        client=(cl, ct, cl + cw, ct + ch),
    )


def restore_snapshot(hwnd: int, frame_pos: tuple[int, int],
                     frame_size: tuple[int, int]) -> WindowSnapshot:
    """按外框位置与尺寸还原窗口，返回还原后的快照。"""
    x, y = frame_pos
    w, h = frame_size
    win32gui.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True)
    return snapshot(hwnd)


def move_frame_to(hwnd: int, x: int, y: int) -> WindowSnapshot:
    """只移动，不改尺寸。"""
    fl, ft, fr, fb = win32gui.GetWindowRect(hwnd)
    win32gui.MoveWindow(hwnd, int(x), int(y), fr - fl, fb - ft, True)
    return snapshot(hwnd)
