# 嘉立创 EDA 实验作业核验工具

参赛话题：#嘉立创EDA AI生态热身赛

一个面向嘉立创 EDA `.eprj3` 工程的本地命令行核验工具。当前处于开发早期：已有可运行的命令行入口、环境自检 `doctor`、只读导出 `export`、工程结构检查 `inspect`，以及读取 Excel 规则并逐条给出证据化结果的 `check`。

目前 `check` 已支持 `component_required`（必需器件及属性）规则，并输出 `PASS`、`FAIL`、`UNVERIFIABLE` 三态结果和 `check.json`。其他规则类型、人工复核项以及最终的 `feedback.xlsx`、`class.xlsx`、`report.json` 尚在开发中。

## 这个项目是什么

labcheck 面向嘉立创 EDA `.eprj3` 工程：规则制定者提供明确的检查规则，提交者提交真实工程，工具通过嘉立创 EDA 官方 CLI 读取工程，再按同一套规则逐项核对并给出可追溯的证据。

教学验收是当前优先落地的场景；核心能力是规则化工程核验。

## 要解决的问题

人工检查多个 EDA 工程时，需要反复打开图纸、核对器件和连接，再把结果填进表格。这个过程重复、容易漏看，反馈也不够具体。

本项目希望把检查规则写成结构化表格，由工具自动读取工程，逐项给出结果和证据，同时把需要人工判断的项目单独列出，不把“无法确认”误报为通过。

## 首版目标（开发计划）

- 读取规则工作簿，并校验规则是否填写正确；
- 通过嘉立创 EDA 官方 CLI 读取真实 `.eprj3` 工程，获取网表和 BOM；
- 支持必需器件及属性、引脚属于指定网络、两引脚同网/不同网、器件数量范围等自动规则；
- 每条自动规则输出 `PASS`、`FAIL` 或 `UNVERIFIABLE`，并附实际证据；
- 需要计算或人工判断的条款单列为“待人工确认”，不冒充自动判定；
- 输出逐份反馈 `feedback.xlsx`、批量汇总 `class.xlsx` 和机器档案 `report.json`。

以上是首版目标，不代表均已实现；实际进度见下文。

## 当前进度

- 已通过嘉立创 EDA 官方 `lceda-pro` CLI 连通性验证，并实现环境自检 `doctor`。
- 已实现 `export`：既保留从当前唯一已打开的 GUI 工程导出的旧模式，也支持用 `--project` 按磁盘 `.eprj3` 路径只读导出。
- 使用 `--project` 时，程序先把工程复制到临时目录，再由官方 CLI 在后台独立会话中打开副本并导出网表和 BOM；不会直接写入原工程。没有 `--project` 时才读取当前 GUI 会话。
- 已实现 `inspect`：对单个工程做只读解析和交叉核查，输出器件、网络、连接、BOM 的结构化模型摘要；可选用 `--output` 保存完整模型 JSON。`inspect` 只检查结构，不做规则判定。
- 已实现 `check` 的第一个最小闭环：读取并校验 Excel 规则工作簿 → 通过官方 CLI 对工程取数 → 解析建模 → 逐条判定 → 输出三态结果与证据。
- 目前自动规则只支持 `component_required`；`check.json` 是本阶段的结构化检查结果，不是最终交付的 Excel 报告或 `report.json`。
- 已用真实 `.eprj3` 测试工程和示例工作簿验证 `check`：5 条演示规则得到 `PASS 3 / FAIL 1 / UNVERIFIABLE 1`。其余规则类型、人工复核、批量汇总、Excel 报告、正式测试案例和演示视频仍在开发或准备中。

## 安装与运行

### 环境要求

- Windows；
- Python 3.10 或更高版本（实际开发与测试环境为 Python 3.13.5）；
- 嘉立创 EDA 专业版及其官方 `lceda-pro` CLI（已在 4.1.140 系列实测）；
- Python 依赖：`openpyxl==3.1.5`，用于读取 Excel 规则工作簿。

在仓库根目录安装依赖：

```powershell
python -m pip install -r requirements.txt
```

`doctor`、`export`、`inspect` 的取数和解析层使用 Python 标准库；`check` 需要 `openpyxl`。

### 获取代码

```powershell
git clone https://github.com/123lbz/lceda-lab-check.git
cd lceda-lab-check
```

也可以从 GitHub 仓库页面下载 ZIP 并解压。以下命令都需要在仓库根目录运行，也就是能看到 `labcheck` 文件夹的位置。

### 命令行入口

```powershell
python -m labcheck --version
```

预期输出：

```text
labcheck 0.1.0
```

```powershell
python -m labcheck --help
```

当前应看到 `doctor`、`export`、`inspect`、`check` 四个子命令及中文说明。

### 环境自检 doctor

先启动嘉立创 EDA，并确保官方 CLI 已连接。然后运行：

```powershell
python -m labcheck doctor
```

环境全部正常时，退出码为 0，预期看到类似结果（版本号和路径以实际环境为准）：

```text
PASS: Python 3.13.5
PASS: lceda-pro D:\...\lceda-pro.EXE
PASS: lceda-pro doctor 正常返回
PASS: 已连接嘉立创 EDA
PASS: CLI 与 EDA 版本匹配
PASS: 结果通道可用
```

如果 EDA 未启动或未连接，`doctor` 会报告 `FAIL` 并返回退出码 1；如果 CLI 超时、无法启动、返回非零退出码或非法 JSON，也会报告失败而不是误判为通过。

### 只读导出网表和 BOM：export

#### 按工程路径导出（推荐）

要核验的工程已保存为 `.eprj3` 时，把 `--project` 指向 `.eprj3` 入口文件，或指向包含唯一 `.eprj3` 入口的工程文件夹：

```powershell
python -m labcheck export --project "D:\path\to\测试工程2" --out reports\export
```

程序会在临时目录中处理工程副本并调用官方 CLI 导出，不依赖当前 GUI 正在显示哪个工程。成功后在 `--out` 目录生成：

- `netlist.net`：官方返回的原始网表字节；
- `bom.csv`：官方返回的原始 BOM 字节（保留官方原始编码，可能是带 BOM 的 UTF-16LE 制表符文本，不一定能用普通 UTF-8 编辑器直接阅读）；
- `export.json`：记录导出模式、来源、官方 API、原始文件名、字节数和 SHA-256 等信息的导出清单。

#### 从当前 GUI 工程导出（兼容模式）

省略 `--project` 时保留旧行为：

```powershell
python -m labcheck export --out reports\export
```

此模式只从当前唯一已打开的授权 EDA 用户会话取数；需要先在 EDA 中打开并保存工程，没有合适会话或导出失败时返回退出码 1。`--out` 必填，重复运行会覆盖输出目录中的同名文件。

导出文件是后续解析和核验的取数证据，本身不是规则核验结果。

### 只读查看工程模型：inspect

```powershell
python -m labcheck inspect --project "D:\path\to\测试工程2"
```

程序通过官方 CLI 导出后，解析网表和 BOM 并交叉核查，在终端打印器件数量、网络数量、引脚连接数量、BOM 行数和数据疑点等摘要。

需要保留完整模型供排查或后续开发时，可指定输出文件：

```powershell
python -m labcheck inspect --project "D:\path\to\测试工程2" --output reports\model.json
```

`inspect` 只报告工程结构，不判断是否符合实验规则，也不产生 `PASS` / `FAIL` 的规则结论。复杂多图页、多个原理图及异常工程仍需继续验证边界。

### 按 Excel 规则核验：check

`check` 先读取并完整校验规则工作簿，再按工程路径只读取数、建模并逐条判定，结果同时打印到终端并保存为 `check.json`。

```powershell
python -m labcheck check --workbook examples\component_required_demo.xlsx --project "D:\path\to\测试工程2" --out reports\check
```

三个参数都必填：

- `--workbook`：规则工作簿 `.xlsx`；
- `--project`：要检查的 `.eprj3` 入口文件或包含唯一入口的工程文件夹；
- `--out`：保存 `check.json` 的目录（不存在时创建）。

#### 规则工作簿格式

当前只读取名为 `自动规则` 的工作表。第一行必须是以下五列表头，列顺序固定：

```text
规则ID | 规则类型 | 位号 | 期望值 | 期望封装
```

当前仅支持规则类型 `component_required`。它检查指定位号是否在工程中存在，并核对期望的 `Value` 和封装；`期望值`、`期望封装` 可以留空，留空表示不检查该属性，但两者不能同时留空。

示例工作簿 `examples/component_required_demo.xlsx` 包含 5 条演示规则：

| 规则ID | 位号 | 期望值 | 期望封装 | 在测试工程上的结果 |
|---|---|---|---|---|
| `R1_VALUE` | R1 | 820kΩ | R0402 | PASS |
| `C1_VALUE` | C1 | 160pF | C0603 | PASS |
| `D1_EXISTS` | D1 | 留空 | SOD-123_L2.8-W1.8-LS3.7-RD | PASS |
| `R1_WRONG_VALUE` | R1 | 10kΩ | 留空 | FAIL（实际为 820kΩ） |
| `D1_VALUE_UNKNOWN` | D1 | 1N4148W | 留空 | UNVERIFIABLE（官方导出的 Value 为空） |

规则填写错误属于**配置错误**，例如：缺少 `自动规则` 工作表、表头不符、类型不支持、必填列留空、规则ID重复、期望值写成数字或公式、文本首尾多空格、工作簿没有规则等。程序会报告明确原因并停止本次检查，不会把配置错误计为工程的 `FAIL`。

#### 三态结果与证据

- `PASS`：数据足够且唯一，要求的属性都符合期望；
- `FAIL`：数据足够，确定不符合某项期望；
- `UNVERIFIABLE`：网表或 BOM 缺失、为空、冲突或无法唯一归属，不能猜成通过或失败。

每条结果包含规则ID、类型、状态、中文说明、期望、实际值和证据引用（例如网表行号、BOM行号及数据疑点）。`check.json` 还包含规则工作簿与工程路径、模型摘要、三态统计等结构化字段。

真实测试工程上的成功输出类似：

```text
PASS: [R1_VALUE] ...
PASS: [C1_VALUE] ...
PASS: [D1_EXISTS] ...
FAIL: [R1_WRONG_VALUE] ...
UNVERIFIABLE: [D1_VALUE_UNKNOWN] ...
INFO: 规则核验完成：共 5 条，PASS 3，FAIL 1，UNVERIFIABLE 1
INFO: 结构化结果已写入：...\check.json
```

退出码约定：

- 检查流程成功并写出 `check.json` 时返回 0，即使报告里有 `FAIL` 或 `UNVERIFIABLE`；
- 规则工作簿错误、官方导出失败、工程解析失败、输出冲突等流程或配置错误返回 1，不生成不完整报告。

当前限制：

- 自动规则只有 `component_required` 一种；引脚网络类、器件数量类规则尚未接入 `check`；
- 尚未输出人工复核项，也没有最终 `feedback.xlsx`、`class.xlsx`、`report.json`；
- 一次只处理一个工程，尚无批量汇总、自动分发或坏工程隔离；
- 仅核验规则表中明确写出的项目，不做电路性能、电气正确性或任意工程等价判断。

## 目标验收表

| 验收目标 | 当前状态 | 验收方式或证据 | 未完成部分或限制 |
|---|---|---|---|
| 中文 README、项目定位和使用边界 | 已完成，随开发更新 | 本 README | 继续同步真实进度 |
| 官方 CLI 环境自检 | 已实现 | `python -m labcheck doctor`；已测试正常与异常分支 | 自动测试尚未全部整理入库 |
| 按磁盘 `.eprj3` 路径只读导出网表和 BOM | 已实现单工程 | `python -m labcheck export --project <工程> --out <目录>`；另保留无 `--project` 的 GUI 兼容模式 | 批量队列、复杂多图页和坏工程隔离仍需继续开发验证 |
| 工程结构解析与交叉核查 | 已实现 | `python -m labcheck inspect --project <工程> [--output <文件>]` | 仅结构模型，不做规则判定 |
| 规则工作簿读取与校验 | 已实现首版 | 读取 `自动规则` 表；`check` 在启动 EDA 前完整校验；已有真实演示工作簿 | 目前仅支持 `component_required` 一种类型 |
| 自动规则与三态结论 | 部分实现 | `check` 已用真实 `.eprj3` 实测，5 条演示规则得到 PASS 3、FAIL 1、UNVERIFIABLE 1，并附行级证据 | 引脚属于指定网络、两引脚同网/不同网、器件数量范围等尚未接入 |
| 人工复核项单列 | 未开始 | 待实现后验证“待人工确认”不进入自动 PASS/FAIL | 首版计划 |
| `feedback.xlsx`、`class.xlsx`、`report.json` | 未开始 | 当前仅有结构化中间结果 `check.json`；待最终报告实现后检查字段、结果与证据 | 首版计划 |
| 至少 3 个可运行测试案例 | 进行中 | 已有 1 个示例规则工作簿（5 条规则）用于三态演示；另有本地自动化测试（69 项通过，测试文件尚未全部上传） | 仍需整理至少 3 个独立可复现案例及完整说明 |
| 演示视频 | 未开始 | 3–5 分钟真实操作、结果、异常与复现说明 | 待核心功能稳定后录制 |

## 后续计划

1. 扩展 `check` 的规则类型：先把 `pin_on_net`（引脚属于指定网络）接入现有闭环，再逐步支持两引脚同网/不同网和器件数量范围；
2. 增加人工复核项，使需要查手册或人工判断的条款单独标为待人工确认；
3. 生成逐份反馈 `feedback.xlsx`、批量汇总 `class.xlsx` 和最终机器档案 `report.json`；
4. 整理至少 3 个可复现的真实测试案例和自动化测试，完善多图页、异常工程等边界；
5. 更新演示与边界说明，录制演示视频。
