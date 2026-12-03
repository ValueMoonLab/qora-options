"""synthetic test data only — never write to data/."""
import numpy as np
import pandas as pd

from conftest import DAYS, build_day
from daily_check import check
from iv_schema import COLUMNS, validate


def test_validate_splits_bad_rows_and_keeps_schema():
    df = pd.DataFrame(build_day(DAYS[0]))
    df["delta"] = df["delta"].astype(object)
    df.loc[0, "delta"] = "abc"          # 不可 coerce
    df.loc[1, "contract"] = ""          # 关键列空
    df.loc[2, "underlying"] = "999999"  # 非法标的
    df.loc[3, "date"] = "not-a-date"    # 日期不可解析

    clean, dirty, reasons = validate(df)
    assert len(clean) == len(df) - 4
    assert len(dirty) == 4
    assert list(clean.columns) == list(COLUMNS)
    assert str(clean["date"].dtype) == "datetime64[ms]"
    assert reasons["type_coerce:delta"] == 1
    assert reasons["null_value:contract"] == 1
    assert reasons["underlying_invalid"] == 1
    assert reasons["date_invalid"] == 1
    got = set(";".join(dirty["reason"].astype(str)).split(";"))
    assert {"type_coerce:delta", "null_value:contract",
            "underlying_invalid", "date_invalid"} <= got


def test_optional_numeric_nan_is_allowed():
    df = pd.DataFrame(build_day(DAYS[0]))
    for col in ("strike", "delta", "gamma", "vega", "theta"):
        df[col] = np.nan
    clean, dirty, reasons = validate(df)
    assert len(clean) == len(df)
    assert dirty.empty
    assert reasons == {}


def test_missing_required_column_marks_every_row():
    df = pd.DataFrame(build_day(DAYS[0])).drop(columns=["iv"])
    clean, dirty, reasons = validate(df)
    assert clean.empty
    assert len(dirty) == len(df)
    assert reasons["missing_column:iv"] == len(df)
    assert dirty["reason"].astype(str).str.contains("missing_column:iv").all()


def test_uncoercible_iv_is_dirty():
    df = pd.DataFrame(build_day(DAYS[0]))
    df["iv"] = "abc"
    clean, dirty, reasons = validate(df)
    assert clean.empty and len(dirty) == len(df)
    assert reasons["type_coerce:iv"] == len(df)
    assert reasons["iv_missing"] == len(df)


def test_empty_frame_is_safe():
    clean, dirty, reasons = validate(pd.DataFrame(columns=COLUMNS))
    assert clean.empty and dirty.empty and reasons == {}
    clean2, dirty2, _ = validate(None)
    assert clean2.empty and dirty2.empty


def test_daily_check_passes_complete_day_fails_partial(merged):
    data_dir = merged["data_dir"]

    ok = check(DAYS[0], data_dir=data_dir)
    assert ok["ok"] is True
    assert ok["rows"] == 40
    assert all(n > 0 for n in ok["underlying_rows"].values())

    partial = check(DAYS[1], data_dir=data_dir)
    assert partial["ok"] is False
    assert partial["partial"] is True
    assert any("588080" in r for r in partial["reasons"])
    assert "_meta partial=True" in partial["reasons"]

    missing = check("20261204", data_dir=data_dir)
    assert missing["ok"] is False
    assert "_meta 缺失" in missing["reasons"]
