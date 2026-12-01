"""Run a formula against a universe on one trading day."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Callable

import numpy as np
import pandas as pd

from .data import (
    SESSION_ASOF_CUTOFF,
    default_asof,
    load_or_fetch_universe,
    load_unadj_bars,
    make_session,
    now,
    now_iso,
    sina_symbol,
)
from .errors import DataError, FormulaError
from .evaluator import evaluate_formula, is_st_name, last_values, lookback_bars
from .functions import fn_ma
from .parser import parse_formula

# Sort used when the formula exposes 区间振幅 / 当前价位置 (matches the
# earlier bottom-volume screen).
W_AMP, W_POS, W_VOL = 0.40, 0.40, 0.20
AMP_MAX, POS_MAX, VOL_MID, VOL_HALFSPAN = 0.35, 0.45, 1.9, 0.6


def _scalar(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if not np.isfinite(v) else float(v)
    if isinstance(v, pd.Series):
        if v.empty:
            return None
        return _scalar(v.iloc[-1])
    return v


def score_bottom_volume(row: dict) -> float | None:
    amp = row.get("区间振幅")
    pos = row.get("当前价位置")
    vol_ratio = row.get("vol_ma_ratio")
    if amp is None or pos is None or vol_ratio is None:
        return None
    try:
        return float(
            W_AMP * (float(amp) / AMP_MAX)
            + W_POS * (float(pos) / POS_MAX)
            + W_VOL * abs(float(vol_ratio) - VOL_MID) / VOL_HALFSPAN
        )
    except (TypeError, ValueError):
        return None


def sort_rule_text(used: str) -> str:
    if used == "bottom_volume":
        return (
            f"命中超过截取上限时，按综合分升序："
            f"score = {W_AMP}*(区间振幅/{AMP_MAX}) + {W_POS}*(当前价位置/{POS_MAX}) "
            f"+ {W_VOL}*abs(V/MA(V,20)-{VOL_MID})/{VOL_HALFSPAN}；"
            "分数越低越接近“振幅更小、更靠区间下部、量能更接近温和区间中枢 1.9 倍”。"
        )
    if used == "code":
        return "命中超过截取上限时，按股票代码升序截取（公式未提供可解释的排序中间量）。"
    return used


def evaluate_stock(
    bars: pd.DataFrame,
    program,
    *,
    asof: str,
    name: str,
    min_bars: int,
    needed: int,
) -> dict:
    d = bars[pd.to_datetime(bars["date"]) <= pd.Timestamp(asof)].copy()
    d = d.drop_duplicates("date").sort_values("date").reset_index(drop=True)
    rec: dict[str, Any] = {
        "bars_used": int(len(d)),
        "first_date": str(pd.to_datetime(d["date"]).min().date()) if len(d) else None,
        "last_date": str(pd.to_datetime(d["date"]).max().date()) if len(d) else None,
        "source": d["source"].iloc[-1] if len(d) and "source" in d.columns else None,
    }
    if len(d) == 0 or str(pd.to_datetime(d["date"]).max().date()) != asof:
        rec["exclude_reason"] = "停牌或基准日无K线"
        rec["matched"] = False
        return rec
    last = d.iloc[-1]
    close = float(last["close"])
    vol = float(last["volume"])
    rec.update(
        {
            "close": close,
            "open": float(last["open"]),
            "high": float(last["high"]),
            "low": float(last["low"]),
            "volume": vol,
        }
    )
    if close <= 0 or vol < 0 or not np.isfinite(close):
        rec["exclude_reason"] = "基准日收盘价或成交量无效"
        rec["matched"] = False
        return rec
    if vol == 0:
        rec["exclude_reason"] = "基准日成交量为0（疑似停牌）"
        rec["matched"] = False
        return rec
    need = max(min_bars, needed)
    if len(d) < need:
        rec["exclude_reason"] = f"上市或有效K线不足{need}个交易日"
        rec["matched"] = False
        return rec

    try:
        result = evaluate_formula(program, d, name=name)
    except FormulaError:
        raise
    except Exception as e:
        rec["exclude_reason"] = f"公式计算失败：{e}"
        rec["matched"] = False
        return rec

    snap = last_values(result.assignments)
    rec.update(snap)
    # Helper columns (unit-invariant ratios) for reporting / sorting.
    try:
        vol_ma = fn_ma(d["volume"], 20)
        rec["vol_ma_ratio"] = _scalar(d["volume"].iloc[-1] / vol_ma.iloc[-1]) if pd.notna(vol_ma.iloc[-1]) and vol_ma.iloc[-1] else None
    except Exception:
        rec["vol_ma_ratio"] = None
    try:
        if len(d) >= 2 and float(d["volume"].iloc[-2]) > 0:
            rec["vol_yday_ratio"] = float(d["volume"].iloc[-1] / d["volume"].iloc[-2])
        else:
            rec["vol_yday_ratio"] = None
    except Exception:
        rec["vol_yday_ratio"] = None

    matched = bool(result.signal.iloc[-1]) if len(result.signal) else False
    rec["matched"] = matched
    rec["output_name"] = result.output_name
    rec["computable"] = True
    return rec


def run_screen(
    formula_text: str,
    *,
    asof: str | None = None,
    universe: str = "a-share",
    min_bars: int = 60,
    exclude_st: bool = True,
    exclude_suspended: bool = True,
    top_n: int = 20,
    refresh: bool = False,
    log: Callable[[str], None] | None = None,
) -> dict:
    def _log(msg: str) -> None:
        if log:
            log(msg)

    run_dt = now()
    program = parse_formula(formula_text)
    needed = lookback_bars(program)
    univ, univ_prov = load_or_fetch_universe(universe, refresh=refresh, log=_log)
    univ = univ.copy()
    univ["code"] = univ["code"].astype(str).str.zfill(6)
    if "name" not in univ.columns:
        univ["name"] = ""
    if "symbol" not in univ.columns:
        univ["symbol"] = univ["code"].map(sina_symbol)
    if "is_st" not in univ.columns:
        univ["is_st"] = univ["name"].map(is_st_name)

    if asof is None:
        asof = default_asof(refresh=refresh)
        asof_reason = (
            f"运行时点 {run_dt.strftime('%Y-%m-%d %H:%M:%S %Z')}；"
            f"沪深常规收盘 {SESSION_ASOF_CUTOFF}；"
            + (
                "已过收盘，可用当天K线。"
                if run_dt.strftime("%H:%M:%S") >= SESSION_ASOF_CUTOFF
                else "尚未收盘，使用最近一个完整交易日，丢弃当日未完成K线。"
            )
        )
    else:
        asof_reason = f"用户指定基准日 {asof}"

    st_rows = univ[univ["is_st"] == True]  # noqa: E712
    targets = univ[univ["is_st"] != True] if exclude_st else univ  # noqa: E712

    results: list[dict] = []
    fail = 0
    datalen = max(250, needed + 40, min_bars + 40)

    def work(row: dict) -> dict:
        code, name, symbol = row["code"], str(row.get("name") or ""), str(row.get("symbol") or sina_symbol(row["code"]))
        rec = {
            "code": code,
            "name": name,
            "symbol": symbol,
            "is_st": bool(row.get("is_st", False)),
            "matched": False,
        }
        try:
            # thread-local session created lazily via make_session; reuse one per call
            bars, src = load_unadj_bars(
                code,
                symbol,
                asof=asof,
                min_bars=min_bars,
                required_bars=max(min_bars, needed),
                datalen=datalen,
                session=make_session(),
                refresh=refresh,
            )
            ev = evaluate_stock(
                bars,
                program,
                asof=asof,
                name=name,
                min_bars=min_bars,
                needed=needed,
            )
            rec.update(ev)
            rec["fetch_source"] = ev.get("source") or src
            if not exclude_suspended and ev.get("exclude_reason") == "停牌或基准日无K线":
                # still not a match, but keep the reason
                pass
            if rec.get("is_st") and exclude_st:
                rec["matched"] = False
                rec["exclude_reason"] = rec.get("exclude_reason") or "名称含ST或退市"
        except FormulaError:
            raise
        except Exception as e:
            rec["ok"] = False
            rec["exclude_reason"] = f"行情获取失败: {e}"
            rec["error"] = str(e)
        return rec

    rows = targets.to_dict("records")
    _log(f"universe={universe} size={len(univ)} targets={len(rows)} st={int(univ['is_st'].sum())} asof={asof}")
    # Sequential is fine when everything is cached; threads help on refetch.
    # Use threads always — parquet reads + eval are cheap enough.
    formula_error = None
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = [ex.submit(work, row) for row in rows]
        done = 0
        for fut in as_completed(futs):
            try:
                rec = fut.result()
            except FormulaError as e:
                formula_error = e
                # cancel remaining? still need to drain
                rec = None
            if formula_error is not None:
                continue
            results.append(rec)
            if str(rec.get("exclude_reason") or "").startswith("行情获取失败"):
                fail += 1
            done += 1
            if done % 500 == 0 or done == len(rows):
                _log(
                    f"progress {done}/{len(rows)} fail={fail} "
                    f"matches={sum(1 for r in results if r.get('matched'))}"
                )
    if formula_error is not None:
        raise formula_error

    if exclude_st:
        for _, r in st_rows.iterrows():
            results.append(
                {
                    "code": r["code"],
                    "name": r["name"],
                    "symbol": r.get("symbol"),
                    "is_st": True,
                    "matched": False,
                    "exclude_reason": "名称含ST或退市（NOT(ST) / STRFIND(STKNAME,'ST',1)=0 按名称剔除，含 *ST、SST、退市）",
                }
            )

    res_df = pd.DataFrame(results)
    matches = res_df[res_df["matched"] == True].copy()  # noqa: E712

    sort_used = "code"
    if len(matches):
        # Auto scoring when the bottom-volume intermediates exist.
        if "区间振幅" in matches.columns and "当前价位置" in matches.columns:
            matches["score"] = matches.apply(lambda r: score_bottom_volume(r.to_dict()), axis=1)
            if matches["score"].notna().any():
                matches = matches.sort_values(
                    ["score", "区间振幅", "当前价位置", "code"],
                    ascending=True,
                )
                sort_used = "bottom_volume"
            else:
                matches = matches.sort_values("code")
                sort_used = "code"
        else:
            matches = matches.sort_values("code")
            sort_used = "code"
        matches = matches.reset_index(drop=True)

    top = matches.head(int(top_n)) if top_n and len(matches) > top_n else matches
    computable = res_df[res_df.get("computable") == True] if "computable" in res_df.columns else pd.DataFrame()  # noqa: E712

    summary = {
        "mode": "screen",
        "run_at": run_dt.isoformat(timespec="seconds"),
        "finished_at": now_iso(),
        "timezone": "Asia/Shanghai",
        "asof_date": asof,
        "asof_reason": asof_reason,
        "universe": universe,
        "universe_provenance": univ_prov,
        "universe_count": int(len(univ)),
        "st_excluded": int(len(st_rows)) if exclude_st else 0,
        "exclude_st": exclude_st,
        "exclude_suspended": exclude_suspended,
        "targets": int(len(targets)),
        "fetch_fail": int(fail),
        "computable": int(len(computable)),
        "match_count": int(len(matches)),
        "top_n": int(len(top)),
        "top_n_requested": int(top_n),
        "sort_rule": sort_rule_text(sort_used),
        "sort_used": sort_used,
        "min_bars": min_bars,
        "formula_lookback": needed,
        "price_adjust": "不复权（对齐同花顺选股习惯）。近窗口内分红送转会造成区间跳空。",
        "st_rule": (
            "名称含 ST 或 退（含 *ST、ST、SST、退市等）视为 ST。"
            "公式里的 NOT(ST) 与 STRFIND(STKNAME,'ST',1)=0 均按名称剔除处理；"
            "同花顺官方并未将 ST 列为基础函数，这是本程序的约定。"
        ),
        "bar_source": (
            "优先本机缓存与历史验证缓存；主源为新浪财经 CN_MarketDataService.getKLineData"
            "（不复权，成交量股转手），备选腾讯 kline。"
        ),
        "hhv_llv": "HHV/LLV 窗口含基准日。",
        "formula_text": formula_text,
    }
    return {
        "summary": summary,
        "all": res_df,
        "matches": matches,
        "top": top,
    }
