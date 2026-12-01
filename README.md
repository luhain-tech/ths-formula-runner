# 同花顺 / 麦语言公式运行器

把用户粘贴的同花顺选股公式编译后，在真实行情上做**选股**或**回测**。不为每条公式手写 Python。

- **源码正本（持久）**：本目录。云电脑系统盘刷新后仍保留。
- **venv 与大宗行情缓存（可重建）**：`/workspace/ths-formula-runner-cache/`
- **输出**：默认 `/workspace/ths-formula-runner-cache/runs/<时间戳_任务名>/`
- 本程序计算结果不是买卖建议。

## 一键重建环境

云电脑更新后，先重建虚拟环境（行情缓存若还在会自动复用；没有就按需重拉）：

```bash
bash /cursor/stores/store-a0e0dfd6-e416-4b46-88d9-32c1800f14a1/ths-formula-runner/setup_env.sh
```

之后一律用缓存里的解释器调用本目录的 `run.py`：

```bash
PY=/workspace/ths-formula-runner-cache/.venv/bin/python
ROOT=/cursor/stores/store-a0e0dfd6-e416-4b46-88d9-32c1800f14a1/ths-formula-runner

$PY $ROOT/run.py screen --formula $ROOT/formulas/bottom_volume.ths --date 2026-11-30 --universe a-share
$PY $ROOT/run.py backtest --formula $ROOT/formulas/formula6_fixed.ths --start 2024-12-01 --end 2026-11-30 --universe hs300 --hold 5
```

也可从标准输入或 `--formula-text` 读公式。`/workspace/ths-formula-runner/run` 是指向上述命令的包装脚本。

## 子命令

### screen（选股）

在指定交易日（默认最近一个完整交易日：未到 15:00 则不用当天 K 线）对股池跑公式。

```bash
$PY $ROOT/run.py screen --formula formula.ths --date 2026-11-30 --universe a-share
$PY $ROOT/run.py screen --formula-text 'CROSS(C,MA(C,20)) AND C>O;' --universe hs300 --top 20
```

常用参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--date` | 最近完整交易日 | 基准日 |
| `--universe` | `a-share` | `a-share` 沪深 A 股（不含北交所）或 `hs300` |
| `--min-bars` | 60 | 上市/有效 K 线不足则排除 |
| `--top` | 20 | 命中过多时 result.md 只展示前 N；`matches.csv` 含全部 |
| `--include-st` | 关 | 默认按名称排除 ST/*ST/退 |
| `--refresh` | 关 | 忽略缓存，重新拉名单与行情 |
| `--out` / `--name` | 自动 | 输出目录或任务名 |

选股使用**不复权**日线。默认排除基准日无 K 线或成交量为 0 的停牌。结果太多且公式含「区间振幅」「当前价位置」时，按与历史「底部盘整+温和放量」相同的综合分升序截取，并在 summary 写明总命中与规则。

### backtest（回测）

信号日次日开盘买入；持有 N 个交易日后下一开卖出。默认股池 `hs300`。全市场 `a-share` 可用但较重。

```bash
$PY $ROOT/run.py backtest --formula formula.ths --start 2024-12-01 --end 2026-11-30 --universe hs300 --hold 5
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--hold` | 5 | 也可 10 / 20 |
| `--min-bars` | 120 | 信号前最少 K 线 |
| `--no-state-first-only` | 关 | 默认状态条件只在**首日**开仓；加此开关则每个为真的交易日都计信号 |
| `--commission` / `--stamp` / `--slip` | 0.0003 / 0.0005 / 0.0001 | 买卖佣金、卖出印花税、单边滑点（来回约 0.13%） |

规则：开盘涨停或停牌则跳过买入；一字跌停或停牌可推迟卖出最多 10 个交易日。信号与收益用**前复权**，涨跌停判断用**不复权**。对照为相同买卖日的沪深300 与等权池（同样扣成本），另报无条件持有基线。

### parse

只检查语法，不取数。遇到不支持的函数立即失败（退出码 2），给出函数名、行列和扩展方法。

## 已支持的语法与函数

语法：赋值 `:=` 与 `:`；分号 `;`；注释 `{ }` 与 `//`；`AND` / `OR` / `NOT`；比较与四则运算；括号。亦接受全角标点和 HTML 实体（`&gt;`）。

函数：`ABS`、`REF`、`MA`、`EMA`、`SMA(X,N,M)`（麦语言平滑，**不是** pandas 简单均线）、`CROSS`、`HHV`、`LLV`、`IF`、`STRFIND`。

字段别名：`C/O/H/L/V` = `CLOSE/OPEN/HIGH/LOW/VOL`（亦接受 `VOLUME`）。

- `HHV` / `LLV` **含当日**。因此 `CLOSE>HHV(CLOSE,20)` 在数学上不成立。
- 除零（如 `HHV=LLV`、`LLV=0`）得到 NaN，比较视为假，不会崩溃。
- `ST` 不是同花顺官方基础函数。本程序把 `NOT(ST)` 以及 `STRFIND(STKNAME,'ST',1)=0` 都按**名称**剔除 ST/*ST 处理；名称含「退」也视为 ST 并在默认 `--exclude-st` 中剔除。请在报告中写明这一约定。
- 不支持的函数或语法：立即报错并退出非 0，**不会**静默忽略或编造结果。扩展方法：在 `ths_runner/functions.py` 的 `FUNCTIONS` 中注册，并补 `tests/` 测试。

尚未支持（遇到会报错，需要改程序）：`BARSLAST`、`COUNT`、`EVERY`、`EXIST`、`HHVBARS`、`FILTER`、`BETWEEN`、`REFX`、绘图函数（`COLORRED`、`DRAWTEXT` 等）、财务函数、以及未列出的其他同花顺函数。

## 数据

- **选股**：新浪财经 Market_Center 名单（`sh_a`+`sz_a`）+ `CN_MarketDataService.getKLineData` 不复权日线（成交量由股转手）；备选腾讯 kline。东财 push2 在本环境曾 502，上交所名单曾超时，故不用作主源。
- **回测**：中证指数沪深300 名单（`ak.index_stock_cons_csindex`）；个股 `ak.stock_zh_a_hist_sina`（备选腾讯）；指数 `ak.index_zh_daily_sina(symbol='sh000300')`。
- 自动复用只读历史缓存：`/workspace/ths-bottom-volume-screen/data`、`/workspace/ths-formula-verify/data`（**绝不写入**这两个目录）。新下载写入 `/workspace/ths-formula-runner-cache/data/`。
- 取不到数会失败并写明原因，禁止假数据。结果中注明来源、接口、拉取时间（Asia/Shanghai）、区间与股池。

## 输出

每个任务目录至少包含：

- `summary.json`
- 选股：`matches.csv`（全部命中）、`top.csv`、`all_evaluated.csv`
- 回测：`trades.csv`、`metrics.csv`
- `result.md`（中文，结论先行，注明数据来源、时间、股池、成本与规则）

## 测试与冒烟

```bash
$PY $ROOT/tests/test_interpreter.py
bash $ROOT/scripts/smoke.sh
```

给主助手的调用备忘见 `USAGE_FOR_ASSISTANT.md`。
