"""synthetic test data only — never write to data/."""
import json

import pandas as pd

import integrity_report

DAYS = ["20260105", "20260106", "20260108"]
CAL = ["20260105", "20260106", "20260107", "20260108", "20260109"]
IV_SENTINEL = 0.123456789
STRIKE_SENTINEL = 7.777


def _rows(day, n_expiries=1):
    rows = []
    for underlying in ("510050", "510300"):
        for expiry in ("2601", "2603")[:n_expiries]:
            for cp in ("call", "put"):
                rows.append({
                    "date": day,
                    "underlying": underlying,
                    "expiry": expiry,
                    "cp": cp,
                    "strike": STRIKE_SENTINEL,
                    "delta": 0.4,
                    "iv": IV_SENTINEL,
                })
    return rows


def _write_iv(iv_dir, day, rows, drop_iv=False):
    df = pd.DataFrame(rows)
    if drop_iv:
        df = df.drop(columns=["iv"])
    iv_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(iv_dir / f"iv_{day}.parquet", index=False)


def _write_calendar(data_root):
    path = data_root / "calendar" / "trading_days.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"trade_date": pd.Series(CAL, dtype="string")}).to_parquet(
        path, index=False)


def _setup(tmp_path):
    data_root = tmp_path / "data"
    iv_dir = data_root / "etf_option_iv"
    _write_iv(iv_dir, DAYS[0], _rows(DAYS[0]))
    _write_iv(iv_dir, DAYS[1], _rows(DAYS[1]))
    _write_iv(iv_dir, DAYS[2], _rows(DAYS[2], n_expiries=2))
    _write_calendar(data_root)
    return data_root, iv_dir


def test_coverage_gaps_and_no_value_leak(tmp_path):
    data_root, iv_dir = _setup(tmp_path)
    out_dir = data_root / "reports"

    report = integrity_report.main(iv_dir, out_dir, calendar_mode="auto",
                                   data_root=data_root, day_tag="20990101")

    summary = report["summary"]
    assert summary["actual_days"] == 3
    assert summary["expected_days"] == 4
    assert summary["gap_count"] == 1
    assert summary["coverage_pct"] == 75.0
    assert [d for item in report["gaps_by_year"] for d in item["dates"]] == [
        "20260107"]
    assert report["missing_dimensions"] == []

    md_text = (out_dir / "integrity_20990101.md").read_text(encoding="utf-8")
    json_text = (out_dir / "integrity_20990101.json").read_text(encoding="utf-8")
    for text in (md_text, json_text):
        assert str(IV_SENTINEL) not in text
        assert str(STRIKE_SENTINEL) not in text
        assert "510050C" not in text
    assert '"strike"' not in json_text


def test_missing_iv_dimension_is_reported_not_fatal(tmp_path):
    data_root, iv_dir = _setup(tmp_path)
    _write_iv(iv_dir, "20260109", _rows("20260109"), drop_iv=True)
    out_dir = data_root / "reports"

    report = integrity_report.main(iv_dir, out_dir, calendar_mode="auto",
                                   data_root=data_root, day_tag="20990102")

    assert "iv" in report["missing_dimensions"]
    assert report["missing_dimension_files"]["iv"] == 1
    md_text = (out_dir / "integrity_20990102.md").read_text(encoding="utf-8")
    assert "该维度缺失，跳过" in md_text
    assert json.loads((out_dir / "integrity_20990102.json").read_text(
        encoding="utf-8"))["summary"]["actual_days"] == 4
