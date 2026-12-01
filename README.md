# 同花顺 / 麦语言公式运行器

把同花顺（麦语言）选股公式直接拿来，在 A 股真实行情上做**选股**或**回测**。一条公式进、一份结果出，不必为每条公式单独写分析脚本。

本程序的计算结果**不是买卖建议**。

## 要解决什么问题

日常需求通常是：「把这条公式在最近一个交易日跑一遍选股」，或「用近一两年真实行情回测，看历史上怎么表现」。本程序按这个目标设计：

- 读入公式（文件、命令行文本或标准输入）
- 先检查语法和是否支持该函数；遇到还不支持的函数会立刻报错（退出码 2），不会假装跑完
- 用公开行情数据完成选股或回测
- 把命中列表、交易明细和中文说明写到结果目录
- 取不到数据就失败并写明原因，不用假数据顶上

## 功能

**语法检查**（`parse`）：编译公式，并检查用到的函数是否已实现，不联网取数。适合先确认公式能不能被本程序识别和运行。

**选股**（`screen`）：在指定交易日对股池逐只计算，输出命中列表。

- 默认基准日是最近一个完整交易日（当天 15:00 前不用当天 K 线）
- 默认股池是沪深 A 股（不含北交所），也可用沪深 300
- 默认排除名称含 ST、\*ST、退 的股票，以及基准日停牌（无 K 线或成交量为 0）
- 上市或有效 K 线不足 60 根的，默认排除
- 命中过多时，说明文档只展示前 20 只；完整名单在 `matches.csv`
- 选股使用**不复权**日线

**回测**（`backtest`）：按固定规则把历史信号变成模拟交易，并给出对照。

- 信号日的**次日开盘**买入；持有 N 个交易日（默认 5，也可 10 / 20）后，在下一开盘卖出
- 默认股池是沪深 300（全市场也能跑，但更重、更慢）
- 默认「状态类」条件只在**首次满足**那天开仓；若要每个满足日都开仓，加 `--no-state-first-only`
- 开盘涨停或停牌则跳过买入；一字跌停或停牌时，卖出最多推迟 10 个交易日
- 信号和收益率用**前复权**，涨跌停判断用**不复权**。优先用行情源提供的前收盘/涨跌幅；没有时再用前复权与不复权收盘价还原除权日参考价
- **尚未处理：** ST 股票 5% 涨跌幅、注册制次新股上市前五日不设涨跌停
- 默认成本：买卖佣金各 0.03%、卖出印花税 0.05%、单边滑点 0.01%（来回约 0.13%）
- 同时给出同期沪深 300、等权股池（同样扣成本）以及「无条件持有」基线，便于对照，不是荐股
- 胜率、平均净收益等是**每笔成交的等权平均**，不是按资金复利得到的组合净值
- 沪深 300 股池使用**回测结束时的成分**回看历史，存在存活者偏差（被调出的股票不会出现在更早的日期里）

## 尚未支持

下面这些目前没有。公式里一旦用到会报错退出（退出码 2），不会悄悄跳过：

- 函数：`BARSLAST`、`COUNT`、`EVERY`、`EXIST`、`HHVBARS`、`FILTER`、`BETWEEN`、`REFX`，以及其他未列出的同花顺函数
- 绘图语句（如 `COLORRED`、`DRAWTEXT`）
- 财务数据、资金流、龙虎榜、分时或周线
- 盘中买入、止损止盈、仓位管理，以及「固定持有 N 日」以外的出场规则

要增加这些能力，需要改程序，而不是只换一条公式。

## 运行要求

- **系统**：Linux 或 macOS 更省事（附带 `setup_env.sh`）。只要有 Python，也可以在其他系统用命令行运行。
- **Python**：3.10 或更高（开发与验证环境为 Python 3.13）。
- **依赖库**：见 `requirements.txt`（已钉版本，主要包括 AKShare 1.20.70、pandas 3.1.2、numpy 2.5.5、pyarrow 26.0.1、requests 等）。首次安装需要能访问 PyPI，或使用你自己的镜像。
- **网络**：选股和回测需要访问公开行情源（新浪财经、中证指数等）。源站故障时程序会失败并说明原因。
- **磁盘**：虚拟环境、行情缓存和运行结果写在缓存根目录，不会写入本仓库。缓存根目录的选择顺序：环境变量 `THS_RUNNER_CACHE`；若 `/workspace/ths-formula-runner-cache` 已存在且可写（或 `/workspace` 可写），仍用该目录，以免打乱云电脑上的现有缓存；否则用 `$XDG_CACHE_HOME/ths-formula-runner` 或 `~/.cache/ths-formula-runner`（Windows 为 `%LOCALAPPDATA%\ths-formula-runner`）。请保证所选路径可写。

## 安装

```bash
git clone https://github.com/luhain-tech/ths-formula-runner.git
cd ths-formula-runner
bash setup_env.sh
```

`setup_env.sh` 按上面的规则确定缓存根目录，在其中的 `.venv` 创建虚拟环境并安装依赖。若该目录已有环境，则只更新依赖。也可以先设置 `THS_RUNNER_CACHE` 再运行脚本。

也可以自己建立虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

若使用项目目录里的 `.venv`，下面命令中的 `PY` 请改成 `.venv/bin/python`。行情缓存和运行结果仍写到上面的缓存根目录（可用 `THS_RUNNER_CACHE` 覆盖）。

## 怎么用

先设定解释器变量（按你的安装方式二选一）：

```bash
PY=/workspace/ths-formula-runner-cache/.venv/bin/python
# 或：PY=.venv/bin/python
# 或：PY="$THS_RUNNER_CACHE/.venv/bin/python"
```

公式可以来自文件（`--formula`）、命令行文本（`--formula-text`）或标准输入。`--formula` 也可以直接写 `formulas/` 目录下的文件名。

### 先检查公式

```bash
$PY run.py parse --formula formulas/bottom_volume.ths
$PY run.py parse --formula-text 'CROSS(C,MA(C,20)) AND C>O;'
```

### 选股

```bash
# 沪深 A 股，最近一个完整交易日
$PY run.py screen --formula formulas/bottom_volume.ths --universe a-share --name 底部盘整

# 指定日期、只要沪深 300
$PY run.py screen --formula-text 'CROSS(C,MA(C,20)) AND C>O;' --date 2026-11-30 --universe hs300 --top 20
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--date` | 最近完整交易日 | 基准日，格式 `YYYY-MM-DD` |
| `--universe` | `a-share` | `a-share` 为沪深 A 股（不含北交所），`hs300` 为沪深 300 |
| `--min-bars` | 60 | 有效 K 线不足则排除 |
| `--top` | 20 | 说明文档只展示前 N 只；`matches.csv` 含全部命中 |
| `--include-st` | 关 | 加上后不再按名称排除 ST / \*ST / 退 |
| `--include-suspended` | 未实现 | 加上后会报错退出；目前不能在停牌日改用上一根 K 线计算 |
| `--refresh` | 关 | 忽略缓存，重新拉名单与行情。不加时，名单和指数会在自然日变更后自动刷新；选股默认基准日也会对齐到真正的最近完整交易日 |
| `--out` / `--name` | 自动 | 指定输出目录，或只用任务名自动建目录 |

若命中数量很多，并且公式里有「区间振幅」「当前价位置」这类赋值，说明文档会按综合分排序后截取前 N 只，并在摘要里写明总命中数和排序规则；否则按代码排序。

### 回测

```bash
$PY run.py backtest --formula formulas/formula6_fixed.ths --universe hs300 --hold 5

# 指定窗口；每个信号日都开仓（与默认「只计条件首次成立」相对）
$PY run.py backtest --formula formulas/ma_bull.ths --start 2024-12-01 --end 2026-11-30 --universe hs300 --hold 5 --no-state-first-only
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--start` / `--end` | 结束日前约一年 / 最近完整交易日 | 信号窗口；`--end` 同时也是数据截止日。历史行情会再从 `--start` 向前多取一段，供公式回溯和最少 K 线使用（不再写死从 2022-01-01 起） |
| `--universe` | `hs300` | 也可设为 `a-share` |
| `--hold` | 5 | 持有交易日数 |
| `--min-bars` | 120 | 信号前最少 K 线根数 |
| `--no-state-first-only` | 关 | 加上后，每个条件为真的交易日都计为信号 |
| `--commission` / `--stamp` / `--slip` | `0.0003` / `0.0005` / `0.0001` | 单边佣金、卖出印花税、单边滑点 |
| `--include-st` / `--refresh` / `--out` / `--name` | 同选股 | 含义相同 |

## 公式写法：已支持与注意点

**语法**：赋值 `:=` 与 `:`；分号 `;`；注释 `{ }` 与 `//`；`AND` / `OR` / `NOT`；比较与四则运算；括号。也接受全角标点和 HTML 实体（例如 `&gt;`）。

本程序把 `=` 和 `==` 都当作**相等比较**（例如 `STRFIND(STKNAME,'ST',1)=0`）。这与同花顺官方「`=` 与 `:=` 都是赋值，比较请用 `==`」不同；官方写法 `A=MA(C,5);` 在本程序里不会被当成赋值。请用 `:=` 或 `:` 做赋值。

**函数**：`ABS`、`REF`、`MA`、`EMA`、`SMA(X,N,M)`、`CROSS`、`HHV`、`LLV`、`IF`、`STRFIND`。

其中 `SMA(X,N,M)` 是麦语言的平滑平均，**不是**常见的简单移动平均（简单均线请用 `MA`）。

**行情字段**：`C` / `O` / `H` / `L` / `V` 等同于 `CLOSE` / `OPEN` / `HIGH` / `LOW` / `VOL`（也接受 `VOLUME`）。

使用时请注意：

- `HHV` / `LLV` **包含当天**。因此 `CLOSE>HHV(CLOSE,20)` 在数学上不成立。若要和「过去 20 日」比较，应写成 `CLOSE>REF(HHV(CLOSE,20),1)`。仓库里的 `formulas/formula6_orig.ths` 是原文，`formulas/formula6_fixed.ths` 是修正写法。
- 除零（例如最高价等于最低价、最低价为 0）会得到空值，比较视为不成立，程序不会因此崩溃。
- `ST` 不是同花顺官方的基础函数。本程序把 `NOT(ST)` 以及 `STRFIND(STKNAME,'ST',1)=0` 都按**股票名称**是否含 ST / \*ST 处理；名称里带「退」的也按 ST 对待，并在默认规则下排除。报告里会写明这一约定。

`formulas/` 目录里有可直接运行的示例：底部盘整 + 温和放量、均线多头、放量突破（原文与修正）。

## 数据来源

| 用途 | 主数据源 | 备选 |
| --- | --- | --- |
| 选股名单 | 新浪财经 Market_Center（`sh_a` + `sz_a`） | — |
| 选股日线 | 新浪 `CN_MarketDataService.getKLineData`（不复权；成交量由股转手） | 腾讯 K 线 |
| 回测沪深 300 名单 | 中证指数，经 AKShare `index_stock_cons_csindex` | — |
| 回测个股行情 | AKShare `stock_zh_a_hist_sina` | 腾讯 K 线 |
| 回测指数对照 | AKShare `index_zh_daily_sina(symbol='sh000300')` | — |

结果文件会注明来源、接口、拉取时间（Asia/Shanghai，北京时间）、区间和股池。东方财富 push2、上交所名单在开发环境中不稳定，因此不用作主源。

行情缓存写在缓存根目录下的 `data/`。选股的短窗口日线与回测用的长历史分开存放，短缓存不会当成全部上市历史。名单和指数缓存跨自然日后会自动刷新；选股默认基准日在当天 15:00（Asia/Shanghai）前不用当天 K 线。

## 结果在哪里

默认目录：`<缓存根目录>/runs/<时间戳_任务名>/`（云电脑上通常是 `/workspace/ths-formula-runner-cache/runs/...`）

每个任务至少包含：

- `summary.json`：机器可读的摘要
- `result.md`：中文说明，结论在前，并写明数据来源、时间、股池、成本和规则
- 选股另有：`matches.csv`（全部命中）、`top.csv`、`all_evaluated.csv`
- 回测另有：`trades.csv`、`metrics.csv`

## 测试

```bash
$PY tests/test_interpreter.py
bash scripts/smoke.sh
```

冒烟脚本会按以往验证过的案例再跑一遍选股和回测，需要已经装好环境，并且能够访问行情源。脚本里的回测日期是写死的，方便对照旧结果；日常使用不必再写 `--start` / `--end`。

## 给助手的调用说明

若由助手在云电脑上代跑，请先读 [USAGE_FOR_ASSISTANT.md](USAGE_FOR_ASSISTANT.md)。那里写有本环境的固定路径，以及「直接调用本程序、不要为新公式重写脚本」的约定。普通使用不必看那份文件。
