"""入口。

关键：ensure_dpi_aware() 必须在 import PySide6 / pyautogui / mss 之前执行，
否则 Qt 会抢先决定 DPI 模式，之后改不动，坐标就会偏。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

# ---- 第 1 步：DPI（绝对要在所有截图 / GUI 库之前）----
from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

_DPI_MODE = ensure_dpi_aware()

# ---- 第 2 步：其余依赖 ----
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.ui.main_window import MainWindow  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("AutoProject")

    win = MainWindow(dpi_mode=_DPI_MODE)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
