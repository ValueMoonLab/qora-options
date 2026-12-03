"""synthetic: ΔIV 网格/差值 null 规则 + build_compare CLI 缺日/缺标的退出码.

测试数据全部写在 pytest tmp_path，不触碰 data/，不发网络请求。
"""
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "viz"))

import build_compare  # noqa: E402
from build_compare import DELTAS  # noqa: E402

DAY = "20261202"
# 2026-12-02 -> 2703 第4个周三 DTE=112, 2706 DTE=203（均在 20..240 内）
EXPIRY_SHORT = "2703"
EXPIRY_LONG = "2706"


def _rows(underlying, expiry, deltas, iv):
    return [{
        "date": pd.Timestamp(DAY),
        "underlying": underlying,
        "cp": "call",
        "expiry": expiry,
        "delta": float(d),
        "iv": float(iv),
    } for d in deltas]


def _synthetic_df():
    """synthetic: A 覆盖 Δ0.30..0.70，B 覆盖 Δ0.20..0.60（部分重叠）。"""
    rows = []
    # A: 两个到期；短到期与 B 有重叠，长到期 B 没有
    rows += _rows("510050", EXPIRY_SHORT, [0.30, 0.70], 0.20)
    rows += _rows("510050", EXPIRY_LONG, [0.30, 0.70], 0.25)
    # B: 仅短到期，[0.20, 0.60]
    rows += _rows("510300", EXPIRY_SHORT, [0.20, 0.60], 0.18)
    return pd.DataFrame(rows)


@pytest.fixture
def synth_parquet(tmp_path):
    path = tmp_path / "etf_option_iv.parquet"
    _synthetic_df().to_parquet(path, index=False)
    return path


def _diff_by_dte(path, day=DAY):
    df = build_compare.load_merged(path)
    rows_a = build_compare.extract_rows(df, day, "510050")
    rows_b = build_compare.extract_rows(df, day, "510300")
    diff = build_compare.diff_iv(rows_a, rows_b)
    return {r["dte"]: r["iv"] for r in diff}


def test_diff_where_both_present(synth_parquet):
    row = _diff_by_dte(synth_parquet)[112]
    i50 = DELTAS.index(0.50)
    # A=20.0%, B=18.0% -> ΔIV=2.0（不是把 null 当 0）
    assert row[i50] == pytest.approx(2.0)


def test_diff_null_when_one_side_missing_edge(synth_parquet):
    row = _diff_by_dte(synth_parquet)[112]
    i65 = DELTAS.index(0.65)  # A 覆盖到 0.70，B 只到 0.60 -> B null
    i25 = DELTAS.index(0.25)  # A 从 0.30 起 -> A null，B 有值
    i10 = DELTAS.index(0.10)  # 双方都 null
    assert row[i65] is None
    assert row[i25] is None
    assert row[i10] is None
    # 明确断言“不是 0”
    assert row[i65] != 0 and row[i25] != 0


def test_diff_null_when_dte_missing_on_one_side(synth_parquet):
    long_row = _diff_by_dte(synth_parquet)[203]  # 只有 A 有 2706，B 没有该 DTE
    assert all(v is None for v in long_row)


def test_grid_interpolation_and_out_of_range_null(synth_parquet):
    df = build_compare.load_merged(synth_parquet)
    rows_a = build_compare.extract_rows(df, DAY, "510050")
    short = [r for r in rows_a if r["dte"] == 112][0]
    # A 在 [0.30,0.70] 内为 20.0；0.10/0.90 超出观测范围 -> null
    assert short["iv"][DELTAS.index(0.50)] == pytest.approx(20.0)
    assert short["iv"][DELTAS.index(0.70)] == pytest.approx(20.0)
    assert short["iv"][DELTAS.index(0.10)] is None
    assert short["iv"][DELTAS.index(0.90)] is None


def test_cli_missing_day_exits_nonzero(synth_parquet, tmp_path):
    out = tmp_path / "compare_missing_day.html"
    r = subprocess.run(
        [sys.executable, str(ROOT / "viz" / "build_compare.py"),
         "--day", "19990101", "--a", "510050", "--b", "510300",
         "--src", str(synth_parquet), "--out", str(out), "--inline-vendor"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode != 0
    assert "无数据" in (r.stdout + r.stderr)
    assert not out.exists()


def test_cli_missing_underlying_exits_nonzero(synth_parquet, tmp_path):
    out = tmp_path / "compare_missing_u.html"
    # 510500 是已知标的，但合成 parquet 里没有它的观测
    r = subprocess.run(
        [sys.executable, str(ROOT / "viz" / "build_compare.py"),
         "--day", DAY, "--a", "510050", "--b", "510500",
         "--src", str(synth_parquet), "--out", str(out), "--inline-vendor"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode != 0
    assert "无有效 call 观测" in (r.stdout + r.stderr)
    assert not out.exists()


def test_cli_happy_path_writes_html(synth_parquet, tmp_path):
    out = tmp_path / "compare_ok.html"
    r = subprocess.run(
        [sys.executable, str(ROOT / "viz" / "build_compare.py"),
         "--day", DAY, "--a", "510050", "--b", "510300",
         "--src", str(synth_parquet), "--out", str(out), "--inline-vendor"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    html = out.read_text(encoding="utf-8")
    assert "__DATA__" not in html
    assert "ΔIV" in html
    assert 'id="chartA"' in html and 'id="chartD"' in html
