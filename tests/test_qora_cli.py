"""synthetic：qora CLI 路由测试，不执行任何采集/计算，不发网络请求。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import qora  # noqa: E402


class Recorder:
    """替代 subprocess.run：记录 cmd/cwd/env，并按脚本名返回合成 exit code。"""

    def __init__(self, codes=None):
        self.calls = []
        self.codes = codes or {}

    def __call__(self, cmd, cwd=None, env=None):
        self.calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        name = Path(cmd[1]).name
        return SimpleNamespace(returncode=self.codes.get(name, 0))

    def names(self):
        return [Path(c["cmd"][1]).name for c in self.calls]


@pytest.fixture
def rec(monkeypatch):
    r = Recorder()
    monkeypatch.setattr(qora.subprocess, "run", r)
    return r


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    monkeypatch.setenv("QORA_DATA_DIR", str(d))
    monkeypatch.delenv("PYTHON", raising=False)
    return d


def test_fetch_defaults_to_today(rec, data_dir, monkeypatch):
    monkeypatch.setattr(qora, "_today", lambda: "20261203")
    assert qora.main(["fetch"]) == 0
    call = rec.calls[0]
    assert Path(call["cmd"][1]).name == "etf_iv_fetch.py"
    assert call["cmd"][2:] == ["20261203", "20261203"]
    assert call["env"]["QORA_DATA_DIR"] == str(data_dir)
    assert call["cwd"] == str(ROOT)


def test_fetch_explicit_range_and_single_start(rec, data_dir):
    assert qora.main(["fetch", "20250101", "20250131"]) == 0
    assert qora.main(["fetch", "20250201"]) == 0
    assert rec.calls[0]["cmd"][2:] == ["20250101", "20250131"]
    assert rec.calls[1]["cmd"][2:] == ["20250201", "20250201"]


def test_merge_and_report_route(rec, data_dir):
    assert qora.main(["merge"]) == 0
    assert qora.main(["report", "--calendar", "none"]) == 0
    assert rec.names() == ["merge_iv.py", "integrity_report.py"]
    assert rec.calls[1]["cmd"][2:] == ["--calendar", "none"]


def test_surface_days_and_unknown_args_passthrough(rec, data_dir):
    assert qora.main(["surface", "--days", "30", "--inline-vendor"]) == 0
    cmd = rec.calls[0]["cmd"]
    assert Path(cmd[1]).name == "build_surface_anim.py"
    assert cmd[2:] == ["--days", "30", "--inline-vendor"]


def test_surface_compare_snapshot_forwarded(rec, data_dir):
    assert qora.main(["surface", "--compare", "20260101", "20260201",
                      "--snapshot", "20260301,510300"]) == 0
    cmd = rec.calls[0]["cmd"]
    assert "--compare" in cmd and cmd.count("20260101") == 1
    assert "--snapshot" in cmd and "20260301,510300" in cmd
    assert cmd[cmd.index("--days") + 1] == "60"


def test_analyze_order_and_failure_continues(rec, data_dir):
    rec.codes["iv_vrp.py"] = 9
    assert qora.main(["analyze", "--days", "45"]) == 1
    assert rec.names() == [
        "moneyness.py", "iv_skew.py", "skew_metrics.py", "iv_vrp.py", "signals.py",
    ]
    for name in ("moneyness.py", "skew_metrics.py"):
        cmd = next(c["cmd"] for c in rec.calls if Path(c["cmd"][1]).name == name)
        assert cmd[2:] == ["--days", "45"]
    assert all(c["env"]["QORA_DATA_DIR"] == str(data_dir) for c in rec.calls)


def test_analyze_all_ok_returns_zero(rec, data_dir):
    assert qora.main(["analyze"]) == 0
    assert len(rec.calls) == 5


def test_status_reads_synthetic_status_file(rec, data_dir, capsys):
    logs = data_dir / "logs"
    logs.mkdir(parents=True)
    # synthetic：手工构造的状态记录，不是真实采集结果
    (logs / "last_status.json").write_text(json.dumps({
        "step": "signals", "ok": False, "ts": "2026-12-03T20:00:00+08:00",
        "error": "signals exit 3: boom",
    }), encoding="utf-8")
    history = [
        {"step": "iv_vrp", "ok": True, "ts": "t1", "error": None},
        {"step": "signals", "ok": False, "ts": "t2", "error": "boom"},
        {"step": "integrity", "ok": True, "ts": "t3", "error": None},
    ]
    (logs / "daily_history.jsonl").write_text(
        "".join(json.dumps(h) + "\n" for h in history), encoding="utf-8")

    assert qora.main(["status", "--history", "2"]) == 0
    out = capsys.readouterr().out
    assert "step : signals" in out
    assert "ok   : False" in out
    assert "boom" in out
    assert "t2 signals FAIL" in out and "t3 integrity OK" in out
    assert "t1" not in out


def test_status_missing_file_exits_1(data_dir, capsys):
    assert qora.main(["status"]) == 1
    assert "请先运行 bash scripts/run_daily.sh" in capsys.readouterr().err
