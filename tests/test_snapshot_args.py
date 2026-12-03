"""synthetic: --snapshot 参数解析 + Playwright 缺失/浏览器缺失的优雅降级.

不真跑浏览器：用 monkeypatch 或子进程注入假 playwright 触发失败路径。
"""
import argparse
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIZ = ROOT / "viz"
sys.path.insert(0, str(VIZ))

import snapshot_util  # noqa: E402


def test_parse_snapshot_ok():
    assert snapshot_util.parse_snapshot_arg("20261202,510050") == ("20261202", "510050")
    assert snapshot_util.parse_snapshot_arg(" 20261202 , 510300 ") == ("20261202", "510300")


@pytest.mark.parametrize("bad", [
    "",                       # 空
    "20261202",               # 无逗号
    "2026120,510050",         # 日期 7 位
    "20261202,51005",         # 标的 5 位
    "20261202,510050,extra",  # 多余字段
    "20261202,abcdef",        # 标的非数字
])
def test_parse_snapshot_bad_format(bad):
    with pytest.raises(ValueError):
        snapshot_util.parse_snapshot_arg(bad)


def test_snapshot_argparse_wiring():
    ap = argparse.ArgumentParser()
    snapshot_util.add_snapshot_argument(ap)
    ns = ap.parse_args(["--snapshot", "20261202,510300"])
    assert ns.snapshot == "20261202,510300"
    assert ap.parse_args([]).snapshot is None


# ---- graceful degradation (in-process, fake sync_playwright) ----
class _FakeChromium:
    def launch(self, **kwargs):
        raise RuntimeError(
            "Executable doesn't exist at /root/.cache/ms-playwright/"
            "chromium_headless_shell-1217/chrome-headless-shell-linux64/chrome-headless-shell")


class _FakePW:
    def __init__(self):
        self.chromium = _FakeChromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_launch_failure_is_clean_systemexit(tmp_path):
    out = tmp_path / "snap.png"
    with pytest.raises(SystemExit) as ei:
        snapshot_util.capture_snapshot(
            "file:///nonexistent.html", out,
            loader=lambda: (lambda: _FakePW()))
    assert ei.value.code not in (0, None)
    assert "playwright install chromium" in str(ei.value)


def test_missing_playwright_package_is_clean_systemexit(tmp_path):
    def boom():
        raise ImportError("No module named 'playwright'")

    with pytest.raises(SystemExit) as ei:
        snapshot_util.capture_snapshot("file:///x.html", tmp_path / "x.png", loader=boom)
    assert ei.value.code not in (0, None)
    assert "requirements-dev.txt" in str(ei.value)


def test_subprocess_missing_playwright_stderr_has_hint(tmp_path):
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(VIZ)!r})\n"
        "import snapshot_util\n"
        "def boom():\n"
        "    raise ImportError('No module named playwright')\n"
        "snapshot_util._load_sync_playwright = boom\n"
        f"snapshot_util.capture_snapshot('file:///nope.html', {str(tmp_path / 'a.png')!r})\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    blob = r.stdout + r.stderr
    assert r.returncode != 0
    assert "requirements-dev.txt" in blob
    assert "Traceback" not in r.stderr


def test_subprocess_browser_missing_stderr_has_hint(tmp_path):
    script = tmp_path / "fake_launch.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(VIZ)!r})\n"
        "import snapshot_util\n"
        "class Chromium:\n"
        "    def launch(self, **kw):\n"
        "        raise RuntimeError(\"Executable doesn't exist at /fake/chrome\")\n"
        "class PW:\n"
        "    def __init__(self): self.chromium = Chromium()\n"
        "    def __enter__(self): return self\n"
        "    def __exit__(self, *a): return False\n"
        "snapshot_util._load_sync_playwright = lambda: (lambda: PW())\n"
        f"snapshot_util.capture_snapshot('file:///nope.html', {str(tmp_path / 'b.png')!r})\n",
        encoding="utf-8")
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    blob = r.stdout + r.stderr
    assert r.returncode != 0
    assert "python3 -m playwright install chromium" in blob
    assert "Traceback" not in r.stderr
