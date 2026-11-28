# AutoProject 项目交接说明

## 一句话

Qt 写的自动化流程制作器：Obsidian 式文件树 + 缩进节点列表，节点可无限嵌套，可视化搭流程并直接运行。

## 运行

```bat
cd D:\PythonProjects\AutoProject
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m AutoProject.seed      :: 生成示例工作区（可选）
.venv\Scripts\python.exe run.py
```

依赖：PySide6、opencv-python、numpy、Pillow、pywin32、mss、pytesseract（+ 需装 Tesseract-OCR）

## 核心设计

### 只有一种东西：`.flow` 文件

文件里是一串节点，节点可无限嵌套。**同一个文件，被别处调用时叫"组件"，被打开运行时叫"流"**，程序里没有两种类型。

### 节点类型（8 种）

| 节点 | 字段 | 说明 |
|---|---|---|
| `action` | action=click/longpress/wait, point, duration, hold, seconds | 点击/长按/等待 |
| `call` | ref | 引用另一个 .flow（相对工作区路径） |
| `if` | cond, then[], otherwise[] | 条件成立走 then |
| `loop` | loop_mode=times/until, times, until, body[], max_loops | 重复 N 次 / 直到条件 |
| `check` | cond, expect(bool), timeout, interval | **只看不点**：等条件出现/消失 |
| `read` | var, region | OCR 读数字进变量 |
| `set` | var, op(= += -=), value | 变量运算 |
| `stop` | — | 结束整个流程 |

所有节点都有 `enabled` 和 `on_fail`(stop/skip)。

### 条件类型（3 种）

- `color`：一组采样点，**全部命中才算命中（AND）**，单通道最大差 ≤ tol（0~255）
- `template`：模板相似度 ≥ threshold
- `var`：变量比较（> >= < <= == !=）

### 工作区布局

```
AutoData/
  ab2/
    components/
      回主页.flow
      清除数据.flow
      牌色/金牌.flow
    flows/
      宝箱翻牌.flow
  assets/          ← 拖进画面区的图片自动存这里
```

`components/` 和 `flows/` 只是文件夹，无特殊含义。引用用相对工作区根路径。

## 重要：DPI 与坐标系

Windows 125% 缩放下有两套坐标系。**必须声明 DPI 感知，且在所有截图/GUI 库 import 之前**：

```python
# main.py 第一行
from AutoProject.core.winenv.dpi import ensure_dpi_aware
_DPI_MODE = ensure_dpi_aware()          # Per-Monitor V2
from PySide6.QtWidgets import QApplication   # 之后才 import
```

声明后 mss / pyautogui / win32gui 全部工作在**物理像素**，坐标一致。

**实测结论（本机）**：
- AppliedDPI=120（125%），但屏幕 1920×1080 下三个读数完全一致，**没有偏移问题**
- `461×1028` 是**窗口外框**尺寸，`443×981` 是**客户区**尺寸，差 18×47 是边框+标题栏
- 程序量的是客户区，所以默认值用 **443×981**

## 代码结构

```
AutoProject/
  main.py             入口（DPI 声明在最前）
  run.py              最短启动入口
  seed.py             生成示例工作区
  core/
    winenv/dpi.py     DPI 感知声明
    winenv/window.py  找窗口、取客户区、锁尺寸
    capture/grabber.py  mss 抓帧（一帧只截一次）
    recognize/checks.py    颜色(AND) / 模板 判定
    recognize/evaluator.py 条件求值 + 模板缓存
    recognize/ocr.py      数字识别（多阈值投票）
    control/mouse.py      点击/长按
    engine.py             递归执行节点树（后台线程，可中断）
  model/
    nodes.py          Node/Condition/FlowFile 数据结构 + JSON 往返
    workspace.py      文件树、读写 .flow、引用扫描与改名重写
  ui/
    file_tree.py      仿 Obsidian 文件树 + 右键菜单
    node_list.py      缩进节点列表 + 分支锚点 + 右键插入
    screen_view.py    画面区：实时帧、点选坐标、框选、拖图当模板
    props_panel.py    右侧属性面板
    history_field.py  窗口历史（标题+尺寸绑定）
    settings.py       QSettings 封装
    main_window.py    组合
```

约束：`core` 不含 Qt，`ui` 不调 cv2 底层。

## 使用方式

### 顶栏
- **工作区**：下拉选最近，`▾` 打开历史（可删单条/清空）
- **窗口**：标题关键字 + 尺寸，`▾` 打开历史（**标题和尺寸一起切换**）
- **测试窗口**：校验尺寸，不符时**自动提示"实际是 X×Y，是否改用"**
- 保存 / 运行 / 停止

启动初值：上次工作区 → 最近一条存在的 → 包内 `AutoData/`；窗口配置同理，默认 `Phone-3802c8f6 [443×981]`

### 文件树（仿 Obsidian）
- 双击 `.flow` 开标签页
- 右键文件夹：新建流/新建文件夹/重命名/创建副本/删除/复制路径/在资源管理器显示
- 右键文件：打开/重命名/创建副本/删除/复制引用路径/在资源管理器显示
- **目录改名会自动重写所有引用**

### 节点列表
右键任意行「插入到…」：

| 选中行 | 插入到 |
|---|---|
| `▸ then` / `▸ else` / `▸ body` 锚点 | 对应分支 |
| `如果` 本身 | 它的 then |
| `循环` 本身 | 它的 body |
| 普通节点 | 同级 |
| 不选 | 顶层末尾 |

菜单第一项写明落点。另有：创建副本/删除/上移/下移/包进「如果」/包进「循环」。

### 画面区
- **抓取当前画面**：按窗口配置抓一帧
- **点选坐标**：选中动作节点后点一下，写上位置
- **框选区域**：选中「如果」或「检测」→ 自动生成颜色条件（四角+中心 5 点）；选中「读数字」→ 设 OCR 区域
- **拖图片进来**：先选中「如果」或「检测」，拖入图片 → 复制到 assets/ 并设为模板

### 检测 vs 如果

| 需求 | 用 |
|---|---|
| 判断是否某界面，**是就点** | 如果 + then 放点击 |
| **确认**已到某界面，没到就报错 | 检测（超时→停止） |
| **等广告消失**再继续 | 检测（期望：消失） |
| 只看不点 | 检测 |

## 测试

```bat
.venv\Scripts\python.exe _devcheck.py     :: 引擎与判定 10 项
.venv\Scripts\python.exe _profcheck.py    :: 窗口/工作区历史 14 项
.venv\Scripts\python.exe _checktest.py    :: 检测节点 11 项
.venv\Scripts\python.exe _anchortest.py   :: 分支锚点 15 项
.venv\Scripts\python.exe _diag.py Phone   :: DPI 三方读数诊断
```

当前 50 项全过。

## 与旧 AutoProject 的差异

| 旧 | 新 |
|---|---|
| 屏幕绝对坐标，窗口必须在 (0,0) | 客户区相对坐标，只锁尺寸不锁位置 |
| 每点截一次全屏 | 一帧只截一次，所有判定共用 |
| 阈值是 RGB 平方和且 `>=`（方向反了） | 单通道最大差 ≤ tol，越大越宽松 |
| `sleep(100000)` 表示停下 | 停止信号，可随时中断 |
| `raise Exception` / `except: continue` | 节点级 on_fail: stop/skip |
| 9 个 copy 的 case 脚本 | 一个流 + 判断节点 |
| 坐标写在 .py 里 | 存进 `.flow` JSON，界面可视化编辑 |
| 组件和流两套概念 | 同一个 `.flow`，看你怎么用 |

## 已知缺口（未实现）

1. **随机选位置**：旧代码 `random.randint(0,4)` 在 5 张牌里随机选，当前只能固定点一个位置
2. **"只有某牌色才停"表达不顺**：现在是多个 `如果` 各带 `停止流程`，翻到哪张都停；需要一个"目标集合"的更顺手表达
3. **文件树拖拽移动未实现**：Qt 的 InternalMove 只挪界面项不动磁盘文件，已禁用；目前靠右键菜单
4. **变量作用域简化**：所有 `call` 共享一张变量表，没有真正的局部变量

## 待办建议优先级

1. 随机选位置（翻牌必需）
2. 目标牌色的更顺表达
3. 文件树拖拽移动（需自己实现 + 移动后重写引用）
4. 变量作用域
