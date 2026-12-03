"""synthetic test data only — never write to data/; zero network.

覆盖 ``scripts/qivix.py``（VIX 白皮书参数化复现）的核心口径：

- Black-Scholes 解析解对照（手写正态 CDF，不依赖 scipy，也不用被测实现）；
- 展期边界 ``dte == roll_days`` 与 ``roll_days + 1``；
- ``zero-volume`` / ``two-consecutive`` 截断位置差异；
- K0 选择与 K0 处 call/put 均值；
- 近远月方差插值权重与单月退化；
- 无效价格剔除、无效日返回 None（绝不填充）。

所有价格链都在内存里合成，不读取真实 ``data/``。
"""
import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

import qivix

DAYS_PER_YEAR = 365.0
TARGET_YEARS = 30.0 / DAYS_PER_YEAR
EPS = 1e-12


# ---------------------------------------------------------------- helpers


def _ncdf(x: float) -> float:
    """手写标准正态 CDF（math.erf），与被测实现解耦。"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_price(forward: float, strike: float, T: float, rate: float,
              sigma: float, is_call: bool) -> float:
    """以远期价计价的 Black-Scholes 欧式价格（手写，供解析对照）。"""
    if T <= 0 or sigma <= 0:
        intrinsic = max(forward - strike, 0.0) if is_call else max(
            strike - forward, 0.0)
        return intrinsic
    vol_t = sigma * math.sqrt(T)
    d1 = (math.log(forward / strike) + 0.5 * vol_t * vol_t) / vol_t
    d2 = d1 - vol_t
    disc = math.exp(-rate * T)
    if is_call:
        return disc * (forward * _ncdf(d1) - strike * _ncdf(d2))
    return disc * (strike * _ncdf(-d2) - forward * _ncdf(-d1))


def _dense_strikes(forward: float, step: float = 0.025,
                   band: float = 0.40) -> list:
    """以 ``step`` 为间距、覆盖 forward±band 的行权价网格。"""
    lo = forward * (1.0 - band)
    hi = forward * (1.0 + band)
    first = int(math.ceil(round(lo / step, 6)))
    last = int(math.floor(round(hi / step, 6)))
    return [round(k * step, 10) for k in range(first, last + 1)]


def _otm_chain(sigma: float, forward: float = 2.5, rate: float = 0.03,
               T: float = TARGET_YEARS, step: float = 0.025,
               band: float = 0.40, volume: float = 100.0):
    """合成 OTM 价格链：K<K0 用 put，K>K0 用 call，K=K0 取均值。"""
    strikes = _dense_strikes(forward, step=step, band=band)
    k0 = qivix.select_k0(strikes, forward)
    assert k0 is not None
    rows = []
    for strike in strikes:
        if strike < k0 - EPS:
            price = _bs_price(forward, strike, T, rate, sigma, False)
            cp = "P"
        elif strike > k0 + EPS:
            price = _bs_price(forward, strike, T, rate, sigma, True)
            cp = "C"
        else:
            call = _bs_price(forward, strike, T, rate, sigma, True)
            put = _bs_price(forward, strike, T, rate, sigma, False)
            price = 0.5 * (call + put)
            cp = "M"
        rows.append({"strike": strike, "price": price,
                     "vol": volume, "cp": cp})
    return pd.DataFrame(rows), k0


def _full_chain(sigma: float, forward: float = 2.5, rate: float = 0.03,
                T: float = TARGET_YEARS, step: float = 0.025,
                band: float = 0.40, volume: float = 100.0) -> pd.DataFrame:
    """合成同时含 call/put 的原始链，供 ``compute_expiry`` 反推 F。"""
    strikes = _dense_strikes(forward, step=step, band=band)
    rows = []
    for strike in strikes:
        for cp in ("C", "P"):
            price = _bs_price(forward, strike, T, rate, sigma, cp == "C")
            rows.append({"s_month": "201507", "call_put": cp,
                         "exercise_price": strike, "close": price,
                         "settle": price, "vol": volume})
    return pd.DataFrame(rows)


def _raw_month_chain(month: str, day: date, sigma: float,
                     forward: float = 2.5, rate: float = 0.03,
                     step: float = 0.025, band: float = 0.40,
                     volume: float = 100.0) -> pd.DataFrame:
    """为某个 ``s_month`` 合成原始 call/put 链（T 由到期日推算）。"""
    expiry = qivix.s_month_to_expiry(month)
    T = qivix.year_fraction(day, expiry)
    strikes = _dense_strikes(forward, step=step, band=band)
    rows = []
    for strike in strikes:
        for cp in ("C", "P"):
            price = _bs_price(forward, strike, T, rate, sigma, cp == "C")
            rows.append({"s_month": str(month), "call_put": cp,
                         "exercise_price": strike, "close": price,
                         "settle": price, "vol": volume})
    return pd.DataFrame(rows)


def _wing_chain(k0: float, vols) -> pd.DataFrame:
    """构造 K0 + 右侧相邻行权价，vol 依次对应 K0 外侧第 1、2、3... 个。"""
    rows = [{"strike": k0, "price": 1.0, "vol": 10.0, "cp": "M"}]
    for idx, vol in enumerate(vols, start=1):
        rows.append({"strike": k0 + idx * 0.1, "price": 1.0,
                     "vol": float(vol), "cp": "C"})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- a) BS 解析对照


@pytest.mark.parametrize("sigma", [0.25, 0.5])
def test_variance_matches_black_scholes(sigma):
    """密集 OTM 链喂给 compute_variance，QIVIX 应逼近 100*sigma（±1 点）。"""
    chain, k0 = _otm_chain(sigma)

    sigma2 = qivix.compute_variance(chain, forward=2.5, k0=k0,
                                    rate=0.03, T=TARGET_YEARS)
    assert sigma2 is not None
    qivix_points = 100.0 * math.sqrt(max(sigma2, 0.0))

    assert abs(qivix_points - 100.0 * sigma) <= 1.0
    # 方差也应贴近 sigma^2
    assert abs(sigma2 - sigma ** 2) <= 0.02


def test_compute_expiry_recovers_forward_and_sigma():
    """整链经 compute_expiry 反推 F，再得方差，仍应贴近 25。"""
    day = date(2015, 6, 26)
    expiry = day + timedelta(days=30)  # 恰好 T = 30/365
    df = _full_chain(0.25)

    result, status = qivix.compute_expiry(
        df, expiry, day, "close", "fixed", 0.03, "two-consecutive")

    assert status == "ok"
    assert result["forward"] == pytest.approx(2.5, abs=1e-9)
    assert result["k0"] == pytest.approx(2.5)
    assert 100.0 * math.sqrt(result["sigma2"]) == pytest.approx(25.0, abs=1.0)


# ---------------------------------------------------------------- b) 展期边界


def test_roll_boundary_at_and_after_roll_days():
    """dte == roll_days 触发展期；dte == roll_days + 1 保持近远月。"""
    roll = 7

    at_boundary = [("near", roll), ("mid", 45), ("far", 75)]
    assert qivix.select_expiries(at_boundary, roll_days=roll) == ["mid", "far"]

    just_after = [("near", roll + 1), ("mid", 45), ("far", 75)]
    assert qivix.select_expiries(just_after, roll_days=roll) == ["near", "mid"]


def test_roll_without_next_next_falls_back_to_single_far():
    """近月被展期但没有次远月时，退化为单个远月。"""
    candidates = [("near", 7), ("far", 45)]
    assert qivix.select_expiries(candidates, roll_days=7) == ["far"]


# ---------------------------------------------------------------- c) 截断规则


def test_truncation_two_and_third_zero_cut_same_place():
    """K0 外侧第 2、3 个均零成交：两种规则都在第 2 个截断。"""
    k0 = 2.5
    chain = _wing_chain(k0, vols=[10, 0, 0, 10])

    zero_volume = qivix.truncate_chain(chain, k0, "zero-volume")
    two_consecutive = qivix.truncate_chain(chain, k0, "two-consecutive")

    expected = [2.5, 2.6]
    assert zero_volume["strike"].tolist() == pytest.approx(expected)
    assert two_consecutive["strike"].tolist() == pytest.approx(expected)


def test_truncation_isolated_zero_kept_by_two_consecutive():
    """第 2 个零、第 3 个非零：zero-volume 截断，two-consecutive 保留。"""
    k0 = 2.5
    chain = _wing_chain(k0, vols=[10, 0, 10, 0])

    zero_volume = qivix.truncate_chain(chain, k0, "zero-volume")
    two_consecutive = qivix.truncate_chain(chain, k0, "two-consecutive")

    assert zero_volume["strike"].tolist() == pytest.approx([2.5, 2.6])
    assert two_consecutive["strike"].tolist() == pytest.approx(
        [2.5, 2.6, 2.7, 2.8, 2.9])


# ---------------------------------------------------------------- d) K0 与均值


def test_select_k0_is_nearest_strike_at_or_below_forward():
    strikes = [2.3, 2.4, 2.5, 2.6]
    assert qivix.select_k0(strikes, 2.55) == pytest.approx(2.5)
    assert qivix.select_k0(strikes, 2.4) == pytest.approx(2.4)  # 允许相等
    assert qivix.select_k0(strikes, 2.2) is None                # 无下方行权价


def test_build_otm_chain_uses_put_call_and_k0_mean():
    k0 = 2.5
    df = pd.DataFrame([
        {"exercise_price": 2.4, "call_put": "C", "close": 0.30, "vol": 5.0},
        {"exercise_price": 2.4, "call_put": "P", "close": 0.05, "vol": 7.0},
        {"exercise_price": 2.5, "call_put": "C", "close": 0.20, "vol": 9.0},
        {"exercise_price": 2.5, "call_put": "P", "close": 0.15, "vol": 3.0},
        {"exercise_price": 2.6, "call_put": "C", "close": 0.10, "vol": 11.0},
        {"exercise_price": 2.6, "call_put": "P", "close": 0.40, "vol": 2.0},
    ])

    chain = qivix.build_otm_chain(df, k0, price_col="close")
    by_strike = chain.set_index("strike")

    assert by_strike.loc[2.4, "price"] == pytest.approx(0.05)  # 下方用 put
    assert by_strike.loc[2.4, "cp"] == "P"
    assert by_strike.loc[2.5, "price"] == pytest.approx(0.175)  # K0 取均值
    assert by_strike.loc[2.5, "cp"] == "M"
    assert by_strike.loc[2.6, "price"] == pytest.approx(0.10)  # 上方用 call
    assert by_strike.loc[2.6, "cp"] == "C"


# ---------------------------------------------------------------- e) 方差插值


def test_interpolation_weight_formula():
    t1 = 20.0 / DAYS_PER_YEAR
    t2 = 50.0 / DAYS_PER_YEAR
    var1, var2 = 0.04, 0.09

    var, w = qivix.interpolate_variance(t1, t2, var1, var2)

    expected_w = (t2 - TARGET_YEARS) / (t2 - t1)
    assert w == pytest.approx(expected_w)
    assert var == pytest.approx(expected_w * var1 + (1.0 - expected_w) * var2)


def test_single_month_does_not_extrapolate():
    """只有一个有效月份：直接使用其方差，w_near 为 NaN。"""
    # 退化输入：t2 <= t1 时直接返回第一段方差，权重 1。
    var, w = qivix.interpolate_variance(0.1, 0.1, 0.0625, 0.01)
    assert var == pytest.approx(0.0625)
    assert w == 1.0

    day = qivix.s_month_to_expiry("202002") - timedelta(days=20)
    only_month = _raw_month_chain("202002", day, 0.25)
    row = qivix.compute_day(only_month, day, qivix.Variant("t"))

    assert row is not None
    assert row["n_days_used"] == 1
    assert math.isnan(row["w_near"])
    assert math.isnan(row["t_far_years"])
    assert row["qivix"] == pytest.approx(25.0, abs=1.0)


def test_two_month_weight_matches_formula():
    """两个有效月份时，返回的 w_near 必须等于插值公式。"""
    near, far = "202002", "202003"
    day = qivix.s_month_to_expiry(near) - timedelta(days=20)
    df = pd.concat([
        _raw_month_chain(near, day, 0.25),
        _raw_month_chain(far, day, 0.40),
    ], ignore_index=True)

    row = qivix.compute_day(df, day, qivix.Variant("t"))

    assert row is not None
    assert row["n_days_used"] == 2
    t1, t2 = row["t_near_years"], row["t_far_years"]
    assert row["w_near"] == pytest.approx((t2 - TARGET_YEARS) / (t2 - t1))
    assert 25.0 < row["qivix"] < 40.0  # 介于两个月 sigma 之间


# ---------------------------------------------------------------- f) 剔除/跳过


def test_build_otm_chain_drops_nonpositive_and_missing_prices():
    k0 = 2.5
    df = pd.DataFrame([
        # 下方行权价用 put：put 缺失 -> 剔除
        {"exercise_price": 2.3, "call_put": "C", "close": 0.35, "vol": 4.0},
        {"exercise_price": 2.3, "call_put": "P", "close": np.nan, "vol": 4.0},
        {"exercise_price": 2.4, "call_put": "P", "close": 0.08, "vol": 4.0},
        {"exercise_price": 2.5, "call_put": "C", "close": 0.20, "vol": 4.0},
        {"exercise_price": 2.5, "call_put": "P", "close": 0.15, "vol": 4.0},
        # 上方行权价用 call：call <=0 -> 剔除
        {"exercise_price": 2.6, "call_put": "C", "close": 0.0, "vol": 4.0},
        {"exercise_price": 2.6, "call_put": "P", "close": 0.45, "vol": 4.0},
        {"exercise_price": 2.7, "call_put": "C", "close": 0.05, "vol": 4.0},
    ])

    chain = qivix.build_otm_chain(df, k0, price_col="close")
    assert chain["strike"].tolist() == pytest.approx([2.4, 2.5, 2.7])
    assert (chain["price"] > 0).all()


def test_invalid_day_returns_none_without_fill():
    day = date(2020, 2, 6)
    variant = qivix.Variant("t")

    # 空表
    assert qivix.compute_day(pd.DataFrame(), day, variant) is None
    # 缺少 s_month 列
    assert qivix.compute_day(pd.DataFrame({"x": [1]}), day, variant) is None
    # 全部价格 <=0（无法反推 F）
    bad = _raw_month_chain("202002", day, 0.25)
    bad["close"] = 0.0
    bad["settle"] = 0.0
    assert qivix.compute_day(bad, day, variant) is None
    # 只剩已到期月份
    expired = _raw_month_chain("202001", day, 0.25)
    assert qivix.compute_day(expired, day, variant) is None


def test_compute_day_none_is_not_a_zero_row():
    """跳过必须返回 None，不能填充成 0 或 NaN 行。"""
    day = date(2020, 2, 6)
    result = qivix.compute_day(pd.DataFrame(), day, qivix.Variant("t"))
    assert result is None
    assert not isinstance(result, (pd.Series, pd.DataFrame))
