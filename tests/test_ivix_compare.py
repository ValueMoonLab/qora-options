"""synthetic-only 测试：不读真实 data/，不发网络请求。

覆盖 ``scripts/ivix_compare.py`` 的核心口径：

- Pearson / MAE / RMSE / 均值差的手算对照；
- 官方窗口过滤（窗口外行必须被丢弃）；
- 事件分段端点包含关系；
- 换月事件日 ±3 交易日窗口归类；
- 变体敏感性表（vs default 与 vs 官方）；
- 报告 JSON / markdown 输出。
"""
import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

import ivix_compare as ivc


# ---------------------------------------------------------------- helpers


def _series(dates, values):
    index = pd.to_datetime(list(dates)).normalize()
    return pd.Series(list(values), index=index, dtype="float64")


def _write_official(path, rows):
    """rows: list[(date_str, close)] -> 带 OHLC 列的官方表。"""
    df = pd.DataFrame({
        "date": pd.to_datetime([r[0] for r in rows]),
        "open": [r[1] for r in rows],
        "high": [r[1] for r in rows],
        "low": [r[1] for r in rows],
        "close": [r[1] for r in rows],
    })
    df.to_parquet(path, index=False)
    return path


def _write_qivix(path, rows):
    """rows: list[(date_yyyymmdd, variant_id, qivix)]。"""
    df = pd.DataFrame({
        "date": [r[0] for r in rows],
        "variant_id": [r[1] for r in rows],
        "price_source": "close",
        "roll_days": 7,
        "rate_mode": "fixed",
        "rate": 0.03,
        "strike_truncation": "two-consecutive",
        "qivix": [r[2] for r in rows],
    })
    df.to_parquet(path, index=False)
    return path


def _write_basic(path, delist_dates):
    df = pd.DataFrame({
        "ts_code": [f"c{i}" for i in range(len(delist_dates))],
        "delist_date": delist_dates,
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


# ---------------------------------------------------------------- metrics


def test_metrics_matches_manual():
    dates = ["2015-07-01", "2015-07-02", "2015-07-03"]
    off = _series(dates, [10.0, 20.0, 30.0])
    rep = _series(dates, [12.0, 18.0, 33.0])

    m = ivc.metrics(rep, off)

    assert m["n"] == 3
    assert m["mae"] == pytest.approx(7.0 / 3.0)
    assert m["rmse"] == pytest.approx(math.sqrt(17.0 / 3.0))
    assert m["mean_diff"] == pytest.approx(1.0)
    assert m["pearson"] == pytest.approx(210.0 / math.sqrt(234.0 * 200.0))


def test_metrics_aligns_on_date_intersection():
    rep = _series(["2015-07-01", "2015-07-02", "2015-07-03", "2015-07-06"],
                  [1.0, 2.0, 3.0, 4.0])
    off = _series(["2015-07-02", "2015-07-03", "2015-07-06", "2015-07-07"],
                  [2.0, 3.0, 4.0, 5.0])
    m = ivc.metrics(rep, off)
    assert m["n"] == 3
    assert m["mae"] == pytest.approx(0.0)


def test_metrics_single_sample_has_no_pearson():
    m = ivc.metrics(_series(["2015-07-01"], [5.0]),
                    _series(["2015-07-01"], [4.0]))
    assert m["n"] == 1
    assert m["pearson"] is None
    assert m["mae"] == pytest.approx(1.0)


def test_diff_metrics_matches_manual():
    dates = ["2015-07-01", "2015-07-02", "2015-07-03"]
    base = _series(dates, [12.0, 18.0, 33.0])
    variant = _series(dates, [10.0, 20.0, 32.0])
    d = ivc.diff_metrics(variant, base)
    # 差异: [-2, 2, -1]
    assert d["n"] == 3
    assert d["mae"] == pytest.approx(5.0 / 3.0)
    assert d["rmse"] == pytest.approx(math.sqrt(9.0 / 3.0))
    assert d["mean_diff"] == pytest.approx(-1.0 / 3.0)
    assert d["max_abs_diff"] == pytest.approx(2.0)


# ---------------------------------------------------------------- windowing


def test_official_window_filter_drops_outside_rows(tmp_path):
    path = _write_official(tmp_path / "official.parquet", [
        ("2015-06-25", 9999.0),   # 窗口前，必须丢弃
        ("2015-06-26", 30.0),     # 窗口首日
        ("2017-01-03", 20.0),
        ("2018-02-14", 10.0),     # 窗口末日
        ("2018-02-15", 9999.0),   # 窗口后，必须丢弃
    ])
    df = ivc.load_official(path)
    got = {d.strftime("%Y-%m-%d") for d in df["date"]}
    assert got == {"2015-06-26", "2017-01-03", "2018-02-14"}
    assert len(df) == 3
    assert df["close"].max() == pytest.approx(30.0)


def test_build_report_ignores_out_of_window_rows(tmp_path):
    official = _write_official(tmp_path / "official.parquet", [
        ("2015-06-25", 9999.0),
        ("2015-07-01", 10.0),
        ("2015-07-02", 20.0),
        ("2015-07-03", 30.0),
        ("2018-02-15", 9999.0),
    ])
    qivix = _write_qivix(tmp_path / "qivix.parquet", [
        ("20150701", "default", 10.0),
        ("20150702", "default", 20.0),
        ("20150703", "default", 30.0),
    ])
    off_df = ivc.load_official(official)
    qivix_df = ivc.load_qivix(qivix)
    report = ivc.build_report(off_df, qivix_df, roll_days=[])
    overall = report["overall_default_vs_official"]
    assert overall["n"] == 3
    assert overall["mae"] == pytest.approx(0.0)
    assert overall["mean_diff"] == pytest.approx(0.0)


# ---------------------------------------------------------------- segments


def test_segment_bounds_are_inclusive():
    assert ivc.SEGMENTS[0] == ("crash2015", date(2015, 6, 26), date(2015, 9, 30))
    assert ivc.SEGMENTS[1] == ("fuse201601", date(2016, 1, 1), date(2016, 1, 31))
    assert ivc.SEGMENTS[2] == ("lowvol2016_2017",
                               date(2016, 2, 1), date(2017, 12, 31))
    assert ivc.SEGMENTS[3] == ("plunge201802",
                               date(2018, 2, 1), date(2018, 2, 14))

    series = _series(
        ["2015-06-25", "2015-06-26", "2015-09-30", "2015-10-01",
         "2015-12-31", "2016-01-01", "2016-01-31", "2016-02-01",
         "2017-12-31", "2018-01-01", "2018-01-31", "2018-02-01",
         "2018-02-14", "2018-02-15"],
        range(14),
    )

    crash = ivc.slice_window(series, date(2015, 6, 26), date(2015, 9, 30))
    assert [d.strftime("%Y-%m-%d") for d in crash.index] == [
        "2015-06-26", "2015-09-30"]

    fuse = ivc.slice_window(series, date(2016, 1, 1), date(2016, 1, 31))
    assert [d.strftime("%Y-%m-%d") for d in fuse.index] == [
        "2016-01-01", "2016-01-31"]

    lowvol = ivc.slice_window(series, date(2016, 2, 1), date(2017, 12, 31))
    assert [d.strftime("%Y-%m-%d") for d in lowvol.index] == [
        "2016-02-01", "2017-12-31"]

    plunge = ivc.slice_window(series, date(2018, 2, 1), date(2018, 2, 14))
    assert [d.strftime("%Y-%m-%d") for d in plunge.index] == [
        "2018-02-01", "2018-02-14"]


def test_report_segment_sample_counts(tmp_path):
    dates = ["2015-06-26", "2015-09-30", "2015-10-01",
             "2016-01-01", "2016-01-31", "2016-02-01",
             "2017-12-31", "2018-02-01", "2018-02-14"]
    official = _write_official(
        tmp_path / "official.parquet", [(d, 10.0) for d in dates])
    qivix = _write_qivix(
        tmp_path / "qivix.parquet",
        [(d.replace("-", ""), "default", 10.0) for d in dates])
    report = ivc.build_report(
        ivc.load_official(official), ivc.load_qivix(qivix), roll_days=[])
    seg = report["segments"]
    assert seg["crash2015"]["n"] == 2          # 06-26, 09-30
    assert seg["fuse201601"]["n"] == 2         # 01-01, 01-31
    assert seg["lowvol2016_2017"]["n"] == 2    # 02-01, 12-31
    assert seg["plunge201802"]["n"] == 2       # 02-01, 02-14


# ---------------------------------------------------------------- roll window


def test_roll_window_centered_plus_minus_three():
    trading = list(pd.bdate_range("2016-01-04", periods=11))
    window = ivc.roll_window_dates([trading[5]], trading, k=3)
    assert window == set(trading[2:9])
    assert len(window) == 7


def test_roll_window_clamps_at_edges():
    trading = list(pd.bdate_range("2016-01-04", periods=11))
    window = ivc.roll_window_dates([trading[1]], trading, k=3)
    assert window == set(trading[0:5])


def test_roll_window_uses_nearest_trading_day_for_weekend():
    trading = list(pd.bdate_range("2016-01-04", periods=11))
    saturday = trading[4] + pd.Timedelta(days=1)  # Friday + 1
    window = ivc.roll_window_dates([saturday], trading, k=3)
    # 最近交易日为周五 (index 4)，窗口 trading[1:8]
    assert window == set(trading[1:8])


def test_roll_attribution_splits_dates():
    trading = list(pd.bdate_range("2016-01-04", periods=11))
    roll_day = trading[5]
    roll_window = set(ivc.roll_window_dates([roll_day], trading, k=3))
    off = _series([d.strftime("%Y-%m-%d") for d in trading], [10.0] * 11)
    rep_values = [15.0 if d in roll_window else 10.0 for d in trading]
    rep = _series([d.strftime("%Y-%m-%d") for d in trading], rep_values)

    attr = ivc.roll_attribution(rep, off, [roll_day], trading, k=3)
    assert attr["n_roll_days"] == 7
    assert attr["n_other_days"] == 4
    assert attr["roll_mean_abs_dev"] == pytest.approx(5.0)
    assert attr["other_mean_abs_dev"] == pytest.approx(0.0)
    assert attr["diff"] == pytest.approx(5.0)


def test_load_roll_days_filters_window(tmp_path):
    path = _write_basic(tmp_path / "opt_daily" / "basic.parquet",
                        ["20140101", "20160120", "20160224", "20190101"])
    got = ivc.load_roll_days(path)
    assert [d.strftime("%Y%m%d") for d in got] == ["20160120", "20160224"]


# ---------------------------------------------------------------- sensitivity


def test_variant_sensitivity_table(tmp_path):
    dates = ["2015-07-01", "2015-07-02", "2015-07-03"]
    official = _write_official(
        tmp_path / "official.parquet",
        [(d, v) for d, v in zip(dates, [10.0, 20.0, 30.0])])
    qivix = _write_qivix(tmp_path / "qivix.parquet", [
        ("20150701", "default", 12.0),
        ("20150702", "default", 18.0),
        ("20150703", "default", 33.0),
        ("20150701", "settle", 10.0),
        ("20150702", "settle", 20.0),
        ("20150703", "settle", 32.0),
    ])
    sens, closest = ivc.compute_sensitivity(
        ivc.load_official(official), ivc.load_qivix(qivix))

    settle = sens["settle"]
    assert settle["vs_default"]["n"] == 3
    assert settle["vs_default"]["mae"] == pytest.approx(5.0 / 3.0)
    assert settle["vs_default"]["rmse"] == pytest.approx(math.sqrt(9.0 / 3.0))
    assert settle["vs_default"]["mean_diff"] == pytest.approx(-1.0 / 3.0)
    assert settle["vs_default"]["max_abs_diff"] == pytest.approx(2.0)

    assert settle["vs_official"]["n"] == 3
    assert settle["vs_official"]["mae"] == pytest.approx(2.0 / 3.0)
    assert settle["vs_official"]["rmse"] == pytest.approx(math.sqrt(4.0 / 3.0))
    assert settle["vs_official"]["mean_diff"] == pytest.approx(2.0 / 3.0)

    # default 不与自己比较
    assert sens["default"]["vs_default"] is None
    # settle 比 default 更接近官方（MAE 2/3 < 7/3）
    assert closest["by_mae"] == "settle"


# ---------------------------------------------------------------- outputs


def test_write_outputs_json_and_markdown(tmp_path):
    dates = ["2015-07-01", "2015-07-02", "2015-07-03"]
    official = _write_official(
        tmp_path / "official.parquet",
        [(d, v) for d, v in zip(dates, [10.0, 20.0, 30.0])])
    qivix = _write_qivix(tmp_path / "qivix.parquet", [
        ("20150701", "default", 11.0),
        ("20150702", "default", 19.0),
        ("20150703", "default", 31.0),
        ("20150701", "settle", 12.0),
        ("20150702", "settle", 18.0),
        ("20150703", "settle", 32.0),
    ])
    report = ivc.build_report(
        ivc.load_official(official), ivc.load_qivix(qivix), roll_days=[])
    json_path, md_path = ivc.write_outputs(report, tmp_path / "reports")

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["overall_default_vs_official"]["n"] == 3
    assert "segments" in payload and "crash2015" in payload["segments"]
    assert "variant_sensitivity" in payload
    assert payload["meta"]["official_rows_in_window"] == 3

    text = md_path.read_text(encoding="utf-8")
    assert "差异" in text
    assert "敏感性" in text
    assert "2015-06-26" in text          # 首日跳过说明
    assert "错误" not in text
    assert "不可靠" not in text
