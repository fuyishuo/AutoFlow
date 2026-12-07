# -*- coding: utf-8 -*-
"""assets 展示、图片引用扫描（含 if/elif/check）与一键清理无引用图片离屏自检。"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent))

from AutoFlow.core.winenv.dpi import ensure_dpi_aware  # noqa: E402

ensure_dpi_aware()

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from AutoFlow.model.nodes import (  # noqa: E402
    C_TEMPLATE,
    CheckCase,
    CondItem,
    Condition,
    FlowFile,
    IfBranch,
    N_CHECK,
    N_IF,
    Node,
)
from AutoFlow.model.workspace import Workspace  # noqa: E402
from AutoFlow.ui.file_tree import ROLE_IS_ASSET, ROLE_IS_ASSET_DIR, AssetUsageDialog, FileTree  # noqa: E402

app = QApplication(sys.argv)
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))


with tempfile.TemporaryDirectory() as td:
    ws = Workspace(root=pathlib.Path(td) / "ws")
    ws.ensure()

    # 放 3 张真实小 png：used_if.png（在 if + check 里引用）、used_elif.png（在 elif 里引用）、orphan.png（无引用）
    img = QImage(16, 16, QImage.Format_RGB32)
    img.fill(0xFF3B82F6)
    for fname in ("used_if.png", "used_elif.png", "orphan.png"):
        img.save(str(ws.assets_dir / fname), "PNG")

    fp = ws.new_flow(ws.root, "demo")
    flow = FlowFile(
        nodes=[
            Node(
                type=N_IF,
                note="主判断",
                cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="used_if.png")]),
                elifs=[
                    IfBranch(
                        cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="used_elif.png")]),
                        body=[],
                    )
                ],
            ),
            Node(
                type=N_CHECK,
                cases=[
                    CheckCase(
                        name="情况1",
                        cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="used_if.png")]),
                    )
                ],
            ),
        ]
    )
    ws.write_flow(fp, flow)

    assets = [p.name for p in ws.list_assets()]
    check("list_assets 列出全部 3 张图片", assets == ["orphan.png", "used_elif.png", "used_if.png"], str(assets))

    refs_if = ws.find_asset_references("used_if.png")
    refs_elif = ws.find_asset_references("used_elif.png")
    refs_orphan = ws.find_asset_references("orphan.png")
    check("used_if.png 查到 2 处引用（if + check）", len(refs_if) == 2, f"len={len(refs_if)}")
    check("used_elif.png 查到 1 处引用（elif）", len(refs_elif) == 1)
    check("orphan.png 无引用", len(refs_orphan) == 0)

    unused = [p.name for p in ws.find_unused_assets()]
    check("find_unused_assets 仅返回 orphan.png", unused == ["orphan.png"], str(unused))

    # FileTree 显示 assets 目录与未引用标记
    ft = FileTree()
    ft.set_workspace(ws)
    root_it = ft.topLevelItem(0)
    asset_dir_items = [
        root_it.child(i)
        for i in range(root_it.childCount())
        if root_it.child(i).data(0, ROLE_IS_ASSET_DIR)
    ]
    check("FileTree 显示 assets 分组", len(asset_dir_items) == 1)
    ad = asset_dir_items[0]
    check("assets 分组包含 3 个图片项", ad.childCount() == 3)
    labels = [ad.child(i).text(0) for i in range(ad.childCount())]
    check("未引用图片带 (未引用) 标注", any("orphan.png (未引用)" in s for s in labels), str(labels))
    check("文件树图片项带有真实缩略图 QIcon", not ad.child(0).icon(0).isNull())

    # 滚轮/切图弹窗导航
    dlg = AssetUsageDialog(ws, ws.list_assets(), start_index=0)
    check("弹窗初始显示第 0 张", dlg.current_path() is not None and dlg.current_path().name == "orphan.png")
    dlg.step(1)
    check("切到下一张", dlg.current_path() is not None and dlg.current_path().name == "used_elif.png")
    dlg.step(-1)
    check("切回上一张", dlg.current_path() is not None and dlg.current_path().name == "orphan.png")
    dlg.close()

    # 图片重命名 + 全工作区引用重构
    new_p, hits = ws.rename_asset(ws.assets_dir / "used_if.png", "info_btn")
    check("重命名自动保留 .png 后缀", new_p.name == "info_btn.png" and new_p.is_file())
    check("同步重构 2 处模板引用（if + check）", hits >= 2, f"hits={hits}")
    reloaded = ws.read_flow(fp)
    check("磁盘 .flow 已更新为 info_btn.png",
          reloaded.nodes[0].cond.items[0].template == "info_btn.png"
          and reloaded.nodes[1].cases[0].cond.items[0].template == "info_btn.png")

    clicked_paths: list[pathlib.Path] = []
    ft.asset_clicked.connect(clicked_paths.append)
    ft._on_click(ad.child(0), 0)
    check("点击 assets 图片发出 asset_clicked 信号", len(clicked_paths) == 1 and clicked_paths[0].name == "orphan.png")

    # 一键清理无引用图片
    removed = [p.name for p in ws.delete_unused_assets()]
    check("delete_unused_assets 仅删除 orphan.png", removed == ["orphan.png"])
    check("清理后剩余 2 张被引用图片", [p.name for p in ws.list_assets()] == ["info_btn.png", "used_elif.png"])

    # ---- 新建顶层项目文件夹自动在 assets/ 下建同名目录 + 一键归类旧图 + 重命名同步 ----
    proj_dir = ws.new_folder(ws.root, "ab2")
    check("新建顶层文件夹 ab2 自动生成 assets/ab2/", (ws.assets_dir / "ab2").is_dir())
    sub_dir = ws.new_folder(proj_dir, "flows")
    check("新建二级子文件夹不建多余 assets 子目录", not (ws.assets_dir / "flows").exists())

    # 放一张旧图在根目录并由 ab2/flows/t.flow 引用 -> 一键归类到 assets/ab2/
    img.save(str(ws.assets_dir / "old_root.png"), "PNG")
    ab2_fp = ws.new_flow(sub_dir, "t")
    ws.write_flow(
        ab2_fp,
        FlowFile(
            nodes=[
                Node(
                    type=N_IF,
                    cond=Condition(items=[CondItem(name="项1", kind=C_TEMPLATE, template="old_root.png")]),
                )
            ]
        ),
    )
    moved = ws.organize_root_assets()
    check("organize_root_assets 把 old_root.png 归类到 ab2/",
          any(o == "old_root.png" and n == "ab2/old_root.png" for o, n, _ in moved), str(moved))
    check("归类后磁盘文件移入 assets/ab2/", (ws.assets_dir / "ab2" / "old_root.png").is_file())
    check("归类后 ab2/flows/t.flow 引用已更新",
          ws.read_flow(ab2_fp).nodes[0].cond.items[0].template == "ab2/old_root.png")

    # 重命名顶层项目 ab2 -> ab3，同步重命名 assets/ab2/ -> assets/ab3/ 并重构模板引用
    ws.rename(proj_dir, "ab3")
    check("重命名顶层文件夹同步重命名 assets/ab3/", (ws.assets_dir / "ab3" / "old_root.png").is_file())
    check("重命名顶层文件夹同步重构模板引用前缀",
          ws.read_flow(ws.root / "ab3" / "flows" / "t.flow").nodes[0].cond.items[0].template == "ab3/old_root.png")

ok_all = True
for name, ok, detail in results:
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" ({detail})" if detail else ""))
    if not ok:
        ok_all = False

sys.exit(0 if ok_all else 1)
