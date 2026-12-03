"""Snapshot helpers shared by the viz pages (Playwright, import-safe).

Importing this module has no side effects: Playwright is imported lazily inside
``_load_sync_playwright`` so the normal HTML build works without a browser. All
failures are converted to ``SystemExit`` with a friendly Chinese hint instead of
letting a raw traceback escape.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_DAY_RE = re.compile(r"^\d{8}$")
_SYMBOL_RE = re.compile(r"^\d{6}$")


def add_snapshot_argument(parser):
    """Attach the shared ``--snapshot YYYYMMDD,SYMBOL`` option to ``parser``."""
    parser.add_argument(
        "--snapshot", default=None, metavar="YYYYMMDD,SYMBOL",
        help="生成后截图到 $QORA_DATA_DIR/snapshots/snapshot_<day>_<symbol>.png")
    return parser


def parse_snapshot_arg(raw):
    """Parse ``YYYYMMDD,SYMBOL`` -> ``(day, symbol)`` or raise ``ValueError``."""
    if raw is None:
        raise ValueError("--snapshot 需要 YYYYMMDD,标的，例如 20261202,510050")
    parts = str(raw).split(",")
    if len(parts) != 2:
        raise ValueError(f"--snapshot 格式应为 YYYYMMDD,标的，收到: {raw!r}")
    day, symbol = parts[0].strip(), parts[1].strip()
    if not _DAY_RE.match(day):
        raise ValueError(f"--snapshot 日期应为 8 位 YYYYMMDD，收到: {day!r}")
    if not _SYMBOL_RE.match(symbol):
        raise ValueError(f"--snapshot 标的应为 6 位代码，收到: {symbol!r}")
    return day, symbol


def _load_sync_playwright():
    """Lazily import Playwright's sync API (kept separate for tests to monkeypatch)."""
    from playwright.sync_api import sync_playwright  # local import: optional dev dep
    return sync_playwright


def capture_snapshot(url, out_png, *, viewport=(390, 844), device_scale_factor=2,
                     full_page=False, wait_ms=1200, ready_timeout=20000,
                     loader=None):
    """Open ``url`` in headless Chromium and save a PNG to ``out_png``.

    Raises ``SystemExit`` with an actionable Chinese message when Playwright or
    its Chromium build is unavailable (never a bare traceback).
    """
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    load = loader or _load_sync_playwright

    try:
        sync_playwright = load()
    except ImportError:
        raise SystemExit(
            "截图需要 Playwright：请先运行 pip install -r requirements-dev.txt")

    try:
        with sync_playwright() as p:
            launch_kw = dict(
                headless=True,
                args=["--use-gl=angle", "--use-angle=swiftshader",
                      "--enable-unsafe-swiftshader", "--hide-scrollbars"])
            chromium_path = os.environ.get("PLAYWRIGHT_CHROMIUM")
            if chromium_path:
                launch_kw["executable_path"] = chromium_path
            browser = p.chromium.launch(**launch_kw)
            context = browser.new_context(
                viewport={"width": viewport[0], "height": viewport[1]},
                device_scale_factor=device_scale_factor)
            page = context.new_page()
            page.goto(url, wait_until="load")
            try:
                page.wait_for_function("window.__ready === true", timeout=ready_timeout)
            except Exception:
                page.wait_for_timeout(wait_ms)
            else:
                page.wait_for_timeout(wait_ms)
            page.screenshot(path=str(out_png), full_page=full_page)
            browser.close()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - convert every failure to a clean exit
        msg = str(exc).lower()
        if "executable doesn't exist" in msg or "executable does not exist" in msg:
            raise SystemExit(
                "截图需要 Chromium 浏览器：请先运行 python3 -m playwright install chromium")
        raise SystemExit(f"截图失败：{exc}")
    return out_png
