"""synthetic test data only — never write to data/; zero network."""
import numpy as np
import pandas as pd

import signals

U = "510050"
BE_COLS = ["date", "underlying", "expiry", "dte", "atm_iv"]


def _vt(dates, iv30, vrp20_pct=None, vrp20=None, u=U):
    n = len(dates)
    return pd.DataFrame({
        "date": pd.to_datetime(dates),
        "underlying": u,
        "iv30": np.asarray(iv30, float),
        "vrp20": np.full(n, np.nan) if vrp20 is None else np.asarray(vrp20, float),
        "vrp20_pct": (np.full(n, np.nan) if vrp20_pct is None
                      else np.asarray(vrp20_pct, float)),
    })


def _be_day(day, near_iv, far_iv, u=U):
    return [
        {"date": pd.Timestamp(day), "underlying": u, "expiry": "2612",
         "dte": 10, "atm_iv": near_iv},
        {"date": pd.Timestamp(day), "underlying": u, "expiry": "2703",
         "dte": 40, "atm_iv": far_iv},
    ]


def _empty_be():
    return pd.DataFrame(columns=BE_COLS)


def test_sell_crowding_triggers_when_iv_high_and_vrp_pct_low():
    dates = pd.bdate_range("2026-01-01", periods=61)
    iv = np.array([0.20] * 60 + [0.40])          # 末日为历史最高 -> iv30_pct = 1.0
    vpct = np.array([np.nan] * 60 + [0.10])      # 末日 vrp20_pct < 0.2
    vt = _vt(dates, iv, vrp20_pct=vpct, vrp20=np.array([np.nan] * 60 + [0.05]))

    new = signals.build_signals(vt, _empty_be())
    sell = new[new["signal"] == signals.SIG_SELL]
    assert len(sell) == 1
    row = sell.iloc[0]
    assert row["date"] == dates[-1].strftime("%Y-%m-%d")
    assert np.isclose(row["iv30_pct"], 1.0)
    assert np.isclose(row["vrp20_pct"], 0.10)
    assert np.isclose(row["iv30"], 0.40)
    assert pd.isna(row["slope_today"])


def test_sell_crowding_iv_pct_equal_threshold_does_not_trigger():
    # 65 个样本，末日 <= 占比恰为 52/65 = 0.8，等于阈值 -> 不触发
    dates = pd.bdate_range("2026-01-01", periods=65)
    iv = np.array([0.10] * 51 + [0.30] * 13 + [0.20])
    vpct = np.array([np.nan] * 64 + [0.0])       # vrp20_pct 满足 < 0.2
    vt = _vt(dates, iv, vrp20_pct=vpct)

    new = signals.build_signals(vt, _empty_be())
    # 校验构造确实得到 0.8 分位
    pct = signals.compute_iv_pct(vt)["iv30_pct"].iloc[-1]
    assert np.isclose(pct, 0.8)
    assert (new["date"] == dates[-1].strftime("%Y-%m-%d")).sum() == 0


def test_sell_crowding_vrp_pct_equal_threshold_does_not_trigger():
    dates = pd.bdate_range("2026-01-01", periods=61)
    iv = np.array([0.20] * 60 + [0.40])          # iv30_pct = 1.0 > 0.8
    vpct = np.array([np.nan] * 60 + [0.20])      # vrp20_pct == 0.2，不满足严格 <
    vt = _vt(dates, iv, vrp20_pct=vpct)

    new = signals.build_signals(vt, _empty_be())
    assert (new["date"] == dates[-1].strftime("%Y-%m-%d")).sum() == 0


def test_event_shock_contango_to_backwardation_triggers():
    d = ["2026-12-01", "2026-12-02", "2026-12-03"]
    be = pd.DataFrame(
        _be_day(d[0], 0.20, 0.25) +    # Contango
        _be_day(d[1], 0.20, 0.25) +    # Contango
        _be_day(d[2], 0.25, 0.20),     # Backwardation
        columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2, 0.2], vrp20_pct=[0.9, 0.9, 0.9], vrp20=[0, 0, 0])

    new = signals.build_signals(vt, be)
    ev = new[new["signal"] == signals.SIG_EVENT]
    assert len(ev) == 1
    row = ev.iloc[0]
    assert row["date"] == "2026-12-03"
    assert np.isclose(row["slope_prev"], 0.05)
    assert np.isclose(row["slope_today"], -0.05)
    assert pd.isna(row["iv30"]) and pd.isna(row["vrp20_pct"])


def test_event_shock_backwardation_to_contango_does_not_trigger():
    d = ["2026-12-01", "2026-12-02", "2026-12-03"]
    be = pd.DataFrame(
        _be_day(d[0], 0.25, 0.20) +    # Back
        _be_day(d[1], 0.25, 0.20) +    # Back
        _be_day(d[2], 0.20, 0.25),     # Contango
        columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2, 0.2], vrp20_pct=[0.9, 0.9, 0.9])
    new = signals.build_signals(vt, be)
    assert (new["signal"] == signals.SIG_EVENT).sum() == 0


def test_event_shock_previous_day_missing_does_not_trigger():
    d = ["2026-12-01", "2026-12-02", "2026-12-03"]
    # d1 在 vrp_ts 中存在（交易日），但期限结构缺失 -> slope 缺失 -> 不触发
    be = pd.DataFrame(
        _be_day(d[0], 0.20, 0.25) + _be_day(d[2], 0.25, 0.20),
        columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2, 0.2], vrp20_pct=[0.9, 0.9, 0.9])
    new = signals.build_signals(vt, be)
    assert (new["signal"] == signals.SIG_EVENT).sum() == 0


def test_event_shock_neutral_previous_does_not_trigger():
    d = ["2026-12-01", "2026-12-02"]
    be = pd.DataFrame(
        _be_day(d[0], 0.20, 0.20) +    # slope 0 -> 中性
        _be_day(d[1], 0.25, 0.20),     # Back
        columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2], vrp20_pct=[0.9, 0.9])
    new = signals.build_signals(vt, be)
    assert (new["signal"] == signals.SIG_EVENT).sum() == 0


def test_event_shock_requires_two_expiries():
    d = ["2026-12-01", "2026-12-02"]
    one_expiry = [
        {"date": pd.Timestamp(d[0]), "underlying": U, "expiry": "2612",
         "dte": 10, "atm_iv": 0.20},
        {"date": pd.Timestamp(d[1]), "underlying": U, "expiry": "2612",
         "dte": 10, "atm_iv": 0.25},
        {"date": pd.Timestamp(d[1]), "underlying": U, "expiry": "2703",
         "dte": 40, "atm_iv": 0.20},
    ]
    be = pd.DataFrame(one_expiry, columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2], vrp20_pct=[0.9, 0.9])
    new = signals.build_signals(vt, be)
    # d0 仅 1 个期限 -> slope 缺失，不构成前一交易日 Contango
    assert (new["signal"] == signals.SIG_EVENT).sum() == 0


def test_signals_csv_dedup_idempotent(tmp_path):
    d = ["2026-12-01", "2026-12-02", "2026-12-03"]
    be = pd.DataFrame(
        _be_day(d[0], 0.20, 0.25) + _be_day(d[1], 0.20, 0.25)
        + _be_day(d[2], 0.25, 0.20), columns=BE_COLS)
    vt = _vt(d, [0.2, 0.2, 0.2], vrp20_pct=[0.9, 0.9, 0.9], vrp20=[0, 0, 0])
    vt.to_parquet(tmp_path / "vrp_ts.parquet", index=False)
    be.to_parquet(tmp_path / "etf_iv_skew_by_expiry.parquet", index=False)
    out = tmp_path / "signals.csv"

    first = signals.main(data_dir=tmp_path, out=out)
    second = signals.main(data_dir=tmp_path, out=out)
    assert len(first) == len(second) == 1

    df = pd.read_csv(out)
    assert list(df.columns) == signals.SIGNAL_COLS
    assert df.duplicated(subset=["date", "underlying", "signal"]).sum() == 0
    assert len(df) == 1
    assert df.iloc[0]["signal"] == signals.SIG_EVENT
