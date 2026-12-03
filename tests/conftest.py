"""synthetic test data only — never write to data/.

所有测试数据都在 pytest tmp_path 内生成；不发网络请求、不 import akshare。
"""
import hashlib
import json
import socket
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import alerts  # noqa: E402
import merge_iv  # noqa: E402

UNDERLYINGS = ["510050", "510300", "510500", "588000", "588080"]
DAYS = ["20261201", "20261202", "20261203"]
EXPIRIES = ["2612", "2703"]
STRIKES = [2.50, 3.00]

# 固定特殊行键（underlying, cp, expiry, strike）
IV_ZERO = ("510050", "call", "2612", 2.50)
IV_HIGH = ("510300", "put", "2703", 3.00)
DELTA_BAD = ("510500", "call", "2612", 2.50)
IV_JUMP = ("510050", "put", "2703", 3.00)
IV_NAN = ("588000", "call", "2612", 2.50)


def contract_of(u, cp, expiry, strike):
    letter = "C" if cp == "call" else "P"
    return f"{u}{letter}{expiry}M{int(round(strike * 1000)):05d}"


def _base_rows(day):
    rows = []
    for ui, u in enumerate(UNDERLYINGS):
        for ei, expiry in enumerate(EXPIRIES):
            for cp in ("call", "put"):
                for si, strike in enumerate(STRIKES):
                    rows.append({
                        "date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
                        "security_id": f"{ui}{ei}{si}{0 if cp == 'call' else 1}",
                        "contract": contract_of(u, cp, expiry, strike),
                        "underlying": u,
                        "cp": cp,
                        "expiry": expiry,
                        "strike": strike,
                        "delta": 0.45 + 0.05 * si,
                        "gamma": 0.01,
                        "vega": 0.10,
                        "theta": -0.01,
                        "iv": round(0.20 + 0.01 * ui + 0.02 * ei
                                    + (0.01 if cp == "put" else 0.0), 4),
                    })
    return rows


def _patch(rows, key, **values):
    u, cp, expiry, strike = key
    contract = contract_of(u, cp, expiry, strike)
    for row in rows:
        if row["contract"] == contract:
            row.update(values)
            return row
    raise KeyError(contract)


def _copy_row(rows, key):
    u, cp, expiry, strike = key
    contract = contract_of(u, cp, expiry, strike)
    for row in rows:
        if row["contract"] == contract:
            return dict(row)
    raise KeyError(contract)


def build_day(day):
    """构造单日合成数据（含固定 qc 特殊行）。"""
    rows = _base_rows(day)
    # iv=4.0 在三天保持常量，避免额外跳变；iv=0 仅在首日，prev=0 不触发跳变。
    _patch(rows, IV_HIGH, iv=4.0)
    if day == DAYS[0]:
        _patch(rows, IV_ZERO, iv=0.0)
        _patch(rows, IV_JUMP, iv=0.10)
    else:
        _patch(rows, IV_JUMP, iv=0.30)
    if day == DAYS[1]:
        rows = [r for r in rows if r["underlying"] != "588080"]  # 缺一标的
        _patch(rows, DELTA_BAD, delta=1.5)
    if day == DAYS[2]:
        bad = _copy_row(rows, IV_NAN)                         # 1 行脏数据（不断言标的）
        bad.update({"contract": "588000C2612M09999", "security_id": "dirty-iv-nan",
                    "strike": 9.99, "iv": float("nan")})
        rows.append(bad)
    return rows


def write_day(data_dir, day, rows):
    data_dir = Path(data_dir)
    src = data_dir / "etf_option_iv"
    meta_dir = data_dir / "_meta"
    src.mkdir(parents=True, exist_ok=True)
    meta_dir.mkdir(parents=True, exist_ok=True)
    path = src / f"iv_{day}.parquet"
    pd.DataFrame(rows).to_parquet(path, index=False)
    counts = {u: int(sum(1 for r in rows if r["underlying"] == u)) for u in UNDERLYINGS}
    meta = {
        "date": day,
        "rows": len(rows),
        "underlying_rows": counts,
        "partial": any(n == 0 for n in counts.values()),
        "_checksum": hashlib.md5(path.read_bytes()).hexdigest(),
        "ts": "2026-12-03T00:00:00+08:00",
    }
    (meta_dir / f"{day}.json").write_text(json.dumps(meta), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """禁网 + 禁止写仓库 data/（告警只进 tmp_path）。"""
    monkeypatch.delenv("QORA_ALERT_WEBHOOK", raising=False)

    def _blocked(*_args, **_kwargs):
        raise AssertionError("network access disabled in tests")

    monkeypatch.setattr(socket.socket, "connect", _blocked, raising=False)
    monkeypatch.setattr(alerts, "ALERT_LOG", tmp_path / "alerts.log")
    sent = []
    monkeypatch.setattr(alerts, "send_alert",
                        lambda title, detail="": sent.append((title, detail)) or True)
    return sent


@pytest.fixture
def synth(tmp_path):
    data_dir = tmp_path / "data"
    for day in DAYS:
        write_day(data_dir, day, build_day(day))
    return {
        "data_dir": data_dir,
        "src": data_dir / "etf_option_iv",
        "out": data_dir / "etf_option_iv.parquet",
        "days": DAYS,
    }


@pytest.fixture
def merged(synth):
    summary = merge_iv.main(synth["src"], synth["out"], data_dir=synth["data_dir"])
    return {**synth, "summary": summary}
