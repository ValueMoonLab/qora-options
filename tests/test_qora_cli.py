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


def test_surface_compare_routes_to_build_compare(rec, data_dir):
    assert qora.main(["surface", "--compare", "510050", "510300",
                      "--day", "20261202", "--inline-vendor"]) == 0
    cmd = rec.calls[0]["cmd"]
    assert Path(cmd[1]).name == "build_compare.py"
    # build_compare.py 不认识 --days/--compare，只收 --day/--a/--b 与透传参数
    assert cmd[2:] == ["--day", "20261202", "--a", "510050", "--b", "510300",
                       "--inline-vendor"]


def test_surface_compare_snapshot_is_store_true_flag(rec, data_dir):
    assert qora.main(["surface", "--compare", "510050", "510300",
                      "--day", "20261202", "--snapshot"]) == 0
    cmd = rec.calls[0]["cmd"]
    assert Path(cmd[1]).name == "build_compare.py"
    assert cmd[2:] == ["--day", "20261202", "--a", "510050", "--b", "510300",
                       "--snapshot"]


def test_surface_compare_default_day_from_merged_parquet(rec, data_dir, monkeypatch):
    seen = {}

    def fake_latest(src=None):
        seen["src"] = src
        return "20261202"

    monkeypatch.setattr(qora, "_latest_merged_day", fake_latest)
    assert qora.main(["surface", "--compare", "510050", "510300",
                      "--src", "custom.parquet"]) == 0
    assert seen["src"] == "custom.parquet"
    cmd = rec.calls[0]["cmd"]
    assert Path(cmd[1]).name == "build_compare.py"
    assert cmd[2:] == ["--day", "20261202", "--a", "510050", "--b", "510300",
                       "--src", "custom.parquet"]


def test_latest_merged_day_reads_parquet_dates(tmp_path):
    pd = pytest.importorskip("pandas")
    src = tmp_path / "etf_option_iv.parquet"
    # synthetic：仅用于验证“取最大日期”的纯读取逻辑
    pd.DataFrame({"date": ["20261130", "20261202", "20261201"]}).to_parquet(src)
    assert qora._latest_merged_day(src) == "20261202"


def test_latest_merged_day_missing_file_is_friendly(tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        qora._latest_merged_day(tmp_path / "nope.parquet")
    assert "--day" in str(excinfo.value)


def test_surface_snapshot_animation_mode_keeps_string(rec, data_dir):
    assert qora.main(["surface", "--snapshot", "20261202,510050"]) == 0
    cmd = rec.calls[0]["cmd"]
    assert Path(cmd[1]).name == "build_surface_anim.py"
    assert cmd[2:] == ["--days", "60", "--snapshot", "20261202,510050"]


def test_surface_day_without_compare_is_rejected(rec, data_dir, capsys):
    assert qora.main(["surface", "--day", "20261202"]) == 2
    assert rec.calls == []
    assert "--day 只在 --compare 模式下有效" in capsys.readouterr().err


def test_surface_compare_snapshot_value_is_rejected(rec, data_dir, capsys):
    assert qora.main(["surface", "--compare", "510050", "510300",
                      "--snapshot", "20261202,510050"]) == 2
    assert rec.calls == []
    assert "不带参数的开关" in capsys.readouterr().err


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
