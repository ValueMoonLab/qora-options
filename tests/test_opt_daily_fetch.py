"""synthetic — 50ETF 期权日线采集器过滤/续传/缺口测试。

所有数据均为合成；网络层被替换为内存 FakeApi，绝不真实调用 Tushare，
也不写仓库 data/（全部落在 pytest tmp_path）。
"""
import json
from pathlib import Path

import pandas as pd
import pytest

import opt_daily_fetch as odf

BASIC_FIELDS = list(odf.BASIC_FIELDS)
DAILY_FIELDS = list(odf.DAILY_FIELDS)

C_1503 = "510050C1503M02000"
P_1503 = "510050P1503M02000"
C_1603 = "510050C1603M02500"
C_1803 = "510050C1803M03000"
C_1809 = "510050C1809M03000"
OTHER_300 = "510300C1601M03000"
OTHER_300_2 = "510300C1603M03000"


def basic_rows():
    def row(ts_code, opt_code, list_date):
        return {
            "ts_code": ts_code, "opt_code": opt_code, "call_put": "C",
            "s_month": "201503", "exercise_price": 2.0,
            "exercise_type": "E", "list_date": list_date,
            "delist_date": "20150325", "opt_type": "M", "name": "50ETF期权",
        }
    return [
        row(C_1503, "OP510050.SH", "20150209"),
        row(P_1503, "OP510050.SH", "20150209"),
        row(C_1803, "OP510050.SH", "20171201"),
        # 晚于窗口末日，应排除
        row(C_1809, "OP510050.SH", "20180301"),
        # 非 50ETF，应排除
        row(OTHER_300, "OP510300.SH", "20151201"),
        # list_date 缺失，应排除
        row("510050C1701M02500", "OP510050.SH", ""),
    ]


def daily_rows(day):
    base = {"trade_date": day, "pre_settle": 0.1, "pre_close": 0.1,
            "open": 0.11, "high": 0.12, "low": 0.09, "close": 0.1,
            "settle": 0.1, "vol": 100.0, "amount": 1000.0, "oi": 500.0}
    rows = []
    for ts_code in (C_1503, P_1503, C_1803):
        rows.append({**base, "ts_code": ts_code})
    for ts_code in (OTHER_300, OTHER_300_2):
        rows.append({**base, "ts_code": ts_code})
    return rows


class FakeApi:
    """内存假接口：记录调用，替换 odf._http_post。"""

    def __init__(self, fail_days=(), empty_days=()):
        self.fail_days = set(fail_days)
        self.empty_days = set(empty_days)
        self.calls = []

    @property
    def daily_calls(self):
        return [c["params"].get("trade_date") for c in self.calls
                if c["api"] == "opt_daily"]

    def __call__(self, api_name, params, fields, token):
        self.calls.append({"api": api_name, "params": dict(params), "token": token})
        if api_name == "opt_basic":
            return pd.DataFrame(basic_rows(), columns=list(fields))
        day = params["trade_date"]
        if day in self.fail_days:
            raise ConnectionError("synthetic network failure")
        if day in self.empty_days:
            return pd.DataFrame(columns=list(fields))
        return pd.DataFrame(daily_rows(day), columns=list(fields))


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    """去掉限速 sleep 与退避等待，保留调用逻辑。"""
    monkeypatch.setattr(odf.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(odf, "_last_request_at", 0.0)


@pytest.fixture
def two_days(monkeypatch):
    days = ["20150626", "20160104"]
    monkeypatch.setattr(odf, "trade_days", lambda _s, _e: list(days))
    return days


def run(tmp_path, api, days, **kwargs):
    monkeypatch = kwargs.pop("monkeypatch")
    monkeypatch.setattr(odf, "_http_post", api)
    return odf.main(days[0], days[-1], data_dir=tmp_path / "data",
                    token="synthetic-token")


def test_filter_basic_by_opt_code_and_list_date():
    out = odf.filter_basic(pd.DataFrame(basic_rows(), columns=BASIC_FIELDS),
                           "20180214")
    assert list(out["ts_code"]) == [C_1503, P_1503, C_1803]
    assert set(out["opt_code"]) == {"OP510050.SH"}


def test_main_filters_daily_to_50etf_contracts(tmp_path, two_days, monkeypatch):
    api = FakeApi()
    stats = run(tmp_path, api, two_days, monkeypatch=monkeypatch)

    out_dir = tmp_path / "data" / "opt_daily"
    basic = pd.read_parquet(out_dir / "opt_basic_50etf.parquet")
    # 窗口末日为 20160104：C_1803(2017) / C_1809(2018) 均晚于窗口，不应落盘。
    assert set(basic["ts_code"]) == {C_1503, P_1503}
    assert not (out_dir / "opt_basic_50etf.parquet.tmp").exists()

    day1 = pd.read_parquet(out_dir / "od_20150626.parquet")
    assert set(day1["ts_code"]) == {C_1503, P_1503}
    assert OTHER_300 not in set(day1["ts_code"])

    assert stats["requested_days"] == 2
    assert stats["success"] == 2
    assert stats["skipped"] == 0
    assert stats["total_rows"] == 4            # 2 天 × 2 个 50ETF 合约
    assert stats["gap_dates"] == []

    saved = json.loads((out_dir / "fetch_stats.json").read_text(encoding="utf-8"))
    assert saved["total_rows"] == 4
    assert saved["failed"] == 0
    assert not list(out_dir.glob("*.tmp"))


def test_resume_skips_existing_day_file(tmp_path, two_days, monkeypatch):
    out_dir = tmp_path / "data" / "opt_daily"
    out_dir.mkdir(parents=True)
    existing = pd.DataFrame(
        [{"ts_code": C_1503, "trade_date": "20150626", "close": 0.1}])
    existing.to_parquet(out_dir / "od_20150626.parquet", index=False)

    api = FakeApi()
    stats = run(tmp_path, api, two_days, monkeypatch=monkeypatch)

    assert api.daily_calls == ["20160104"]          # 第一天不再请求
    assert stats["skipped"] == 1
    assert stats["success"] == 1
    assert stats["requested_days"] == 2
    assert stats["total_rows"] == 1 + 2             # 已有 1 行 + 次日 2 行
    assert (out_dir / "od_20160104.parquet").exists()


def test_gap_recorded_after_retries_without_fabrication(tmp_path, two_days,
                                                        monkeypatch):
    api = FakeApi(fail_days={"20160104"})
    stats = run(tmp_path, api, two_days, monkeypatch=monkeypatch)

    out_dir = tmp_path / "data" / "opt_daily"
    assert not (out_dir / "od_20160104.parquet").exists()
    assert api.daily_calls.count("20160104") == odf.RETRIES + 1
    assert stats["success"] == 1
    assert stats["failed"] == 1
    assert stats["failed_dates"] == ["20160104"]
    assert stats["gap_dates"] == ["20160104"]
    assert stats["total_rows"] == 2                 # 仅成功日 2 个 50ETF 合约

    saved = json.loads((out_dir / "fetch_stats.json").read_text(encoding="utf-8"))
    assert saved["gap_dates"] == ["20160104"]
    assert saved["failed"] == 1


def test_empty_api_response_is_gap(tmp_path, two_days, monkeypatch):
    api = FakeApi(empty_days={"20150626"})
    stats = run(tmp_path, api, two_days, monkeypatch=monkeypatch)

    out_dir = tmp_path / "data" / "opt_daily"
    assert not (out_dir / "od_20150626.parquet").exists()
    assert api.daily_calls.count("20150626") == odf.RETRIES + 1
    assert stats["gap_dates"] == ["20150626"]
    assert stats["success"] == 1


def test_token_required_and_not_leaked(tmp_path, monkeypatch):
    monkeypatch.setattr(odf, "TOKEN_PATH", tmp_path / "missing.token")
    with pytest.raises(odf.TokenMissing) as excinfo:
        odf.read_token()
    assert "missing.token" in str(excinfo.value)
