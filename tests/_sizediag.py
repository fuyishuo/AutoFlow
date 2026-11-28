"""诊断：主窗口的最小尺寸是谁撑大的。不修改任何项目文件。

运行：.venv\\Scripts\\python.exe _sizediag.py
"""
import os
import pathlib
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()  # 必须在 import PySide6 之前

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

MIN_SHOW_W = 100


def eff_size(w: QWidget) -> tuple[int, int]:
    hint = w.minimumSizeHint()
    m = w.minimumSize()
    return (
        m.width() if m.width() > 0 else hint.width(),
        m.height() if m.height() > 0 else hint.height(),
    )


def walk(w: QWidget, depth: int, rows: list) -> None:
    ew, eh = eff_size(w)
    rows.append(
        (
            depth,
            type(w).__name__,
            w.objectName(),
            ew,
            eh,
            w.minimumSizeHint().width(),
            w.minimumSize().width(),
        )
    )
    for c in w.children():
        if isinstance(c, QWidget) and not c.isWindow():
            walk(c, depth + 1, rows)


def main() -> None:
    app = QApplication(sys.argv)

    # 用临时工作区，避免依赖用户真实数据
    import tempfile

    tmp = tempfile.mkdtemp(prefix="ap2size_")
    ws_root = pathlib.Path(tmp)
    from AutoProject.model.nodes import FlowFile, Node, A_CLICK, A_WAIT, N_ACTION
    from AutoProject.model.workspace import Workspace

    ws = Workspace(ws_root)
    ws.ensure()
    ws.write_flow(
        ws_root / "demo.flow",
        FlowFile(
            name="demo",
            nodes=[
                Node(type=N_ACTION, action=A_CLICK, point=[1, 1]),
                Node(type=N_ACTION, action=A_WAIT, seconds=1.0),
            ],
        ),
    )

    from AutoProject.ui.main_window import MainWindow

    win = MainWindow()
    win.ws = ws
    win.cb_ws.setCurrentText(str(ws_root))
    win.tree.set_workspace(ws)
    win.open_flow(ws_root / "demo.flow")
    win.show()
    app.processEvents()

    mh, ms = win.minimumSizeHint(), win.minimumSize()
    lay = win.centralWidget().layout()
    print("=== 主窗口 ===")
    print(f"minimumSizeHint = {mh.width()}x{mh.height()}")
    print(f"minimumSize     = {ms.width()}x{ms.height()}")
    print(f"central layout  = {lay.minimumSize().width()}x{lay.minimumSize().height()}")
    print(f"当前实际尺寸    = {win.width()}x{win.height()}")

    print("\n=== 主体三栏（含最小尺寸/hint） ===")
    for i in range(win.hsplit.count()):
        w = win.hsplit.widget(i)
        ew, eh = eff_size(w)
        print(
            f"  {type(w).__name__:<14} 有效={ew}x{eh}"
            f"  hint={w.minimumSizeHint().width()}x{w.minimumSizeHint().height()}"
            f"  显式最小={w.minimumSize().width()}x{w.minimumSize().height()}"
        )

    rows: list = []
    walk(win, 0, rows)
    print(f"\n=== 有效最小宽度 >= {MIN_SHOW_W} 的控件（按宽度降序） ===")
    big = [r for r in rows if r[3] >= MIN_SHOW_W]
    big.sort(key=lambda r: -r[3])
    for depth, cls, name, ew, eh, hint_w, min_w in big[:20]:
        print(
            f"{'  ' * min(depth, 8)}{cls} {name or ''}"
            f"  有效={ew}x{eh}  hint宽={hint_w}  显式最小宽={min_w}"
        )

    print("\n=== 有效最小高度 >= 80 的控件（按高度降序） ===")
    tall = [r for r in rows if r[4] >= 80]
    tall.sort(key=lambda r: -r[4])
    for depth, cls, name, ew, eh, hint_w, min_w in tall[:15]:
        print(f"{'  ' * min(depth, 8)}{cls} {name or ''}  有效={ew}x{eh}")

    print("\n=== 顶栏两行各控件宽度 ===")
    for li in range(lay.count()):
        item = lay.itemAt(li)
        sub = item.layout()
        if sub is None:
            continue
        print(f"  [布局 {li}]")
        total = 0
        for i in range(sub.count()):
            w = sub.itemAt(i).widget()
            if w is None:
                continue
            ew, _ = eff_size(w)
            total += ew
            txt = w.text() if isinstance(w, (QPushButton, QLabel)) else ""
            pol = w.sizePolicy().horizontalPolicy()
            pol_name = {
                QSizePolicy.Fixed: "Fixed",
                QSizePolicy.Minimum: "Minimum",
                QSizePolicy.Maximum: "Maximum",
                QSizePolicy.Preferred: "Preferred",
                QSizePolicy.Expanding: "Expanding",
                QSizePolicy.MinimumExpanding: "MinExpanding",
                QSizePolicy.Ignored: "Ignored",
            }.get(pol, str(pol))
            print(f"    [{i:2d}] {type(w).__name__:<22} {ew:5d}  {pol_name:<14} {txt}")
        print(f"    小计 ≈ {total}")

    # 尝试缩到 700x500，看实际能到多小
    print("\n=== 尝试 resize(700,500) ===")
    win.resize(700, 500)
    app.processEvents()
    print(f"  请求 700x500 → 实际 {win.width()}x{win.height()}")

    win.close()


if __name__ == "__main__":
    main()
