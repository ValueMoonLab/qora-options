#!/usr/bin/env python3
"""SSE 期权隐含波动率曲面采集：按日抓上交所期权风险指标，落 parquet。

用法: python3 scripts/etf_iv_fetch.py 20261101 20261130 [--out-dir DIR] [--refresh-calendar]

日文件默认写入 $QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet，
数据根目录由环境变量 QORA_DATA_DIR 指定（默认 ./data）。

可靠性约定（第1期任务A）：
- 每个交易日最多 3 次尝试，失败后 sleep 2**attempt（attempt=0,1；第3次失败不再 sleep）。
- 显式区分「失败」（异常）与「空返回」（接口正常但无数据）：空返回不写文件、计入 empty。
- 写盘后做同日完整性自检，产出 $QORA_DATA_DIR/_meta/YYYYMMDD.json（MD5 + 分标的行数）。
- 原始字段与 scripts/schema_snapshot.json 比对，漂移只告警 + 计数，不中断、不改快照。
- 统计累计写入 $QORA_DATA_DIR/logs/fetch_stats.json（保留 merge 侧追加的未知键）。
"""
import argparse
import hashlib
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import akshare as ak
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alerts  # noqa: E402
import trading_calendar  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
OUT = DATA / "etf_option_iv"
META = DATA / "_meta"
STATS = DATA / "logs" / "fetch_stats.json"
SNAPSHOT = Path(__file__).resolve().with_name("schema_snapshot.json")

UNDERLYINGS = ("510050", "510300", "510500", "588000", "588080")
MAX_ATTEMPTS = 3
STAT_KEYS = ("success", "fail", "empty", "schema_drift")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("qora.fetch")

# akshare 默认不设超时，SSE 限速时会把进程挂死；统一加超时
_orig = requests.Session.request


def _req(self, *a, **kw):
    kw.setdefault("timeout", (10, 40))
    return _orig(self, *a, **kw)


requests.Session.request = _req


class EmptyResponse(Exception):
    """接口正常返回但没有数据。"""


def trade_days(start, end, refresh=False):
    """交易日列表（YYYYMMDD），委托给本地化的 trading_calendar 模块。"""
    return trading_calendar.get_trade_days(start, end, refresh=refresh)


def parse(df):
    cid = df["CONTRACT_ID"].astype(str)
    out = pd.DataFrame({
        "date": df["TRADE_DATE"],
        "security_id": df["SECURITY_ID"],
        "contract": cid,
        "underlying": cid.str[:6],
        "cp": cid.str[6].map({"C": "call", "P": "put"}),
        "expiry": cid.str[7:11],
        "strike": cid.str[-4:].astype(float) / 1000,
        "delta": pd.to_numeric(df["DELTA_VALUE"], errors="coerce"),
        "gamma": pd.to_numeric(df["GAMMA_VALUE"], errors="coerce"),
        "vega": pd.to_numeric(df["VEGA_VALUE"], errors="coerce"),
        "theta": pd.to_numeric(df["THETA_VALUE"], errors="coerce"),
        "iv": pd.to_numeric(df["IMPLC_VOLATLTY"], errors="coerce"),
    })
    return out


# ---------------------------------------------------------------- stats

def load_stats(path=STATS):
    stats = {}
    if Path(path).exists():
        try:
            stats = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(stats, dict):
                raise ValueError("stats 不是对象")
        except (OSError, ValueError) as exc:
            log.warning("fetch_stats 读取失败(%s)，按空统计重建", exc)
            stats = {}
    for key in STAT_KEYS:  # 保留未知键（merge 侧可能追加）
        stats.setdefault(key, 0)
    stats.setdefault("last_run", None)
    return stats


def save_stats(stats, path=STATS):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- fetch

def fetch_raw(day):
    """抓一天原始数据。返回 DataFrame；空返回抛 EmptyResponse；其它异常原样抛出。"""
    last_exc = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            raw = ak.option_risk_indicator_sse(date=day)
        except (requests.exceptions.ConnectionError, json.JSONDecodeError) as exc:
            last_exc = exc
            log.warning("%s 第%d/%d次请求失败: %s", day, attempt + 1, MAX_ATTEMPTS,
                        type(exc).__name__)
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            log.warning("%s 第%d/%d次请求失败: %s", day, attempt + 1, MAX_ATTEMPTS,
                        type(exc).__name__)
        except Exception as exc:
            last_exc = exc
            log.warning("%s 第%d/%d次请求异常: %s", day, attempt + 1, MAX_ATTEMPTS,
                        type(exc).__name__)
        else:
            if raw is None or raw.empty:
                last_exc = EmptyResponse(f"{day} 接口返回空数据")
                log.warning("%s 第%d/%d次返回空数据", day, attempt + 1, MAX_ATTEMPTS)
            else:
                return raw
        if attempt < MAX_ATTEMPTS - 1:
            time.sleep(2 ** attempt)
    raise last_exc


def check_schema(raw):
    """与快照比对原始列；返回 (added, removed)。快照缺失时返回 (None, None)。"""
    try:
        snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        expected = {str(c) for c in snap["columns"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("schema 快照不可用(%s)，跳过漂移检查", exc)
        return None, None
    got = {str(c) for c in raw.columns}
    if got == expected:
        return set(), set()
    return got - expected, expected - got


# ---------------------------------------------------------------- integrity

def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_meta(day, path, df=None):
    """同日完整性自检：统计 5 标的行数，写 _meta/YYYYMMDD.json。"""
    path = Path(path)
    if df is None:
        df = pd.read_parquet(path, columns=["underlying"])
    counts = {u: 0 for u in UNDERLYINGS}
    if "underlying" in df.columns and len(df):
        vc = df["underlying"].astype(str).value_counts()
        for u in UNDERLYINGS:
            counts[u] = int(vc.get(u, 0))
    partial = any(n == 0 for n in counts.values())
    meta = {
        "date": day,
        "rows": int(len(df)),
        "underlying_rows": counts,
        "partial": bool(partial),
        "_checksum": _md5(path),
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    META.mkdir(parents=True, exist_ok=True)
    (META / f"{day}.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if partial:
        log.warning("%s 完整性自检 partial=True: %s", day, counts)
    return meta


# ---------------------------------------------------------------- main

def main(start, end, out_dir=OUT, refresh_calendar=False):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    days = trade_days(start, end, refresh=refresh_calendar)
    if not days:
        print(f"{start}~{end} 无交易日，退出", flush=True)
        return
    print(f"交易日 {len(days)} 天: {days[0]} ~ {days[-1]}", flush=True)

    stats = load_stats()
    delta = {k: 0 for k in STAT_KEYS}
    got, fail, empty, skipped = 0, [], [], 0
    drift_reported = False

    for i, d in enumerate(days):
        path = out_dir / f"iv_{d}.parquet"
        if path.exists():
            skipped += 1
            if not (META / f"{d}.json").exists():
                try:
                    write_meta(d, path)
                except Exception as exc:
                    log.warning("%s 补算 _meta 失败: %s", d, type(exc).__name__)
            continue

        try:
            raw = fetch_raw(d)
        except EmptyResponse as exc:
            delta["empty"] += 1
            empty.append(d)
            log.warning("%s 重试耗尽仍为空返回，跳过不写文件", d)
            print(f"[{i+1}/{len(days)}] {d} EMPTY", flush=True)
            continue
        except Exception as exc:
            delta["fail"] += 1
            fail.append((d, type(exc).__name__))
            detail = f"{d} 采集失败（3 次尝试后）: {type(exc).__name__}: {exc}"
            print(f"[{i+1}/{len(days)}] {d} FAIL {type(exc).__name__}", flush=True)
            log.error(detail)
            alerts.send_alert("etf_iv_fetch 当日采集失败", detail)
            continue

        if not drift_reported:
            added, removed = check_schema(raw)
            if added is not None and (added or removed):
                delta["schema_drift"] += 1
                drift_reported = True
                detail = (f"原始字段漂移 +{sorted(added)} -{sorted(removed)}；"
                          "采集继续，快照待人工更新")
                log.warning(detail)
                alerts.send_alert("option_risk_indicator_sse 字段漂移", detail)

        try:
            df = parse(raw)
            tmp = path.with_suffix(".parquet.tmp")
            df.to_parquet(tmp, index=False, compression="snappy")
            os.replace(tmp, path)
        except Exception as exc:
            Path(str(path) + ".tmp").unlink(missing_ok=True)
            if path.exists():
                path.unlink(missing_ok=True)
            delta["fail"] += 1
            fail.append((d, type(exc).__name__))
            detail = f"{d} 解析/写盘失败: {type(exc).__name__}: {exc}"
            print(f"[{i+1}/{len(days)}] {d} FAIL {type(exc).__name__}", flush=True)
            log.error(detail)
            alerts.send_alert("etf_iv_fetch 当日采集失败", detail)
            continue

        got += 1
        delta["success"] += 1
        try:
            meta = write_meta(d, path, df)
            flag = " partial" if meta["partial"] else ""
            print(f"[{i+1}/{len(days)}] {d} rows={len(df)}{flag}", flush=True)
        except Exception as exc:
            log.warning("%s _meta 写入失败: %s", d, type(exc).__name__)
            print(f"[{i+1}/{len(days)}] {d} rows={len(df)}", flush=True)

    for key in STAT_KEYS:
        stats[key] = int(stats.get(key, 0)) + delta[key]
    stats["last_run"] = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        save_stats(stats)
    except OSError as exc:
        log.error("fetch_stats 写入失败: %s", exc)

    print(f"完成 新增 {got} 天, 跳过已存在 {skipped} 天, "
          f"失败 {len(fail)} {fail[:5]}, 空返回 {len(empty)} {empty[:5]}", flush=True)
    if fail:
        alerts.send_alert(
            "etf_iv_fetch 运行结束有失败日",
            f"{start}~{end} 失败 {len(fail)} 天: {[x[0] for x in fail[:10]]}",
        )


def cli():
    ap = argparse.ArgumentParser(description="按日采集上交所 ETF 期权风险指标到 parquet")
    ap.add_argument("start", help="起始交易日 YYYYMMDD")
    ap.add_argument("end", help="结束交易日 YYYYMMDD")
    ap.add_argument("--out-dir", default=str(OUT),
                    help="日文件输出目录（默认 $QORA_DATA_DIR/etf_option_iv）")
    ap.add_argument("--refresh-calendar", action="store_true",
                    help="强制从 akshare 重新拉取交易日历并覆盖本地缓存")
    a = ap.parse_args()
    main(a.start, a.end, a.out_dir, a.refresh_calendar)


if __name__ == "__main__":
    cli()
