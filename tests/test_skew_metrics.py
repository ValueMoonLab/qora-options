"""synthetic test data only — never write to data/; zero network."""
import numpy as np
import pandas as pd

import iv_skew
import skew_metrics

DAY = "20261201"
U = "510050"
DELTAS = [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50, 0.60, 0.75, 0.90]


def _chain(day, expiry, deltas=DELTAS, put_offset=0.04, u=U):
    """call IV 只依赖 |delta|；put 在同样曲线上整体加 put_offset。"""
    rows = []
    for d in deltas:
        iv = 0.20 + 0.10 * (0.5 - d)
        rows.append({"date": pd.Timestamp(day), "underlying": u, "expiry": expiry,
                     "cp": "call", "strike": 3.0, "delta": d, "iv": iv})
        rows.append({"date": pd.Timestamp(day), "underlying": u, "expiry": expiry,
                     "cp": "put", "strike": 3.0, "delta": -d, "iv": iv + put_offset})
    return rows


def _write_merged(tmp_path, rows):
    src = tmp_path / "etf_option_iv.parquet"
    pd.DataFrame(rows).to_parquet(src, index=False)
    return src, tmp_path / "skew_metrics.parquet"


def _run(tmp_path, rows, **kwargs):
    src, out = _write_merged(tmp_path, rows)
    summary = skew_metrics.main(src, out, **kwargs)
    return summary, pd.read_parquet(out)


def test_single_expiry_values_and_sign(tmp_path):
    _, out = _run(tmp_path, _chain(DAY, "2612", put_offset=0.04))
    assert list(out.columns) == skew_metrics.OUT_COLS
    assert len(out) == 1
    row = out.iloc[0]

    c25, p25 = 0.225, 0.265
    atm = (0.20 + 0.24) / 2
    assert np.isclose(row["risk_reversal"], c25 - p25)
    assert np.isclose(row["skew_25d"], p25 - c25)
    assert np.isclose(row["skew_25d"], -row["risk_reversal"])
    assert np.isclose(row["butterfly"], (c25 + p25) / 2 - atm)


def test_30d_interpolation_across_expiries(tmp_path):
    rows = _chain(DAY, "2612", put_offset=0.04) + _chain(DAY, "2701", put_offset=0.09)
    _, out = _run(tmp_path, rows)

    dte1 = (iv_skew.expiry_date("2612") - pd.Timestamp(DAY)).days
    dte2 = (iv_skew.expiry_date("2701") - pd.Timestamp(DAY)).days
    expected_rr = float(np.interp(30.0, [dte1, dte2], [-0.04, -0.09]))
    row = out.iloc[0]
    assert np.isclose(row["risk_reversal"], expected_rr)
    assert np.isclose(row["skew_25d"], -expected_rr)
    assert np.isclose(row["butterfly"], 0.025)


def test_missing_25d_coverage_yields_nan(tmp_path):
    rows = _chain(DAY, "2612", deltas=[0.50, 0.60, 0.80], put_offset=0.04)
    _, out = _run(tmp_path, rows)
    assert len(out) == 1
    assert out[["skew_25d", "risk_reversal", "butterfly"]].isna().all().all()


def test_days_limits_to_latest_dates(tmp_path):
    rows = (_chain("20261130", "2612") + _chain("20261201", "2612"))
    summary, out = _run(tmp_path, rows, days=1)
    assert summary["days"] == 1
    assert set(out["date"]) == {pd.Timestamp("2026-12-01")}
