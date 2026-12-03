#!/usr/bin/env python3
"""按固定 moneyness 网格汇总各到期日的 IV 曲线（逐日文件处理，内存安全）。

输入：``$QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet`` 日文件（逐日读取）。
输出：``$QORA_DATA_DIR/term_structure_by_moneyness.parquet`` 长表：
``date, underlying, expiry, dte(自然日), moneyness, iv``。

口径：
- ``F`` = 当日该标的的 ETF 收盘价，来自 ``etf_daily`` 缓存/联网更新。拿不到 F
  时该日该标的整组跳过并计数警告；**不使用行权价中位数等替代值**。
- ``moneyness = ln(K / F)``，K 为原始行权价（日文件 strike 列，不解析合约编码）。
- 固定网格 ``np.arange(-0.15, 0.15 + 1e-9, 0.025)``（13 点）。
- 每个 ``(date, underlying, expiry)``：先过滤 ``iv ∈ (0, 3)``，按 strike 排序后
  去重（同一 strike 同时存在 call/put 时按 (strike, cp) 排序保留首条，call 优先，
  不平均），再把观测点换算到 moneyness 轴，用 ``np.interp`` 插值。
- 只在该组观测 moneyness 的覆盖区间 ``[min, max]`` 内插值；区间外的网格点仍输出
  行，但 ``iv`` 为 ``NaN``（null）——不外推、不填充。观测点 < 2 的组整组跳过。

用法: python3 scripts/moneyness.py [--src-dir DIR] [--out FILE] [--days N] [--data-dir DIR]
"""
import argparse
import os
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import etf_daily  # noqa: E402
import iv_skew  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SRC = DATA / "etf_option_iv"
OUT = DATA / "term_structure_by_moneyness.parquet"

GRID = np.arange(-0.15, 0.15 + 1e-9, 0.025)
EDGE_EPS = 1e-12  # 吸收 ln(K/F) 的浮点往返误差，仅用于判定覆盖边界
COLS = ["underlying", "expiry", "cp", "strike", "iv"]
OUT_COLS = ["date", "underlying", "expiry", "dte", "moneyness", "iv"]


def _empty_out():
    return pd.DataFrame({
        "date": pd.Series(dtype="datetime64[ns]"),
        "underlying": pd.Series(dtype="object"),
        "expiry": pd.Series(dtype="object"),
        "dte": pd.Series(dtype="int64"),
        "moneyness": pd.Series(dtype="float64"),
        "iv": pd.Series(dtype="float64"),
    })


def day_files(src_dir, days=None):
    """按文件名（YYYYMMDD）升序返回日文件；days=N 只取最近 N 个。"""
    paths = sorted(Path(src_dir).glob("iv_*.parquet"),
                   key=lambda p: p.name)
    if days is not None:
        if days <= 0:
            raise ValueError("--days 必须为正整数")
        paths = paths[-days:]
    return paths


def day_from_name(path):
    m = re.search(r"iv_(\d{8})\.parquet$", Path(path).name)
    return m.group(1) if m else None


def _interp_group(sub, F):
    """把单个 (date, underlying, expiry) 组的 IV 插到固定网格。

    返回 13 个网格点的 iv（覆盖区间外为 NaN）；观测点 < 2 时返回 None（整组跳过）。
    """
    s = (sub.sort_values(["strike", "cp"], kind="mergesort")
            .drop_duplicates(subset="strike", keep="first"))
    m = np.log(s["strike"].to_numpy(float) / F)
    y = s["iv"].to_numpy(float)
    if len(m) < 2:
        return None
    lo, hi = m[0], m[-1]
    return np.array([float(np.interp(min(max(g, lo), hi), m, y))
                     if lo - EDGE_EPS <= g <= hi + EDGE_EPS else np.nan
                     for g in GRID])


def compute_day(day, df, prices, missing_price, groups_lt2):
    """处理单日数据，返回输出行列表；缺 F 的标的整组跳过并计入 missing_price。"""
    date = pd.Timestamp(day)
    rows = []
    for u, gu in df.groupby("underlying", sort=True):
        series = prices.get(u)
        F = np.nan
        if series is not None and len(series):
            F = float(series.get(date, np.nan))
        if not np.isfinite(F) or F <= 0:
            missing_price.append((day, u))
            print(f"[moneyness] WARN {day} {u}: 无 ETF 收盘价 F，整组跳过",
                  file=sys.stderr)
            continue
        for e, g in gu.groupby("expiry", sort=True):
            vals = _interp_group(g, F)
            if vals is None:
                groups_lt2.append((day, u, e))
                continue
            try:
                dte = int((iv_skew.expiry_date(e) - date).days)
            except Exception as exc:
                print(f"[moneyness] WARN {day} {u} {e}: 到期日无法解析 ({exc})",
                      file=sys.stderr)
                continue
            for gx, v in zip(GRID, vals):
                rows.append({"date": date, "underlying": u, "expiry": e,
                             "dte": dte, "moneyness": float(gx), "iv": float(v)})
    return rows


def main(src_dir=None, out=None, days=None, data_dir=None):
    src_dir = Path(src_dir) if src_dir is not None else SRC
    out = Path(out) if out is not None else OUT
    if days is not None and days <= 0:
        raise SystemExit("--days 必须为正整数")
    paths = day_files(src_dir, days)
    if not paths:
        raise SystemExit(f"找不到日文件: {src_dir}/iv_*.parquet")

    prices = {}

    def price_series(u):
        if u not in prices:
            prices[u] = etf_daily.closes_by_date(u, data_dir=data_dir)
        return prices[u]

    missing_price, groups_lt2, all_rows = [], [], []
    for path in paths:
        day = day_from_name(path)
        if day is None:
            print(f"[moneyness] WARN 跳过无法解析日期的文件 {path}", file=sys.stderr)
            continue
        df = pd.read_parquet(path, columns=COLS)
        df = df[(df["iv"] > 0) & (df["iv"] < 3)]
        df = df[np.isfinite(df["strike"]) & (df["strike"] > 0)]
        if df.empty:
            continue
        for u in df["underlying"].unique():
            price_series(u)
        all_rows.extend(compute_day(day, df, prices, missing_price, groups_lt2))

    res = pd.DataFrame(all_rows, columns=OUT_COLS) if all_rows else _empty_out()
    if len(res):
        res = res.sort_values(["date", "underlying", "expiry", "moneyness"],
                              kind="mergesort").reset_index(drop=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    res.to_parquet(out, index=False)

    summary = {"days": len(paths), "rows": len(res),
               "missing_price": len(missing_price),
               "groups_lt2": len(groups_lt2), "out": str(out)}
    print(f"处理 {len(paths)} 个日文件 -> {len(res):,} 行 -> {out}")
    if missing_price:
        print(f"[moneyness] WARN 缺 F 跳过 {len(missing_price)} 个 (日期, 标的) 组")
    if groups_lt2:
        print(f"[moneyness] 观测点<2 跳过 {len(groups_lt2)} 个组")
    return summary


def cli():
    ap = argparse.ArgumentParser(description="固定 moneyness 网格的期限结构 IV")
    ap.add_argument("--src-dir", default=str(SRC), help="日文件目录")
    ap.add_argument("--out", default=str(OUT), help="输出 parquet")
    ap.add_argument("--days", type=int, default=None, help="只处理最近 N 个日文件")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR；ETF 缓存在其 etf_daily/ 下）")
    a = ap.parse_args()
    main(a.src_dir, a.out, a.days, a.data_dir)


if __name__ == "__main__":
    cli()
