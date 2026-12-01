"""Command-line entry: screen / backtest / parse."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .backtest import DEFAULT_COMMISSION, DEFAULT_SLIP, DEFAULT_STAMP, run_backtest
from .errors import DataError, FormulaError
from .parser import parse_formula
from . import paths
from .paths import ROOT, ensure_cache_dirs
from .report import write_backtest_outputs, write_screen_outputs
from .screen import run_screen

TZ = ZoneInfo("Asia/Shanghai")


def read_formula(args: argparse.Namespace) -> str:
    chunks = []
    if getattr(args, "formula", None):
        path = Path(args.formula)
        if str(path) == "-":
            chunks.append(sys.stdin.read())
        else:
            if not path.exists():
                # also try relative to project root / formulas
                alt = ROOT / args.formula
                alt2 = ROOT / "formulas" / args.formula
                if alt.exists():
                    path = alt
                elif alt2.exists():
                    path = alt2
                else:
                    raise DataError(f"找不到公式文件：{args.formula}")
            chunks.append(path.read_text(encoding="utf-8"))
    if getattr(args, "formula_text", None):
        chunks.append(args.formula_text)
    # stdin if nothing given and not a tty
    if not chunks and not sys.stdin.isatty():
        chunks.append(sys.stdin.read())
    text = "\n".join(chunks).strip()
    if not text:
        raise DataError("请通过 --formula、--formula-text 或标准输入提供公式")
    return text


def make_out_dir(args: argparse.Namespace, mode: str) -> Path:
    if getattr(args, "out", None):
        out = Path(args.out)
    else:
        ensure_cache_dirs()
        stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
        name = getattr(args, "name", None) or mode
        # sanitize
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
        out = paths.runs_dir() / f"{stamp}_{safe}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _log_printer(quiet: bool):
    def log(msg: str) -> None:
        if not quiet:
            ts = datetime.now(TZ).strftime("%H:%M:%S")
            print(f"[{ts}] {msg}", flush=True)

    return log


def cmd_parse(args: argparse.Namespace) -> int:
    text = read_formula(args)
    try:
        prog = parse_formula(text)
    except FormulaError as e:
        print(str(e), file=sys.stderr)
        return 2
    assigns = [s.name for s in prog.statements if hasattr(s, "name")]
    print(f"OK 语句数={len(prog.statements)} 赋值={assigns}")
    return 0


def cmd_screen(args: argparse.Namespace) -> int:
    if getattr(args, "include_suspended", False):
        raise DataError(
            "--include-suspended 尚未实现：目前无法在停牌日改用上一根有效 K 线计算。"
            "请去掉该参数（默认已排除基准日停牌）。"
        )
    text = read_formula(args)
    out = make_out_dir(args, "screen")
    log = _log_printer(args.quiet)
    log(f"output={out}")
    try:
        payload = run_screen(
            text,
            asof=args.date,
            universe=args.universe,
            min_bars=args.min_bars,
            exclude_st=not args.include_st,
            exclude_suspended=not args.include_suspended,
            top_n=args.top,
            refresh=args.refresh,
            log=log,
        )
    except FormulaError as e:
        print(str(e), file=sys.stderr)
        return 2
    except DataError as e:
        print(f"数据错误：{e}", file=sys.stderr)
        return 1
    write_screen_outputs(out, payload)
    s = payload["summary"]
    print(
        f"选股完成 基准日={s['asof_date']} 股池={s['universe']} "
        f"可计算={s['computable']} 命中={s['match_count']} 输出={out}"
    )
    print("本结果不是买卖建议。")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    text = read_formula(args)
    out = make_out_dir(args, "backtest")
    log = _log_printer(args.quiet)
    log(f"output={out}")
    state_first = not args.no_state_first_only
    from .data import resolve_backtest_window
    start, end = resolve_backtest_window(args.start, args.end, refresh=args.refresh)
    log(f"window={start}..{end}")
    try:
        payload = run_backtest(
            text,
            start=start,
            end=end,
            universe=args.universe,
            hold=args.hold,
            min_bars=args.min_bars,
            exclude_st=not args.include_st,
            state_first_only=state_first,
            commission=args.commission,
            stamp=args.stamp,
            slip=args.slip,
            refresh=args.refresh,
            formula_id=args.name or "formula",
            log=log,
        )
    except FormulaError as e:
        print(str(e), file=sys.stderr)
        return 2
    except DataError as e:
        print(f"数据错误：{e}", file=sys.stderr)
        return 1
    write_backtest_outputs(out, payload)
    m = payload["metrics"]
    print(
        f"回测完成 窗口={start}..{payload['summary']['last_signal']} "
        f"股池={args.universe} 持有={m['hold_days']} "
        f"信号={m['signals_raw']} 成交={m['trades']} 胜率={m['win_rate']} "
        f"均净={m['avg_net']} 输出={out}"
    )
    print("本结果不是买卖建议。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="run.py",
        description="同花顺/麦语言公式选股与回测（解释器，不为每条公式手写 Python）",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_formula(sp):
        sp.add_argument("--formula", help="公式文件路径，或 - 表示标准输入")
        sp.add_argument("--formula-text", help="直接传入公式文本")
        sp.add_argument("--name", help="任务名，用于输出目录")
        sp.add_argument("--out", help="输出目录（默认 cache/runs/<时间戳_任务名>/）")
        sp.add_argument("--refresh", action="store_true", help="忽略缓存，重新拉取行情与名单")
        sp.add_argument("--quiet", action="store_true")
        sp.add_argument("--include-st", action="store_true", help="保留名称含 ST/退 的股票（默认排除）")

    sp = sub.add_parser("parse", help="只检查公式语法，不取数")
    sp.add_argument("--formula")
    sp.add_argument("--formula-text")
    sp.set_defaults(func=cmd_parse)

    ss = sub.add_parser("screen", help="在指定交易日对股池选股")
    add_formula(ss)
    ss.add_argument("--date", help="基准日 YYYY-MM-DD，默认最近一个完整交易日")
    ss.add_argument("--universe", default="a-share", help="a-share 或 hs300（默认 a-share）")
    ss.add_argument("--min-bars", type=int, default=60, help="上市/有效 K 线最少根数（默认 60）")
    ss.add_argument("--top", type=int, default=20, help="结果太多时截取前 N（默认 20；matches.csv 仍含全部命中）")
    ss.add_argument("--include-suspended", action="store_true", help="尚未实现：加入后会报错退出，不会改用上一根 K 线计算")
    ss.set_defaults(func=cmd_screen)

    sb = sub.add_parser("backtest", help="按次日开盘规则回测")
    add_formula(sb)
    sb.add_argument(
        "--start",
        default=None,
        help="信号窗口起点 YYYY-MM-DD（默认：结束日前约一年）",
    )
    sb.add_argument(
        "--end",
        default=None,
        help="信号窗口终点/数据截止 YYYY-MM-DD（默认：最近一个完整交易日）",
    )
    sb.add_argument("--universe", default="hs300", help="hs300（默认）或 a-share（全市场较重）")
    sb.add_argument("--hold", type=int, default=5, help="持有交易日数（默认 5，可设 10/20）")
    sb.add_argument("--min-bars", type=int, default=120, help="信号前最少 K 线（默认 120）")
    sb.add_argument(
        "--no-state-first-only",
        action="store_true",
        help="关闭“状态条件只在首日开仓”，每个为真的交易日都计为信号",
    )
    sb.add_argument("--commission", type=float, default=DEFAULT_COMMISSION, help="单边佣金，默认 0.0003")
    sb.add_argument("--stamp", type=float, default=DEFAULT_STAMP, help="卖出印花税，默认 0.0005")
    sb.add_argument("--slip", type=float, default=DEFAULT_SLIP, help="单边滑点，默认 0.0001")
    sb.set_defaults(func=cmd_backtest)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except FormulaError as e:
        print(str(e), file=sys.stderr)
        return 2
    except DataError as e:
        print(f"数据错误：{e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
