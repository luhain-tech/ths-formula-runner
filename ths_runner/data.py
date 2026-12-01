"""Market-data access: Sina / Tencent / AKShare, with legacy-cache reuse.

Never writes into /workspace/ths-formula-verify or /workspace/ths-bottom-volume-screen.
New downloads go under the cache root resolved by ths_runner.paths.cache_root().
Short screening bars and long backtest history are stored separately.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .errors import DataError
from . import paths
from .paths import (
    LEGACY_CONS,
    LEGACY_INDEX,
    LEGACY_QFQ,
    LEGACY_RAW,
    LEGACY_SCREEN_BARS,
    LEGACY_SCREEN_UNIVERSE,
    LEGACY_VERIFY_META,
    ensure_cache_dirs,
)

TZ = ZoneInfo("Asia/Shanghai")
SESSION_ASOF_CUTOFF = "15:00:00"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
SINA_PAGE_SIZE = 80
DEFAULT_SCREEN_DATALEN = 250
WORKERS = 16
SLEEP = 0.12
MAX_RETRY = 4

MAX_RETRY = 4

# Official / common names for previous close and daily percent change.
PRECLOSE_NAMES = ("preclose", "prevclose", "前收盘", "pre_close", "official_preclose")
PCT_NAMES = ("pct", "pct_chg", "p_change", "涨跌幅", "changepercent", "official_pct", "change_pct")

# When a hist cache starts slightly after the requested start (weekends), still accept it.
HIST_START_TOLERANCE_DAYS = 12


def parse_shanghai_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def fetched_same_shanghai_day(fetched_at: str | None, run_dt: datetime | None = None) -> bool:
    """True if fetched_at falls on the same Asia/Shanghai calendar date as run_dt."""
    dt = parse_shanghai_datetime(fetched_at)
    if dt is None:
        return False
    run_dt = run_dt or now()
    return dt.date() == run_dt.date()


def past_session_close(run_dt: datetime | None = None) -> bool:
    run_dt = run_dt or now()
    return run_dt.strftime("%H:%M:%S") >= SESSION_ASOF_CUTOFF


def hist_fetch_start(signal_start: str, min_bars: int = 120, lookback: int = 0) -> str:
    """Calendar date to begin downloading history: signal start minus lookback pad.

    Pad is about two calendar days per needed trading bar, plus a buffer.
    Not a fixed floor such as 2022-01-01.
    """
    need = max(int(min_bars or 0), int(lookback or 0), 120)
    pad_days = need * 2 + 30
    start = pd.Timestamp(signal_start) - pd.Timedelta(days=pad_days)
    return str(start.date())


def resolve_backtest_window(
    start: str | None,
    end: str | None,
    *,
    asof: str | None = None,
    refresh: bool = False,
) -> tuple[str, str]:
    """Default end = latest complete session; default start = about one year earlier."""
    resolved_end = end or asof or default_asof(refresh=refresh)
    if start:
        resolved_start = start
    else:
        resolved_start = str((pd.Timestamp(resolved_end) - pd.Timedelta(days=365)).date())
    if pd.Timestamp(resolved_start) > pd.Timestamp(resolved_end):
        raise DataError(f"回测起点 {resolved_start} 晚于终点 {resolved_end}")
    return resolved_start, resolved_end


def _pick_named_column(df: pd.DataFrame, names: tuple[str, ...]) -> str | None:
    cols = {str(c).lower(): c for c in df.columns}
    for name in names:
        if name.lower() in cols:
            return cols[name.lower()]
    return None


def _write_parquet_with_meta(path: Path, df: pd.DataFrame, meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    payload = dict(meta)
    payload.setdefault("written_at", now_iso())
    path.with_suffix(".meta.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def _read_bars_meta(path: Path) -> dict:
    meta_path = path.with_suffix(".meta.json")
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def screen_cache_ok(
    df: pd.DataFrame,
    *,
    asof: str | None,
    required_bars: int,
    requested_datalen: int | None = None,
    meta: dict | None = None,
) -> bool:
    """Whether a short screening cache covers asof and the required lookback.

    A short series is accepted only when a previous fetch already asked for at
    least `requested_datalen` bars (the source had nothing more). A short file
    without that metadata is treated as incomplete, not as a new listing.
    """
    if df is None or df.empty:
        return False
    dates = pd.to_datetime(df["date"])
    if asof:
        last = str(dates.max().date())
        if last < asof:
            return False
        have = int((dates <= pd.Timestamp(asof)).sum())
    else:
        have = int(len(df))
    need = max(int(required_bars or 0), 1)
    if have >= need:
        return True
    meta = meta or {}
    fetched = meta.get("datalen")
    try:
        fetched_i = int(fetched) if fetched is not None else None
    except (TypeError, ValueError):
        fetched_i = None
    want = int(requested_datalen or need)
    if fetched_i is not None and fetched_i >= want:
        return True
    return False


def hist_cache_ok(
    df: pd.DataFrame,
    *,
    start: str,
    end: str,
    meta: dict | None = None,
) -> bool:
    """Whether a long history cache covers [start, end] (start may include lookback pad)."""
    if df is None or df.empty:
        return False
    dates = pd.to_datetime(df["date"])
    first = dates.min()
    last = dates.max()
    need_from = pd.Timestamp(start)
    need_to = pd.Timestamp(end)
    if last < need_to:
        meta = meta or {}
        fetch_end = meta.get("fetch_end")
        if not fetch_end or str(pd.Timestamp(fetch_end).date()) < end:
            return False
    if first <= need_from:
        return True
    # Starts after the requested start: accept only if we already fetched from
    # on or before that start (the stock listed later), or the gap is just a weekend.
    if first <= need_from + pd.Timedelta(days=HIST_START_TOLERANCE_DAYS):
        return True
    meta = meta or {}
    fetch_start = meta.get("fetch_start")
    if fetch_start and pd.Timestamp(fetch_start) <= need_from:
        return True
    return False



def now() -> datetime:
    return datetime.now(TZ)


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def sina_symbol(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("6", "9", "5")):
        return "sh" + code
    return "sz" + code


def is_hs_a(code: str, symbol: str = "") -> bool:
    symbol = (symbol or "").lower()
    if symbol.startswith("bj"):
        return False
    if not re.fullmatch(r"\d{6}", str(code)):
        return False
    return bool(re.match(r"^(60|68|69|000|001|002|003|300|301)", str(code)))


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    retry = Retry(
        total=2,
        connect=2,
        read=2,
        backoff_factor=0.4,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=WORKERS, pool_maxsize=WORKERS)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


def parse_sina_jsonp(text: str) -> list:
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end < start:
        raise ValueError(f"no json array in jsonp: {text[:180]}")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, list):
        raise ValueError("jsonp payload is not a list")
    return data


def fetch_sina_kline(session: requests.Session, symbol: str, datalen: int) -> pd.DataFrame:
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/IO.X=/CN_MarketDataService.getKLineData"
    params = {"symbol": symbol, "scale": 240, "ma": "no", "datalen": datalen}
    r = session.get(url, params=params, timeout=15, headers={"Referer": "https://finance.sina.com.cn/"})
    r.raise_for_status()
    raw = parse_sina_jsonp(r.text)
    if not raw:
        raise ValueError("empty sina kline")
    df = pd.DataFrame(raw)
    out = pd.DataFrame(
        {
            "date": pd.to_datetime(df["day"]),
            "open": pd.to_numeric(df["open"], errors="coerce"),
            "high": pd.to_numeric(df["high"], errors="coerce"),
            "low": pd.to_numeric(df["low"], errors="coerce"),
            "close": pd.to_numeric(df["close"], errors="coerce"),
            "volume_shares": pd.to_numeric(df["volume"], errors="coerce"),
        }
    )
    out["volume"] = out["volume_shares"] / 100.0  # 手
    out["source"] = "sina"
    out["adjust"] = "raw"
    return (
        out.dropna(subset=["date", "open", "high", "low", "close", "volume"])
        .sort_values("date")
        .reset_index(drop=True)
    )


def fetch_tencent_kline(session: requests.Session, symbol: str, datalen: int) -> pd.DataFrame:
    url = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
    params = {"param": f"{symbol},day,,,{datalen},"}
    r = session.get(url, params=params, timeout=15, headers={"Referer": "https://finance.qq.com/"})
    r.raise_for_status()
    payload = r.json()
    data = (payload or {}).get("data") or {}
    block = data.get(symbol) or {}
    bars = block.get("day") or []
    if not bars:
        raise ValueError(f"empty tencent kline: {str(payload)[:200]}")
    rows = []
    for b in bars:
        rows.append({"date": b[0], "open": b[1], "close": b[2], "high": b[3], "low": b[4], "volume": b[5]})
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["volume_shares"] = df["volume"] * 100.0
    df["source"] = "tencent"
    df["adjust"] = "raw"
    return (
        df.dropna(subset=["date", "open", "high", "low", "close", "volume"])
        .sort_values("date")
        .reset_index(drop=True)
    )


def fetch_unadj_bars(session: requests.Session, symbol: str, datalen: int) -> tuple[pd.DataFrame, str]:
    last_err = None
    for attempt in range(3):
        try:
            return fetch_sina_kline(session, symbol, datalen), "sina"
        except Exception as e:
            last_err = e
            time.sleep(0.35 * (attempt + 1))
    try:
        return fetch_tencent_kline(session, symbol, datalen), "tencent"
    except Exception as e:
        raise DataError(f"{symbol} 日线获取失败 sina={last_err}; tencent={e}") from e


def sina_node_count(session: requests.Session, node: str) -> int:
    url = (
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/"
        f"json_v2.php/Market_Center.getHQNodeStockCount?node={node}"
    )
    r = session.get(url, timeout=15, headers={"Referer": "https://finance.sina.com.cn/"})
    r.raise_for_status()
    return int(r.text.strip().strip('"'))


def sina_node_page(session: requests.Session, node: str, page: int, num: int) -> list[dict]:
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    params = {"page": page, "num": num, "sort": "symbol", "asc": 1, "node": node, "symbol": "", "_s_r_a": "init"}
    r = session.get(url, params=params, timeout=20, headers={"Referer": "https://vip.stock.finance.sina.com.cn/"})
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError(f"unexpected node page payload for {node} p{page}: {str(data)[:200]}")
    return data


def fetch_a_share_universe(session: requests.Session, log=lambda *_: None) -> pd.DataFrame:
    rows = []
    for node in ("sh_a", "sz_a"):
        count = sina_node_count(session, node)
        n_pages = (count + SINA_PAGE_SIZE - 1) // SINA_PAGE_SIZE
        log(f"universe node={node} count={count} pages={n_pages}")
        seen = 0
        for page in range(1, n_pages + 1):
            last_err = None
            for attempt in range(4):
                try:
                    chunk = sina_node_page(session, node, page, SINA_PAGE_SIZE)
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    time.sleep(0.6 * (attempt + 1))
            if last_err is not None:
                raise DataError(f"拉取股票名单失败 {node} page {page}: {last_err}") from last_err
            for item in chunk:
                rows.append(
                    {
                        "symbol": str(item.get("symbol", "")).lower(),
                        "code": str(item.get("code", "")).zfill(6),
                        "name": str(item.get("name", "")),
                        "node": node,
                    }
                )
            seen += len(chunk)
            time.sleep(0.08)
        if seen != count:
            log(f"WARN {node} fetched {seen} != announced {count}")
    df = pd.DataFrame(rows).drop_duplicates(subset=["code"], keep="first")
    df = df[df.apply(lambda r: is_hs_a(r["code"], r["symbol"]), axis=1)].copy()
    df["is_st"] = df["name"].str.contains(r"ST|退", regex=True, case=False)
    df["source"] = "sina Market_Center sh_a+sz_a"
    df["fetched_at"] = now_iso()
    return df.reset_index(drop=True)


def _normalize_cons(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "code" not in out.columns:
        if "成分券代码" in out.columns:
            out["code"] = out["成分券代码"].astype(str).str.zfill(6)
        else:
            raise DataError(f"成分股表缺少代码列：{list(out.columns)}")
    else:
        out["code"] = out["code"].astype(str).str.zfill(6)
    if "name" not in out.columns:
        if "成分券名称" in out.columns:
            out["name"] = out["成分券名称"].astype(str)
        else:
            out["name"] = ""
    out["symbol"] = out["code"].map(sina_symbol)
    if "is_st" not in out.columns:
        out["is_st"] = out["name"].astype(str).str.contains(r"ST|退", regex=True, case=False)
    else:
        out["is_st"] = out["is_st"].isin((True, "True", "true", 1, "1"))
    return out



def _read_universe_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"code": str})
    df["code"] = df["code"].astype(str).str.zfill(6)
    return df


def _universe_cache_current(
    df: pd.DataFrame,
    path: Path,
    *,
    fetched_at: str | None = None,
    run_dt: datetime | None = None,
) -> bool:
    """Universe lists are refreshed when the calendar day changes (Asia/Shanghai)."""
    stamp = fetched_at
    if not stamp and "fetched_at" in df.columns and len(df) and pd.notna(df["fetched_at"].iloc[0]):
        stamp = str(df["fetched_at"].iloc[0])
    if not stamp:
        meta = _read_bars_meta(path)
        stamp = meta.get("fetched_at") or meta.get("written_at")
    if not stamp:
        try:
            stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=TZ).isoformat(timespec="seconds")
        except OSError:
            return False
    return fetched_same_shanghai_day(stamp, run_dt)


def load_or_fetch_universe(
    universe: str,
    *,
    refresh: bool = False,
    log=lambda *_: None,
) -> tuple[pd.DataFrame, dict]:
    """Return a frame with code/name/symbol/is_st plus provenance."""
    ensure_cache_dirs()
    universe = universe.lower().replace("_", "-")
    provenance = {"universe": universe, "fetched_at": now_iso(), "timezone": "Asia/Shanghai"}
    if universe in ("a-share", "ashare", "a", "hs-a", "all"):
        cache_path = paths.universe_dir() / "a_share.csv"
        cached = _read_universe_csv(cache_path) if cache_path.exists() else None
        if not refresh and cached is not None and _universe_cache_current(cached, cache_path):
            provenance.update({"source": "local cache " + str(cache_path), "used_cache": True})
            return cached, provenance
        legacy_df = None
        if LEGACY_SCREEN_UNIVERSE.exists():
            legacy_df = _read_universe_csv(LEGACY_SCREEN_UNIVERSE)
            if "is_st" not in legacy_df.columns:
                legacy_df["is_st"] = legacy_df["name"].astype(str).str.contains(r"ST|退", regex=True, case=False)
            if "symbol" not in legacy_df.columns:
                legacy_df["symbol"] = legacy_df["code"].map(sina_symbol)
        if not refresh and cached is None and legacy_df is not None and _universe_cache_current(legacy_df, LEGACY_SCREEN_UNIVERSE):
            provenance.update(
                {
                    "source": "legacy 新浪 Market_Center 缓存 " + str(LEGACY_SCREEN_UNIVERSE),
                    "used_cache": True,
                    "legacy": True,
                }
            )
            return legacy_df, provenance
        log("fetching A-share universe from Sina Market_Center")
        session = make_session()
        try:
            df = fetch_a_share_universe(session, log=log)
        except Exception as e:
            stale = cached if cached is not None else legacy_df
            if stale is not None:
                provenance.update(
                    {
                        "source": "stale cache after refresh failure " + str(cache_path if cached is not None else LEGACY_SCREEN_UNIVERSE),
                        "used_cache": True,
                        "stale": True,
                        "refresh_error": str(e),
                    }
                )
                return stale, provenance
            raise DataError(f"无法获取沪深 A 股名单：{e}") from e
        df.to_csv(cache_path, index=False, encoding="utf-8-sig")
        provenance.update(
            {
                "source": "新浪财经 Market_Center.getHQNodeData，节点 sh_a + sz_a",
                "used_cache": False,
                "count": int(len(df)),
            }
        )
        return df, provenance

    if universe in ("hs300", "csi300", "000300"):
        cache_path = paths.universe_dir() / "hs300.csv"
        cached = _normalize_cons(pd.read_csv(cache_path, dtype={"code": str})) if cache_path.exists() else None
        if not refresh and cached is not None and _universe_cache_current(cached, cache_path):
            provenance.update({"source": "local cache " + str(cache_path), "used_cache": True})
            return cached, provenance
        legacy_df = None
        legacy_meta = {}
        if LEGACY_CONS.exists():
            legacy_df = _normalize_cons(pd.read_csv(LEGACY_CONS, dtype={"code": str}))
            if LEGACY_VERIFY_META.exists():
                legacy_meta = json.loads(LEGACY_VERIFY_META.read_text(encoding="utf-8"))
        if not refresh and cached is None and legacy_df is not None and _universe_cache_current(
            legacy_df, LEGACY_CONS, fetched_at=legacy_meta.get("fetched_at")
        ):
            provenance.update(
                {
                    "source": legacy_meta.get(
                        "constituent_source",
                        "中证指数 ak.index_stock_cons_csindex(symbol='000300')（历史缓存）",
                    ),
                    "constituent_asof": legacy_meta.get("constituent_asof"),
                    "used_cache": True,
                    "legacy": True,
                    "legacy_fetched_at": legacy_meta.get("fetched_at"),
                }
            )
            return legacy_df, provenance
        log("fetching CSI 300 constituents via AKShare")
        try:
            import akshare as ak
        except ImportError as e:
            raise DataError("未安装 akshare，无法拉取沪深300 成分股。请先运行 setup_env.sh") from e
        try:
            raw = ak.index_stock_cons_csindex(symbol="000300")
        except Exception as e:
            stale = cached if cached is not None else legacy_df
            if stale is not None:
                provenance.update(
                    {
                        "source": "stale cache after refresh failure " + str(cache_path if cached is not None else LEGACY_CONS),
                        "used_cache": True,
                        "stale": True,
                        "refresh_error": str(e),
                        "constituent_asof": legacy_meta.get("constituent_asof") if cached is None else None,
                    }
                )
                return stale, provenance
            raise DataError(f"无法获取沪深300 成分股：{e}") from e
        df = _normalize_cons(raw)
        df.to_csv(cache_path, index=False, encoding="utf-8-sig")
        provenance.update(
            {
                "source": "中证指数 ak.index_stock_cons_csindex(symbol='000300')",
                "used_cache": False,
                "akshare_version": getattr(__import__("akshare"), "__version__", None),
            }
        )
        return df, provenance

    raise DataError(f"未知股池：{universe}（支持 a-share、hs300）")


def infer_asof(sample_frames: list[pd.DataFrame], run_dt: datetime | None = None) -> str:
    run_dt = run_dt or now()
    today = run_dt.date().isoformat()
    past_close = run_dt.strftime("%H:%M:%S") >= SESSION_ASOF_CUTOFF
    last_dates = []
    for df in sample_frames:
        if df is None or df.empty:
            continue
        dates = pd.to_datetime(df["date"]).dt.date.astype(str)
        if past_close:
            cand = dates.max()
        else:
            prior = dates[dates < today]
            cand = prior.max() if len(prior) else None
        if cand:
            last_dates.append(cand)
    if not last_dates:
        raise DataError("无法从样本 K 线推断最近完整交易日")
    return str(pd.Series(last_dates).mode().iloc[0])


def _read_parquet(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def find_unadj_bars(
    code: str,
    asof: str | None,
    required_bars: int,
    requested_datalen: int | None = None,
) -> tuple[pd.DataFrame | None, str | None]:
    """Look up short unadjusted bars for screening (never long backtest history)."""
    # Prefer the dedicated short-bar directory; fall back to leftover short files
    # in bars_raw only when they satisfy screen_cache_ok (they will not be used
    # as long history).
    paths_to_try: list[tuple[Path, str]] = [
        (paths.bars_screen() / f"{code}.parquet", "screen-cache"),
        (paths.bars_raw() / f"{code}.parquet", "legacy-mixed-raw"),
        (LEGACY_SCREEN_BARS / f"{code}.parquet", "legacy-screen"),
    ]
    for path, label in paths_to_try:
        if not path.exists():
            continue
        # Do not reuse long hist files as if they were a short screen pull unless
        # they also cover the asof window (they usually do). screen_cache_ok still
        # applies: enough bars or a datalen meta.
        df = _read_parquet(path)
        meta = _read_bars_meta(path)
        if meta.get("kind") == "hist":
            # Long history is fine for screening if it covers asof and required bars.
            if screen_cache_ok(
                df, asof=asof, required_bars=required_bars,
                requested_datalen=requested_datalen, meta=meta,
            ):
                return df, f"{label}:{path}"
            continue
        if screen_cache_ok(
            df, asof=asof, required_bars=required_bars,
            requested_datalen=requested_datalen, meta=meta,
        ):
            return df, f"{label}:{path}"
    return None, None


def load_unadj_bars(
    code: str,
    symbol: str,
    *,
    asof: str | None,
    min_bars: int,
    datalen: int,
    session: requests.Session | None = None,
    refresh: bool = False,
    required_bars: int | None = None,
) -> tuple[pd.DataFrame, str]:
    need = int(required_bars if required_bars is not None else min_bars)
    if not refresh:
        df, src = find_unadj_bars(code, asof, need, requested_datalen=datalen)
        if df is not None:
            return df, src or "cache"
    sess = session or make_session()
    df, src = fetch_unadj_bars(sess, symbol, datalen)
    ensure_cache_dirs()
    dest = paths.bars_screen() / f"{code}.parquet"
    _write_parquet_with_meta(
        dest,
        df,
        {
            "kind": "screen",
            "code": code,
            "datalen": int(datalen),
            "asof": asof,
            "source": src,
            "fetched_at": now_iso(),
        },
    )
    return df, src


def normalize_ak_bars(df: pd.DataFrame, code: str) -> pd.DataFrame:
    if df is None or df.empty:
        raise DataError(f"{code} 行情为空")
    cols = {c.lower(): c for c in df.columns}
    rename = {}
    mapping = {"date": "日期", "open": "开盘", "high": "最高", "low": "最低", "close": "收盘", "volume": "成交量"}
    for std in ("date", "open", "high", "low", "close", "volume"):
        if std in cols:
            rename[cols[std]] = std
        elif std in df.columns:
            rename[std] = std
        elif mapping[std] in df.columns:
            rename[mapping[std]] = std
        else:
            raise DataError(f"{code} 缺列 {std}，实际列={list(df.columns)}")
    keep = ["date", "open", "high", "low", "close", "volume"]
    out = df.rename(columns=rename).copy()
    # Keep official previous-close / percent-change when the source provides them.
    pre_col = _pick_named_column(df, PRECLOSE_NAMES)
    pct_col = _pick_named_column(df, PCT_NAMES)
    if pre_col is not None:
        out["preclose"] = pd.to_numeric(df[pre_col], errors="coerce")
        keep.append("preclose")
    if pct_col is not None:
        out["pct_chg"] = pd.to_numeric(df[pct_col], errors="coerce")
        keep.append("pct_chg")
    if "amount" in {c.lower() for c in df.columns}:
        amount_col = _pick_named_column(df, ("amount", "成交额"))
        if amount_col is not None:
            out["amount"] = pd.to_numeric(df[amount_col], errors="coerce")
            keep.append("amount")
    elif "成交额" in df.columns:
        out["amount"] = pd.to_numeric(df["成交额"], errors="coerce")
        keep.append("amount")
    out = out[keep].copy()
    out["date"] = pd.to_datetime(out["date"])
    for c in ("open", "high", "low", "close", "volume"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out["code"] = str(code).zfill(6)
    out = out.dropna(subset=["date", "open", "high", "low", "close"])
    out = out[out["close"] > 0].sort_values("date").drop_duplicates("date")
    return out.reset_index(drop=True)


def _find_hist(
    code: str,
    adjust: str,
    *,
    start: str,
    end: str,
) -> tuple[pd.DataFrame | None, str | None]:
    """Look up long history only. Short screening files are never used here."""
    name = f"{code}.parquet"
    ours = (paths.bars_qfq() if adjust == "qfq" else paths.bars_raw()) / name
    if ours.exists():
        df = _read_parquet(ours)
        meta = _read_bars_meta(ours)
        if meta.get("kind") == "screen":
            df = None
        elif hist_cache_ok(df, start=start, end=end, meta=meta):
            return df, f"cache:{ours}"
    legacy = (LEGACY_QFQ if adjust == "qfq" else LEGACY_RAW) / name
    if legacy.exists():
        df = _read_parquet(legacy)
        if hist_cache_ok(df, start=start, end=end, meta={"kind": "hist"}):
            return df, f"legacy:{legacy}"
    return None, None


def fetch_ak_hist(code: str, adjust: str, start: str, end: str) -> tuple[pd.DataFrame, str]:
    try:
        import akshare as ak
    except ImportError as e:
        raise DataError("未安装 akshare，无法拉取前复权/不复权历史。请先运行 setup_env.sh") from e
    last_err = None
    start_s = start.replace("-", "")
    end_s = end.replace("-", "")
    for i in range(MAX_RETRY):
        try:
            df = ak.stock_zh_a_hist_sina(
                symbol=sina_symbol(code),
                period="daily",
                start_date=start_s,
                end_date=end_s,
                adjust=adjust,
            )
            return normalize_ak_bars(df, code), "sina"
        except Exception as e:
            last_err = e
            time.sleep(0.8 * (i + 1))
    try:
        df = ak.stock_zh_a_hist_tx(
            symbol=sina_symbol(code),
            start_date=start_s,
            end_date=end_s,
            adjust=adjust,
        )
        return normalize_ak_bars(df, code), "tencent"
    except Exception as e:
        raise DataError(f"{code} adjust={adjust} 拉取失败 sina={last_err}; tx={e}") from e


def load_hist_pair(
    code: str,
    *,
    start: str,
    end: str,
    refresh: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Return (qfq, raw, provenance) covering [start, end] when possible.

    `start` should already include the lookback pad from hist_fetch_start().
    Short screening caches are never treated as complete history.
    """
    ensure_cache_dirs()
    info = {"code": code, "fetch_start": start, "fetch_end": end}
    qfq = raw = None
    if not refresh:
        qfq, qs = _find_hist(code, "qfq", start=start, end=end)
        raw, rs = _find_hist(code, "raw", start=start, end=end)
        info["qfq_source"] = qs
        info["raw_source"] = rs
    if qfq is None:
        qfq, src = fetch_ak_hist(code, "qfq", start, end)
        _write_parquet_with_meta(
            paths.bars_qfq() / f"{code}.parquet",
            qfq,
            {
                "kind": "hist",
                "adjust": "qfq",
                "code": code,
                "fetch_start": start,
                "fetch_end": end,
                "source": src,
                "fetched_at": now_iso(),
            },
        )
        time.sleep(SLEEP)
        info["qfq_source"] = src
    if raw is None:
        raw, src = fetch_ak_hist(code, "", start, end)
        _write_parquet_with_meta(
            paths.bars_raw() / f"{code}.parquet",
            raw,
            {
                "kind": "hist",
                "adjust": "raw",
                "code": code,
                "fetch_start": start,
                "fetch_end": end,
                "source": src,
                "fetched_at": now_iso(),
            },
        )
        time.sleep(SLEEP)
        info["raw_source"] = src
        info["raw_path"] = str(paths.bars_raw() / f"{code}.parquet")
    return qfq, raw, info


def _index_needs_refresh(df: pd.DataFrame, meta: dict, run_dt: datetime) -> bool:
    if df is None or df.empty:
        return True
    last = str(pd.to_datetime(df["date"]).max().date())
    today = run_dt.date().isoformat()
    if past_session_close(run_dt):
        if last >= today:
            return False
        # Missing today's bar. Reuse only if we already fetched after today's close
        # (source has nothing newer, e.g. today is not a trading day).
        if fetched_same_shanghai_day(meta.get("fetched_at"), run_dt) and meta.get("past_close"):
            return False
        return True
    # Before close: refresh when the list was not fetched today (cross-day).
    return not fetched_same_shanghai_day(meta.get("fetched_at"), run_dt)


def load_index(start: str | None = None, end: str | None = None, refresh: bool = False) -> tuple[pd.DataFrame, dict]:
    ensure_cache_dirs()
    run_dt = now()
    prov = {"timezone": "Asia/Shanghai", "fetched_at": now_iso()}
    path_ours = paths.index_dir() / "index_000300.parquet"
    df = None
    meta: dict = {}
    if path_ours.exists():
        df = _read_parquet(path_ours)
        meta = _read_bars_meta(path_ours)
        prov["source"] = f"cache:{path_ours}"
    elif LEGACY_INDEX.exists():
        df = _read_parquet(LEGACY_INDEX)
        if LEGACY_VERIFY_META.exists():
            meta = json.loads(LEGACY_VERIFY_META.read_text(encoding="utf-8"))
            prov["legacy_fetched_at"] = meta.get("fetched_at")
            prov["index_source"] = meta.get("index_source")
        meta = {**meta, "fetched_at": meta.get("fetched_at") or meta.get("legacy_fetched_at")}
        prov["source"] = (
            "legacy 新浪 ak.index_zh_daily_sina(symbol='sh000300') " + str(LEGACY_INDEX)
        )
    if df is not None and (refresh or _index_needs_refresh(df, meta, run_dt)):
        log_stale = df
        df = None
    else:
        log_stale = None
    if df is None:
        try:
            import akshare as ak
        except ImportError as e:
            if log_stale is not None:
                df = log_stale
                prov["stale"] = True
                prov["refresh_error"] = "未安装 akshare"
            else:
                raise DataError("未安装 akshare，无法拉取沪深300 指数。请先运行 setup_env.sh") from e
        if df is None:
            try:
                raw = ak.index_zh_daily_sina(symbol="sh000300")
                df = normalize_ak_bars(raw, "000300")
                _write_parquet_with_meta(
                    path_ours,
                    df,
                    {
                        "kind": "index",
                        "symbol": "sh000300",
                        "fetched_at": now_iso(),
                        "past_close": past_session_close(),
                        "source": "新浪财经 ak.index_zh_daily_sina(symbol='sh000300')",
                    },
                )
                prov["source"] = "新浪财经 ak.index_zh_daily_sina(symbol='sh000300')"
                prov["fetched_at"] = now_iso()
            except Exception as e:
                if log_stale is not None:
                    df = log_stale
                    prov["stale"] = True
                    prov["refresh_error"] = str(e)
                else:
                    raise DataError(f"无法获取沪深300 指数行情：{e}") from e
    full = df
    if start:
        df = df[df["date"] >= pd.Timestamp(start)]
    if end:
        df = df[df["date"] <= pd.Timestamp(end)]
    if df.empty:
        raise DataError("指数行情在指定区间内为空")
    prov["first"] = str(df["date"].min().date())
    prov["last"] = str(df["date"].max().date())
    prov["rows"] = int(len(df))
    prov["full_last"] = str(pd.to_datetime(full["date"]).max().date())
    return df.reset_index(drop=True), prov



def asof_memo_is_fresh(memo: dict, run_dt: datetime | None = None) -> bool:
    """Reuse a default_asof memo only on the same Shanghai day.

    A memo taken before 15:00 is discarded once the session has closed, so the
    day's bar can be picked up. A memo taken after close is kept until midnight.
    """
    run_dt = run_dt or now()
    checked = parse_shanghai_datetime(memo.get("checked_at"))
    asof = memo.get("asof")
    if checked is None or not asof:
        return False
    if checked.date() != run_dt.date():
        return False
    if memo.get("past_close") or not past_session_close(run_dt):
        return True
    return False


def default_asof(refresh: bool = False, run_dt: datetime | None = None) -> str:
    """Latest complete A-share session (Asia/Shanghai; no same-day bar before 15:00).

    Memoized for the rest of the calendar day (a pre-close memo is discarded after 15:00).
    Live sample bars are fetched unless a same-day memo already exists.
    """
    run_dt = run_dt or now()
    ensure_cache_dirs()
    memo_path = paths.meta_dir() / "default_asof.json"
    if not refresh and memo_path.exists():
        try:
            memo = json.loads(memo_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            memo = {}
        if asof_memo_is_fresh(memo, run_dt):
            return str(memo["asof"])
    samples = []
    session = make_session()
    for symbol in ("sh600519", "sz000001", "sh600000"):
        try:
            bars, _ = fetch_unadj_bars(session, symbol, 30)
            samples.append(bars)
        except Exception:
            continue
    if len(samples) < 2:
        for code, symbol in (("600519", "sh600519"), ("000001", "sz000001"), ("600000", "sh600000")):
            df, _ = find_unadj_bars(code, asof=None, required_bars=1, requested_datalen=30)
            if df is not None:
                samples.append(df)
    if not samples:
        idx, _ = load_index(refresh=refresh)
        last = str(idx["date"].max().date())
        if run_dt.strftime("%H:%M:%S") < SESSION_ASOF_CUTOFF and last == run_dt.date().isoformat():
            prior = idx[idx["date"] < pd.Timestamp(last)]
            if prior.empty:
                raise DataError("无法确定最近完整交易日")
            asof = str(prior["date"].max().date())
        else:
            asof = last
    else:
        asof = infer_asof(samples, run_dt=run_dt)
    memo_path.write_text(
        json.dumps(
            {
                "asof": asof,
                "checked_at": run_dt.isoformat(timespec="seconds"),
                "past_close": past_session_close(run_dt),
                "timezone": "Asia/Shanghai",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return asof


class Provenance:
    items: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.items)
