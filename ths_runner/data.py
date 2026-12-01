"""Market-data access: Sina / Tencent / AKShare, with legacy-cache reuse.

Never writes into /workspace/ths-formula-verify or /workspace/ths-bottom-volume-screen.
New downloads go to /workspace/ths-formula-runner-cache/data/.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .errors import DataError
from .paths import (
    BARS_QFQ,
    BARS_RAW,
    INDEX_DIR,
    LEGACY_CONS,
    LEGACY_INDEX,
    LEGACY_QFQ,
    LEGACY_RAW,
    LEGACY_SCREEN_BARS,
    LEGACY_SCREEN_UNIVERSE,
    LEGACY_VERIFY_META,
    META_DIR,
    UNIVERSE_DIR,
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
        cache_path = UNIVERSE_DIR / "a_share.csv"
        if not refresh and cache_path.exists():
            df = pd.read_csv(cache_path, dtype={"code": str})
            df["code"] = df["code"].astype(str).str.zfill(6)
            provenance.update({"source": "local cache " + str(cache_path), "used_cache": True})
            return df, provenance
        if not refresh and LEGACY_SCREEN_UNIVERSE.exists():
            df = pd.read_csv(LEGACY_SCREEN_UNIVERSE, dtype={"code": str})
            df["code"] = df["code"].astype(str).str.zfill(6)
            if "is_st" not in df.columns:
                df["is_st"] = df["name"].astype(str).str.contains(r"ST|退", regex=True, case=False)
            if "symbol" not in df.columns:
                df["symbol"] = df["code"].map(sina_symbol)
            provenance.update(
                {
                    "source": "legacy 新浪 Market_Center 缓存 " + str(LEGACY_SCREEN_UNIVERSE),
                    "used_cache": True,
                    "legacy": True,
                }
            )
            return df, provenance
        log("fetching A-share universe from Sina Market_Center")
        session = make_session()
        try:
            df = fetch_a_share_universe(session, log=log)
        except Exception as e:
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
        cache_path = UNIVERSE_DIR / "hs300.csv"
        if not refresh and cache_path.exists():
            df = _normalize_cons(pd.read_csv(cache_path, dtype={"code": str}))
            provenance.update({"source": "local cache " + str(cache_path), "used_cache": True})
            return df, provenance
        if not refresh and LEGACY_CONS.exists():
            df = _normalize_cons(pd.read_csv(LEGACY_CONS, dtype={"code": str}))
            meta = {}
            if LEGACY_VERIFY_META.exists():
                meta = json.loads(LEGACY_VERIFY_META.read_text(encoding="utf-8"))
            provenance.update(
                {
                    "source": meta.get(
                        "constituent_source",
                        "中证指数 ak.index_stock_cons_csindex(symbol='000300')（历史缓存）",
                    ),
                    "constituent_asof": meta.get("constituent_asof"),
                    "used_cache": True,
                    "legacy": True,
                    "legacy_fetched_at": meta.get("fetched_at"),
                }
            )
            return df, provenance
        log("fetching CSI 300 constituents via AKShare")
        try:
            import akshare as ak
        except ImportError as e:
            raise DataError("未安装 akshare，无法拉取沪深300 成分股。请先运行 setup_env.sh") from e
        try:
            raw = ak.index_stock_cons_csindex(symbol="000300")
        except Exception as e:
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


def _cache_ok(df: pd.DataFrame, asof: str | None, min_bars: int) -> bool:
    if df is None or df.empty:
        return False
    dates = pd.to_datetime(df["date"])
    if asof:
        d = df[dates <= pd.Timestamp(asof)]
        if d.empty or str(pd.to_datetime(d["date"]).max().date()) != asof:
            # asof itself may be a non-trading day for this stock (suspension);
            # still OK as a cache if last date >= some recent day? For "has asof bar"
            # we don't require it here; the screen layer decides suspension.
            # Cache is stale only if it ends before asof AND we expected more data
            # (i.e. last < asof means we might be missing later bars).
            last = str(dates.max().date())
            if last < asof:
                return False
        if len(d) < min_bars:
            # still usable if that's all the stock has; don't force refetch
            return True
        return True
    return len(df) >= min_bars


def find_unadj_bars(code: str, asof: str | None, min_bars: int) -> tuple[pd.DataFrame | None, str | None]:
    """Look up unadjusted bars in our cache then the legacy screen cache."""
    our = BARS_RAW / f"{code}.parquet"
    if our.exists():
        df = _read_parquet(our)
        if _cache_ok(df, asof, min_bars):
            return df, f"cache:{our}"
    legacy = LEGACY_SCREEN_BARS / f"{code}.parquet"
    if legacy.exists():
        df = _read_parquet(legacy)
        if _cache_ok(df, asof, min_bars):
            return df, f"legacy:{legacy}"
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
) -> tuple[pd.DataFrame, str]:
    if not refresh:
        df, src = find_unadj_bars(code, asof, min_bars)
        if df is not None:
            return df, src or "cache"
    sess = session or make_session()
    df, src = fetch_unadj_bars(sess, symbol, datalen)
    ensure_cache_dirs()
    df.to_parquet(BARS_RAW / f"{code}.parquet", index=False)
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
    out = df.rename(columns=rename)[["date", "open", "high", "low", "close", "volume"]].copy()
    if "amount" in cols:
        out["amount"] = pd.to_numeric(df[cols["amount"]], errors="coerce")
    elif "成交额" in df.columns:
        out["amount"] = pd.to_numeric(df["成交额"], errors="coerce")
    else:
        out["amount"] = pd.NA
    out["date"] = pd.to_datetime(out["date"])
    for c in ("open", "high", "low", "close", "volume"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out["code"] = str(code).zfill(6)
    out = out.dropna(subset=["date", "open", "high", "low", "close"])
    out = out[out["close"] > 0].sort_values("date").drop_duplicates("date")
    return out.reset_index(drop=True)


def _find_hist(code: str, adjust: str) -> tuple[pd.DataFrame | None, str | None]:
    name = f"{code}.parquet"
    ours = (BARS_QFQ if adjust == "qfq" else BARS_RAW) / name
    if ours.exists():
        return _read_parquet(ours), f"cache:{ours}"
    legacy = (LEGACY_QFQ if adjust == "qfq" else LEGACY_RAW) / name
    # For raw, our BARS_RAW may be short sina klines (120 days). Prefer long
    # AKShare history from the verify cache when present.
    if adjust == "raw" and legacy.exists():
        return _read_parquet(legacy), f"legacy:{legacy}"
    if adjust == "qfq" and legacy.exists():
        return _read_parquet(legacy), f"legacy:{legacy}"
    if ours.exists():
        return _read_parquet(ours), f"cache:{ours}"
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
    """Return (qfq, raw, provenance) covering [start, end] when possible."""
    ensure_cache_dirs()
    info = {"code": code}
    qfq = raw = None
    if not refresh:
        qfq, qs = _find_hist(code, "qfq")
        raw, rs = _find_hist(code, "raw")
        info["qfq_source"] = qs
        info["raw_source"] = rs
        # Raw short-screen cache is not enough for a multi-year backtest.
        if raw is not None and (raw["date"].min() > pd.Timestamp(start) + pd.Timedelta(days=30)):
            # still accept if legacy-long not available? try anyway if length is large
            if len(raw) < 200:
                raw, rs = None, None
                info["raw_source"] = None
    if qfq is None:
        qfq, src = fetch_ak_hist(code, "qfq", start, end)
        qfq.to_parquet(BARS_QFQ / f"{code}.parquet", index=False)
        time.sleep(SLEEP)
        info["qfq_source"] = src
    if raw is None:
        raw, src = fetch_ak_hist(code, "", start, end)
        # Don't overwrite a short screen kline in BARS_RAW with the same name
        # if that file is the 120-day unadjusted screen cache. Store long raw
        # under a dedicated long-hist filename as well as BARS_RAW only when
        # the existing file is long or missing.
        dest = BARS_RAW / f"{code}.parquet"
        write_ok = True
        if dest.exists():
            try:
                existing = _read_parquet(dest)
                if len(existing) < 200 and len(raw) >= 200:
                    # keep short file? We need long raw for backtests. Write to
                    # a sibling long path.
                    dest = BARS_RAW / f"{code}_hist.parquet"
                elif len(existing) >= len(raw):
                    write_ok = False
            except Exception:
                pass
        if write_ok:
            raw.to_parquet(dest, index=False)
        time.sleep(SLEEP)
        info["raw_source"] = src
        info["raw_path"] = str(dest)
    return qfq, raw, info


def load_index(start: str | None = None, end: str | None = None, refresh: bool = False) -> tuple[pd.DataFrame, dict]:
    ensure_cache_dirs()
    prov = {"timezone": "Asia/Shanghai", "fetched_at": now_iso()}
    path_ours = INDEX_DIR / "index_000300.parquet"
    df = None
    if not refresh and path_ours.exists():
        df = _read_parquet(path_ours)
        prov["source"] = f"cache:{path_ours}"
    elif not refresh and LEGACY_INDEX.exists():
        df = _read_parquet(LEGACY_INDEX)
        prov["source"] = (
            "legacy 新浪 ak.index_zh_daily_sina(symbol='sh000300') " + str(LEGACY_INDEX)
        )
        if LEGACY_VERIFY_META.exists():
            meta = json.loads(LEGACY_VERIFY_META.read_text(encoding="utf-8"))
            prov["legacy_fetched_at"] = meta.get("fetched_at")
            prov["index_source"] = meta.get("index_source")
    if df is None:
        try:
            import akshare as ak
        except ImportError as e:
            raise DataError("未安装 akshare，无法拉取沪深300 指数。请先运行 setup_env.sh") from e
        try:
            raw = ak.index_zh_daily_sina(symbol="sh000300")
        except Exception as e:
            raise DataError(f"无法获取沪深300 指数行情：{e}") from e
        df = normalize_ak_bars(raw, "000300")
        df.to_parquet(path_ours, index=False)
        prov["source"] = "新浪财经 ak.index_zh_daily_sina(symbol='sh000300')"
    if start:
        df = df[df["date"] >= pd.Timestamp(start)]
    if end:
        df = df[df["date"] <= pd.Timestamp(end)]
    if df.empty:
        raise DataError("指数行情在指定区间内为空")
    prov["first"] = str(df["date"].min().date())
    prov["last"] = str(df["date"].max().date())
    prov["rows"] = int(len(df))
    return df.reset_index(drop=True), prov


def default_asof(refresh: bool = False) -> str:
    """Infer the latest complete A-share session from cached or live sample bars."""
    samples = []
    for code, symbol in (("600519", "sh600519"), ("000001", "sz000001"), ("600000", "sh600000")):
        df, _ = find_unadj_bars(code, asof=None, min_bars=1)
        if df is not None:
            samples.append(df)
    if len(samples) < 2 or refresh:
        session = make_session()
        for symbol in ("sh600519", "sz000001", "sh600000"):
            try:
                bars, _ = fetch_unadj_bars(session, symbol, 30)
                samples.append(bars)
            except Exception:
                continue
    if not samples:
        # fall back to index last date
        idx, _ = load_index()
        last = str(idx["date"].max().date())
        run_dt = now()
        if run_dt.strftime("%H:%M:%S") < SESSION_ASOF_CUTOFF and last == run_dt.date().isoformat():
            # drop today if market not closed
            prior = idx[idx["date"] < pd.Timestamp(last)]
            if prior.empty:
                raise DataError("无法确定最近完整交易日")
            return str(prior["date"].max().date())
        return last
    return infer_asof(samples)


@dataclass
class Provenance:
    items: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.items)
