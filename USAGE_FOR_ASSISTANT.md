# 主助手调用备忘（同花顺公式运行器）

功能和运行要求见仓库根目录的 [README.md](README.md)。本文件只写助手在云电脑上如何调用，避免为新公式重写脚本。

源码正本（持久，刷新云电脑后仍在）：

`/cursor/stores/store-a0e0dfd6-e416-4b46-88d9-32c1800f14a1/ths-formula-runner/`

venv / 缓存 / 输出（可重建）：默认仍是 `/workspace/ths-formula-runner-cache/`（该目录在云电脑上已存在且可写）。也可用环境变量 `THS_RUNNER_CACHE` 覆盖；普通电脑上若没有 `/workspace`，则用 `~/.cache/ths-formula-runner`（或 `$XDG_CACHE_HOME/ths-formula-runner`）。

用户以后只给公式或参数时：**直接调用本程序**，不要为该公式重写分析脚本。只有程序缺能力时才改代码，并且先告知用户会消耗 AI 额度。

包装入口：`/workspace/ths-formula-runner/run`（若在，等价于下面的 `$PY $ROOT/run.py`）。

## 命令模板

```bash
PY=/workspace/ths-formula-runner-cache/.venv/bin/python
ROOT=/cursor/stores/store-a0e0dfd6-e416-4b46-88d9-32c1800f14a1/ths-formula-runner

# 环境不在时先重建（不改源码）
bash $ROOT/setup_env.sh

# 先语法检查（可选）
$PY $ROOT/run.py parse --formula-text '公式...'

# 选股：默认最近完整交易日（当天 15:00 前不用当天 K 线）、沪深A股、排除ST/停牌、不足60日上市排除
$PY $ROOT/run.py screen --formula-text '公式...' --universe a-share --name 任务名
$PY $ROOT/run.py screen --formula $ROOT/formulas/bottom_volume.ths --date 2026-11-30 --universe a-share

# 回测：默认窗口为最近完整交易日及其前约一年，股池 hs300，持有5日，状态条件只计首日，成本 0.03%/0.05%/0.01%
$PY $ROOT/run.py backtest --formula-text '公式...' --universe hs300 --hold 5 --name 任务名

# 指定窗口，或与“每个信号日都开仓”的旧回测对齐：
$PY $ROOT/run.py backtest --formula-text '公式...' --start 2024-12-01 --end 2026-11-30 --universe hs300 --hold 5 --no-state-first-only
```

也可 `--formula 文件` 或 stdin。公式可用 `{ }` / `//` 注释。

输出目录：`<缓存根目录>/runs/<时间戳_任务名>/`（云电脑上一般为 `/workspace/ths-formula-runner-cache/runs/...`）

- 选股读 `result.md`、`summary.json`、`matches.csv`
- 回测读 `result.md`、`summary.json`、`metrics.csv`、`trades.csv`
- 向用户转述时结论先行，注明数据来源、时间（Asia/Shanghai）、股池、成本与规则；**不要给买卖建议**。回测指标是每笔成交平均净收益（不是组合净值）；沪深300用的是回测结束时的成分，有存活者偏差；ST 的 5% 涨跌幅和次新股前五日不设涨跌停尚未处理。

## 何时必须改程序（不要硬跑）

出现以下情况应停止、说明缺能力，并征得同意后再改代码：

- 退出码 2，报「不支持的函数」或语法错误（如 `BARSLAST`、`COUNT`、`EVERY`、`EXIST`、`FILTER`、财务函数、绘图语句）。`parse` 现在也会检查函数是否已实现，不再把含未实现函数的公式报成 OK。
- 用户要分时/周线、资金流、龙虎榜、财务数据，或要程序里没有的交易规则（盘中买入、止损止盈、仓位管理、固定持有以外的出场）。
- 数据源失败且缓存不够：先如实失败，不要造数；只有换源或修拉取逻辑才改程序。
- 选股排序规则用户另有明确指定，而当前自动排序（有「区间振幅/当前价位置」才用综合分，否则按代码）不够用。

不要使用尚未实现的 `--include-suspended`（会报错退出）。

不要为「再跑一条新公式」去改 Python。那正是解释器的工作。
