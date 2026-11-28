"""一键生成示例工作区，坐标取自旧 AutoProject 的 ab2 代码。

用法：
    python -m AutoProject.seed
会生成 ./AutoData/ 目录。
"""

from __future__ import annotations

from pathlib import Path

from .model.nodes import (
    A_CLICK,
    A_LONGPRESS,
    A_WAIT,
    C_COLOR,
    L_TIMES,
    N_ACTION,
    N_CALL,
    N_IF,
    N_LOOP,
    N_STOP,
    Node,
    Sample,
    Condition,
    FlowFile,
)
from .model.workspace import Workspace

ROOT = Path(__file__).resolve().parent / "AutoData"

# 旧代码 apply/xiaomi14pro/ab2/ab2ops.py 里的坐标
HOME_POINT = [490, 554]
CARD_POINTS = [[221, 350], [224, 436], [224, 500], [224, 590], [221, 680]]
FLIP_SAMPLES = [(246, 333, (255, 141, 105)), (248, 701, (255, 145, 107))]
CARD_COLORS = {
    "橙牌": (237, 197, (238, 145, 0)),
    "金牌": (237, 197, (247, 202, 27)),
    "红牌": (237, 174, (246, 99, 171)),
    "紫牌": (237, 174, (157, 87, 197)),
    "蓝牌": (237, 174, (79, 150, 204)),
    "灰牌": (237, 174, (94, 142, 141)),
}


def click(p, **kw) -> Node:
    return Node(type=N_ACTION, action=A_CLICK, point=list(p), **kw)


def longpress(p, hold=1.0, **kw) -> Node:
    return Node(type=N_ACTION, action=A_LONGPRESS, point=list(p), hold=hold, **kw)


def wait(s, **kw) -> Node:
    return Node(type=N_ACTION, action=A_WAIT, seconds=s, **kw)


def color_cond(samples) -> Condition:
    return Condition(
        kind=C_COLOR,
        samples=[Sample(x, y, rgb) for (x, y, rgb) in samples],
        tol=60,
    )


def build() -> Workspace:
    ws = Workspace(root=ROOT)
    ws.ensure()

    # ---------- 组件：回主页 ----------
    home = FlowFile(name="回主页", nodes=[click(HOME_POINT) for _ in range(4)] + [wait(0.2)])
    ws.write_flow(ROOT / "ab2/components/回主页.flow", home)

    # ---------- 组件：清除数据 ----------
    clear = FlowFile(
        name="清除数据",
        nodes=[
            longpress([384, 462], 1.0),
            wait(1.0),
            Node(type=N_ACTION, action=A_WAIT, seconds=0.1),  # 占位，下面替换
        ],
    )
    # 用「如果 看到个人资料 → 点 i」替换占位
    clear.nodes[2] = Node(
        type=N_IF,
        cond=color_cond([(229, 379, (141, 241, 217))]),
        then=[click([304, 304])],
        otherwise=[],
    )
    clear.nodes += [
        click([375, 960]),
        wait(1.0),
        click([213, 785]),
        wait(1.0),
        click([315, 933]),
        wait(1.5),
    ]
    ws.write_flow(ROOT / "ab2/components/清除数据.flow", clear)

    # ---------- 组件：等待翻牌界面 ----------
    wait_flip = FlowFile(
        name="等待翻牌界面",
        nodes=[
            Node(
                type=N_LOOP,
                loop_mode="until",
                max_loops=120,
                until=color_cond(FLIP_SAMPLES),
                body=[wait(0.5)],
            )
        ],
    )
    ws.write_flow(ROOT / "ab2/components/等待翻牌界面.flow", wait_flip)

    # ---------- 组件：翻牌 ----------
    # 在翻牌界面上，随机点 5 张牌之一。
    # 说明：当前节点模型没有"随机选一个位置"的原语，
    # 这里先固定点第一张，作为示例骨架；随机选择留待后续加。
    flip = FlowFile(
        name="翻牌",
        nodes=[
            Node(
                type=N_IF,
                cond=color_cond(FLIP_SAMPLES),
                then=[click(CARD_POINTS[0])],
                otherwise=[],
            )
        ],
    )
    ws.write_flow(ROOT / "ab2/components/翻牌.flow", flip)

    # ---------- 组件库：六种牌色 ----------
    for name, (x, y, rgb) in CARD_COLORS.items():
        f = FlowFile(name=name, nodes=[])
        ws.write_flow(ROOT / f"ab2/components/牌色/{name}.flow", f)

    # ---------- 流：宝箱翻牌 ----------
    # 回主页 → 清除数据 → 循环[ 等翻牌 → 翻牌 → 等2s → 判色 ]
    # 判色：命中某个牌色 → 停止整个流程（等你接手）；都没中 → 下一轮
    judge_nodes = []
    for name, (x, y, rgb) in CARD_COLORS.items():
        judge_nodes.append(
            Node(
                type=N_IF,
                cond=color_cond([(x, y, rgb)]),
                then=[Node(type=N_STOP)],
                otherwise=[],
            )
        )

    main_flow = FlowFile(
        name="宝箱翻牌",
        nodes=[
            Node(type=N_CALL, ref="ab2/components/回主页.flow"),
            Node(type=N_CALL, ref="ab2/components/清除数据.flow"),
            Node(
                type=N_LOOP,
                loop_mode=L_TIMES,
                times=100,
                body=[
                    Node(type=N_CALL, ref="ab2/components/等待翻牌界面.flow"),
                    Node(type=N_CALL, ref="ab2/components/翻牌.flow"),
                    wait(2.0),
                    *judge_nodes,
                ],
            ),
        ],
    )
    ws.write_flow(ROOT / "ab2/flows/宝箱翻牌.flow", main_flow)

    return ws


def main() -> None:
    ws = build()
    print(f"示例工作区已生成：{ws.root}")
    print("流程：")
    for p in ws.list_all_flows():
        print("   ", ws.rel(p))


if __name__ == "__main__":
    main()
