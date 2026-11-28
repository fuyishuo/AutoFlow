"""工作区：一个文件夹，里面是 .flow 文件和 assets/。

    AutoData/
      ab2/
        components/
          翻牌.flow
          清除数据.flow
        flows/
          宝箱翻牌.flow
      assets/
        3fa1c2.png      ← 模板图、拖进来的图片

约束：
    - .flow 文件可以放在任意子文件夹，层级由你决定。
    - 文件之间用"相对工作区根的路径"互相引用（可带也可以不带 .flow 后缀）。
    - assets/ 下的图片按文件名引用，拖进画面区的图会复制到这里。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .nodes import FlowFile, new_id


class WorkspaceError(RuntimeError):
    pass


FLOW_EXT = ".flow"
ASSETS_DIR = "assets"
ORDER_FILE = ".order.json"

# 文件名里不允许的字符
_BAD_NAME = re.compile(r'[\\/:*?"<>|]')


def valid_name(name: str) -> bool:
    return bool(name.strip()) and not _BAD_NAME.search(name)


@dataclass
class TreeEntry:
    """文件树的一项。"""

    path: Path
    name: str
    is_dir: bool
    name_no_ext: str = ""


@dataclass(frozen=True)
class RefHit:
    """一条受影响的引用记录（用于重构预览与删除警示）。"""

    file: Path
    file_rel: str
    old_ref: str
    new_ref: str = ""


@dataclass
class Workspace:
    root: Path
    recent: list[str] = field(default_factory=list)

    @property
    def assets_dir(self) -> Path:
        return self.root / ASSETS_DIR

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)

    # ---------------- 路径 ----------------
    def rel(self, p: Path) -> str:
        """转成相对工作区根、用 / 分隔的路径。"""
        return p.resolve().relative_to(self.root.resolve()).as_posix()

    def abs(self, rel: str) -> Path:
        return (self.root / rel).resolve()

    def normalize_ref(self, ref: str) -> str:
        """引用路径归一化：补 .flow 后缀，统一分隔符。"""
        ref = ref.replace("\\", "/").strip()
        if not ref.endswith(FLOW_EXT):
            ref += FLOW_EXT
        return ref

    # ---------------- 文件夹自定义排序（持久化到 .order.json） ----------------
    def _order_path(self) -> Path:
        return self.root / ORDER_FILE

    def _folder_key(self, folder: Path) -> str:
        fr = folder.resolve()
        rr = self.root.resolve()
        if fr == rr:
            return ""
        try:
            return fr.relative_to(rr).as_posix()
        except ValueError:
            return ""

    def _load_orders(self) -> dict[str, list[str]]:
        p = self._order_path()
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}

    def _save_orders(self, orders: dict[str, list[str]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._order_path().write_text(
            json.dumps(orders, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def reorder(self, folder: Path, src_name: str, index: int) -> bool:
        """调整 folder 内 src_name 的显示顺序并持久化到 .order.json。"""
        entries = self.tree(folder)
        names = [e.name for e in entries]
        if src_name not in names:
            return False
        old_idx = names.index(src_name)
        index = max(0, min(index, len(names)))
        if old_idx < index:
            index -= 1
        if index == old_idx:
            return False
        names.pop(old_idx)
        names.insert(index, src_name)
        orders = self._load_orders()
        orders[self._folder_key(folder)] = names
        self._save_orders(orders)
        return True

    def _update_order_on_rename(self, old_path: Path, new_path: Path, is_dir: bool) -> None:
        orders = self._load_orders()
        if not orders:
            return
        changed = False
        parent_key = self._folder_key(old_path.parent)
        if parent_key in orders and old_path.name in orders[parent_key]:
            orders[parent_key] = [
                new_path.name if x == old_path.name else x for x in orders[parent_key]
            ]
            changed = True
        if is_dir:
            old_key = self._folder_key(old_path)
            new_key = self._folder_key(new_path)
            updated: dict[str, list[str]] = {}
            for k, v in orders.items():
                if k == old_key:
                    updated[new_key] = v
                    changed = True
                elif k.startswith(old_key + "/"):
                    updated[new_key + k[len(old_key):]] = v
                    changed = True
                else:
                    updated[k] = v
            orders = updated
        if changed:
            self._save_orders(orders)

    def _update_order_on_move(self, old_path: Path, new_path: Path, is_dir: bool) -> None:
        orders = self._load_orders()
        if not orders:
            return
        changed = False
        old_pk = self._folder_key(old_path.parent)
        if old_pk in orders and old_path.name in orders[old_pk]:
            orders[old_pk] = [x for x in orders[old_pk] if x != old_path.name]
            changed = True
        new_pk = self._folder_key(new_path.parent)
        if new_pk in orders and new_path.name not in orders[new_pk]:
            orders[new_pk].append(new_path.name)
            changed = True
        if is_dir:
            old_key = self._folder_key(old_path)
            new_key = self._folder_key(new_path)
            updated: dict[str, list[str]] = {}
            for k, v in orders.items():
                if k == old_key:
                    updated[new_key] = v
                    changed = True
                elif k.startswith(old_key + "/"):
                    updated[new_key + k[len(old_key):]] = v
                    changed = True
                else:
                    updated[k] = v
            orders = updated
        if changed:
            self._save_orders(orders)

    # ---------------- 文件树 ----------------
    def tree(self, folder: Path, depth: int = 0, max_depth: int = 8) -> list[TreeEntry]:
        """列出某文件夹的内容：优先按 .order.json 顺序，未记录项按文件夹在前、名称排序。"""
        if depth > max_depth:
            return []
        out: list[TreeEntry] = []
        orders = self._load_orders()
        order_list = orders.get(self._folder_key(folder), [])
        order_idx = {name: i for i, name in enumerate(order_list)}
        fallback_rank = len(order_list)
        try:
            items = sorted(
                folder.iterdir(),
                key=lambda p: (
                    order_idx.get(p.name, fallback_rank),
                    not p.is_dir(),
                    p.name.lower(),
                ),
            )
        except OSError:
            return out

        for p in items:
            if p.name.startswith("."):
                continue
            if p.is_dir():
                if p.name == ASSETS_DIR and p.parent == self.root:
                    continue  # assets 内部不显示在树里
                out.append(TreeEntry(path=p, name=p.name, is_dir=True))
            elif p.suffix == FLOW_EXT:
                out.append(
                    TreeEntry(
                        path=p,
                        name=p.name,
                        is_dir=False,
                        name_no_ext=p.stem,
                    )
                )
        return out

    def list_all_flows(self) -> list[Path]:
        return sorted(self.root.rglob(f"*{FLOW_EXT}"))

    # ---------------- 新建 / 改名 / 删除 ----------------
    def new_folder(self, parent: Path, name: str) -> Path:
        if not valid_name(name):
            raise WorkspaceError(f"文件夹名不合法：{name!r}")
        p = parent / name
        if p.exists():
            raise WorkspaceError(f"已存在：{name}")
        p.mkdir(parents=True)
        return p

    def new_flow(self, parent: Path, name: str) -> Path:
        if not valid_name(name):
            raise WorkspaceError(f"文件名不合法：{name!r}")
        p = parent / f"{name}{FLOW_EXT}"
        if p.exists():
            raise WorkspaceError(f"已存在：{name}{FLOW_EXT}")
        self.write_flow(p, FlowFile(name=name))
        return p

    def rename(self, p: Path, new_name: str) -> Path:
        if not valid_name(new_name):
            raise WorkspaceError(f"名字不合法：{new_name!r}")
        if p.is_dir():
            target = p.parent / new_name
        else:
            target = p.parent / f"{new_name}{FLOW_EXT}"
        if target.exists():
            raise WorkspaceError(f"已存在：{target.name}")

        is_dir = p.is_dir()
        old_rel = self.rel(p)
        p.rename(target)
        new_rel = self.rel(target)

        if is_dir:
            # 目录改名后，所有引用该目录下文件的地方都要跟着改
            self._rewrite_refs(old_rel + "/", new_rel + "/")
        else:
            self._rewrite_file_ref(old_rel, new_rel)
        self._update_order_on_rename(p, target, is_dir)
        return target

    def move(self, src: Path, dst_dir: Path) -> Path:
        """把文件或文件夹移动到 dst_dir 下，并自动重写所有指向它的引用。"""
        src_r = src.resolve()
        dst_r = dst_dir.resolve()
        if not src_r.exists():
            raise WorkspaceError(f"源路径不存在：{src.name}")
        if not dst_r.is_dir():
            raise WorkspaceError(f"目标不是文件夹：{dst_dir.name}")
        if src_r == self.root.resolve():
            raise WorkspaceError("不能移动工作区根目录")
        if src_r.parent == dst_r:
            return src
        if src_r.is_dir() and (dst_r == src_r or src_r in dst_r.parents):
            raise WorkspaceError("不能把文件夹移动到自身或子文件夹中")

        target = dst_r / src_r.name
        if target.exists():
            raise WorkspaceError(f"目标文件夹已存在同名项：{target.name}")

        is_dir = src_r.is_dir()
        old_rel = self.rel(src_r)
        shutil.move(str(src_r), str(target))
        new_rel = self.rel(target)

        if is_dir:
            self._rewrite_refs(old_rel + "/", new_rel + "/")
        else:
            self._rewrite_file_ref(old_rel, new_rel)
        self._update_order_on_move(src_r, target, is_dir)
        return target

    def delete(self, p: Path) -> None:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()

    # ---------------- 读写 flow ----------------
    def read_flow(self, p: Path) -> FlowFile:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise WorkspaceError(f"{p.name} 不是合法的 JSON：{e}") from e
        return FlowFile.from_dict(d, fallback_name=p.stem)

    def write_flow(self, p: Path, flow: FlowFile) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(flow.to_dict(), ensure_ascii=False, indent=2)
        tmp = p.parent / f".{p.name}.{new_id()}.tmp"
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, p)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # ---------------- assets ----------------
    def import_asset(self, src: Path) -> str:
        """把外部图片复制进 assets/，返回文件名。"""
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix.lower() or ".png"
        name = f"{new_id()}{ext}"
        shutil.copy2(src, self.assets_dir / name)
        return name

    def asset_path(self, name: str) -> Path:
        return self.assets_dir / name

    # ---------------- 引用扫描与重构 ----------------
    def _iter_call_nodes(self, flow: FlowFile):
        def walk(nodes):
            for n in nodes:
                if n.type == "call" and n.ref:
                    yield n
                yield from walk(n.then)
                yield from walk(n.otherwise)
                yield from walk(n.body)
                yield from walk(n.max_body)
                yield from walk(n.break_body)
                for c in n.cases:
                    yield from walk(c.body)

        yield from walk(flow.nodes)

    def _collect_refs(self, flow: FlowFile) -> list[str]:
        return [n.ref for n in self._iter_call_nodes(flow)]

    def _compute_new_ref(
        self, ref: str, old_rel: str, new_rel: str, is_dir: bool
    ) -> Optional[str]:
        """若 ref 命中 old_rel（目录前缀或单个文件），返回重构后的新 ref；否则返回 None。"""
        norm_r = self.normalize_ref(ref).lstrip("/")
        if is_dir:
            old_prefix = old_rel.replace("\\", "/").strip("/") + "/"
            new_prefix = new_rel.replace("\\", "/").strip("/") + "/"
            if norm_r.startswith(old_prefix):
                return new_prefix + norm_r[len(old_prefix):]
            return None
        old_norm = self.normalize_ref(old_rel).lstrip("/")
        new_norm = self.normalize_ref(new_rel).lstrip("/")
        if norm_r == old_norm:
            return new_norm
        return None

    def rewrite_flow_refs(
        self, flow: FlowFile, old_path: Path, new_path: Path, is_dir: bool
    ) -> int:
        """在内存中重写 flow 内所有指向 old_path 的 call 引用，返回改写条数。"""
        old_rel = self.rel(old_path)
        new_rel = self.rel(new_path)
        count = 0
        for n in self._iter_call_nodes(flow):
            updated = self._compute_new_ref(n.ref, old_rel, new_rel, is_dir)
            if updated is not None and updated != n.ref:
                n.ref = updated
                count += 1
        return count

    def preview_refactor(self, src: Path, dst: Path) -> list[RefHit]:
        """预览把 src 移动或重命名为 dst 会影响哪些 .flow 文件里的引用（不改磁盘）。"""
        is_dir = src.is_dir()
        old_rel = self.rel(src)
        new_rel = self.rel(dst)
        if old_rel == new_rel:
            return []
        hits: list[RefHit] = []
        for fp in self.list_all_flows():
            try:
                flow = self.read_flow(fp)
            except WorkspaceError:
                continue
            frel = self.rel(fp)
            for n in self._iter_call_nodes(flow):
                updated = self._compute_new_ref(n.ref, old_rel, new_rel, is_dir)
                if updated is not None and updated != n.ref:
                    hits.append(RefHit(file=fp, file_rel=frel, old_ref=n.ref, new_ref=updated))
        return hits

    def find_references(self, target: Path) -> list[RefHit]:
        """找出工作区内所有引用了 target（文件或文件夹）的 call 节点。"""
        is_dir = target.is_dir()
        old_rel = self.rel(target)
        hits: list[RefHit] = []
        for fp in self.list_all_flows():
            try:
                flow = self.read_flow(fp)
            except WorkspaceError:
                continue
            frel = self.rel(fp)
            for n in self._iter_call_nodes(flow):
                # 复用匹配逻辑（用占位 new_rel 判断是否命中）
                if self._compute_new_ref(n.ref, old_rel, "__MATCH__", is_dir) is not None:
                    hits.append(RefHit(file=fp, file_rel=frel, old_ref=n.ref, new_ref=""))
        return hits

    def _rewrite_refs(self, old_prefix: str, new_prefix: str) -> None:
        """目录改名或移动后，把指向旧路径的引用改到新路径。"""
        old_rel = old_prefix.rstrip("/")
        new_rel = new_prefix.rstrip("/")
        for fp in self.list_all_flows():
            try:
                flow = self.read_flow(fp)
            except WorkspaceError:
                continue
            changed = False
            for n in self._iter_call_nodes(flow):
                updated = self._compute_new_ref(n.ref, old_rel, new_rel, is_dir=True)
                if updated is not None and updated != n.ref:
                    n.ref = updated
                    changed = True
            if changed:
                self.write_flow(fp, flow)

    def _rewrite_file_ref(self, old_rel: str, new_rel: str) -> None:
        """单个 .flow 改名或移动后，把指向它的引用改到新路径。"""
        for fp in self.list_all_flows():
            try:
                flow = self.read_flow(fp)
            except WorkspaceError:
                continue
            changed = False
            for n in self._iter_call_nodes(flow):
                updated = self._compute_new_ref(n.ref, old_rel, new_rel, is_dir=False)
                if updated is not None and updated != n.ref:
                    n.ref = updated
                    changed = True
            if changed:
                self.write_flow(fp, flow)

    def find_dangling_refs(self) -> list[tuple[Path, str]]:
        """找出引用了不存在文件的 call 节点。"""
        bad: list[tuple[Path, str]] = []
        for fp in self.list_all_flows():
            try:
                flow = self.read_flow(fp)
            except WorkspaceError:
                continue
            for r in self._collect_refs(flow):
                if not self.abs(self.normalize_ref(r)).exists():
                    bad.append((fp, r))
        return bad

    def resolve_ref(self, ref: str) -> Optional[Path]:
        p = self.abs(self.normalize_ref(ref))
        return p if p.exists() else None
