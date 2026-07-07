# 海关统计独立自动采集工具

这是一个面向 macOS 的中国海关统计数据自动导出工具。程序控制正常安装的 Microsoft Edge，打开可变查询 URL，并通过网页自身的“导出数据”与“确定”按钮下载 CSV。

程序可以脱离 Codex 独立运行，不依赖 Playwright、Selenium、浏览器扩展或远程调试端口，只需要：

- macOS；
- Microsoft Edge；
- Python 3；
- 人工完成一次网站滑块验证；
- macOS 辅助功能与 Edge Apple Events JavaScript 权限。

程序不会绕过滑块、验证码或网站风控。验证有效期间，URL 生成、批次拆分、页面计数、按钮点击、下载识别、CSV 校验、断点续跑和最终合并均可自动完成。

## 1. 最快开始

进入项目目录：

```bash
cd /path/to/customs-export-standalone
```

检查 `config/config.json` 后，依次执行：

```bash
# 1. 检查本机运行条件
python3 src/customs_exporter.py --config config/config.json doctor

# 2. 预览前两个采集批次，不打开浏览器、不下载
python3 src/customs_exporter.py --config config/config.json dry-run --show 2

# 3. 首次只成功导出一个批次
python3 src/customs_exporter.py --config config/config.json run --limit 1

# 4. 单批测试成功后继续全部剩余任务
python3 src/customs_exporter.py --config config/config.json run
```

另开终端可以随时查看状态：

```bash
python3 src/customs_exporter.py --config config/config.json status
```

## 2. 项目文件

- `src/customs_exporter.py`：主程序，包含配置加载、URL 构造、浏览器控制、状态保存、CSV 校验和合并。
- `src/applescript/`：Edge 导航、页面读取与按钮点击脚本。
- `config/config.json`：当前实际运行配置；被 `.gitignore` 排除，不建议公开提交。
- `config/config.example.json`：最小示例配置。
- `data/商品参数导出.csv`：当前使用的真实商品编码表。
- `data/commodity_codes.example.csv`：仅包含 3 个编码的测试表示例。
- `scripts/run.command`：可从 Finder 双击运行完整任务，并把输出写入 `logs/`。
- `scripts/status.command`：可从 Finder 双击查看运行状态。
- `tests/test_customs_exporter.py`：不访问网站的单元测试。
- `runtime/state.json`：当前采集进度、任务队列、失败记录和合并结果。
- `runtime/archive/state.json.bak-*`：执行 `reset` 时生成的历史状态备份。
- `output/raw/`：网页导出的原始 CSV。
- `output/final/`：校验并合并后的最终 UTF-8 BOM CSV。
- `output/archive/`：历史原始文件和最终文件备份。
- `logs/`：通过 `scripts/run.command` 运行时生成的日志目录。

整理后的目录结构：

```text
customs-export-standalone/
├── README.md
├── config/
│   ├── config.json
│   └── config.example.json
├── data/
│   ├── 商品参数导出.csv
│   └── commodity_codes.example.csv
├── src/
│   ├── customs_exporter.py
│   └── applescript/
│       ├── navigate_edge.applescript
│       ├── read_page_text.applescript
│       ├── click_dom.applescript
│       └── click_named.applescript
├── scripts/
│   ├── run.command
│   └── status.command
├── tests/
│   └── test_customs_exporter.py
├── runtime/
│   ├── state.json
│   └── archive/
├── output/
│   ├── raw/
│   ├── final/
│   └── archive/
└── logs/
```

`.DS_Store` 是 Finder 自动生成的显示设置文件，与采集程序无关。

## 3. 浏览器准备与权限

### 3.1 完成人工验证

1. 正常启动 Microsoft Edge，不要添加远程调试参数。
2. 打开 `http://stats.customs.gov.cn/`。
3. 人工完成滑块验证。
4. 手动执行一次较小查询，确认页面可以显示“共查询到 X 条数据”。
5. 保持 Edge 窗口和验证会话打开。

滑块状态与浏览器会话绑定。验证过期后，程序不会绕过验证，而是停止并保留进度；重新人工验证后再次运行即可。

### 3.2 macOS 辅助功能

打开：

```text
系统设置 → 隐私与安全性 → 辅助功能
```

允许 Terminal、iTerm 或实际运行脚本的终端程序控制电脑。首次出现“终端想要控制 Microsoft Edge/System Events”提示时选择允许。

### 3.3 Edge 页面 JavaScript 权限

在 macOS 屏幕最上方的系统菜单栏中选择：

```text
查看 → 开发人员 → 允许 Apple 事件中的 JavaScript
```

注意：这个选项不在 Edge 的设置页面，也不在右上角三点菜单中。

默认 `click_method=javascript` 依赖该选项，用于快速、准确地点击“导出数据”和确认弹窗中的“确定”。可以用下面的无副作用命令检查权限；正常结果为 `NOT_FOUND`：

```bash
osascript src/applescript/click_dom.applescript __NO_MATCH_TEST__
```

如果企业策略不允许启用，可以把 `click_method` 改成 `accessibility`。兼容模式无需页面 JavaScript 权限，但需要遍历辅助功能树，在大表格页面上可能很慢。

## 4. 配置文件

所有任务在 `config/config.json` 中定义。推荐保留 `config/config.example.json` 作为模板，只编辑实际配置。

### 4.1 顶层配置字段

| 字段 | 是否通常修改 | 作用 |
|---|---:|---|
| `base_url` | 通常不改 | 已验证的历史结果页 URL 模板。程序保留其他参数，只替换查询变量。 |
| `commodity_csv` | 必改 | 商品编码表路径，必须包含 `商品编码` 列，可包含 `年份` 列。 |
| `commodity_year` | 视情况 | 先按编码表中的年份筛选；设为 `null` 表示不限制编码表年份。 |
| `output_dir` | 可选 | 原始与最终 CSV 输出目录。 |
| `state_file` | 可选 | 断点状态文件位置。 |
| `download_dir` | 视情况 | Edge 的实际下载目录，默认 `~/Downloads`。 |
| `download_glob` | 通常不改 | 网站下载文件名匹配规则，默认 `数据导出*.csv`。 |
| `click_method` | 通常不改 | `javascript` 为推荐模式，`accessibility` 为慢速兼容模式。 |
| `confirm_delay_seconds` | 可选 | 点击“导出数据”后等待确认弹窗出现的时间。 |
| `timeout_seconds` | 可选 | 等待结果页出现的最长时间。 |
| `download_timeout_seconds` | 可选 | 点击确认后等待 CSV 下载的最长时间。 |
| `interval_seconds` | 可选 | 页面与下载轮询间隔。 |
| `export_attempts` | 可选 | 单批次导出失败后的尝试次数。 |
| `max_records` | 通常不改 | 网页单次导出上限，默认 10,000。 |
| `deduplicate` | 可选 | 合并时是否跳过完全相同的数据行。 |
| `queries` | 必改 | 一个或多个进口、出口采集任务。 |

`base_url` 中的 `currentStartTime`、`currentEndTime` 等字段属于历史模板，不等同于你要查询的目标年份。目标年份由 `queries[].year` 控制。

### 4.2 查询任务字段

| 字段 | 说明 |
|---|---|
| `name` | 唯一任务名，同时决定最终文件名，例如 `2024_import`。 |
| `direction` | `import` 表示进口，`export` 表示出口。程序自动转换为网站的 `iEType`。 |
| `year` | 需要采集的数据年份。 |
| `start_month` | 起始月份；全年查询填 `1`。 |
| `end_month` | 结束月份；全年查询填 `12`。 |
| `code_length` | 商品编码位数，8 位编码填 `8`。 |
| `start_index` | 商品编码表筛选、去重后的起始序号，从 1 开始。省略时默认为 1。 |
| `end_index` | 商品编码表筛选、去重后的结束序号，包含该序号。省略时使用全部编码。 |
| `batch_size` | 初始每个 URL 包含的商品编码数量，建议从 100 开始。 |

`start_index` 和 `end_index` 是商品编码在列表中的位置，不是商品编码数值。例如 `101-500` 表示筛选后第 101 至第 500 个编码。

如果需要按编码值范围筛选，例如 `01000000-05000000`，应先生成对应的商品编码 CSV 子集，再让 `commodity_csv` 指向该文件。

### 4.3 年度进口和出口配置示例

下面以 2024 年全年、全部商品编码为例。省略 `start_index/end_index` 表示使用编码表中的全部编码：

```json
{
  "base_url": "保留 config/config.example.json 中的完整历史 URL 模板",
  "commodity_csv": "../data/商品参数导出.csv",
  "commodity_year": 2024,
  "output_dir": "../output",
  "state_file": "../runtime/state.json",
  "download_dir": "~/Downloads",
  "download_glob": "数据导出*.csv",
  "click_script": "../src/applescript/click_named.applescript",
  "click_method": "javascript",
  "confirm_delay_seconds": 0.5,
  "timeout_seconds": 60,
  "download_timeout_seconds": 120,
  "interval_seconds": 1.0,
  "export_attempts": 2,
  "max_records": 10000,
  "deduplicate": false,
  "queries": [
    {
      "name": "2024_import",
      "direction": "import",
      "year": 2024,
      "start_month": 1,
      "end_month": 12,
      "code_length": 8,
      "batch_size": 100
    },
    {
      "name": "2024_export",
      "direction": "export",
      "year": 2024,
      "start_month": 1,
      "end_month": 12,
      "code_length": 8,
      "batch_size": 100
    }
  ]
}
```

如果商品编码表没有目标年份记录，把 `commodity_year` 设为 `null`，程序会使用表中全部编码。

### 4.4 `batch_size` 如何选择

`batch_size` 表示初始每个查询 URL 中放入多少个商品编码：

- 推荐从 `100` 开始；
- 数据密集时可以降为 `50`、`20`；
- 数值越小，导出次数越多，但单批次更容易低于 10,000 条；
- 如果页面结果超过 `max_records`，程序会优先把商品编码批次二分并重新查询；
- 如果只剩一个商品编码仍超过 10,000 条，程序会继续按月份区间二分，例如全年拆为 `1–6月` 和 `7–12月`，必要时继续拆到单月；
- 只有单个商品编码在单月内仍超过 10,000 条时，程序才会停止并要求按其他字段拆分。

## 5. 命令说明

所有命令都应在项目目录运行，并把全局 `--config` 放在子命令前面。

### 5.1 `doctor`：环境自检

```bash
python3 src/customs_exporter.py --config config/config.json doctor
```

检查系统、Edge、下载目录、AppleScript 文件和商品编码表。它不能代替人工滑块验证，也不能保证 Edge 菜单中的 Apple Events JavaScript 已启用。

### 5.2 `dry-run`：预览任务

```bash
python3 src/customs_exporter.py --config config/config.json dry-run --show 2
```

该命令不会打开 Edge，也不会下载数据。它会：

- 检查配置文件；
- 加载、筛选并去重商品编码；
- 生成采集批次；
- 显示前 `2` 个批次的完整 URL；
- 帮助核对年份、月份、进出口方向和 `outerValue1` 商品编码。

### 5.3 `run --limit 1`：单批冒烟测试

```bash
python3 src/customs_exporter.py --config config/config.json run --limit 1
```

只成功导出一个批次后停止。超限批次的自动拆分不计入成功数。成功进度会写入 `runtime/state.json`，测试完成后无需 `reset`，直接运行完整命令即可继续。

### 5.4 `run`：完整运行或断点续跑

```bash
python3 src/customs_exporter.py --config config/config.json run
```

如果 `runtime/state.json` 已存在，程序跳过已完成批次，从队列首项继续。运行期间不要操作 Edge 前台窗口。

也可以双击 `scripts/run.command`。该方式会把完整终端输出写到 `logs/run-时间.log`；直接在终端执行 Python 命令时不会自动生成日志文件。

### 5.5 `status`：查看状态

```bash
python3 src/customs_exporter.py --config config/config.json status
```

主要字段：

- `pending`：待处理批次数量；
- `completed`：已校验完成批次数量；
- `failures`：当前记录的失败数量；
- `active`：当前任务和阶段；
- `merged[...]`：最终合并文件、行数和路径。

阶段含义：

- `opening`：正在设置并打开结果 URL；
- `page_loaded`：已经从页面读到结果数；
- `exporting`：正在点击按钮、等待网站生成文件或等待下载完成；
- `failed`：当前批次失败，错误已写入状态文件。

### 5.6 `reset`：归档旧状态并从头开始

```bash
python3 src/customs_exporter.py --config config/config.json reset
```

该命令把 `runtime/state.json` 改名归档为类似：

```text
runtime/archive/state.json.bak-20260706-203839
```

它不会删除 `output/` 中的 CSV。以下情况需要执行：

- 修改查询年份、月份或进出口方向；
- 修改商品编码表；
- 修改 `start_index/end_index`；
- 想从头重新采集。

只是意外中断并继续相同任务时不要执行 `reset`，直接再次运行 `run`。

### 5.7 `merge`：重新合并

```bash
python3 src/customs_exporter.py --config config/config.json merge
```

只合并指定任务：

```bash
python3 src/customs_exporter.py --config config/config.json merge --query 2024_import
```

该命令不重新访问网站，只读取已经校验完成的原始 CSV。

## 6. 程序运行流程

每个批次依次执行：

1. 从历史 `base_url` 替换 `pageNum`、`iEType`、年份、月份、编码长度和 `outerValue1`。
2. 通过 AppleScript 直接设置 Edge 当前标签页 URL。
3. 通过 Edge 页面脚本读取页面文字，并核对年份、起止月份、首个商品编码和“共查询到 X 条数据”。只有这些信息都与当前任务一致时才继续导出，避免把上一个月份任务的旧页面误判为已加载完成。
4. 如果超过 10,000 条，先按商品编码二分；单编码仍超限时自动按月份区间二分，直到单月。
5. 精确点击网页“导出数据”。
6. 等待确认弹窗，再点击“确定”。
7. 监听 `download_dir` 中新出现的 `数据导出*.csv`。
8. 检测文件稳定后读取 CSV，并核对数据行数与网页结果数。
9. 将校验通过的文件复制到 `output/raw/<任务名>/`。
10. 原子更新 `runtime/state.json`。
11. 全部批次完成后合并为 `output/final/<任务名>.csv`。

## 7. 输出文件

### 7.1 原始文件

```text
output/raw/<任务名>/<任务名>-<起始序号>-<结束序号>-m<起始月>-<结束月>-<哈希>.csv
```

例如：

```text
output/raw/2023_export/2023_export-3235-3235-m01-06-a1b2c3d4e5.csv
```

其中 `3235-3235` 是商品编码序号范围，`m01-06` 表示 1 至 6 月，末尾哈希用于防止不同编码和月份任务重名。旧版本生成的不带月份文件名仍可正常合并。

### 7.2 最终文件

```text
output/final/<任务名>.csv
```

例如：

```text
output/final/2018_import.csv
output/final/2018_export.csv
```

原始网站 CSV 通常为 `gb18030`；最终文件统一写为 `utf-8-sig`，可直接用 Excel 打开。

### 7.3 文件保护

- 下载完成不代表数据正确，程序必须通过网页行数与 CSV 行数校验；
- 行数不一致的文件保留为 `.csv.invalid`；
- 覆盖已有原始或最终文件前，旧文件改名为带时间戳的 `.bak-*`；
- 合并时检查表头和每行列数；
- `deduplicate=true` 时才会跳过完全相同的重复行。

## 8. 常见问题

### `invalid commodity index range 1-500`

表示按 `commodity_year` 筛选、去重后的编码数量不足 500。最常见原因是仍在使用只有 3 个编码的 `data/commodity_codes.example.csv`。

改用真实编码表：

```json
"commodity_csv": "../data/商品参数导出.csv"
```

也可以删除 `start_index/end_index`，自动使用全部可用编码。

### 页面可以显示数据，但程序没有点击导出

确认以下选项已启用：

```text
macOS 顶部菜单栏 → 查看 → 开发人员 → 允许 Apple 事件中的 JavaScript
```

并确认配置为：

```json
"click_method": "javascript"
```

### 停留在 `EXPORT ... attempt=1/2`

程序正在等待确认弹窗、网站生成文件或下载完成。小文件通常很快，但网站生成导出文件可能需要一段时间。另开终端运行 `status`，并检查 `~/Downloads` 是否出现新的 `数据导出*.csv`。

如果最终超时，检查：

- Edge 下载目录是否与 `download_dir` 一致；
- Edge 是否弹出下载阻止提示；
- 网站是否仍显示“正在导出中”；
- Apple Events JavaScript 权限是否开启。

### 页面没有出现“共查询到 X 条数据”

通常表示滑块验证过期、查询 URL 失效或页面尚未加载完成。回到网站人工验证并执行一次小查询，然后重新运行相同 `run` 命令；不要执行 `reset`。

程序会等待页面显示的年份、起止月份和首个商品编码与当前任务完全一致。若 Edge 仍停留在上一月份区间，程序会继续等待并最终报超时，而不会使用旧页面的行数执行导出。

### 修改配置后提示配置指纹不一致

程序在 `runtime/state.json` 中保存配置指纹，防止把旧进度误用到新任务。确认确实需要新任务后执行：

```bash
python3 src/customs_exporter.py --config config/config.json reset
```

### 单个商品编码仍超过 10,000 条

程序会自动把该编码的时间范围二分，从全年逐步拆为半年、季度和单月，无需修改配置或执行 `reset`。日志会显示类似：

```text
SPLIT 2023_export-3235-3235-... -> months 01-06 and 07-12
```

如果单月数据仍超过 10,000 条，程序才会停止；此时需要增加贸易伙伴、贸易方式等其他拆分维度。

### 如何安全停止

在运行终端按 `Ctrl+C`。程序会保留已经完成的批次和当前队列。再次执行 `run` 即可继续。

## 9. 测试程序本身

离线运行单元测试：

```bash
python3 -B -m unittest -v tests/test_customs_exporter.py
```

测试覆盖 URL 参数替换、编码表分批、网页结果数解析、GB18030 CSV 识别和最终合并，不会访问海关网站或点击浏览器。
