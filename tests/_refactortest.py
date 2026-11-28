# -*- coding: utf-8 -*-
"""文件结构变动时的引用重构（预览、移动/改名同步已打开标签页、删除警示、失效引用扫描）自检（offscreen）。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoProject.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoProject.model.nodes import CheckCase, FlowFile, N_CALL, N_CHECK, N_IF, Node  # noqa: E402
from AutoProject.model.workspace import Workspace  # noqa: E402
from AutoProject.ui.file_tree import _DanglingRefsDialog, _RefactorPreviewDialog  # noqa: E402
from AutoProject.ui.main_window import MainWindow  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td))
    ws.ensure()

    d_comp = ws.new_folder(ws.root, "components")
    d_flows = ws.new_folder(ws.root, "flows")
    sub_fp = ws.new_flow(d_comp, "回主页")

    # main.flow 在顶层和嵌套的 if / check.cases 里分别引用回主页（含不带 .flow 后缀的写法）
    main_fp = d_flows / "主流程.flow"
    ws.write_flow(
        main_fp,
        FlowFile(
            name="主流程",
            nodes=[
                Node(type=N_CALL, ref="components/回主页"),
                Node(
                    type=N_IF,
                    then=[Node(type=N_CALL, ref="components/回主页.flow")],
                ),
                Node(
                    type=N_CHECK,
                    cases=[
                        CheckCase(name="情况1", body=[Node(type=N_CALL, ref="components/回主页.flow")])
                    ],
                ),
            ],
        ),
    )

    # ---------------- 1) preview_refactor（只预览不改盘） ----------------
    print("== 1) preview_refactor ==")
    hits = ws.preview_refactor(sub_fp, d_flows / "回主页.flow")
    check("预览命中 3 处引用", len(hits) == 3, str(len(hits)))
    check("预览新路径正确", all(h.new_ref == "flows/回主页.flow" for h in hits), str(hits))
    check("预览不改磁盘文件", sub_fp.exists() and ws.read_flow(main_fp).nodes[0].ref == "components/回主页")

    # 预览弹窗构造无异常
    dlg = _RefactorPreviewDialog("移动", ws.rel(sub_fp), "flows/回主页.flow", hits)
    check("重构预览弹窗正常构造", dlg.windowTitle().startswith("移动"))

    # ---------------- 2) find_references（删除前警示） ----------------
    print("\n== 2) find_references ==")
    refs_file = ws.find_references(sub_fp)
    refs_dir = ws.find_references(d_comp)
    check("find_references(文件) 找到 3 处", len(refs_file) == 3)
    check("find_references(目录) 找到 3 处", len(refs_dir) == 3)

    # ---------------- 3) MainWindow 打开标签页内存同步 + 不被自动保存覆盖回去 ----------------
    print("\n== 3) MainWindow 已打开标签页同步重构 ==")
    w = MainWindow(dpi_mode="offscreen")
    w.set_workspace(ws.root)
    w.open_flow(main_fp)
    tab_main = w.current_tab
    w.open_flow(sub_fp)
    tab_sub = w.current_tab

    # 模拟跨目录移动 components/回主页.flow -> flows/回主页.flow
    w.tree.before_mutate.emit()
    new_sub = ws.move(sub_fp, d_flows)
    w.tree.path_moved.emit(sub_fp, new_sub)

    check("被移动标签页路径更新", tab_sub.path.resolve() == new_sub.resolve())
    check(
        "已打开的 main 标签页内存中 3 处引用全部同步更新",
        tab_main.nodes.flow.nodes[0].ref == "flows/回主页.flow"
        and tab_main.nodes.flow.nodes[1].then[0].ref == "flows/回主页.flow"
        and tab_main.nodes.flow.nodes[2].cases[0].body[0].ref == "flows/回主页.flow",
    )

    # 在 main 标签页里再做一次普通修改并落盘，确认不会把引用覆盖回旧路径
    tab_main.nodes.flow.nodes[0].note = "回主页"
    w.commit_edit(tab_main)
    w.flush_all()
    check("后续自动保存保持新引用不被覆盖", ws.read_flow(main_fp).nodes[0].ref == "flows/回主页.flow")

    # 目录重命名：flows -> v2
    new_dir = ws.rename(d_flows, "v2")
    w.tree.path_moved.emit(d_flows, new_dir)
    check("目录改名后两个已打开标签页路径都更新", tab_main.path.parent.name == "v2" and tab_sub.path.parent.name == "v2")
    check("目录改名后内存引用更新为 v2/回主页.flow", tab_main.nodes.flow.nodes[0].ref == "v2/回主页.flow")

    # ---------------- 4) 删除文件自动关闭孤儿标签页 + 断链扫描 ----------------
    print("\n== 4) 删除关闭标签页与断链扫描 ==")
    del_target = tab_sub.path
    ws.delete(del_target)
    w.tree.path_deleted.emit(del_target)
    open_paths = [w.tabs.widget(i).path.resolve() for i in range(w.tabs.count())]
    check("删除后自动关闭已打开的孤儿标签页", del_target.resolve() not in open_paths and not del_target.exists())

    bad = ws.find_dangling_refs()
    check("断链扫描检出 3 处失效引用", len(bad) == 3, str(bad))

    opened: list[pathlib.Path] = []
    ddlg = _DanglingRefsDialog(ws, bad, on_open=opened.append)
    # 模拟双击第一条失效引用
    from PySide6.QtWidgets import QListWidget
    lb = ddlg.findChild(QListWidget)
    ddlg._open_item(lb.item(0))
    check("双击断链条目可打开对应流", len(opened) == 1 and opened[0].resolve() == tab_main.path.resolve())

    w.close()

# ---------------- 汇总 ----------------
print("\n" + "=" * 50)
ok_cnt = sum(1 for _, ok, _ in results if ok)
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {name}" + (f"  ({detail})" if detail else ""))
print(f"\n结果：{ok_cnt}/{len(results)} 通过")
sys.exit(0 if ok_cnt == len(results) else 1)
