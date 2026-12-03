"""synthetic test data only — never write to data/; zero network."""
import numpy as np
import pandas as pd
import pytest

import etf_daily
import moneyness
import iv_skew

DAY = "20261201"
F = 3.0


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """任何测试都不得真正联网：把 akshare 拉取替换成抛错，走缓存降级路径。"""
    def boom(*_args, **_kwargs):
        raise RuntimeError("offline in tests")

    monkeypatch.setattr(etf_daily, "_fetch_em", boom)


def _rows(underlying, expiry, moneyness_obs, iv_obs, cp="call", day=DAY):
    return [{"date": day, "underlying": underlying, "expiry": expiry, "cp": cp,
             "strike": float(F * np.exp(m)), "delta": 0.5, "iv": float(v)}
            for m, v in zip(moneyness_obs, iv_obs)]


def _write_day(src_dir, day, rows):
    src_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(src_dir / f"iv_{day}.parquet", index=False)


def _write_etf_cache(data_dir, symbol, dates, closes):
    cache = data_dir / "etf_daily"
    cache.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": pd.to_datetime(dates), "close": closes}).to_parquet(
        cache / f"{symbol}.parquet", index=False)


def test_interpolates_inside_coverage_and_nan_outside(tmp_path):
    data_dir = tmp_path / "data"
    src = data_dir / "etf_option_iv"
    obs = np.array([-0.10, -0.05, 0.0, 0.05, 0.10])
    iv = 0.20 - 0.4 * obs  # 对 moneyness 线性，插值应精确复现
    _write_day(src, DAY, _rows("510050", "2612", obs, iv))
    _write_etf_cache(data_dir, "510050", [DAY], [F])

    summary = moneyness.main(src, data_dir / "out.parquet", data_dir=data_dir)
    out = pd.read_parquet(data_dir / "out.parquet")

    assert summary["missing_price"] == 0
    assert len(out) == len(moneyness.GRID) == 13
    g = out.set_index("moneyness").sort_index()
    inside = (g.index >= obs.min() - 1e-12) & (g.index <= obs.max() + 1e-12)
    assert np.allclose(g.loc[inside, "iv"], 0.20 - 0.4 * g.index[inside])
    assert g.loc[~inside, "iv"].isna().all()
    assert (g["dte"] == (iv_skew.expiry_date("2612") - pd.Timestamp(DAY)).days).all()
    assert list(out.columns) == moneyness.OUT_COLS


def test_missing_price_skips_whole_underlying_group(tmp_path):
    data_dir = tmp_path / "data"
    src = data_dir / "etf_option_iv"
    obs = np.array([-0.05, 0.0, 0.05])
    rows = (_rows("510050", "2612", obs, [0.2, 0.21, 0.22])
            + _rows("510300", "2612", obs, [0.3, 0.31, 0.32]))
    _write_day(src, DAY, rows)
    _write_etf_cache(data_dir, "510050", [DAY], [F])  # 510300 故意无缓存/无网络

    summary = moneyness.main(src, data_dir / "out.parquet", data_dir=data_dir)
    out = pd.read_parquet(data_dir / "out.parquet")

    assert set(out["underlying"]) == {"510050"}
    assert summary["missing_price"] == 1
    # 510300 一行都没有（不是用行权价中位数等替代 F 造出来的）
    assert (out["underlying"] == "510300").sum() == 0


def test_group_with_single_observation_is_skipped(tmp_path):
    data_dir = tmp_path / "data"
    src = data_dir / "etf_option_iv"
    obs = np.array([-0.05, 0.0, 0.05])
    rows = _rows("510050", "2612", obs, [0.2, 0.21, 0.22])
    rows += _rows("510050", "2701", [0.0], [0.25])  # 仅 1 个观测点
    _write_day(src, DAY, rows)
    _write_etf_cache(data_dir, "510050", [DAY], [F])

    summary = moneyness.main(src, data_dir / "out.parquet", data_dir=data_dir)
    out = pd.read_parquet(data_dir / "out.parquet")
    assert set(out["expiry"]) == {"2612"}
    assert summary["groups_lt2"] == 1


def test_all_prices_missing_writes_typed_empty_table(tmp_path):
    data_dir = tmp_path / "data"
    src = data_dir / "etf_option_iv"
    obs = np.array([-0.05, 0.0, 0.05])
    _write_day(src, DAY, _rows("510050", "2612", obs, [0.2, 0.21, 0.22]))

    summary = moneyness.main(src, data_dir / "out.parquet", data_dir=data_dir)
    out = pd.read_parquet(data_dir / "out.parquet")
    assert out.empty
    assert list(out.columns) == moneyness.OUT_COLS
    assert summary["missing_price"] == 1


def test_days_takes_most_recent_files(tmp_path):
    data_dir = tmp_path / "data"
    src = data_dir / "etf_option_iv"
    obs = np.array([-0.05, 0.0, 0.05])
    _write_day(src, "20261130", _rows("510050", "2612", obs, [0.20, 0.20, 0.20],
                                      day="20261130"))
    _write_day(src, "20261201", _rows("510050", "2612", obs, [0.25, 0.25, 0.25]))
    _write_etf_cache(data_dir, "510050", ["20261130", "20261201"], [F, F])

    moneyness.main(src, data_dir / "out.parquet", days=1, data_dir=data_dir)
    out = pd.read_parquet(data_dir / "out.parquet")
    assert set(out["date"]) == {pd.Timestamp("2026-12-01")}
    assert np.allclose(out["iv"].dropna(), 0.25)


def test_etf_daily_no_cache_offline_returns_empty(tmp_path):
    df = etf_daily.get_etf_daily("510050", data_dir=tmp_path)
    assert df.empty
    assert list(df.columns) == ["date", "close"]
    assert not (tmp_path / "etf_daily" / "510050.parquet").exists()


def test_etf_daily_incremental_merge_and_cache_write(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_etf_cache(data_dir, "510050", ["2026-12-01"], [3.0])
    calls = []
    monkeypatch.setattr(etf_daily, "_today", lambda: pd.Timestamp("2026-12-03"))

    def fake_fetch(symbol, start_date, end_date):
        calls.append((symbol, start_date, end_date))
        return etf_daily._normalize(pd.DataFrame({
            "date": ["2026-12-02", "2026-12-03"],
            "close": [3.1, 3.2]}))

    monkeypatch.setattr(etf_daily, "_fetch_em", fake_fetch)
    df = etf_daily.get_etf_daily("510050", data_dir=data_dir)

    assert calls and calls[0][1] == "20261202"  # 只拉缓存最后日期之后
    assert list(df["date"].dt.strftime("%Y-%m-%d")) == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert np.allclose(df["close"], [3.0, 3.1, 3.2])
    cached = pd.read_parquet(data_dir / "etf_daily" / "510050.parquet")
    assert len(cached) == 3
    s = etf_daily.closes_by_date("510050", data_dir=data_dir)
    assert s.loc[pd.Timestamp("2026-12-03")] == 3.2
