"""synthetic-only 测试：viz/build_ivix_compare.py。

不读真实 data/、不发网络请求；全部数据写在 pytest tmp_path。
覆盖：
- 官方窗口外行被丢弃；
- default 缺失日差值留空（不填充）；
- 页面内 KPI 与 reports JSON 优先两种来源；
- 单文件 HTML：vendor 内联、无 http 外链、事件窗口标注；
- 空数据 / 缺 default 的友好报错；
- CLI 端到端写出。
"""
import re
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "viz"))

import build_ivix_compare as biv  # noqa: E402

OFFICIAL_ROWS = [
    ("2015-06-25", 9999.0),   # 窗口前，必须丢弃
    ("2015-06-26", 30.0),     # 窗口首日
    ("2015-07-01", 25.0),
    ("2017-01-03", 20.0),
    ("2018-02-14", 10.0),     # 窗口末日
    ("2018-02-15", 9999.0),   # 窗口后，必须丢弃
]

QIVIX_ROWS = [
    ("20150625", "default", 1.0),    # 窗口前，必须丢弃
    ("20150626", "default", 31.0),
    ("20150701", "default", 26.0),
    # 20170103 default 故意缺失 -> 差值留空
    ("20180214", "default", 11.0),
    ("20150626", "settle", 30.0),
    ("20150701", "settle", 25.0),
    ("20170103", "settle", 20.0),
    ("20180214", "settle", 10.0),
]


def _official(rows=OFFICIAL_ROWS):
    return pd.DataFrame({
        "date": pd.to_datetime([r[0] for r in rows]),
        "open": [r[1] for r in rows],
        "high": [r[1] for r in rows],
        "low": [r[1] for r in rows],
        "close": [r[1] for r in rows],
    })


def _qivix(rows=QIVIX_ROWS):
    return pd.DataFrame({
        "date": [r[0] for r in rows],
        "variant_id": [r[1] for r in rows],
        "price_source": "close",
        "roll_days": 7,
        "rate_mode": "fixed",
        "rate": 0.03,
        "strike_truncation": "two-consecutive",
        "qivix": [r[2] for r in rows],
    })


def _payload(rows_official=OFFICIAL_ROWS, rows_qivix=QIVIX_ROWS, report=None):
    return biv.build_payload(_official(rows_official), _qivix(rows_qivix),
                             report=report)


# ---------------------------------------------------------------- windowing


def test_official_rows_outside_window_are_dropped():
    payload = _payload()
    assert payload["dates"] == ["2015-06-26", "2015-07-01",
                                "2017-01-03", "2018-02-14"]
    assert payload["n_official"] == 4
    assert 9999.0 not in payload["official"]
    assert max(v for v in payload["official"] if v is not None) == 30.0


def test_qivix_rows_outside_window_are_dropped():
    payload = _payload()
    # 2015-06-25 的 default=1.0 不应出现在对齐序列中
    assert 1.0 not in payload["variants"]["default"]


def test_diff_is_null_when_default_missing():
    payload = _payload()
    idx = payload["dates"].index("2017-01-03")
    assert payload["official"][idx] == 20.0
    assert payload["variants"]["default"][idx] is None
    assert payload["diff"][idx] is None
    # 明确断言“不是 0”
    assert payload["diff"][idx] != 0


def test_overlay_order_excludes_default_and_is_expected_order():
    payload = _payload()
    assert "default" not in payload["overlay_order"]
    assert payload["overlay_order"] == ["settle"]


# ---------------------------------------------------------------- metrics


def test_kpis_computed_from_aligned_intersection():
    payload = _payload()
    # 三个同日都有观测：差值均为 +1
    assert payload["kpi_source"] == "computed"
    assert payload["n_aligned"] == 3
    assert payload["kpis"]["n"] == 3
    assert payload["kpis"]["mae"] == pytest.approx(1.0)
    assert payload["kpis"]["rmse"] == pytest.approx(1.0)
    assert payload["kpis"]["mean_diff"] == pytest.approx(1.0)
    assert payload["kpis"]["pearson"] == pytest.approx(1.0)


def test_report_kpis_take_precedence():
    report = {"overall_default_vs_official": {
        "n": 644, "pearson": 0.9893, "mae": 1.84,
        "rmse": 2.46, "mean_diff": -1.69}}
    payload = _payload(report=report)
    assert payload["kpi_source"] == "report"
    assert payload["kpis"] == {"n": 644, "pearson": 0.9893, "mae": 1.84,
                               "rmse": 2.46, "mean_diff": -1.69}


# ---------------------------------------------------------------- render


def test_render_single_file_no_external_refs(tmp_path):
    payload = _payload()
    out = tmp_path / "dashboard" / "ivix_compare.html"
    path, size = biv.render_html(payload, out)
    html = path.read_text(encoding="utf-8")

    assert path == out and size == len(html)
    assert len(html) > 900_000          # ECharts vendor 已内联
    assert "echarts.init" in html
    assert 'src="vendor' not in html
    assert re.findall(r'(?:src|href)\s*=\s*[\'"]\s*https?://', html, re.I) == []
    assert re.findall(r'<(?:script|link)[^>]+https?://', html, re.I) == []


def test_render_has_event_markarea_and_labels(tmp_path):
    payload = _payload()
    path, _ = biv.render_html(payload, tmp_path / "ivix_compare.html")
    html = path.read_text(encoding="utf-8")

    assert "markArea" in html
    for name in ("2015 股灾", "2016 熔断", "2018 急跌"):
        assert name in html
    assert "2015-06-26" in html and "2015-09-30" in html
    assert "2016-01-01" in html and "2016-01-31" in html
    assert "2018-02-01" in html and "2018-02-14" in html


def test_render_has_mobile_and_disclaimer_bits(tmp_path):
    payload = _payload()
    path, _ = biv.render_html(payload, tmp_path / "ivix_compare.html")
    html = path.read_text(encoding="utf-8")

    assert 'name="viewport"' in html
    assert "overflow-x:hidden" in html
    assert "addEventListener('resize'" in html
    assert "官方算法细节未公开，本复现不代表官方口径" in html
    assert "无买一卖一报价" in html
    assert "2015-08-24" in html and "2015-08-25" in html and "2016-01-07" in html
    assert "不填充" in html


# ---------------------------------------------------------------- empty


def test_empty_official_window_raises():
    only_outside = [("2015-06-25", 1.0), ("2018-02-15", 2.0)]
    with pytest.raises(ValueError, match="窗口内无数据"):
        biv.build_payload(_official(only_outside), _qivix())


def test_missing_default_variant_raises():
    rows = [r for r in QIVIX_ROWS if r[1] != "default"]
    with pytest.raises(ValueError, match="default"):
        biv.build_payload(_official(), _qivix(rows))


def test_empty_qivix_raises():
    empty = pd.DataFrame({"date": [], "variant_id": [], "qivix": []})
    with pytest.raises(ValueError, match="default"):
        biv.build_payload(_official(), empty)


# ---------------------------------------------------------------- CLI


def test_cli_writes_output(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    official_path = tmp_path / "official.parquet"
    _official().to_parquet(official_path, index=False)
    _qivix().to_parquet(data_dir / "qivix_ts.parquet", index=False)
    out = data_dir / "dashboard" / "ivix_compare.html"

    rc = biv.main(["--data-dir", str(data_dir),
                   "--official", str(official_path),
                   "--out", str(out)])
    assert rc == 0
    assert out.exists()
    assert "官方 iVIX" in out.read_text(encoding="utf-8")


def test_cli_missing_files_exits(tmp_path):
    with pytest.raises(SystemExit):
        biv.main(["--data-dir", str(tmp_path),
                  "--official", str(tmp_path / "nope.parquet"),
                  "--out", str(tmp_path / "x.html")])
