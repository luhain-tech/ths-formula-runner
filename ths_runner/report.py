"""Write run artifacts: summary.json, csv, result.md (Chinese, conclusion first)."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pandas as pd

from .backtest import Trade


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=_default)


def _default(o: Any):
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if isinstance(o, Path):
        return str(o)
    return str(o)


def _pct(x, digits=2) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _f(x, digits=4) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def write_screen_outputs(out_dir: Path, payload: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = payload["summary"]
    matches: pd.DataFrame = payload["matches"]
    top: pd.DataFrame = payload["top"]
    all_df: pd.DataFrame = payload["all"]

    (out_dir / "summary.json").write_text(_json(summary), encoding="utf-8")
    matches.to_csv(out_dir / "matches.csv", index=False, encoding="utf-8-sig")
    top.to_csv(out_dir / "top.csv", index=False, encoding="utf-8-sig")
    all_df.to_csv(out_dir / "all_evaluated.csv", index=False, encoding="utf-8-sig")

    asof = summary.get("asof_date")
    n_match = summary.get("match_count", 0)
    n_comp = summary.get("computable", 0)
    n_univ = summary.get("universe_count", 0)
    top_n = summary.get("top_n", 0)
    univ = summary.get("universe")

    lines = []
    lines.append(f"# 选股结果（基准日 {asof}）")
    lines.append("")
    if n_match == 0:
        lines.append(
            f"**结论：** 基准日 {asof}，股池 {univ} 共 {n_univ} 只，"
            f"可计算 {n_comp} 只，命中 **0** 只。"
        )
    elif n_match > top_n:
        lines.append(
            f"**结论：** 基准日 {asof}，股池 {univ} 共 {n_univ} 只，"
            f"可计算 {n_comp} 只，命中 **{n_match}** 只。"
            f"下表为按既定规则排序后的前 {top_n} 只（完整名单见 matches.csv）。"
        )
    else:
        lines.append(
            f"**结论：** 基准日 {asof}，股池 {univ} 共 {n_univ} 只，"
            f"可计算 {n_comp} 只，命中 **{n_match}** 只。全部列出如下。"
        )
    lines.append("")
    lines.append("本结果由程序根据给定公式计算，不是买卖建议。")
    lines.append("")
    lines.append("## 数据与规则")
    lines.append("")
    lines.append(f"- 时区：Asia/Shanghai。运行时间：{summary.get('run_at')}，完成：{summary.get('finished_at')}。")
    lines.append(f"- 基准日：{asof}。{summary.get('asof_reason', '')}")
    prov = summary.get("universe_provenance") or {}
    lines.append(f"- 股池：{univ}，共 {n_univ} 只。来源：{prov.get('source', '见 summary.json')}。")
    if prov.get("legacy_fetched_at"):
        lines.append(f"- 名单缓存拉取时间：{prov.get('legacy_fetched_at')}（Asia/Shanghai）。")
    if prov.get("fetched_at"):
        lines.append(f"- 本次记录时间：{prov.get('fetched_at')}。")
    lines.append(f"- 行情：{summary.get('bar_source')}")
    lines.append(f"- 复权：{summary.get('price_adjust')}")
    lines.append(f"- HHV/LLV：{summary.get('hhv_llv')}")
    lines.append(f"- ST 规则：{summary.get('st_rule')}")
    lines.append(f"- 排除 ST：{summary.get('exclude_st')}（已排除 {summary.get('st_excluded')} 只）。排除停牌：{summary.get('exclude_suspended')}。")
    lines.append(f"- 最少 K 线：{summary.get('min_bars')}（公式回溯约 {summary.get('formula_lookback')} 根）。")
    lines.append(f"- 获取失败：{summary.get('fetch_fail')}。")
    lines.append(f"- 截取规则：{summary.get('sort_rule')}")
    lines.append("")
    lines.append("## 公式")
    lines.append("")
    lines.append("```")
    lines.append((summary.get("formula_text") or "").rstrip())
    lines.append("```")
    lines.append("")

    show = top if len(top) else matches
    if len(show):
        lines.append("## 命中列表")
        lines.append("")
        cols = ["code", "name", "close"]
        for extra in ("区间振幅", "当前价位置", "vol_ma_ratio", "vol_yday_ratio", "score", "温和放量", "底部盘整", "均线条件"):
            if extra in show.columns:
                cols.append(extra)
        # keep unique
        seen = set()
        cols = [c for c in cols if not (c in seen or seen.add(c))]
        header = "| " + " | ".join(cols) + " |"
        sep = "| " + " | ".join("---" for _ in cols) + " |"
        lines.append(header)
        lines.append(sep)
        for _, r in show.iterrows():
            cells = []
            for c in cols:
                v = r.get(c)
                if c in ("区间振幅", "当前价位置", "vol_ma_ratio", "vol_yday_ratio", "score") and v is not None and pd.notna(v):
                    try:
                        cells.append(f"{float(v):.4f}")
                        continue
                    except (TypeError, ValueError):
                        pass
                if c == "close" and v is not None and pd.notna(v):
                    try:
                        cells.append(f"{float(v):.2f}")
                        continue
                    except (TypeError, ValueError):
                        pass
                if v is None or (isinstance(v, float) and pd.isna(v)):
                    cells.append("")
                else:
                    cells.append(str(v))
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    lines.append("完整命中见 `matches.csv`，逐只评估见 `all_evaluated.csv`，机器可读摘要见 `summary.json`。")
    (out_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_backtest_outputs(out_dir: Path, payload: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = payload["summary"]
    trades: list[Trade] = payload["trades"]
    metrics = payload["metrics"]
    (out_dir / "summary.json").write_text(_json(summary), encoding="utf-8")
    rows = [asdict(t) for t in trades]
    trades_df = pd.DataFrame(rows)
    trades_df.to_csv(out_dir / "trades.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([metrics]).to_csv(out_dir / "metrics.csv", index=False, encoding="utf-8-sig")

    m = metrics
    lines = []
    lines.append(f"# 回测结果（{summary.get('signal_start')} 至 {summary.get('last_signal')}，持有 {m.get('hold_days')} 日）")
    lines.append("")
    n_sig = m.get("signals_raw") or 0
    n_tr = m.get("trades") or 0
    if n_sig == 0:
        lines.append(
            f"**结论：** 股池 {summary.get('universe')} 在信号窗口内产生 **0** 笔信号，成交 0 笔。"
        )
    else:
        lines.append(
            f"**结论：** 股池 {summary.get('universe')} 产生信号（含跳过）{n_sig} 笔，"
            f"成交 **{n_tr}** 笔，跳过 {m.get('skipped')} 笔。"
            f"胜率 {_pct(m.get('win_rate'))}，平均净收益 {_pct(m.get('avg_net'), 3)}，"
            f"中位数 {_pct(m.get('median_net'), 3)}。"
            f"相对沪深300（同买卖日、同样扣成本）超额 {_pct(m.get('avg_excess_vs_idx_net'), 3)}，"
            f"相对等权池超额 {_pct(m.get('avg_excess_vs_ew_net'), 3)}。"
        )
    lines.append("")
    lines.append("本结果由程序根据给定公式计算，不是买卖建议。")
    lines.append("")
    lines.append("## 数据与规则")
    lines.append("")
    lines.append(f"- 时区：Asia/Shanghai。运行时间：{summary.get('run_at')}，完成：{summary.get('finished_at')}。")
    lines.append(
        f"- 信号窗口：{summary.get('signal_start')} 起，用户结束日 {summary.get('signal_end_requested')}，"
        f"数据最后日 {summary.get('data_last')}，因持有期限制最后信号日为 {summary.get('last_signal')}。"
    )
    prov = summary.get("universe_provenance") or {}
    lines.append(f"- 股池：{summary.get('universe')}，名单 {summary.get('universe_count')} 只，成功加载 {summary.get('loaded')} 只，失败 {summary.get('load_fail')}。来源：{prov.get('source', '')}。")
    if prov.get("legacy_fetched_at"):
        lines.append(f"- 成分股缓存拉取时间：{prov.get('legacy_fetched_at')}。")
    ip = summary.get("index_provenance") or {}
    lines.append(f"- 指数：{ip.get('source') or ip.get('index_source') or '沪深300'}，区间 {ip.get('first')} 至 {ip.get('last')}。")
    lines.append(f"- 行情：{summary.get('bar_source')}")
    lines.append(f"- 复权：{summary.get('price_adjust')}")
    lines.append(f"- HHV/LLV：{summary.get('hhv_llv')}")
    lines.append(f"- 交易规则：{summary.get('rules')}")
    costs = summary.get("costs") or {}
    lines.append(
        f"- 成本：买卖佣金各 {costs.get('commission_each_side')}，卖出印花税 {costs.get('stamp_sell')}，"
        f"买卖滑点各 {costs.get('slippage_each_side')}，来回合计约 {costs.get('round_trip_drag')}。"
    )
    lines.append(f"- 状态条件：{summary.get('state_first_only_note')} 本次 state_first_only={summary.get('state_first_only')}。")
    lines.append(f"- 信号前最少 K 线：{summary.get('min_bars_before_signal')}。")
    if summary.get("hist_start"):
        lines.append(f"- 历史行情起始（含公式回溯预留）：{summary.get('hist_start')}。")
    if summary.get("metric_meaning"):
        lines.append(f"- 指标含义：{summary.get('metric_meaning')}")
    if summary.get("survivorship"):
        lines.append(f"- 股池：{summary.get('survivorship')}")
    if summary.get("limit_caveats"):
        lines.append(f"- 涨跌停未处理：{summary.get('limit_caveats')}")
    lines.append("")
    lines.append("## 公式")
    lines.append("")
    lines.append("```")
    lines.append((summary.get("formula_text") or "").rstrip())
    lines.append("```")
    lines.append("")
    lines.append("## 指标")
    lines.append("")
    lines.append("| 项目 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 信号数（含跳过） | {n_sig} |")
    lines.append(f"| 成交数 | {n_tr} |")
    lines.append(f"| 跳过 | {m.get('skipped')} {m.get('skip_reasons') or ''} |")
    lines.append(f"| 胜率 | {_pct(m.get('win_rate'))} |")
    lines.append(f"| 平均净收益 | {_pct(m.get('avg_net'), 3)} |")
    lines.append(f"| 中位数净收益 | {_pct(m.get('median_net'), 3)} |")
    lines.append(f"| 平均毛收益 | {_pct(m.get('avg_gross'), 3)} |")
    lines.append(f"| 平均沪深300净收益 | {_pct(m.get('avg_idx_net'), 3)} |")
    lines.append(f"| 平均等权池净收益 | {_pct(m.get('avg_ew_net'), 3)} |")
    lines.append(f"| 相对指数超额 | {_pct(m.get('avg_excess_vs_idx_net'), 3)} |")
    lines.append(f"| 相对等权超额 | {_pct(m.get('avg_excess_vs_ew_net'), 3)} |")
    lines.append(f"| 无条件持有对照（样本 {m.get('unconditional_pool_n')}）均净收益 | {_pct(m.get('unconditional_pool_avg_net'), 3)}，胜率 {_pct(m.get('unconditional_pool_win_rate'))} |")
    lines.append(f"| 推迟卖出笔数 | {m.get('delayed_sells')} |")
    lines.append(f"| 涉及股票数 | {m.get('unique_stocks')} |")
    lines.append("")
    lines.append("逐笔交易见 `trades.csv`，指标见 `metrics.csv`，机器可读摘要见 `summary.json`。")
    (out_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
