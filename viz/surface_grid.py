"""Shared IV surface grid / interpolation helpers.

Used by ``viz/build_surface_anim.py`` (60-day animation) and
``viz/build_compare.py`` (same-day two-underlying comparison). Pure functions
only: no file I/O and no argparse side effects, so tests can import them.

Grid contract (see SCHEMA.md):
- DELTAS: 17 points from 0.10 to 0.90, step 0.05.
- DTE window: 20..240 calendar days (expiry = 4th Wednesday of the month).
- call-only, iv > 0.002, 0.02 < delta < 0.99.
- dedupe by (date, underlying, expiry, delta) with mean IV.
- linear interpolation onto DELTAS; outside observed [min, max] -> None (null).
"""
from __future__ import annotations

import calendar

import numpy as np

NAMES = {
    "510050": "上证50ETF",
    "510300": "沪深300ETF",
    "510500": "中证500ETF",
    "588000": "科创50ETF",
    "588080": "科创板50ETF",
}

DELTAS = [round(float(x), 2) for x in np.arange(0.10, 0.9001, 0.05)]  # 17 pts
ATM_IDX = DELTAS.index(0.5)
DTE_MIN, DTE_MAX = 20, 240
IV_MIN = 0.002
DELTA_MIN, DELTA_MAX = 0.02, 0.99


def fourth_wed(y, m):
    """Return the 4th Wednesday of ``y``-``m`` (SSE expiry convention)."""
    weds = [d for d in calendar.Calendar().itermonthdates(y, m)
            if d.month == m and d.weekday() == 2]
    return weds[3]


_EXP_CACHE = {}


def dte_of(expiry, day):
    """Calendar-day distance from ``day`` to the 4th Wednesday of ``expiry`` (YYMM)."""
    key = (2000 + int(expiry[:2]), int(expiry[2:]))
    if key not in _EXP_CACHE:
        _EXP_CACHE[key] = fourth_wed(*key)
    return (_EXP_CACHE[key] - day).days


def prepare_calls(df, dates):
    """Filter to usable call quotes and dedupe to one IV per (date,u,expiry,delta)."""
    sub = df[df.date.isin(dates) & (df.cp == "call")].copy()
    sub = sub[(sub.iv > IV_MIN) & (sub.delta > DELTA_MIN) & (sub.delta < DELTA_MAX)]
    sub = sub.groupby(["date", "underlying", "expiry", "delta"],
                      as_index=False)["iv"].mean()
    return sub


def grid_rows(s, day):
    """Interpolate one (day, underlying) slice onto DELTAS.

    ``s`` is a frame restricted to one day/underlying with columns
    ``expiry, delta, iv``. ``day`` is a ``datetime.date`` used for DTE.
    Returns rows sorted by DTE: ``[{'dte': int, 'expiry': str,
    'iv': [float | None, ...17]}]
    """
    rows = []
    for e in sorted(s.expiry.unique()):
        dte = dte_of(e, day)
        if not (DTE_MIN <= dte <= DTE_MAX):
            continue
        q = s[s.expiry == e].sort_values("delta")
        xs, ys = q.delta.values, q.iv.values
        if len(xs) < 2:
            continue
        vals = []
        for t in DELTAS:
            if xs.min() - 1e-6 <= t <= xs.max() + 1e-6:
                vals.append(round(float(np.interp(t, xs, ys)) * 100, 2))
            else:
                vals.append(None)
        rows.append({"dte": dte, "expiry": e, "iv": vals})
    rows.sort(key=lambda r: r["dte"])
    return rows


def atm30_from_rows(rows):
    """ATM30 = |Δ|=0.50 column interpolated across expiries to 30 DTE (clamped).

    Returns a rounded percentage or ``None`` when no 0.50 cell is observed.
    """
    pair = [(r["dte"], r["iv"][ATM_IDX]) for r in rows if r["iv"][ATM_IDX] is not None]
    if not pair:
        return None
    px, py = zip(*pair)
    return round(float(np.interp(30, px, py)), 2)
