"""synthetic test data only — never write to data/."""
import json

import pandas as pd
import pytest

import merge_iv
from conftest import DAYS, UNDERLYINGS, contract_of, IV_JUMP, IV_HIGH, DELTA_BAD, IV_ZERO


def _flag(df, underlying, cp, expiry, strike, day):
    sub = df[(df["underlying"] == underlying) & (df["cp"] == cp)
             & (df["expiry"] == expiry)
             & (df["contract"] == contract_of(underlying, cp, expiry, strike))]
    sub = sub[pd.to_datetime(sub["date"]).dt.strftime("%Y%m%d") == day]
    assert len(sub) == 1, (underlying, cp, expiry, strike, day, len(sub))
    return sub["qc_flag"].iloc[0]


def test_merge_quality_gate(merged):
    df = pd.read_parquet(merged["out"])
    summary = merged["summary"]

    # 总行数 = 干净行数（脏行 2 行在 day3 被隔离）
    assert summary["rows"] == 112
    assert len(df) == 112
    assert summary["checksum_fail"] == 0
    assert summary["dirty_rows"] == 1

    day = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d")
    assert set(day) == set(DAYS)
    assert day.value_counts().to_dict() == {DAYS[0]: 40, DAYS[1]: 32, DAYS[2]: 40}

    # partial 列：第 2 天全 True，其余 False
    by_day = df.assign(_day=day).groupby("_day")["partial"].agg(["all", "any"])
    assert bool(by_day.loc[DAYS[1], "all"]) is True
    assert bool(by_day.loc[DAYS[0], "any"]) is False
    assert bool(by_day.loc[DAYS[2], "any"]) is False
    assert df["partial"].dtype == bool

    # 输出 schema：12 列 + partial + qc_flag，date 为 ms
    assert list(df.columns) == [
        "date", "security_id", "contract", "underlying", "cp", "expiry",
        "strike", "delta", "gamma", "vega", "theta", "iv", "partial", "qc_flag"]
    assert str(df["date"].dtype) == "datetime64[ms]"

    # qc 规则逐条命中
    assert "iv_nonpositive" in _flag(df, *IV_ZERO, day=DAYS[0])
    assert "iv_gt_300pct" in _flag(df, *IV_HIGH, day=DAYS[1])
    assert "delta_out_of_range" in _flag(df, *DELTA_BAD, day=DAYS[1])
    assert "iv_jump" in _flag(df, *IV_JUMP, day=DAYS[1])
    assert "iv_jump" not in _flag(df, *IV_JUMP, day=DAYS[0])
    assert "iv_jump" not in _flag(df, *IV_JUMP, day=DAYS[2])

    # 脏行隔离文件带 reason
    qdir = merged["data_dir"] / "quarantine"
    dirty = pd.read_parquet(qdir / f"iv_{DAYS[2]}.dirty.parquet")
    assert len(dirty) == 1
    assert "reason" in dirty.columns
    reasons = set(";".join(dirty["reason"].astype(str)).split(";"))
    assert "iv_missing" in reasons
    assert not (qdir / f"iv_{DAYS[0]}.dirty.parquet").exists()
    assert not (qdir / f"iv_{DAYS[1]}.dirty.parquet").exists()

    stats = json.loads((merged["data_dir"] / "logs" / "fetch_stats.json").read_text())
    assert stats["quarantined_rows"] == 1
    assert stats["checksum_fail"] == 0


def test_md5_mismatch_is_quarantined(synth, isolate):
    day = DAYS[2]
    path = synth["src"] / f"iv_{day}.parquet"
    path.write_bytes(path.read_bytes() + b"corrupt-tail")

    summary = merge_iv.main(synth["src"], synth["out"], data_dir=synth["data_dir"])
    assert summary["checksum_fail"] == 1
    assert summary["rows"] == 72  # day1 40 + day2 32

    df = pd.read_parquet(synth["out"])
    days = set(pd.to_datetime(df["date"]).dt.strftime("%Y%m%d"))
    assert day not in days
    assert days == {DAYS[0], DAYS[1]}

    qdir = synth["data_dir"] / "quarantine"
    assert (qdir / f"iv_{day}.checksum.parquet").exists()
    reason = (qdir / f"iv_{day}.checksum.reason.txt").read_text(encoding="utf-8")
    assert "md5" in reason and "未合并" in reason
    assert not path.exists()
    assert any("md5" in title for title, _ in isolate)

    stats = json.loads((synth["data_dir"] / "logs" / "fetch_stats.json").read_text())
    assert stats["checksum_fail"] == 1


def test_stats_read_modify_write_preserves_unknown_keys(synth):
    stats_path = synth["data_dir"] / "logs" / "fetch_stats.json"
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps({
        "success": 7, "fail": 1, "empty": 2, "schema_drift": 3,
        "last_run": "keep-me", "unknown_key": {"a": 1},
    }), encoding="utf-8")

    merge_iv.main(synth["src"], synth["out"], data_dir=synth["data_dir"])
    stats = json.loads(stats_path.read_text())
    assert stats["success"] == 7
    assert stats["unknown_key"] == {"a": 1}
    assert stats["last_run"] == "keep-me"
    assert stats["checksum_fail"] == 0
    assert stats["quarantined_rows"] == 1
