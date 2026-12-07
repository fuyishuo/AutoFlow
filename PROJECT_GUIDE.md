# AutoProject 项目手册

> 一份从“怎么用”到“代码怎么写的”的完整说明。
> 目标读者：接手这个项目的人（或 AI）。
> 最后更新：已同步撤销/重做与集中式热键管理（可自定义）、实时自动保存（去保存按钮）、子流返回、节点与文件树拖拽、窗口相对坐标、`tests/` 目录整理。

---

## 一、这个项目是干什么的

用 PySide6 写的 **桌面自动化流程制作器**。

你在一棵可无限嵌套的节点树里搭流程（点击、判断、检测、循环、跳出、调用子流程、返回成功/失败），
程序照着这棵树去操作屏幕，用来做游戏/软件的重复操作自动化。

核心设计只有一句话：

> **磁盘上只有一种东西：`.flow` 文件。**
> 你打开它运行，它是“流”；别的流调用它，它是“组件”。
> 程序里没有两种类型，只有一种文件。

---

## 二、运行前准备

```bat
cd D:\PythonProjects\AutoProject
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m AutoProject.seed     :: 生成示例工作区（可选）
.venv\Scripts\python.exe run.py
```

依赖：PySide6、opencv-python、numpy、Pillow、pywin32、mss、pytesseract
（OCR 功能需要额外安装 Tesseract-OCR）

---

## 三、坐标系与窗口管理（最重要的一节）

### 原点规则：窗口模式 vs 全屏模式

- **窗口名不为 `None`（且非空）**：
  - `mss` 依然抓取整个主屏（所以目标窗口、scrcpy 侧边栏、弹窗全都能看到和点击），但逻辑原点 `(0, 0)` = **目标窗口外框左上角**。
  - **拖动窗口不改大小时，所有点选/框选/搜索区坐标自动跟随窗口移动**，不需要重新采集。
  - 窗口外的点同样支持（逻辑坐标可为负数，经 `Frame.to_pixel()` / `Frame.to_screen()` 统一换算）。
- **窗口名写为 `None`（不区分大小写）或留空**：
  - 逻辑原点 `(0, 0)` = **屏幕左上角**，使用屏幕绝对坐标。

### 「保存窗口」与「移动窗口」

- **保存窗口**：读取当前窗口的客户区长宽写入顶部尺寸框，同时在后台保存窗口位置信息（界面和历史下拉里不显示坐标位置）。
- **移动窗口**：按当前尺寸框的长宽数据以及后台保存的坐标位置，移动窗口并调整其客户区大小。

### DPI 必须最先声明

`main.py` 最顶部：

```python
from AutoProject.core.winenv.dpi import ensure_dpi_aware
_DPI_MODE = ensure_dpi_aware()          # 必须在 import PySide6 之前
from PySide6.QtWidgets import QApplication   # 之后
```

Windows 125% 缩放下有两套坐标系。声明 Per-Monitor V2 DPI 感知后，
`mss` / `pyautogui` / `win32gui` 全部工作在**物理像素**，坐标一致。
启动后日志会打印 `DPI 模式：per-monitor-v2`。

---

## 四、界面与交互

### 4.1 界面布局

```
┌ 工作区下拉 ▾ │ 窗口标题 │ 尺寸 │ 移动窗口 │ 保存窗口 │ ↩ │ ↪ │ ⌨ │ 运行 │ 停止 ┐
├──────────┬────────────────────────────┬──────────────────┤
│ 文件树   │ 标签页：缩进节点列表        │ 属性面板          │
│ 拖拽/菜单│ ──────────────────────────  │ 选中节点的参数    │
│          │ 画面区工具栏                │                  │
│          │ 画面区（全屏截图，可缩放平移）│                  │
├──────────┴────────────────────────────┴──────────────────┤
│ 日志                                                      │
└───────────────────────────────────────────────────────────┘
```

- **实时自动保存（类似 PyCharm）**：无手动「保存」按钮、无 `*` 脏标；编辑 `.flow` 后 300ms 防抖静默原子写盘，切标签 / 关标签 / 运行 / 窗口失焦 / 关闭窗口时立即落盘（仅写盘失败时记日志并弹窗）。
- **撤销/重做与热键管理**：
  - 每个打开的 `.flow` 标签页持有独立的 `FlowHistory` 快照历史栈（无 Qt 依赖），所有编辑入口统一经 `MainWindow.commit_edit()` 收口。
  - 顶栏提供 `↩`（撤销）、`↪`（重做）与 `⌨`（快捷键设置）按钮，支持自定义快捷键并持久化到 `QSettings`，带冲突检测与恢复默认。
  - 默认快捷键：撤销 `Ctrl+Z`、重做 `Ctrl+Y` / `Ctrl+Shift+Z`（光标在输入框有未提交文字时优先撤销/重做输入框内文字）、运行 `F5`、停止 `Shift+F5`、抓取当前画面 `F6`、放大画面 `F11`。

### 4.2 文件树（仿 Obsidian）

- 双击 `.flow` 打开标签页
- 右键文件夹：新建流 / 新建文件夹 / 重命名 / 创建副本 / 删除 / 复制路径 / 在资源管理器中显示
- 右键文件：打开 / 重命名 / 创建副本 / 删除 / **复制引用路径** / 复制完整路径 / 在资源管理器中显示
- **鼠标拖拽**：
  - **同级换位**：拖到同级文件或文件夹的上方/下方即可调换顺序，顺序持久化在工作区根目录的 `.order.json`（隐藏文件，不显示在树里）。
  - **跨目录移动**：拖到文件夹本体上或另一目录的某项前/后，真正移动磁盘文件并**自动重写工作区内所有指向它的 `call` 引用**，同时同步已打开标签页的路径。
- **引用重构与保护**：
  - 移动或重命名 `.flow` / 文件夹前先自动刷盘，若影响其他流则先弹出**引用重构预览**确认（列出受影响文件及旧 → 新路径），确认后同步改写磁盘与**所有已打开标签页内存中的 `call` 引用**。
  - 删除被其他流引用的文件/文件夹时，确认框会列出所有引用方警示断链，删除后自动关闭对应的孤儿标签页。
  - 文件树右键提供「检查失效引用」，一键扫描全工作区断链并支持双击打开修复。

### 4.3 节点列表（右键插入 + 鼠标拖拽）

- **右键菜单**：
  - 空白处 → `插入到顶层末尾`
  - 分支锚点（`▸ then` / `▸ else` / `▸ body` / `▸ 达到上限` / `▸ 跳出后` / `▸ 成功` / `▸ 失败`）→ `插入到对应分支`
  - `如果` / `循环` 本体 → 可插入到默认分支（`then` / `body`），也可选择 **「插到该节点之前（同级）」** / **「插到该节点之后（同级）」**
  - 普通节点 / `调用` 节点 → 提供 **「插到该节点之前（同级）」** 和 **「插到该节点之后（同级）」**，精确插入到紧邻位置
- **鼠标拖拽换位 / 换层级**：
  - 拖到某节点上方/下方 → 同级精确换位
  - 拖到 `▸ 成功` / `▸ 失败` / `▸ then` / `▸ else` / `▸ body` 等分支锚点上 → 跨层级移入对应分支并自动展开
  - 拖到空白处 → 移回顶层末尾
  - 自动阻止把容器节点拖入自身或后代分支

### 4.4 画面区工具栏

```
[抓取当前画面] [拖动] [适应] [1:1] [放大画面]    80%  (442,500) RGB 12,34,56
```

- 左键按选中节点类型自动判断点选（动作）或框选（如果 / 检测 / 读数字）；开启「拖动」开关时左键平移画布。
- 滚轮以鼠标为锚缩放（25%~800%），中键或空格+左键平移，F11 / Esc 切换放大画面模式。
- 放大 ≥ 200% 时使用最近邻并显示当前像素格边框。

---

## 五、节点类型（10 种）

| 节点 | 关键字段 | 说明 |
|---|---|---|
| `action` | `action=click/longpress/wait`, `point`, `use_last_hit`, `offset`, `duration`, `hold`, `seconds` | 点击 / 长按 / 等待（支持固定坐标或「上次检测命中位置 + 偏移量」） |
| `call` | `ref`, `result_var`, `fail_on_false`, `then[]`(成功), `otherwise[]`(失败) | 调用另一个 `.flow`，接收子流返回的成功/失败 |
| `if` | `cond`, `then[]`, `otherwise[]` | 条件成立走 `then`，否则走 `otherwise` |
| `loop` | `loop_mode=times/until`, `times`, `until`, `body[]`, `max_loops`, `max_body[]`, `break_body[]` | 重复 N 次 / 直到条件；支持「达到上限」与「跳出后」出口 |
| `check` | `cases[]` (`CheckCase`: `name`/`cond`/`expect`/`hit_action`/`offset`/`body`), `otherwise[]` (超时), `fail_on_timeout`, `timeout`, `interval` | **多路分支检测**：每帧按顺序检测多个情况（各自独立等出现/消失），命中后可直接点击/长按模板中心+偏移并执行子分支，同时写入命中坐标供后续复用；全超时走 `▸ 超时` |
| `read` | `var`, `region` | OCR 读数字进变量 |
| `set` | `var`, `op(= += -=)`, `value` | 变量运算 |
| `stop` | — | 结束整个流程 |
| `break` | `levels` | 跳出 N 层循环（不穿透子流边界，不影响调用方循环） |
| `return` | `return_ok` (`True` / `False`) | 结束当前流并返回 **成功 / 失败**（子流正常跑完默认返回成功） |
| `print` | `message` | **打印**：支持安全 Python f-string 插值（`{变量}` / `{变量:.0f}` / `{_hit_x}` / `{now}`），输出到独立运行标签页 |

### 节点失败行为（`on_fail`）

每个节点都支持 3 种失败行为：
- `stop`：**失败则停止**（报错并终止整个流程）
- `skip`：**失败则跳过**（记日志继续下一节点）
- `return_false`：**失败则返回失败（子流）**（立刻结束当前子流并返回 `False`，供上层 `call` 的 `▸ 失败` 分支处理）

---

## 六、条件：N 个项 + 一条表达式

- 结构：`items: list[CondItem]`（名字固定为 `项1`、`项2`…，调顺序不改名） + `expr: str`（如 `(项1 or 项2) and not 项3`，留空等于全部 `and`）。
- 三种项类型：`color`（采样点全命中 AND，单通道最大差 ≤ `tol`）、`template`（模板匹配相似度 ≥ `threshold`）、`var`（变量比较）。
- 优先级：`not` > `and` > `or`，支持括号与短路求值；属性面板实时校验语法和未定义项名。

---

## 七、代码架构

```
core/     引擎（不含 Qt，可 headless 运行、可单测）
model/    数据结构与磁盘读写（不含 Qt）
ui/       Qt 界面（只调 core 与 model）
tests/    回归测试与诊断脚本
```

**铁律：`core` 和 `model` 不 import Qt；`ui` 不碰底层执行引擎细节。**

```
AutoProject/
  main.py                 入口（DPI 声明必须在所有库之前）
  run.py                  最短启动入口
  seed.py                 生成示例工作区
  core/
    winenv/
      dpi.py              Per-Monitor V2 DPI 声明
      window.py           找窗口、取外框/客户区、is_screen_mode、调整尺寸与位置
    capture/
      grabber.py          mss 全屏抓帧 + Frame 逻辑原点换算（to_screen/to_pixel/from_pixel）
    recognize/
      checks.py           颜色判定（AND）/ 模板判定（支持相对原点）
      evaluator.py        条件求值（项列表 + 表达式）
      logic.py            递归下降布尔表达式解析器
      ocr.py              数字识别（多阈值投票）
    control/
      mouse.py            点击 / 长按 / 滑动
    engine.py             后台线程递归执行，StopRequested / LoopBreak / FlowReturn 控制流
  model/
    nodes.py              Node / CondItem / Condition / FlowFile
    history.py            FlowHistory 单标签页快照撤销/重做栈（无 Qt 依赖）
    workspace.py          文件树、.order.json 排序、原子读写 .flow、move/rename 与引用重写
  ui/
    main_window.py        主窗口、顶栏、标签页、抓帧与放大画面模式
    file_tree.py          仿 Obsidian 文件树（同级拖拽换序 + 跨目录拖拽移动）
    node_list.py          缩进节点列表（分支锚点 + 前后插入 + 拖拽换位/换层级）
    screen_view.py        画面区（纯函数 ViewTransform、缩放/平移/点选/框选）
    props_panel.py        右侧属性面板（含条件项与表达式编辑器）
    hotkeys.py            集中式热键管理、QSettings 持久化、输入框焦点让渡与快捷键设置弹窗
    history_field.py      窗口标题+尺寸历史栏
    settings.py           QSettings 持久化（后台保存外框位置，界面隐藏位置）
  tests/
    run_all.py            一键运行全部离屏回归测试（--all 包含桌面/注册表测试）
    _*.py                 各模块回归测试与诊断工具
```

---

## 八、测试

```bat
cd D:\PythonProjects\AutoProject
.venv\Scripts\python.exe tests\run_all.py          :: 一键跑全部 13 个离屏回归测试
.venv\Scripts\python.exe tests\run_all.py --all    :: 连同依赖真实桌面/注册表的 3 个测试一起跑
```

手动诊断脚本也在 `tests/` 下：`_diag.py`（DPI 诊断）、`_sizediag.py`（最小尺寸诊断）、`_winsizetest.py`（窗口尺寸调整测试）。

---

## 九、已知限制与后续方向

1. **变量作用域简化**：所有 `call` 共享同一张 `ctx.variables` 变量表，暂无局部变量隔离。
2. **随机选位置**：暂未内置“从多个候选点中随机点一个”的动作类型。
