#!/usr/bin/env python3
"""交易日历本地化模块。

缓存文件：$QORA_DATA_DIR/calendar/trading_days.parquet
格式约定：单列 `trade_date`，**string 类型，YYYYMMDD**（如 "20261127"）。
本地不存在时从 ak.tool_trade_date_hist_sina() 拉全量并落盘；断网且无本地缓存时
抛 CalendarUnavailable，提示先联网跑一次。
"""
import logging
import os
from pathlib import Path

import pandas as pd

log = logging.getLogger("qora.calendar")

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
CALENDAR_PATH = DATA / "calendar" / "trading_days.parquet"
COLUMN = "trade_date"


class CalendarUnavailable(RuntimeError):
    """无本地日历且无法联网拉取。"""


def _normalize(series):
    return pd.to_datetime(series).dt.strftime("%Y%m%d")


def _load_local(path):
    df = pd.read_parquet(path)
    if COLUMN not in df.columns:
        raise CalendarUnavailable(
            f"{path} 缺少 {COLUMN} 列（期望单列 trade_date，string YYYYMMDD）"
        )
    return _normalize(df[COLUMN]).sort_values().tolist()


def _refresh(path):
    import akshare as ak

    log.info("拉取全量交易日历: ak.tool_trade_date_hist_sina()")
    cal = ak.tool_trade_date_hist_sina()
    days = sorted(_normalize(cal[COLUMN]).unique().tolist())
    if not days:
        raise CalendarUnavailable("ak.tool_trade_date_hist_sina() 返回空日历")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({COLUMN: pd.Series(days, dtype="string")}).to_parquet(
        path, index=False, compression="snappy"
    )
    log.info("交易日历已落盘 %s（%d 天）", path, len(days))
    return days


def get_trade_days(start, end, refresh=False):
    """返回 [start, end] 闭区间内的交易日列表（YYYYMMDD 字符串）。

    refresh=True 强制重新拉取并覆盖本地缓存。
    无本地缓存且拉取失败时抛 CalendarUnavailable。
    """
    path = CALENDAR_PATH
    days = None
    if path.exists() and not refresh:
        try:
            days = _load_local(path)
        except CalendarUnavailable:
            raise
        except Exception as exc:
            log.warning("本地日历读取失败(%s)，尝试重新拉取", exc)

    if days is None:
        if not path.exists() and not refresh:
            log.warning("本地日历不存在: %s，尝试联网拉取", path)
        try:
            days = _refresh(path)
        except CalendarUnavailable:
            raise
        except Exception as exc:
            if path.exists():
                log.warning("日历刷新失败(%s)，回退本地缓存", exc)
                days = _load_local(path)
            else:
                raise CalendarUnavailable(
                    f"无本地交易日历且联网拉取失败（{type(exc).__name__}: {exc}）。"
                    "请先联网运行一次：python3 scripts/etf_iv_fetch.py <start> <end>"
                    "（或本模块 get_trade_days(..., refresh=True)）以生成本地缓存。"
                ) from exc

    start, end = str(start), str(end)
    return [d for d in days if start <= d <= end]


if __name__ == "__main__":
    import sys

    s = sys.argv[1] if len(sys.argv) > 1 else "20250101"
    e = sys.argv[2] if len(sys.argv) > 2 else "20261231"
    ds = get_trade_days(s, e, refresh="--refresh" in sys.argv)
    print(f"{s}~{e} 共 {len(ds)} 个交易日")
