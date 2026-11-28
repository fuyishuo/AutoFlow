# -*- coding: utf-8 -*-
"""窗口配置 + 工作区初值 自检。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.ui.main_window import MainWindow  # noqa: E402
from AutoProject.ui.settings import WindowProfile, WindowProfileStore  # noqa: E402

app = QApplication(sys.argv)
ok, bad = [], []


def check(name, cond):
    (ok if cond else bad).append(name)


st = WindowProfileStore()
st.clear()
for p in st.recent_workspaces():
    st.remove_workspace(p)

check("empty profiles", st.items() == [])

p1 = WindowProfile("Phone-3802c8f6", 443, 981)
p2 = WindowProfile("LDPlayer", 461, 1028)
st.add(p1)
st.add(p2)
check("two profiles", st.items() == [p2, p1])

# 同标题不同尺寸算不同条目
p3 = WindowProfile("Phone-3802c8f6", 500, 900)
st.add(p3)
check("same title diff size", len(st.items()) == 3)

# 完全重复应去重并提前
st.add(p1)
items = st.items()
check("dedup exact", len(items) == 3 and items[0] == p1)

st.remove(p3)
check("remove exact", len(st.items()) == 2)

# 工作区历史
st.add_workspace("D:/a")
st.add_workspace("D:/b")
st.add_workspace("D:/a")
check("ws dedup order", st.recent_workspaces() == ["D:/a", "D:/b"])
st.remove_workspace("D:/a")
check("ws remove", st.recent_workspaces() == ["D:/b"])

# 主窗口初值
w = MainWindow(dpi_mode="test")
w.show()
app.processEvents()

check("profile bar exists", w.profile_bar is not None)
w.profile_bar.load_profile(p2)
check("load title", w.profile_bar.title() == "LDPlayer")
check("load size", w.profile_bar.size() == (461, 1028))

w.profile_bar.remember()
check("remember adds", any(x.title == "LDPlayer" for x in st.items()))

# 选历史项应同时切标题和尺寸
w.profile_bar._choose(p1)
check("choose switches title", w.profile_bar.title() == "Phone-3802c8f6")
check("choose switches size", w.profile_bar.size() == (443, 981))

# 检测真实客户区（依赖真实窗口，可能没有）
real = w._detect_client_size("Phone-3802c8f6")
print("detected client size:", real)

# 工作区下拉
w._reload_ws_combo()
check("ws combo filled", w.cb_ws.count() >= 1)

# 清理
st.clear()
for x in st.recent_workspaces():
    st.remove_workspace(x)

print("PASS:", ok)
print("FAIL:", bad)
raise SystemExit(1 if bad else 0)
