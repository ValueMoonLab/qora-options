#!/usr/bin/env python3
"""CBOE VIX 白皮书方法（无模型方差互换）对 SSE 50ETF 期权的参数化复现。

口径与实现
----------
- 到期日：SSE 50ETF 期权为到期月第 4 个星期三；本模块由 ``s_month``（YYYYMM）
  推算。``T = (到期日 - 当日).days / 365``，按自然日。节假日顺延规则未建模。
- 近远月：在当日仍有效的到期月中寻找跨过 30 天的相邻两个月
  （``T1 <= 30 < T2``）。``--roll-days N`` 时，若近月剩余自然日 ``<= N``，
  弃近月，改用原远月与次远月。若不存在跨 30 天的组合，只使用最接近 30 天的
  单个月份，不做外推插值（局限见下）。
- 远期价与利率：``--rate-mode fixed`` 使用固定年化利率 ``--rate``，并在同到期
  日 ``|C-P|`` 最小的行权价处用 put-call parity 反推 ``F = K + e^{rT}(C-P)``。
  ``--rate-mode implied`` 对 ``C-P = e^{-rT}(F-K)`` 做线性回归，同时反推 F 与 r；
  回归得到的 r 落在 [-0.05, 0.20] 之外时该日跳过。
- OTM 链：K0 取 F 下方最近行权价；K<K0 用 put，K>K0 用 call，K=K0 取
  call/put 价格均值。价格源为 ``close`` 或 ``settle``；价格缺失或 <=0 的行剔除。
- 截断：从 K0 向两侧扫描，以 ``vol==0`` 作为“无成交/无有效报价”的代理。
  ``zero-volume`` 遇到首个零成交即截断；``two-consecutive`` 遇到连续两个零成交
  即截断（截断从该连续零成交段的第一个行权价开始）。
- 方差：
  ``sigma^2 = (2/T) * sum_i (dK_i/K_i^2) * e^{rT} * Q(K_i)
             - (1/T) * (F/K0 - 1)^2``。
  相邻行权价间距取两侧邻点差的一半；端点使用单侧间距的一半。
- 近远月按 30 天目标在方差层面线性插值：
  ``w = (T2 - 30/365) / (T2 - T1)``，``var = w*v1 + (1-w)*v2``，
  ``qivix = 100 * sqrt(max(var, 0))``。若只有一个有效月份，直接使用该月方差，
  不外推。

重要局限（务必阅读）
--------------------
- CBOE VIX 官方算法细节（具体合约筛选、报价有效性、假期与到期顺延、极端日
  处理等）并未完全公开；本复现是参数化近似，**不代表官方口径**，不能与官方
  VIX 数值直接等价。
- 输入是日线 close/settle，没有买一卖一，无法复现白皮书的中间价口径，也无法
  真正判断“零报价”；本模块用零成交量作代理。
- 到期日只按“第 4 个星期三”计算，未建模交易所节假日顺延。
- 无有效链、全零成交、无法反推 F/r 的交易日直接跳过，绝不填充。
- 单侧月份退化会带来期限错配；近月被 roll 掉后若两个月都长于 30 天，按公式
  插值权重可能大于 1（线性外推），这是白皮书 30 天目标在短端数据不足时的
  已知局限。

用法
----
``python3 scripts/qivix.py --start 20150626 --end 20150710``
``python3 scripts/qivix.py --suite``

``--suite`` 的需求文字写了“默认+4 个单变量变体”，但实际枚举了 5 个单变量
变体（settle/roll3/roll14/rate_implied/trunc_zero）。本实现按枚举全部执行，
即 default 加上这 5 个，共 6 个 variant。若只需要其中一部分，可多次单独运行。
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("qora.qivix")

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
BASIC_NAME = "opt_basic_50etf.parquet"
OUT_NAME = "qivix_ts.parquet"

DEFAULT_START = "20150626"
DEFAULT_END = "20180214"
DAYS_PER_YEAR = 365.0
TARGET_DAYS = 30
TARGET_YEARS = TARGET_DAYS / DAYS_PER_YEAR
RATE_MIN = -0.05
RATE_MAX = 0.20
EPS = 1e-12

OUT_COLUMNS = [
    "date", "variant_id", "price_source", "roll_days", "rate_mode", "rate",
    "strike_truncation", "qivix", "n_days_used", "n_strikes_near",
    "n_strikes_far", "t_near_years", "t_far_years", "f_near", "f_far",
    "k0_near", "k0_far", "w_near",
]


@dataclass(frozen=True)
class Variant:
    """一个参数组合。suite 中的变体只改一个参数。"""

    variant_id: str
    price_source: str = "close"
    roll_days: int = 7
    rate: float = 0.03
    rate_mode: str = "fixed"
    strike_truncation: str = "two-consecutive"


# ---------------------------------------------------------------- calendar


def fourth_wednesday(year: int, month: int) -> date:
    """到期月第 4 个星期三（未建模节假日顺延）。"""
    first = date(year, month, 1)
    offset = (2 - first.weekday()) % 7  # Monday=0, Wednesday=2
    return first + timedelta(days=offset + 21)


def s_month_to_expiry(s_month) -> date:
    """把 ``YYYYMM`` 字符串转换为到期日（第 4 个星期三）。"""
    text = str(s_month).strip()
    if len(text) != 6 or not text.isdigit():
        raise ValueError(f"s_month 必须是 YYYYMM，实际 {s_month!r}")
    return fourth_wednesday(int(text[:4]), int(text[4:6]))


def year_fraction(day: date, expiry: date) -> float:
    """自然日 / 365。"""
    return (expiry - day).days / DAYS_PER_YEAR


# ---------------------------------------------------------------- math


def normal_cdf(x: float) -> float:
    """标准正态 CDF（不依赖 scipy）。"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_price(F: float, K: float, T: float, r: float,
                        sigma: float, is_call: bool) -> float:
    """以远期价 F 计价的 Black-Scholes 欧式期权价格（用于测试/校验）。"""
    if T <= 0 or sigma <= 0 or F <= 0 or K <= 0:
        intrinsic = max(F - K, 0.0) if is_call else max(K - F, 0.0)
        return math.exp(-r * T) * intrinsic if T > 0 else intrinsic
    vol_t = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * vol_t * vol_t) / vol_t
    d2 = d1 - vol_t
    if is_call:
        return math.exp(-r * T) * (F * normal_cdf(d1) - K * normal_cdf(d2))
    return math.exp(-r * T) * (K * normal_cdf(-d2) - F * normal_cdf(-d1))


# ---------------------------------------------------------------- expiry choice


def select_expiries(candidates, roll_days: int = 7,
                    target_days: float = TARGET_DAYS) -> list:
    """选择 1 个或 2 个到期月。

    ``candidates`` 是 ``[(label, dte_days), ...]``，dte 为自然日。
    返回按剩余天数升序的 label 列表：

    - 找到 ``dte <= target < next_dte`` 的近远月组合时返回两个月；
    - 近月 ``dte <= roll_days`` 时弃近月，改用远月与次远月；无次远月则单月；
    - 找不到跨 target 的组合时，返回最接近 target 的单月（不外推）。
    """
    items = sorted(
        ((int(dte), str(label)) for label, dte in candidates if int(dte) > 0),
        key=lambda item: (item[0], item[1]),
    )
    if not items:
        return []

    for i in range(len(items) - 1):
        if items[i][0] <= target_days < items[i + 1][0]:
            near = i
            break
    else:
        best = min(items, key=lambda item: (abs(item[0] - target_days),
                                            item[0], item[1]))
        return [best[1]]

    if items[near][0] <= roll_days:
        near += 1
        if near + 1 >= len(items):
            return [items[near][1]]
        return [items[near][1], items[near + 1][1]]

    return [items[near][1], items[near + 1][1]]


# ---------------------------------------------------------------- forwards


def _paired_prices(df: pd.DataFrame, price_col: str) -> pd.DataFrame:
    """按行权价对齐同一到期月的 call/put 有效价格。"""
    calls = df.loc[df["call_put"] == "C", ["exercise_price", price_col]]
    puts = df.loc[df["call_put"] == "P", ["exercise_price", price_col]]
    calls = calls.rename(columns={"exercise_price": "strike", price_col: "call"})
    puts = puts.rename(columns={"exercise_price": "strike", price_col: "put"})
    calls = calls.dropna(subset=["strike", "call"])
    puts = puts.dropna(subset=["strike", "put"])
    merged = calls.merge(puts, on="strike", how="inner")
    merged = merged[(merged["call"] > 0) & (merged["put"] > 0)]
    return merged.sort_values("strike", kind="mergesort").reset_index(drop=True)


def forward_fixed(df: pd.DataFrame, T: float, rate: float,
                  price_col: str) -> float | None:
    """在 |C-P| 最小的行权价处用 put-call parity 反推远期价。"""
    paired = _paired_prices(df, price_col)
    if paired.empty or T <= 0:
        return None
    diff = (paired["call"] - paired["put"]).abs()
    paired = paired.assign(_diff=diff).sort_values(
        ["_diff", "strike"], kind="mergesort")
    row = paired.iloc[0]
    forward = float(row["strike"] + math.exp(rate * T)
                    * (row["call"] - row["put"]))
    if not math.isfinite(forward) or forward <= 0:
        return None
    return forward


def forward_implied(df: pd.DataFrame, T: float,
                    price_col: str) -> tuple[float | None, float | None, str]:
    """回归 ``C-P = e^{-rT}(F-K)``，同时反推 F 与 r。

    返回 ``(F, r, status)``；status 为 ``ok`` / ``no_forward`` /
    ``rate_out_of_bounds``。
    """
    paired = _paired_prices(df, price_col)
    if len(paired) < 2 or T <= 0:
        return None, None, "no_forward"
    x = paired["strike"].to_numpy(dtype=float)
    y = (paired["call"] - paired["put"]).to_numpy(dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    if not (math.isfinite(slope) and math.isfinite(intercept)):
        return None, None, "no_forward"
    disc = -float(slope)  # e^{-rT}
    if disc <= 0:
        return None, None, "no_forward"
    rate = -math.log(disc) / T
    forward = float(intercept) / disc
    if not (math.isfinite(rate) and math.isfinite(forward) and forward > 0):
        return None, None, "no_forward"
    if rate < RATE_MIN or rate > RATE_MAX:
        return None, None, "rate_out_of_bounds"
    return forward, rate, "ok"


# ---------------------------------------------------------------- chain


def select_k0(strikes, forward: float) -> float | None:
    """F 下方最近行权价（允许 F 恰好等于行权价）。"""
    arr = np.asarray(sorted(set(float(s) for s in strikes
                                if math.isfinite(float(s)))), dtype=float)
    below = arr[arr <= forward + EPS]
    if below.size == 0:
        return None
    return float(below[-1])


def _first_positive(values) -> float | None:
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number) and number > 0:
            return number
    return None


def _first_volume(values) -> float:
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return number
    return 0.0


def build_otm_chain(df: pd.DataFrame, k0: float,
                    price_col: str = "close") -> pd.DataFrame:
    """构造 OTM 价格链：K<K0 用 put，K>K0 用 call，K=K0 取均值。

    返回列 ``strike/price/vol/cp``；价格缺失或 <=0 的行被剔除。
    """
    rows = []
    for strike, group in df.groupby("exercise_price", sort=True):
        try:
            strike = float(strike)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(strike) or strike <= 0:
            continue
        call_rows = group[group["call_put"] == "C"]
        put_rows = group[group["call_put"] == "P"]
        call_price = _first_positive(call_rows[price_col].tolist())
        put_price = _first_positive(put_rows[price_col].tolist())
        call_vol = _first_volume(call_rows["vol"].tolist())
        put_vol = _first_volume(put_rows["vol"].tolist())

        if strike < k0 - EPS:
            price, volume, cp = put_price, put_vol, "P"
        elif strike > k0 + EPS:
            price, volume, cp = call_price, call_vol, "C"
        else:
            prices = [p for p in (call_price, put_price) if p is not None]
            if not prices:
                continue
            price = sum(prices) / len(prices)
            volume = max(call_vol, put_vol)
            cp = "M" if len(prices) == 2 else ("C" if call_price else "P")
        if price is None or price <= 0:
            continue
        rows.append({"strike": strike, "price": float(price),
                     "vol": float(volume), "cp": cp})
    chain = pd.DataFrame(rows, columns=["strike", "price", "vol", "cp"])
    if chain.empty:
        return chain
    return chain.sort_values("strike", kind="mergesort").reset_index(drop=True)


def _truncate_wing(wing: pd.DataFrame, threshold: int) -> pd.DataFrame:
    """按从 K0 向外的顺序截断一条期权链。

    ``threshold`` 为允许的最短连续零成交段长度；命中该长度的第一根即截断，
    该段及其外侧全部丢弃。孤立零成交在 two-consecutive 下保留。
    """
    if wing.empty:
        return wing
    vols = wing["vol"].fillna(0.0).to_numpy(dtype=float)
    vols = np.where(np.isfinite(vols) & (vols > 0), vols, 0.0)
    cut = len(wing)
    for i in range(len(wing)):
        if i + threshold <= len(wing) and not vols[i:i + threshold].any():
            cut = i
            break
    return wing.iloc[:cut]


def truncate_chain(chain: pd.DataFrame, k0: float,
                   mode: str = "two-consecutive") -> pd.DataFrame:
    """从 K0 向两侧按零成交规则截断，K0 本身始终保留。"""
    if mode not in ("zero-volume", "two-consecutive"):
        raise ValueError(f"未知 strike_truncation: {mode}")
    if chain.empty:
        return chain
    threshold = 1 if mode == "zero-volume" else 2
    at_k0 = chain[(chain["strike"] - k0).abs() <= EPS]
    left = chain[chain["strike"] < k0 - EPS].sort_values(
        "strike", ascending=False, kind="mergesort")
    right = chain[chain["strike"] > k0 + EPS].sort_values(
        "strike", ascending=True, kind="mergesort")
    kept = [part for part in (_truncate_wing(left, threshold),
                              at_k0,
                              _truncate_wing(right, threshold))
            if not part.empty]
    if not kept:
        return chain.iloc[0:0]
    return pd.concat(kept, ignore_index=True).sort_values(
        "strike", kind="mergesort").reset_index(drop=True)


# ---------------------------------------------------------------- variance


def compute_variance(chain: pd.DataFrame, forward: float, k0: float,
                     rate: float, T: float) -> float | None:
    """离散 VIX 方差公式；返回 sigma^2（可能为负，由调用方截断）。"""
    if len(chain) < 2 or T <= 0 or k0 <= 0 or forward <= 0:
        return None
    strikes = chain["strike"].to_numpy(dtype=float)
    prices = chain["price"].to_numpy(dtype=float)
    if not (np.all(np.isfinite(strikes)) and np.all(np.isfinite(prices))):
        return None
    if np.any(strikes <= 0) or np.any(prices < 0):
        return None

    n = len(strikes)
    dk = np.empty(n, dtype=float)
    if n == 1:
        return None
    dk[0] = (strikes[1] - strikes[0]) / 2.0
    dk[-1] = (strikes[-1] - strikes[-2]) / 2.0
    if n > 2:
        dk[1:-1] = (strikes[2:] - strikes[:-2]) / 2.0
    if np.any(dk <= 0):
        return None

    weighted = float(np.sum(dk / strikes ** 2
                            * math.exp(rate * T) * prices))
    sigma2 = (2.0 / T) * weighted - (forward / k0 - 1.0) ** 2 / T
    if not math.isfinite(sigma2):
        return None
    return float(sigma2)


def interpolate_variance(t1: float, t2: float, var1: float, var2: float,
                         target: float = TARGET_YEARS) -> tuple[float, float]:
    """按月方差对 30 天目标做线性插值，返回 ``(variance, w_near)``。"""
    if t2 <= t1:
        return float(var1), 1.0
    w = (t2 - target) / (t2 - t1)
    var = w * var1 + (1.0 - w) * var2
    return float(var), float(w)


# ---------------------------------------------------------------- per-expiry


def compute_expiry(df: pd.DataFrame, expiry: date, day: date,
                   price_col: str, rate_mode: str, fixed_rate: float,
                   truncation: str) -> tuple[dict | None, str]:
    """计算单个月份的方差，返回 ``(result, status)``。"""
    T = year_fraction(day, expiry)
    if T <= 0:
        return None, "expired"

    if rate_mode == "fixed":
        forward = forward_fixed(df, T, fixed_rate, price_col)
        rate = fixed_rate
        status = "ok"
    elif rate_mode == "implied":
        forward, rate, status = forward_implied(df, T, price_col)
    else:
        raise ValueError(f"未知 rate_mode: {rate_mode}")
    if forward is None or status != "ok":
        return None, status

    strikes = df["exercise_price"].dropna().unique().tolist()
    k0 = select_k0(strikes, forward)
    if k0 is None:
        return None, "no_k0"

    chain = build_otm_chain(df, k0, price_col=price_col)
    if chain.empty or not np.any((chain["strike"] - k0).abs() <= EPS):
        return None, "empty_chain"
    chain = truncate_chain(chain, k0, truncation)
    if (chain.empty or len(chain) < 2
            or not np.any((chain["strike"] - k0).abs() <= EPS)):
        return None, "empty_chain"

    sigma2 = compute_variance(chain, forward, k0, rate, T)
    if sigma2 is None:
        return None, "empty_chain"
    return {
        "T": float(T),
        "forward": float(forward),
        "rate": float(rate),
        "k0": float(k0),
        "sigma2": float(sigma2),
        "n_strikes": int(len(chain)),
    }, "ok"


def compute_day(day_df: pd.DataFrame, day: date,
                variant: Variant) -> dict | None:
    """计算一个交易日的 QIVIX；无有效链时返回 None。"""
    if day_df is None or day_df.empty:
        return None
    if "s_month" not in day_df.columns:
        return None

    candidates = []
    for s_month in sorted(day_df["s_month"].dropna().astype(str).unique()):
        try:
            expiry = s_month_to_expiry(s_month)
        except ValueError:
            continue
        dte = (expiry - day).days
        if dte > 0:
            candidates.append((s_month, dte))
    selected = select_expiries(candidates, roll_days=variant.roll_days)
    if not selected:
        return None

    evaluated = []
    for s_month in selected:
        expiry = s_month_to_expiry(s_month)
        sub = day_df[day_df["s_month"].astype(str) == s_month]
        result, status = compute_expiry(
            sub, expiry, day, variant.price_source, variant.rate_mode,
            variant.rate, variant.strike_truncation)
        evaluated.append((s_month, result, status))

    if variant.rate_mode == "implied" and any(
            status == "rate_out_of_bounds" for _, _, status in evaluated):
        return None

    valid = [(s_month, result) for s_month, result, _ in evaluated
             if result is not None]
    if not valid:
        return None

    if len(valid) >= 2:
        near, far = valid[0], valid[1]
        var, weight = interpolate_variance(
            near[1]["T"], far[1]["T"], near[1]["sigma2"], far[1]["sigma2"])
        qivix = 100.0 * math.sqrt(max(var, 0.0))
        n_days_used = 2
        n_near, n_far = near[1]["n_strikes"], far[1]["n_strikes"]
        t_near, t_far = near[1]["T"], far[1]["T"]
        f_near, f_far = near[1]["forward"], far[1]["forward"]
        k0_near, k0_far = near[1]["k0"], far[1]["k0"]
    else:
        only = valid[0][1]
        qivix = 100.0 * math.sqrt(max(only["sigma2"], 0.0))
        weight = float("nan")
        n_days_used = 1
        n_near, n_far = only["n_strikes"], 0
        t_near, t_far = only["T"], float("nan")
        f_near, f_far = only["forward"], float("nan")
        k0_near, k0_far = only["k0"], float("nan")

    if not math.isfinite(qivix):
        return None
    if variant.rate_mode == "implied":
        rate = float(np.mean([result["rate"] for _, result in valid]))
    else:
        rate = float(variant.rate)

    return {
        "date": day.strftime("%Y%m%d"),
        "variant_id": variant.variant_id,
        "price_source": variant.price_source,
        "roll_days": int(variant.roll_days),
        "rate_mode": variant.rate_mode,
        "rate": rate,
        "strike_truncation": variant.strike_truncation,
        "qivix": float(qivix),
        "n_days_used": int(n_days_used),
        "n_strikes_near": int(n_near),
        "n_strikes_far": int(n_far),
        "t_near_years": float(t_near),
        "t_far_years": float(t_far),
        "f_near": float(f_near),
        "f_far": float(f_far),
        "k0_near": float(k0_near),
        "k0_far": float(k0_far),
        "w_near": float(weight),
    }


# ---------------------------------------------------------------- pipeline


def suite_variants() -> list[Variant]:
    """默认 + 5 个单变量变体（需求枚举了 5 个，见模块文档）。"""
    return [
        Variant("default"),
        Variant("settle", price_source="settle"),
        Variant("roll3", roll_days=3),
        Variant("roll14", roll_days=14),
        Variant("rate_implied", rate_mode="implied"),
        Variant("trunc_zero", strike_truncation="zero-volume"),
    ]


def _date_files(data_dir: Path, start: str, end: str) -> list[tuple[str, Path]]:
    out = []
    for path in sorted((data_dir / "opt_daily").glob("od_*.parquet")):
        day = path.stem[3:]
        if len(day) == 8 and day.isdigit() and start <= day <= end:
            out.append((day, path))
    return out


def _load_contract_meta(data_dir: Path) -> pd.DataFrame:
    path = data_dir / "opt_daily" / BASIC_NAME
    if not path.exists():
        raise FileNotFoundError(f"缺少合约表: {path}")
    basic = pd.read_parquet(path, columns=[
        "ts_code", "call_put", "s_month", "exercise_price"])
    basic = basic.copy()
    basic["ts_code"] = basic["ts_code"].astype(str)
    basic["call_put"] = basic["call_put"].astype(str)
    basic["s_month"] = basic["s_month"].astype(str)
    return basic.drop_duplicates("ts_code", keep="last")


def _prepare_day(path: Path, meta: pd.DataFrame) -> pd.DataFrame:
    daily = pd.read_parquet(path)
    daily["ts_code"] = daily["ts_code"].astype(str)
    merged = daily.merge(meta, on="ts_code", how="inner")
    for col in ("close", "settle", "vol", "exercise_price"):
        if col in merged.columns:
            merged[col] = pd.to_numeric(merged[col], errors="coerce")
    return merged


def evaluate(variants: list[Variant], start: str, end: str,
             data_dir: Path) -> pd.DataFrame:
    """逐日读取单日 parquet，计算所有变体；绝不把全部日文件读入内存。"""
    meta = _load_contract_meta(data_dir)
    files = _date_files(data_dir, start, end)
    rows = []
    for day_text, path in files:
        day = date(int(day_text[:4]), int(day_text[4:6]), int(day_text[6:8]))
        day_df = _prepare_day(path, meta)
        if day_df.empty:
            continue
        for variant in variants:
            row = compute_day(day_df, day, variant)
            if row is not None:
                rows.append(row)
    return pd.DataFrame(rows, columns=OUT_COLUMNS)


def write_results(new_rows: pd.DataFrame, variant_ids, out_path: Path) -> Path:
    """把指定 variant 的行写入 parquet；同 variant 旧行被整体替换。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    new_rows = new_rows.reindex(columns=OUT_COLUMNS)
    if out_path.exists():
        old = pd.read_parquet(out_path)
        old = old[~old["variant_id"].isin(list(variant_ids))]
    else:
        old = pd.DataFrame(columns=OUT_COLUMNS)

    combined = pd.concat([old, new_rows], ignore_index=True, sort=False)
    for col in OUT_COLUMNS:
        if col not in combined.columns:
            combined[col] = np.nan
    combined = combined[OUT_COLUMNS]
    if not combined.empty:
        combined = combined.sort_values(
            ["date", "variant_id"], kind="mergesort").reset_index(drop=True)

    tmp = out_path.with_name(out_path.name + ".tmp")
    try:
        combined.to_parquet(tmp, index=False, compression="snappy")
        os.replace(tmp, out_path)
    finally:
        tmp.unlink(missing_ok=True)
    return out_path


def _validate_window(start: str, end: str) -> tuple[str, str]:
    start, end = str(start), str(end)
    for name, value in (("start", start), ("end", end)):
        if len(value) != 8 or not value.isdigit():
            raise ValueError(f"{name} 必须是 YYYYMMDD，实际 {value!r}")
    if start > end:
        raise ValueError(f"start({start}) 晚于 end({end})")
    return start, end


# ---------------------------------------------------------------- CLI


def cli(argv=None) -> None:
    ap = argparse.ArgumentParser(
        description="CBOE VIX 白皮书方法的 SSE 50ETF 期权参数化复现")
    ap.add_argument("--price-source", choices=("close", "settle"),
                    default="close", help="价格源（默认 close）")
    ap.add_argument("--roll-days", type=int, default=7,
                    help="近月剩余自然日 <= N 时展期（默认 7）")
    ap.add_argument("--rate", type=float, default=0.03,
                    help="fixed 模式的年化利率（默认 0.03）")
    ap.add_argument("--rate-mode", choices=("fixed", "implied"),
                    default="fixed", help="利率模式（默认 fixed）")
    ap.add_argument("--strike-truncation",
                    choices=("zero-volume", "two-consecutive"),
                    default="two-consecutive",
                    help="行权价截断规则（默认 two-consecutive）")
    ap.add_argument("--variant-id", default="default",
                    help="变体标识（默认 default）")
    ap.add_argument("--start", default=DEFAULT_START,
                    help=f"起始日 YYYYMMDD（默认 {DEFAULT_START}）")
    ap.add_argument("--end", default=DEFAULT_END,
                    help=f"结束日 YYYYMMDD（默认 {DEFAULT_END}）")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR 或 ./data）")
    ap.add_argument("--out", default=None,
                    help="输出 parquet（默认 $QORA_DATA_DIR/qivix_ts.parquet）")
    ap.add_argument("--suite", action="store_true",
                    help="运行 default + 5 个单变量变体")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        start, end = _validate_window(args.start, args.end)
    except ValueError as exc:
        ap.error(str(exc))
    if args.roll_days < 0:
        ap.error("--roll-days 必须 >= 0")

    data_dir = Path(args.data_dir) if args.data_dir is not None else Path(
        os.environ.get("QORA_DATA_DIR", "./data"))
    out_path = Path(args.out) if args.out is not None else data_dir / OUT_NAME

    if args.suite:
        variants = suite_variants()
    else:
        variants = [Variant(
            variant_id=args.variant_id,
            price_source=args.price_source,
            roll_days=args.roll_days,
            rate=args.rate,
            rate_mode=args.rate_mode,
            strike_truncation=args.strike_truncation,
        )]

    result = evaluate(variants, start, end, data_dir)
    write_results(result, [v.variant_id for v in variants], out_path)

    counts = result.groupby("variant_id").size().to_dict() if not result.empty else {}
    for variant in variants:
        print(f"{variant.variant_id}: {counts.get(variant.variant_id, 0)} rows",
              flush=True)
    print(f"共 {len(result)} 行 -> {out_path}", flush=True)
    if result.empty:
        print("警告: 窗口内没有可输出的 QIVIX 行（无有效链/无成交日）",
              file=sys.stderr)


if __name__ == "__main__":
    cli()
