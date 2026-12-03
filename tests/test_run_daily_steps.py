"""synthetic：run_daily.sh 步骤开关/失败传播测试。

PYTHON 指向 tmp_path 里的合成 stub（标注 synthetic）：它只记录被调用的脚本名并
按 QORA_STUB_FAIL 返回退出码，绝不真正采集、不联网、不写仓库 data/。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_daily.sh"

STUB = r"""#!/usr/bin/env bash
# synthetic stub interpreter：write_status/notify 的 here-doc 交给真实解释器执行
if [ "$#" -gt 0 ] && [ "$1" = "-" ]; then
  exec "${QORA_REAL_PY:-python3}" "$@"
fi
name="$(basename "${1:-unknown}")"
printf '%s %s\n' "$name" "$*" >> "$QORA_STUB_LOG"
case ",${QORA_STUB_FAIL:-}," in
  *",$name,"*) exit 7 ;;
esac
exit 0
"""

BASE = ["etf_iv_fetch.py", "merge_iv.py", "daily_check.py"]
ANALYSIS = ["moneyness.py", "iv_skew.py", "skew_metrics.py", "iv_vrp.py", "signals.py"]


def _run(tmp_path, fails=(), env_extra=None):
    stub = tmp_path / "stub_py.sh"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "calls.log"
    data_dir = tmp_path / "data"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHON": str(stub),
        "QORA_REAL_PY": sys.executable,
        "QORA_DATA_DIR": str(data_dir),
        "QORA_STUB_LOG": str(log),
    }
    if fails:
        env["QORA_STUB_FAIL"] = ",".join(fails)
    env.update(env_extra or {})
    proc = subprocess.run(["bash", str(SCRIPT), "20261203"], env=env,
                          capture_output=True, text=True, timeout=120)
    calls = []
    if log.exists():
        calls = [line.split()[0] for line in log.read_text(encoding="utf-8").splitlines()]
    return proc, calls, data_dir, log


def _history(data_dir):
    path = data_dir / "logs" / "daily_history.jsonl"
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]


def test_default_order_and_days(tmp_path):
    proc, calls, data_dir, log = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == BASE + ANALYSIS + ["integrity_report.py"]
    skew_line = next(ln for ln in log.read_text(encoding="utf-8").splitlines()
                     if ln.startswith("skew_metrics.py"))
    assert skew_line.endswith("--days 60")
    assert all(rec["ok"] for rec in _history(data_dir))
    assert len(_history(data_dir)) == 9


def test_switches_off_skip_steps(tmp_path):
    env = {
        "QORA_STEP_MONEYNESS": "0",
        "QORA_STEP_SKEW": "false",
        "QORA_STEP_VRP": "off",
        "QORA_STEP_SIGNALS": "OFF",
    }
    proc, calls, data_dir, _ = _run(tmp_path, env_extra=env)
    assert proc.returncode == 0
    assert calls == BASE + ["integrity_report.py"]
    assert "moneyness SKIPPED" in proc.stdout
    assert "skew/skew_metrics SKIPPED" in proc.stdout
    assert "vrp SKIPPED" in proc.stdout
    assert "signals SKIPPED" in proc.stdout
    assert [r["step"] for r in _history(data_dir)] == [
        "fetch", "merge", "check", "integrity"]


def test_analysis_failure_continues_and_is_recorded(tmp_path):
    proc, calls, data_dir, _ = _run(tmp_path, fails=("skew_metrics.py",))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "skew_metrics FAILED" in proc.stdout
    assert calls.index("skew_metrics.py") < calls.index("iv_vrp.py") < calls.index("signals.py")
    assert calls[-1] == "integrity_report.py"
    rec = next(r for r in _history(data_dir) if r["step"] == "skew_metrics")
    assert rec["ok"] is False and "exit 7" in rec["error"]
    # 既有约定：last_status.json 覆盖写为最近一步，所以末步是 integrity。
    last = json.loads((data_dir / "logs" / "last_status.json").read_text(encoding="utf-8"))
    assert last["step"] == "integrity" and last["ok"] is True


def test_last_analysis_step_failure_lands_in_last_status(tmp_path):
    proc, _, data_dir, _ = _run(tmp_path, fails=("signals.py",),
                                env_extra={"QORA_STEP_INTEGRITY": "0"})
    assert proc.returncode == 0
    last = json.loads((data_dir / "logs" / "last_status.json").read_text(encoding="utf-8"))
    assert last["step"] == "signals" and last["ok"] is False


@pytest.mark.parametrize("failing", ["etf_iv_fetch.py", "merge_iv.py", "daily_check.py"])
def test_core_step_failure_sets_exit_1(tmp_path, failing):
    proc, calls, _, _ = _run(tmp_path, fails=(failing,))
    assert proc.returncode == 1
    assert "signals.py" in calls
    assert "integrity_report.py" in calls
