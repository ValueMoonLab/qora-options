#!/usr/bin/env python3
"""ETF 日线获取 + 本地 parquet 缓存的公共模块。

数据源顺序（自动降级）：
1. ``akshare fund_etf_hist_em``（东方财富 ETF 日线，主源，列名中文 日期/收盘）。
2. ``akshare fund_etf_hist_sina``（新浪，备源，symbol 用 ``shXXXXXX``；返回全历史，
   只取 ``date``/``close``，与缓存合并去重）。主源异常或返回空时自动尝试。
3. 本地缓存 ``$QORA_DATA_DIR/etf_daily/{symbol}.parquet``（列固定 ``date``
   datetime64ns / ``close`` float64）。

缓存：先读缓存；随后尝试只拉「缓存最后日期之后」的增量（新浪备源为全历史，合并去重），
成功则原子写回缓存。两个联网源都不可用才降级到缓存。

降级行为（永不抛网络错误、永不造数）：
- 有缓存：任何联网失败都只打印警告并原样返回缓存。
- 无缓存且联网失败/返回空：返回空 DataFrame（仍带 date/close 两列）并打印警告。
- 缓存文件损坏：视为无缓存处理（警告后尝试联网，失败则返回空）。

用法: python3 scripts/etf_daily.py [SYMBOL ...] [--data-dir DIR]
"""
import argparse
import os
import sys
from pathlib import Path

import pandas as pd

# 与 iv_vrp.py 的 ETF 映射保持一致（键是 6 位代码）。
ETF = {"510050": "sh510050", "510300": "sh510300", "510500": "sh510500",
       "588000": "sh588000", "588080": "sh588080"}

DEFAULT_START = "19900101"
COLUMNS = ["date", "close"]


def _data_dir(data_dir=None):
    return Path(data_dir) if data_dir is not None else Path(
        os.environ.get("QORA_DATA_DIR", "./data"))


def cache_path(symbol, data_dir=None):
    """返回某标的的缓存路径（不保证文件存在）。"""
    return _data_dir(data_dir) / "etf_daily" / f"{symbol}.parquet"


def _empty():
    return pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]"),
                         "close": pd.Series(dtype="float64")})


def _today():
    return pd.Timestamp.today().normalize()


def _normalize(df):
    """统一 date/close 类型，去空、去重（保留最后一条）、按日期排序。"""
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out["close"] = pd.to_numeric(out["close"], errors="coerce").astype(float)
    out = out.dropna(subset=["date", "close"])
    out = out.sort_values("date", kind="mergesort")
    out = out.drop_duplicates(subset="date", keep="last")
    return out[COLUMNS].reset_index(drop=True)


def _read_cache(path):
    if not path.exists():
        return _empty()
    try:
        df = pd.read_parquet(path)
        missing = [c for c in COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(f"缓存缺少列 {missing}")
        return _normalize(df)
    except Exception as exc:  # 损坏的缓存不参与计算，按无缓存处理
        print(f"[etf_daily] WARN 读取缓存失败 {path}: {exc}", file=sys.stderr)
        return _empty()


def _write_cache(path, df):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)


def _fetch_em(symbol, start_date, end_date):
    """拉取 [start_date, end_date] 的 ETF 日线（YYYYMMDD 字符串）。

    无数据返回空 DataFrame；列名漂移抛 ValueError（由调用方降级到缓存）。
    """
    import akshare as ak

    raw = ak.fund_etf_hist_em(symbol=str(symbol), period="daily",
                              start_date=start_date, end_date=end_date,
                              adjust="")
    if raw is None or raw.empty:
        return _empty()
    missing = [c for c in ("日期", "收盘") if c not in raw.columns]
    if missing:
        raise ValueError(f"fund_etf_hist_em 返回缺少列 {missing}: {list(raw.columns)}")
    return _normalize(pd.DataFrame({"date": raw["日期"], "close": raw["收盘"]}))


def _fetch_sina(symbol):
    """拉取该标的**全历史** ETF 日线（新浪备源），只取 date/close。

    ``symbol`` 为 6 位代码，内部映射为 ETF 字典里的 ``shXXXXXX``。
    返回全历史日期（调用方与缓存合并去重）；无数据返回空表；
    列名漂移抛 ValueError（由调用方降级到缓存）。
    """
    import akshare as ak

    sina_symbol = ETF.get(str(symbol), f"sh{symbol}")
    raw = ak.fund_etf_hist_sina(symbol=sina_symbol)
    if raw is None or raw.empty:
        return _empty()
    missing = [c for c in ("date", "close") if c not in raw.columns]
    if missing:
        raise ValueError(f"fund_etf_hist_sina 返回缺少列 {missing}: {list(raw.columns)}")
    return _normalize(pd.DataFrame({"date": raw["date"], "close": raw["close"]}))


def get_etf_daily(symbol, data_dir=None):
    """返回某标的的 ETF 日线 DataFrame（date, close；按日期升序）。

    先读缓存，再尝试增量联网更新；联网失败降级到缓存（无缓存则空表 + 警告）。
    该函数不会因为网络问题抛错，也不会生成任何占位/伪造价格。
    """
    path = cache_path(symbol, data_dir)
    cached = _read_cache(path)

    today = _today()
    if len(cached):
        start = cached["date"].max() + pd.Timedelta(days=1)
    else:
        start = pd.Timestamp(DEFAULT_START)

    if start <= today:
        fresh = _empty()
        got = False
        # 1) 东财主源
        try:
            fresh = _fetch_em(symbol, start.strftime("%Y%m%d"),
                              today.strftime("%Y%m%d"))
            got = len(fresh) > 0
            if not got:
                print(f"[etf_daily] WARN {symbol} 东财返回空，尝试新浪备源",
                      file=sys.stderr)
        except Exception as exc:
            print(f"[etf_daily] WARN {symbol} 东财失败（{exc}），尝试新浪备源",
                  file=sys.stderr)
        # 2) 新浪备源（主源异常或空时）
        if not got:
            try:
                fresh = _fetch_sina(symbol)
                got = len(fresh) > 0
                if not got:
                    print(f"[etf_daily] WARN {symbol} 新浪返回空", file=sys.stderr)
            except Exception as exc:
                print(f"[etf_daily] WARN {symbol} 新浪备源失败（{exc}），使用缓存"
                      f"（{len(cached)} 行）", file=sys.stderr)
        # 3) 合并入库（仅在确实带来变化时写盘）
        if got:
            merged = _normalize(pd.concat([cached, fresh], ignore_index=True))
            if not merged.reset_index(drop=True).equals(cached.reset_index(drop=True)):
                _write_cache(path, merged)
            cached = merged

    if not len(cached):
        print(f"[etf_daily] WARN {symbol} 无缓存且未取到数据，返回空表",
              file=sys.stderr)
    return cached.copy()


def closes_by_date(symbol, data_dir=None):
    """返回以交易日（Timestamp 零点）为索引、收盘价为值的 Series。

    缓存/联网均不可用时返回空 Series；调用方应把缺失日期当作不可用，不得外推。
    """
    df = get_etf_daily(symbol, data_dir=data_dir)
    if df.empty:
        return pd.Series(dtype="float64", name="close")
    s = df.set_index("date")["close"]
    s.index = pd.DatetimeIndex(s.index).normalize()
    s.name = "close"
    return s


def cli():
    ap = argparse.ArgumentParser(description="ETF 日线缓存（读缓存 + 增量联网更新）")
    ap.add_argument("symbols", nargs="*", help="6 位 ETF 代码，默认全部 5 只")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR，否则 ./data）")
    a = ap.parse_args()
    for sym in (a.symbols or list(ETF)):
        df = get_etf_daily(sym, data_dir=a.data_dir)
        if df.empty:
            print(f"{sym}: 0 行（无缓存且联网失败/无数据）")
        else:
            print(f"{sym}: {len(df)} 行 | {df.date.min().date()} -> "
                  f"{df.date.max().date()} | 最新收盘 {df.close.iloc[-1]:.4f}")


if __name__ == "__main__":
    cli()
