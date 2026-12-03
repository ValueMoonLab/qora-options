"""synthetic test data only — never write to data/; zero network."""
import numpy as np
import pandas as pd
import pytest

import etf_daily
import iv_vrp


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """禁网：两个联网源都直接抛错，etf_daily 走缓存降级。"""
    def boom(*_args, **_kwargs):
        raise RuntimeError("offline in tests")

    monkeypatch.setattr(etf_daily, "_fetch_em", boom)
    monkeypatch.setattr(etf_daily, "_fetch_sina", boom)


def _write_cache(data_dir, symbol, dates, closes):
    cache = data_dir / "etf_daily"
    cache.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": pd.to_datetime(dates), "close": closes}).to_parquet(
        cache / f"{symbol}.parquet", index=False)


def _closes_from_returns(returns):
    returns = np.asarray(returns, float)
    return np.concatenate([[1.0], np.cumprod(np.exp(returns))])


def test_rv20_matches_manual_from_known_log_returns():
    returns = np.array([0.010, -0.020, 0.015, -0.005, 0.020,
                        -0.010, 0.000, 0.005, -0.015, 0.010,
                        0.012, -0.008, 0.006, -0.012, 0.018,
                        -0.003, 0.004, 0.009, -0.011, 0.007])
    closes = _closes_from_returns(returns)
    dates = pd.bdate_range("2026-01-01", periods=len(closes))
    out = iv_vrp.rv_from_closes(pd.DataFrame({"date": dates, "close": closes}))

    assert list(out.columns) == ["date", "rv5", "rv10", "rv20", "rv60"]
    # 需要 20 个对数收益 -> 首个有效 rv20 在第 20 行（0-based）
    assert out["rv20"].iloc[:20].isna().all()
    expected20 = np.std(returns[-20:], ddof=1) * np.sqrt(252)
    expected5 = np.std(returns[-5:], ddof=1) * np.sqrt(252)
    assert np.isclose(out["rv20"].iloc[-1], expected20, rtol=1e-12)
    assert np.isclose(out["rv5"].iloc[-1], expected5, rtol=1e-12)
    # 仅 21 个收盘价，rv60 无法计算 -> 全 NaN
    assert out["rv60"].isna().all()


def test_main_writes_vrp_ts_identity_and_preserves_legacy_out(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    n = 80
    returns = 0.002 * np.sin(np.arange(n - 1) / 3.0) + 0.001
    closes = _closes_from_returns(returns)
    dates = pd.bdate_range("2026-01-05", periods=n)
    _write_cache(data_dir, "510050", dates, closes)

    skew = pd.DataFrame({"date": dates, "underlying": "510050",
                         "atm30": 0.25, "rr25_30": -0.02, "bf25_30": 0.01,
                         "skew10_30": -0.03})
    skew_path = data_dir / "etf_iv_skew.parquet"
    skew.to_parquet(skew_path, index=False)
    out_path = data_dir / "etf_iv_vrp.parquet"
    ts_path = data_dir / "vrp_ts.parquet"

    # 缓存已覆盖到最后日期：把 today 设为缓存末日，避免任何联网尝试
    monkeypatch.setattr(etf_daily, "_today", lambda: dates[-1])

    iv_vrp.main(skew_path, out_path, ts_path, data_dir=data_dir)

    ts = pd.read_parquet(ts_path)
    assert list(ts.columns) == iv_vrp.TS_COLS
    assert set(ts["underlying"]) == {"510050"}
    assert np.allclose(ts["iv30"].dropna(), 0.25)
    # vrpN = iv30 - rvN
    for n_ in (5, 10, 20):
        got = ts[f"vrp{n_}"].dropna()
        exp = (ts["iv30"] - ts[f"rv{n_}"]).dropna()
        assert np.allclose(got.to_numpy(), exp.to_numpy())
    # rv20 末值与手算一致
    expected20 = np.std(returns[-20:], ddof=1) * np.sqrt(252)
    assert np.isclose(ts["rv20"].iloc[-1], expected20, rtol=1e-12)

    # 兼容旧输出：etf_iv_vrp.parquet 仍含原报表列
    legacy = pd.read_parquet(out_path)
    for c in ("date", "underlying", "atm30", "rv20", "vrp20", "vrp_ratio"):
        assert c in legacy.columns


def test_rolling_quantiles_and_pct_match_manual():
    n = 200
    vrp = 0.2 + 0.1 * np.sin(np.arange(n) / 7.0) + 0.001 * np.arange(n)
    dates = pd.bdate_range("2026-01-01", periods=n)
    ts = pd.DataFrame({"date": dates, "underlying": "510050", "iv30": 0.3,
                       "rv5": np.nan, "rv10": np.nan, "rv20": np.nan,
                       "vrp5": np.nan, "vrp10": np.nan, "vrp20": vrp})
    out = iv_vrp.add_rolling_quantiles(ts)

    # min_periods=60：前 59 行（0..58）无分位
    assert out["vrp20_p25"].iloc[:59].isna().all()
    assert out["vrp20_pct"].iloc[:59].isna().all()

    for i in (59, 120, 199):
        lo = max(0, i + 1 - 250)
        w = vrp[lo:i + 1]
        assert np.isclose(out["vrp20_p25"].iloc[i], np.quantile(w, 0.25))
        assert np.isclose(out["vrp20_p50"].iloc[i], np.quantile(w, 0.50))
        assert np.isclose(out["vrp20_p75"].iloc[i], np.quantile(w, 0.75))
        assert np.isclose(out["vrp20_pct"].iloc[i], np.mean(w <= vrp[i]))
        assert 0.0 <= out["vrp20_pct"].iloc[i] <= 1.0


def test_rolling_window_respects_250_and_min_periods_incomplete():
    # 300 行：最后一行窗口只应覆盖最近 250 行
    n = 300
    vrp = np.arange(n, dtype=float)
    dates = pd.bdate_range("2025-01-01", periods=n)
    ts = pd.DataFrame({"date": dates, "underlying": "X", "iv30": 1.0,
                       "rv5": np.nan, "rv10": np.nan, "rv20": np.nan,
                       "vrp5": np.nan, "vrp10": np.nan, "vrp20": vrp})
    out = iv_vrp.add_rolling_quantiles(ts)
    w = vrp[-250:]
    assert np.isclose(out["vrp20_p25"].iloc[-1], np.quantile(w, 0.25))
    assert np.isclose(out["vrp20_p50"].iloc[-1], np.quantile(w, 0.50))
    assert np.isclose(out["vrp20_p75"].iloc[-1], np.quantile(w, 0.75))
    assert np.isclose(out["vrp20_pct"].iloc[-1], 1.0)

    # 样本 < min_periods(60)：全 NaN
    small = pd.DataFrame({"date": pd.bdate_range("2026-01-01", periods=30),
                          "underlying": "X", "iv30": 1.0, "rv5": np.nan,
                          "rv10": np.nan, "rv20": np.nan, "vrp5": np.nan,
                          "vrp10": np.nan, "vrp20": np.arange(30, dtype=float)})
    s_out = iv_vrp.add_rolling_quantiles(small)
    for c in ("vrp20_p25", "vrp20_p50", "vrp20_p75", "vrp20_pct"):
        assert s_out[c].isna().all()
