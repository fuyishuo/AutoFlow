"""AutoProject 2.0

分层：
    core/     引擎：窗口、截图、判定、OCR、执行。不含 Qt。
    model/    数据结构与磁盘（.flow 文件）。不含 Qt。
    ui/       Qt 界面，只调 core 与 model。

启动顺序很重要：必须先声明 DPI 感知，再 import 任何截图 / 鼠标 / GUI 库。
见 main.py。
"""
