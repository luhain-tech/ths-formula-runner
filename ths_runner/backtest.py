"""Signal-day + next-open backtest with limit-up / limit-down rules."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

from .data import load_hist_pair, load_index, load_or_fetch_universe, now, now_iso, sina_symbol
from .errors import DataError
from .evaluator import evaluate_formula, first_day, is_st_name, lookback_bars
from .parser import parse_formula

DEFAULT_COMMISSION = 0.0003
DEFAULT_STAMP = 0.0005
DEFAULT_SLIP = 0.0001
LIMIT_EPS = 0.11  # treat official pct >= (limit*100 - 0.11) as at limit
SELL_DELAY_MAX = 10


def limit_pct_for_code(code: str) -> float:
    if str(code).startswith(("300", "301", "688", "689")):
        return 0.20
    if str(code).startswith(("8", "4")):
        return 0.30
    return 0.10


def net_return(buy_open: float, sell_open: float, commission: float, stamp: float, slip: float) -> float:
    buy_px = buy_open * (1.0 + commission + slip)
    sell_px = sell_open * (1.0 - commission - stamp - slip)
    return sell_px / buy_px - 1.0


def gross_return(buy_open: float, sell_open: float) -> float:
    return sell_open / buy_open - 1.0


def board_flags(row: pd.Series, code: str) -> dict:
    lim = limit_pct_for_code(code) * 100.0
    pct = row.get("official_pct", np.nan)
    open_pct = row.get("official_open_pct", np.nan)
    raw_o, raw_h, raw_l, raw_c = (
        row.get("raw_open", np.nan),
        row.get("raw_high", np.nan),
        row.get("raw_low", np.nan),
        row.get("raw_close", np.nan),
    )
    yizi = False
    if pd.notna(raw_o) and pd.notna(raw_h) and pd.notna(raw_l) and pd.notna(raw_c):
        yizi = (abs(raw_h - raw_l) <= 0.011) and (abs(raw_o - raw_c) <= 0.011)
    at_up = pd.notna(pct) and pct >= (lim - LIMIT_EPS)
    at_down = pd.notna(pct) and pct <= -(lim - LIMIT_EPS)
    open_up = pd.notna(open_pct) and open_pct >= (lim - LIMIT_EPS)
    open_down = pd.notna(open_pct) and open_pct <= -(lim - LIMIT_EPS)
    return {
        "limit_pct": lim,
        "at_limit_up": bool(at_up),
        "at_limit_down": bool(at_down),
        "open_limit_up": bool(open_up),
        "open_limit_down": bool(open_down),
        "yizi": bool(yizi),
        "yizi_up": bool(yizi and at_up),
        "yizi_down": bool(yizi and at_down),
        "cannot_buy": bool(open_up),
        "cannot_sell": bool(yizi and at_down),
    }


def merge_qfq_raw(qfq: pd.DataFrame, raw: pd.DataFrame) -> pd.DataFrame:
    df = qfq.sort_values("date").copy()
    raw = raw.sort_values("date").copy()
    raw = raw[["date", "open", "high", "low", "close", "volume"]].rename(
        columns={
            "open": "raw_open",
            "high": "raw_high",
            "low": "raw_low",
            "close": "raw_close",
            "volume": "raw_volume",
        }
    )
    df = df.merge(raw, on="date", how="left")
    df["raw_preclose"] = df["raw_close"].shift(1)
    df["official_pct"] = np.where(
        df["raw_preclose"] > 0,
        (df["raw_close"] / df["raw_preclose"] - 1.0) * 100.0,
        np.nan,
    )
    df["official_open_pct"] = np.where(
        df["raw_preclose"] > 0,
        (df["raw_open"] / df["raw_preclose"] - 1.0) * 100.0,
        np.nan,
    )
    return df


def build_market_calendar(index_df: pd.DataFrame) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(index_df["date"]).sort_values().unique())


def next_market_day(cal: pd.DatetimeIndex, dt: pd.Timestamp) -> pd.Timestamp | None:
    loc = cal.searchsorted(dt, side="right")
    if loc >= len(cal):
        return None
    return cal[loc]


def day_plus(cal: pd.DatetimeIndex, dt: pd.Timestamp, n: int) -> pd.Timestamp | None:
    if dt not in cal:
        loc = cal.searchsorted(dt, side="left")
        if loc >= len(cal) or cal[loc] != dt:
            return None
    else:
        loc = cal.get_loc(dt)
        if isinstance(loc, slice):
            loc = loc.start
    tgt = loc + n
    if tgt >= len(cal):
        return None
    return cal[tgt]


def last_signal_date(cal: pd.DatetimeIndex, hold: int) -> pd.Timestamp | None:
    """Latest signal date such that buy = next(sig) and sell = buy+hold exist."""
    # need day_plus(cal, sig, 1+hold) is not None
    if len(cal) <= hold + 1:
        return None
    return cal[-(hold + 2)]


@dataclass
class Trade:
    formula: str
    code: str
    name: str
    signal_date: str
    buy_date: str
    sell_date: str
    buy_open: float
    sell_open: float
    gross_ret: float
    net_ret: float
    hold_days: int
    sell_delayed: int
    skipped: bool
    skip_reason: str
    idx_gross: float | None
    idx_net: float | None
    ew_gross: float | None
    ew_net: float | None


def precompute_fwd(
    stocks: dict[str, pd.DataFrame],
    cal: pd.DatetimeIndex,
    hold: int,
    commission: float,
    stamp: float,
    slip: float,
) -> dict[str, pd.DataFrame]:
    out = {}
    for code, df in stocks.items():
        d = df.set_index("date").sort_index()
        tradable = d[(d["volume"] > 0) & (d["open"] > 0) & d["open"].notna()].copy()
        records = []
        for buy_dt in tradable.index:
            flags = board_flags(tradable.loc[buy_dt], code)
            if flags["cannot_buy"]:
                records.append({"buy_date": buy_dt, "ok": False, "reason": "open_limit_up"})
                continue
            sell_dt = day_plus(cal, buy_dt, hold)
            delayed = 0
            sold = False
            reason = ""
            sell_open = None
            actual_sell = None
            for extra in range(0, SELL_DELAY_MAX + 1):
                trial = day_plus(cal, buy_dt, hold + extra) if extra else sell_dt
                if trial is None:
                    reason = "no_sell_date"
                    break
                if trial not in tradable.index:
                    delayed += 1
                    reason = "suspended_or_missing"
                    continue
                row = tradable.loc[trial]
                f = board_flags(row, code)
                if f["cannot_sell"]:
                    delayed += 1
                    reason = "yizi_limit_down"
                    continue
                if not (row["open"] > 0) or not pd.notna(row["open"]):
                    delayed += 1
                    reason = "bad_open"
                    continue
                sell_open = float(row["open"])
                actual_sell = trial
                sold = True
                delayed = extra
                reason = ""
                break
            if not sold:
                records.append(
                    {
                        "buy_date": buy_dt,
                        "ok": False,
                        "reason": reason or "cannot_sell",
                        "sell_delayed": delayed,
                    }
                )
                continue
            buy_open = float(tradable.loc[buy_dt, "open"])
            records.append(
                {
                    "buy_date": buy_dt,
                    "sell_date": actual_sell,
                    "buy_open": buy_open,
                    "sell_open": sell_open,
                    "gross": gross_return(buy_open, sell_open),
                    "net": net_return(buy_open, sell_open, commission, stamp, slip),
                    "ok": True,
                    "sell_delayed": delayed,
                    "reason": "",
                }
            )
        out[code] = pd.DataFrame(records).set_index("buy_date") if records else pd.DataFrame()
    return out


def index_fwd(index: pd.DataFrame, cal: pd.DatetimeIndex, hold: int, commission: float, stamp: float, slip: float) -> pd.DataFrame:
    d = index.set_index("date").sort_index()
    recs = []
    for dt in cal:
        sell_dt = day_plus(cal, dt, hold)
        if sell_dt is None or dt not in d.index or sell_dt not in d.index:
            continue
        bo, so = float(d.loc[dt, "open"]), float(d.loc[sell_dt, "open"])
        if bo <= 0 or so <= 0 or not math.isfinite(bo) or not math.isfinite(so):
            continue
        recs.append(
            {
                "buy_date": dt,
                "sell_date": sell_dt,
                "gross": gross_return(bo, so),
                "net": net_return(bo, so, commission, stamp, slip),
            }
        )
    return pd.DataFrame(recs).set_index("buy_date") if recs else pd.DataFrame()


def ew_fwd(fwd: dict[str, pd.DataFrame]) -> pd.DataFrame:
    frames = []
    for code, df in fwd.items():
        if df is None or df.empty:
            continue
        ok = df[df["ok"] == True][["gross", "net"]].copy()  # noqa: E712
        if ok.empty:
            continue
        ok["code"] = code
        frames.append(ok)
    if not frames:
        return pd.DataFrame()
    all_t = pd.concat(frames)
    return all_t.groupby(level=0).agg(ew_gross=("gross", "mean"), ew_net=("net", "mean"), n=("net", "size"))


def summarize(trades: list[Trade], hold: int) -> dict:
    executed = [t for t in trades if not t.skipped]
    skipped = [t for t in trades if t.skipped]
    n = len(executed)
    skip_reasons = pd.Series([t.skip_reason for t in skipped]).value_counts().to_dict() if skipped else {}
    base = {
        "hold_days": hold,
        "signals_raw": len(trades),
        "trades": n,
        "skipped": len(skipped),
        "skip_reasons": skip_reasons,
    }
    if n == 0:
        base.update(
            {
                "win_rate": None,
                "avg_net": None,
                "median_net": None,
                "avg_gross": None,
                "pl_ratio": None,
                "avg_win": None,
                "avg_loss": None,
                "n_win": 0,
                "n_loss": 0,
                "n_flat": 0,
                "best_net": None,
                "worst_net": None,
                "p5_net": None,
                "p95_net": None,
                "avg_idx_net": None,
                "avg_idx_gross": None,
                "avg_ew_net": None,
                "avg_excess_vs_idx_net": None,
                "avg_excess_vs_ew_net": None,
                "delayed_sells": 0,
                "unique_stocks": 0,
            }
        )
        return base
    nets = np.array([t.net_ret for t in executed], dtype=float)
    gross = np.array([t.gross_ret for t in executed], dtype=float)
    wins = nets[nets > 0]
    losses = nets[nets < 0]
    flats = nets[nets == 0]
    idx_nets = np.array([t.idx_net for t in executed if t.idx_net is not None], dtype=float)
    idx_gross = np.array([t.idx_gross for t in executed if t.idx_gross is not None], dtype=float)
    ew_nets = np.array([t.ew_net for t in executed if t.ew_net is not None], dtype=float)
    avg_win = float(np.mean(wins)) if len(wins) else None
    avg_loss = float(np.mean(losses)) if len(losses) else None
    pl_ratio = None
    if avg_win is not None and avg_loss is not None and avg_loss != 0:
        pl_ratio = float(avg_win / abs(avg_loss))
    base.update(
        {
            "win_rate": float(np.mean(nets > 0)),
            "avg_net": float(np.mean(nets)),
            "median_net": float(np.median(nets)),
            "avg_gross": float(np.mean(gross)),
            "pl_ratio": pl_ratio,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "n_win": int(len(wins)),
            "n_loss": int(len(losses)),
            "n_flat": int(len(flats)),
            "best_net": float(np.max(nets)),
            "worst_net": float(np.min(nets)),
            "p5_net": float(np.percentile(nets, 5)),
            "p95_net": float(np.percentile(nets, 95)),
            "avg_idx_net": float(np.mean(idx_nets)) if len(idx_nets) else None,
            "avg_idx_gross": float(np.mean(idx_gross)) if len(idx_gross) else None,
            "avg_ew_net": float(np.mean(ew_nets)) if len(ew_nets) else None,
            "avg_excess_vs_idx_net": float(np.mean(nets) - np.mean(idx_nets)) if len(idx_nets) else None,
            "avg_excess_vs_ew_net": float(np.mean(nets) - np.mean(ew_nets)) if len(ew_nets) else None,
            "delayed_sells": int(sum(1 for t in executed if t.sell_delayed)),
            "unique_stocks": int(len({t.code for t in executed})),
        }
    )
    return base


def run_backtest(
    formula_text: str,
    *,
    start: str,
    end: str,
    universe: str = "hs300",
    hold: int = 5,
    min_bars: int = 120,
    exclude_st: bool = True,
    state_first_only: bool = True,
    commission: float = DEFAULT_COMMISSION,
    stamp: float = DEFAULT_STAMP,
    slip: float = DEFAULT_SLIP,
    refresh: bool = False,
    formula_id: str = "formula",
    log: Callable[[str], None] | None = None,
) -> dict:
    def _log(msg: str) -> None:
        if log:
            log(msg)

    run_dt = now()
    if universe.lower() in ("a-share", "ashare", "a", "hs-a", "all"):
        _log("WARN: 全市场回测较重，可能需要较长时间下载与计算。默认建议使用 --universe hs300。")

    program = parse_formula(formula_text)
    needed = lookback_bars(program)
    univ, univ_prov = load_or_fetch_universe(universe, refresh=refresh, log=_log)
    univ["code"] = univ["code"].astype(str).str.zfill(6)
    index, index_prov = load_index(refresh=refresh)
    # calendar uses full available index, not sliced, so day_plus works around start/end
    cal = build_market_calendar(index)
    last_data = min(pd.Timestamp(end), pd.to_datetime(index["date"]).max())
    last_sig = last_signal_date(cal[cal <= last_data], hold)
    if last_sig is None:
        raise DataError("区间太短，无法在持有期结束后卖出")
    signal_start = pd.Timestamp(start)

    stocks: dict[str, pd.DataFrame] = {}
    signals: dict[str, pd.Series] = {}
    load_fail = 0
    skipped_st = 0
    hist_start = "2022-01-01"
    rows = univ.to_dict("records")
    _log(f"loading {len(rows)} stocks for backtest {start}..{end} hold={hold}")
    for i, row in enumerate(rows, 1):
        code = row["code"]
        name = str(row.get("name") or "")
        if exclude_st and (row.get("is_st") in (True, "True", "true", 1, "1") or is_st_name(name)):
            skipped_st += 1
            continue
        try:
            qfq, raw, prov = load_hist_pair(code, start=hist_start, end=end, refresh=refresh)
            df = merge_qfq_raw(qfq, raw)
            df["name"] = name
            df["code"] = code
            ev = evaluate_formula(program, df.rename(columns={"volume": "volume"}) if "volume" in df.columns else df, name=name)
            sig = ev.signal
            if state_first_only:
                sig = first_day(sig)
            df = df.copy()
            df["signal"] = sig.reindex(df.index).fillna(False).astype(bool)
            # attach date index after eval — evaluate used RangeIndex of df
            # evaluate_formula uses df.index; we kept default RangeIndex. Good, signal aligns.
            stocks[code] = df
            signals[code] = df["signal"]
        except Exception as e:
            load_fail += 1
            _log(f"FAIL {code} {name}: {e}")
        if i % 50 == 0 or i == len(rows):
            _log(f"loaded {i}/{len(rows)} ok={len(stocks)} fail={load_fail}")

    if not stocks:
        raise DataError("没有任何股票成功加载行情，无法回测")

    _log("precompute forward returns")
    fwd = precompute_fwd(stocks, cal, hold, commission, stamp, slip)
    idx_f = index_fwd(index, cal, hold, commission, stamp, slip)
    ew_f = ew_fwd(fwd)

    trades: list[Trade] = []
    for code, df in stocks.items():
        name = str(df["name"].iloc[0]) if "name" in df.columns else ""
        d = df.sort_values("date")
        if len(d) < min_bars + 5:
            continue
        ftab = fwd.get(code)
        if ftab is None or ftab.empty:
            continue
        for _, row in d.iterrows():
            dt = pd.Timestamp(row["date"])
            if dt < signal_start or dt > last_sig:
                continue
            hist = int((pd.to_datetime(d["date"]) <= dt).sum())
            if hist < min_bars:
                continue
            if not bool(row.get("signal", False)):
                continue
            buy_dt = next_market_day(cal, dt)
            if buy_dt is None:
                trades.append(
                    Trade(formula_id, code, name, str(dt.date()), "", "", 0, 0, 0, 0, hold, 0, True, "no_buy_date", None, None, None, None)
                )
                continue
            if buy_dt not in ftab.index:
                trades.append(
                    Trade(formula_id, code, name, str(dt.date()), str(buy_dt.date()), "", 0, 0, 0, 0, hold, 0, True, "buy_bar_missing", None, None, None, None)
                )
                continue
            rec = ftab.loc[buy_dt]
            if isinstance(rec, pd.DataFrame):
                rec = rec.iloc[0]
            if not bool(rec.get("ok", False)):
                sd = rec.get("sell_delayed", 0)
                try:
                    sd_i = 0 if sd is None or (isinstance(sd, float) and math.isnan(sd)) else int(sd)
                except (TypeError, ValueError):
                    sd_i = 0
                trades.append(
                    Trade(
                        formula_id, code, name, str(dt.date()), str(buy_dt.date()), "",
                        0, 0, 0, 0, hold, sd_i, True,
                        str(rec.get("reason", "cannot_trade") or "cannot_trade"),
                        None, None, None, None,
                    )
                )
                continue
            ig = in_ = eg = en = None
            if not idx_f.empty and buy_dt in idx_f.index:
                ig = float(idx_f.loc[buy_dt, "gross"])
                in_ = float(idx_f.loc[buy_dt, "net"])
            if ew_f is not None and not ew_f.empty and buy_dt in ew_f.index:
                eg = float(ew_f.loc[buy_dt, "ew_gross"])
                en = float(ew_f.loc[buy_dt, "ew_net"])
            trades.append(
                Trade(
                    formula=formula_id,
                    code=code,
                    name=name,
                    signal_date=str(dt.date()),
                    buy_date=str(pd.Timestamp(buy_dt).date()),
                    sell_date=str(pd.Timestamp(rec["sell_date"]).date()),
                    buy_open=float(rec["buy_open"]),
                    sell_open=float(rec["sell_open"]),
                    gross_ret=float(rec["gross"]),
                    net_ret=float(rec["net"]),
                    hold_days=hold,
                    sell_delayed=int(rec.get("sell_delayed", 0) or 0),
                    skipped=False,
                    skip_reason="",
                    idx_gross=ig,
                    idx_net=in_,
                    ew_gross=eg,
                    ew_net=en,
                )
            )

    metrics = summarize(trades, hold)
    # Unconditional pool baseline: every successful open-to-open hold in the
    # same buy-date window as the strategy (first buy = next session after the
    # first trading day on/after start; last buy = next session after last_sig).
    def _on_or_after(cal, dt):
        loc = cal.searchsorted(dt, side="left")
        if loc >= len(cal):
            return None
        return cal[loc]

    first_sig = _on_or_after(cal, signal_start)
    first_buy = next_market_day(cal, first_sig) if first_sig is not None else None
    last_buy = next_market_day(cal, last_sig)
    baseline_nets = []
    baseline_gross = []
    for code, ftab in fwd.items():
        if ftab is None or ftab.empty:
            continue
        ok = ftab[ftab["ok"] == True]  # noqa: E712
        for buy_dt, rec in ok.iterrows():
            if first_buy is not None and buy_dt < first_buy:
                continue
            if last_buy is not None and buy_dt > last_buy:
                continue
            baseline_nets.append(float(rec["net"]))
            baseline_gross.append(float(rec["gross"]))
    baseline = {
        "hold_days": hold,
        "n": len(baseline_nets),
        "avg_net": float(np.mean(baseline_nets)) if baseline_nets else None,
        "avg_gross": float(np.mean(baseline_gross)) if baseline_gross else None,
        "win_rate": float(np.mean(np.array(baseline_nets) > 0)) if baseline_nets else None,
    }
    metrics["unconditional_pool_avg_net"] = baseline["avg_net"]
    metrics["unconditional_pool_win_rate"] = baseline["win_rate"]
    metrics["unconditional_pool_n"] = baseline["n"]
    metrics["last_signal"] = str(last_sig.date())
    metrics["formula"] = formula_id

    summary = {
        "mode": "backtest",
        "run_at": run_dt.isoformat(timespec="seconds"),
        "finished_at": now_iso(),
        "timezone": "Asia/Shanghai",
        "signal_start": start,
        "signal_end_requested": end,
        "data_last": str(last_data.date()),
        "last_signal": str(last_sig.date()),
        "universe": universe,
        "universe_provenance": univ_prov,
        "universe_count": int(len(univ)),
        "loaded": int(len(stocks)),
        "load_fail": int(load_fail),
        "st_skipped": int(skipped_st),
        "index_provenance": index_prov,
        "min_bars_before_signal": min_bars,
        "formula_lookback": needed,
        "state_first_only": state_first_only,
        "state_first_only_note": (
            "连续多日为真的条件默认只在条件首日开仓（--state-first-only）。"
            "CROSS 本身已是触发型，再套用首日通常无影响。"
            "若要与“每个信号日都开仓”的旧回测对齐，请加 --no-state-first-only。"
        ),
        "costs": {
            "commission_each_side": commission,
            "stamp_sell": stamp,
            "slippage_each_side": slip,
            "round_trip_drag": commission * 2 + stamp + slip * 2,
        },
        "rules": (
            "信号与收益用前复权价格；涨跌停判断用不复权开高低收。"
            "入场：信号日次日（下一指数交易日）开盘买入；当日停牌或开盘涨停则跳过。"
            f"出场：买入后再持有 {hold} 个交易日，于下一开盘卖出；"
            "若卖出日一字跌停或停牌，最多再推迟 10 个交易日。"
            "同一只股票持仓期内若再出信号仍单独计为一笔。"
        ),
        "price_adjust": "信号与收益：前复权；涨跌停：不复权。",
        "bar_source": (
            "优先历史验证缓存（新浪 ak.stock_zh_a_hist_sina，区间约 2022-01 起）；"
            "备选腾讯 ak.stock_zh_a_hist_tx。指数为 ak.index_zh_daily_sina(symbol='sh000300')。"
        ),
        "hhv_llv": "HHV/LLV 窗口含当日，故 CLOSE>HHV(CLOSE,N) 在数学上不成立。",
        "formula_text": formula_text,
        "metrics": metrics,
        "baseline": baseline,
    }
    return {"summary": summary, "trades": trades, "metrics": metrics}
