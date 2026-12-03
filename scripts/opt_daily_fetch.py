#!/usr/bin/env python3
"""Tushare SSE 50ETF 期权日线采集器（opt_basic + 按日 opt_daily）。

数据源：POST http://api.tushare.pro
token：运行时从 ~/.tushare.token 读取，绝不硬编码，也不写入日志/统计。

落盘根目录 $QORA_DATA_DIR（默认 ./data），实际写入 opt_daily/ 子目录：
- opt_basic_50etf.parquet   opt_basic 过滤后的 50ETF 合约表
- od_YYYYMMDD.parquet       当日 SSE 期权日线中属于 50ETF 合约集的行
- fetch_stats.json          本次运行统计（请求日数/成功/跳过/失败缺口/总行数）

可靠性约定：
- 断点续传：已存在的日文件直接跳过。
- 每次 HTTP 请求间隔 >= MIN_INTERVAL（0.45s）；失败重试 RETRIES 次，指数退避。
- 原子写盘：同目录临时文件 + os.replace。
- 某日重试仍失败只记录缺口并继续，绝不填充/伪造数据。
- 只写单日小文件，统计总行数时只读 parquet 元数据，不把历史读入内存。
"""
import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trading_calendar  # noqa: E402

log = logging.getLogger("qora.opt_daily")

API_URL = "http://api.tushare.pro"
TOKEN_PATH = Path.home() / ".tushare.token"

ETF_OPT_CODE = "OP510050.SH"
BASIC_NAME = "opt_basic_50etf.parquet"
STATS_NAME = "fetch_stats.json"

BASIC_FIELDS = [
    "ts_code", "opt_code", "call_put", "s_month", "exercise_price",
    "exercise_type", "list_date", "delist_date", "opt_type", "name",
]
DAILY_FIELDS = [
    "ts_code", "trade_date", "pre_settle", "pre_close", "open", "high",
    "low", "close", "settle", "vol", "amount", "oi",
]
BASIC_NUMERIC = ("exercise_price",)
DAILY_NUMERIC = ("pre_settle", "pre_close", "open", "high", "low", "close",
                 "settle", "vol", "amount", "oi")

DEFAULT_START = "20150626"
DEFAULT_END = "20180214"

MIN_INTERVAL = 0.45   # 两次 HTTP 请求之间的最小间隔（秒）
RETRIES = 3           # 失败后的重试次数（总尝试 = RETRIES + 1）
BACKOFF_BASE = 2      # 指数退避：2**attempt 秒

_last_request_at = 0.0


class TushareError(RuntimeError):
    """接口调用失败（HTTP/协议/服务端错误）。"""


class EmptyResponse(RuntimeError):
    """接口正常返回但没有数据行。"""


class TokenMissing(RuntimeError):
    """无法读取 Tushare token。"""


# ---------------------------------------------------------------- network

def read_token(path=None):
    """读取 token（默认 ~/.tushare.token）。错误信息只包含路径，不泄露内容。"""
    token_path = Path(path) if path is not None else TOKEN_PATH
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise TokenMissing(f"无法读取 Tushare token 文件: {token_path}") from exc
    if not token:
        raise TokenMissing(f"Tushare token 文件为空: {token_path}")
    return token


def _throttle(min_interval=MIN_INTERVAL):
    """保证相邻两次请求至少间隔 min_interval 秒。"""
    global _last_request_at
    now = time.monotonic()
    wait = _last_request_at + min_interval - now
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def _http_post(api_name, params, fields, token):
    """执行一次 POST 并解析 Tushare 响应，返回 DataFrame（可能为空）。"""
    body = {
        "api_name": api_name,
        "token": token,
        "params": params,
        "fields": ",".join(fields),
    }
    try:
        resp = requests.post(API_URL, json=body, timeout=(10, 40))
        resp.raise_for_status()
    except requests.RequestException as exc:
        # 不把 token/body 放进异常文本。
        raise TushareError(f"{api_name} HTTP 请求失败: {type(exc).__name__}") from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise TushareError(f"{api_name} 返回非 JSON 响应") from exc
    if not isinstance(payload, dict):
        raise TushareError(f"{api_name} 响应格式异常")

    code = payload.get("code")
    if code != 0:
        raise TushareError(
            f"{api_name} 服务端返回失败 code={code} msg={payload.get('msg')}")
    data = payload.get("data")
    if not data:
        return pd.DataFrame(columns=list(fields))
    cols = data.get("fields") or list(fields)
    items = data.get("items") or []
    return pd.DataFrame(items, columns=cols)


def request_table(api_name, params, fields, token, retries=RETRIES):
    """带限速/重试/指数退避的请求；空返回也视为一次失败。"""
    last_exc = None
    total = retries + 1
    for attempt in range(total):
        _throttle()
        try:
            df = _http_post(api_name, params, fields, token)
        except Exception as exc:  # noqa: BLE001 - 统一按可重试失败处理
            last_exc = exc
            log.warning("%s %s 第%d/%d次失败: %s", api_name,
                        params.get("trade_date", ""), attempt + 1, total,
                        type(exc).__name__)
        else:
            if df is None or df.empty:
                last_exc = EmptyResponse(
                    f"{api_name} {params.get('trade_date', '')} 返回空数据")
                log.warning("%s %s 第%d/%d次返回空数据", api_name,
                            params.get("trade_date", ""), attempt + 1, total)
            else:
                return df
        if attempt < retries:
            time.sleep(BACKOFF_BASE ** attempt)
    raise last_exc


# ---------------------------------------------------------------- filtering

def _coerce_numeric(df, columns):
    out = df.copy()
    for col in columns:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    return out


def filter_basic(df, window_end):
    """只保留 opt_code==OP510050.SH 且 list_date<=window_end 的合约。"""
    if "opt_code" not in df.columns or "list_date" not in df.columns:
        raise ValueError("opt_basic 缺少 opt_code/list_date 列")
    out = df.copy()
    opt_code = out["opt_code"].astype("string").fillna("")
    list_date = out["list_date"].astype("string").fillna("")
    mask = ((opt_code == ETF_OPT_CODE) & (list_date != "")
            & (list_date <= str(window_end)))
    return out.loc[mask].reset_index(drop=True)


def filter_daily(df, contracts):
    """只保留 ts_code 属于 50ETF 合约集的日线行（不改变列）。"""
    if "ts_code" not in df.columns:
        raise ValueError("opt_daily 缺少 ts_code 列")
    keep = df["ts_code"].astype("string").isin(list(contracts))
    return df.loc[keep.fillna(False).astype(bool)].reset_index(drop=True)


# ---------------------------------------------------------------- storage

def _atomic_write_parquet(df, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        df.to_parquet(tmp, index=False, compression="snappy")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_write_json(payload, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                                  sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _parquet_rows(path):
    """只读 parquet 元数据取行数，避免把整份数据读入内存。"""
    try:
        return int(pq.ParquetFile(path).metadata.num_rows)
    except Exception as exc:  # noqa: BLE001 - 统计失败不应中断采集
        log.warning("读取行数失败 %s: %s", path, type(exc).__name__)
        return 0


# ---------------------------------------------------------------- pipeline

def trade_days(start, end):
    """交易日列表（YYYYMMDD），委托本地 scripts/trading_calendar.py。"""
    return trading_calendar.get_trade_days(start, end)


def _validate_range(start, end):
    start, end = str(start), str(end)
    for name, value in (("start", start), ("end", end)):
        if len(value) != 8 or not value.isdigit():
            raise ValueError(f"{name} 必须是 YYYYMMDD，实际 {value!r}")
    if start > end:
        raise ValueError(f"start({start}) 晚于 end({end})")
    return start, end


def fetch_basic(token, window_end, out_dir):
    """拉 opt_basic、过滤并原子落盘；返回 (合约表, 路径)。"""
    raw = request_table(
        "opt_basic",
        {"exchange": "SSE", "opt_code": ETF_OPT_CODE},
        BASIC_FIELDS,
        token,
    )
    raw = _coerce_numeric(raw, BASIC_NUMERIC)
    basic = filter_basic(raw, window_end)
    if basic.empty:
        raise TushareError(f"opt_basic 过滤后无 50ETF 合约（list_date<={window_end}）")
    path = Path(out_dir) / BASIC_NAME
    _atomic_write_parquet(basic, path)
    return basic, path


def main(start=DEFAULT_START, end=DEFAULT_END, data_dir=None, token=None):
    """采集 [start, end] 全部交易日的 50ETF 期权日线，返回统计字典。"""
    start, end = _validate_range(start, end)
    root = Path(data_dir) if data_dir is not None else Path(
        os.environ.get("QORA_DATA_DIR", "./data"))
    out_dir = root / "opt_daily"
    out_dir.mkdir(parents=True, exist_ok=True)

    token = token if token is not None else read_token()
    days = trade_days(start, end)

    success = 0
    skipped = 0
    failed_dates = []
    contracts = set()

    if days:
        basic, basic_path = fetch_basic(token, end, out_dir)
        contracts = set(basic["ts_code"].astype(str))
        print(f"opt_basic: {len(basic)} 个 50ETF 合约 -> {basic_path}", flush=True)
    else:
        print(f"{start}~{end} 无交易日", flush=True)

    for i, day in enumerate(days, 1):
        path = out_dir / f"od_{day}.parquet"
        if path.exists():
            skipped += 1
            print(f"[{i}/{len(days)}] {day} SKIP 已存在", flush=True)
            continue

        try:
            raw = request_table(
                "opt_daily",
                {"trade_date": day, "exchange": "SSE"},
                DAILY_FIELDS,
                token,
            )
            day_df = filter_daily(_coerce_numeric(raw, DAILY_NUMERIC), contracts)
            _atomic_write_parquet(day_df, path)
        except Exception as exc:  # noqa: BLE001 - 当日失败转为缺口继续
            failed_dates.append(day)
            log.error("%s 采集失败（重试耗尽），记录缺口: %s: %s",
                      day, type(exc).__name__, exc)
            print(f"[{i}/{len(days)}] {day} FAIL {type(exc).__name__} (gap)",
                  flush=True)
            continue

        success += 1
        print(f"[{i}/{len(days)}] {day} rows={len(day_df)}", flush=True)

    present = [d for d in days if (out_dir / f"od_{d}.parquet").exists()]
    gap_dates = [d for d in days if d not in set(present)]
    total_rows = sum(_parquet_rows(out_dir / f"od_{d}.parquet") for d in present)

    stats = {
        "start": start,
        "end": end,
        "requested_days": len(days),
        "success": success,
        "skipped": skipped,
        "failed": len(failed_dates),
        "failed_dates": failed_dates,
        "gap_dates": gap_dates,
        "total_rows": total_rows,
        "basic_contracts": len(contracts),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    stats_path = out_dir / STATS_NAME
    _atomic_write_json(stats, stats_path)

    print(f"完成: 请求 {len(days)} 天, 成功 {success}, 跳过 {skipped}, "
          f"失败 {len(failed_dates)}, 缺口 {len(gap_dates)}, 总行数 {total_rows}",
          flush=True)
    print(f"统计 -> {stats_path}", flush=True)
    return stats


def cli(argv=None):
    ap = argparse.ArgumentParser(
        description="Tushare SSE 50ETF 期权日线采集（opt_basic + 按日 opt_daily）")
    ap.add_argument("--start", default=DEFAULT_START,
                    help=f"起始交易日 YYYYMMDD（默认 {DEFAULT_START}）")
    ap.add_argument("--end", default=DEFAULT_END,
                    help=f"结束交易日 YYYYMMDD（默认 {DEFAULT_END}）")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR，否则 ./data）")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        stats = main(args.start, args.end, data_dir=args.data_dir)
    except (TokenMissing, TushareError, ValueError) as exc:
        print(f"[opt_daily_fetch] ERROR {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(json.dumps({k: stats[k] for k in
                      ("requested_days", "success", "skipped", "failed",
                       "gap_dates", "total_rows")},
                     ensure_ascii=False))


if __name__ == "__main__":
    cli()
