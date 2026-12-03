"""synthetic test data only — never write to data/; zero network."""
import pandas as pd

import build_mobile

DAY = "20261203"


def _write_day(data_dir):
    src = data_dir / "etf_option_iv"
    src.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({
        "date": pd.to_datetime([DAY, DAY]),
        "underlying": ["510050", "510050"],
        "iv": [0.300, 0.320],
    }).to_parquet(src / f"iv_{DAY}.parquet", index=False)


def _write_vrp(data_dir):
    pd.DataFrame({
        "date": pd.to_datetime([DAY]),
        "underlying": ["510050"],
        "atm30": [0.300],
        "vrp20": [0.010],
    }).to_parquet(data_dir / "etf_iv_vrp.parquet", index=False)


def _write_vrp_ts(data_dir):
    pd.DataFrame({
        "date": pd.to_datetime([DAY]),
        "underlying": ["510050"],
        "iv30": [0.201],
        "rv5": [0.170], "rv10": [0.170], "rv20": [0.170],
        "vrp5": [0.031], "vrp10": [0.031], "vrp20": [0.031],
        "vrp20_p25": [0.010], "vrp20_p50": [0.020], "vrp20_p75": [0.040],
        "vrp20_pct": [0.73],
    }).to_parquet(data_dir / "vrp_ts.parquet", index=False)


def _write_skew(data_dir):
    pd.DataFrame({
        "date": pd.to_datetime([DAY]),
        "underlying": ["510050"],
        "skew_25d": [0.042],
        "risk_reversal": [-0.042],
        "butterfly": [0.010],
    }).to_parquet(data_dir / "skew_metrics.parquet", index=False)


def _write_by_expiry(data_dir):
    pd.DataFrame({
        "date": pd.to_datetime([DAY, DAY]),
        "underlying": ["510050", "510050"],
        "expiry": ["2612", "2703"],
        "dte": [15, 45],
        "atm_iv": [0.200, 0.253],
    }).to_parquet(data_dir / "etf_iv_skew_by_expiry.parquet", index=False)


def _prepare(tmp_path, monkeypatch, *, vrp_ts=True, skew=True, by_expiry=True):
    data_dir = tmp_path / "data"
    out = data_dir / "dashboard" / "index.html"
    _write_day(data_dir)
    _write_vrp(data_dir)
    if vrp_ts:
        _write_vrp_ts(data_dir)
    if skew:
        _write_skew(data_dir)
    if by_expiry:
        _write_by_expiry(data_dir)

    monkeypatch.setattr(build_mobile, "DATA", data_dir)
    monkeypatch.setattr(build_mobile, "OUT", out)
    monkeypatch.setattr(build_mobile, "LEDGER", data_dir / "ledger.csv")
    monkeypatch.setattr(build_mobile, "JOURNAL", data_dir / "journal.csv")
    monkeypatch.setattr(build_mobile, "TRADES", data_dir / "trades.csv")

    build_mobile.build()
    return out.read_text(encoding="utf-8")


def test_kpi_all_present_shows_values(tmp_path, monkeypatch):
    html = _prepare(tmp_path, monkeypatch)
    assert "今日 KPI" in html
    assert "20.1%" in html      # 卡1 IV30
    assert ">73<" in html       # 卡2 vrp20_pct -> 73
    assert "+3.1" in html       # 卡2 vrp20 旁值
    assert "+4.2" in html       # 卡3 skew_25d
    assert "+5.3" in html       # 卡4 曲面陡度（0.253-0.200）


def test_kpi_all_sources_missing_degrades(tmp_path, monkeypatch):
    html = _prepare(tmp_path, monkeypatch, vrp_ts=False, skew=False, by_expiry=False)
    assert "今日 KPI" in html
    assert html.count("暂无数据") >= 4


def test_kpi_only_skew_missing_others_ok(tmp_path, monkeypatch):
    html = _prepare(tmp_path, monkeypatch, skew=False)
    assert "暂无数据" in html
    assert "+4.2" not in html   # 卡3 降级
    assert "20.1%" in html      # 卡1 正常
    assert ">73<" in html       # 卡2 正常
    assert "+5.3" in html       # 卡4 正常
