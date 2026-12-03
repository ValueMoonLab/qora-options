#!/usr/bin/env python3
"""官方 iVIX vs 参数化复现 qivix 的对照主图（单文件静态 HTML）。

用法: python3 viz/build_ivix_compare.py [--data-dir DIR] [--official FILE]
          [--out HTML] [--vendor DIR]

输入
----
- ``$QORA_DATA_DIR/qivix_ts.parquet``：长表 ``date / variant_id / qivix``。
- ``$QORA_DATA_DIR/../.hermes/data/ivix_official_50etf.parquet``（默认
  ``/root/.hermes/data/ivix_official_50etf.parquet``）：官方 iVIX 表。
- ``$QORA_DATA_DIR/reports/ivix_compare.json``：若存在则展示其总体指标；
  不存在时在页面内按同日交集自行计算 Pearson / MAE / RMSE / 均值差。

口径
----
官方表只保留 ``2015-06-26 -> 2018-02-14``（含端点）窗口内的行，窗口外行
一律丢弃；复现侧同样裁到该窗口。两侧按日期取交集绘制差值带，缺失日不填
充、差值留空。vendor（ECharts）默认内联进 HTML，产物零外链、零 CDN。

输出: ``$QORA_DATA_DIR/dashboard/ivix_compare.html``。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
for _p in (_HERE, _ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ivix_compare as ivc  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
DEFAULT_OFFICIAL = Path("/root/.hermes/data/ivix_official_50etf.parquet")
DEFAULT_VENDOR = _HERE / "vendor"
VENDOR_JS = "echarts.min.js"

OFFICIAL_START = date(2015, 6, 26)
OFFICIAL_END = date(2018, 2, 14)
DEFAULT_VARIANT = "default"
OVERLAY_VARIANTS = ["settle", "roll3", "roll14", "rate_implied", "trunc_zero"]

EVENTS = [
    {"name": "2015 股灾", "start": "2015-06-26", "end": "2015-09-30",
     "color": "rgba(229,62,62,0.10)",
     "label_align": "left", "label_offset": [3, -16]},
    {"name": "2016 熔断", "start": "2016-01-01", "end": "2016-01-31",
     "color": "rgba(230,201,138,0.12)",
     "label_align": "left", "label_offset": [3, -4]},
    {"name": "2018 急跌", "start": "2018-02-01", "end": "2018-02-14",
     "color": "rgba(43,108,176,0.14)",
     "label_align": "right", "label_offset": [-3, -16]},
]

MISSING_DAYS = ["2015-06-26", "2015-08-24", "2015-08-25", "2016-01-07"]


# ---------------------------------------------------------------- normalize


def _check_columns(df, required, label):
    if df is None:
        raise ValueError(f"{label} 为空")
    missing = sorted(set(required) - set(getattr(df, "columns", [])))
    if missing:
        raise ValueError(f"{label} 缺少列: {', '.join(missing)}")


def _coerce_official(df) -> pd.DataFrame:
    """标准化官方表为 date/close；不在此处做窗口过滤。"""
    _check_columns(df, ("date", "close"), "官方 iVIX 数据")
    out = df.loc[:, ["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=["date", "close"]).drop_duplicates("date", keep="last")
    return out.sort_values("date").reset_index(drop=True)


def window_official(df, start=OFFICIAL_START, end=OFFICIAL_END) -> pd.DataFrame:
    """只保留 [start, end] 内的官方行（窗口外全部丢弃）。"""
    out = _coerce_official(df)
    start_ts, end_ts = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    out = out[(out["date"] >= start_ts) & (out["date"] <= end_ts)]
    return out.sort_values("date").reset_index(drop=True)


def _coerce_qivix(df, start=OFFICIAL_START, end=OFFICIAL_END) -> pd.DataFrame:
    """标准化 qivix 长表并裁到官方窗口。"""
    _check_columns(df, ("date", "variant_id", "qivix"), "qivix 数据")
    out = df.loc[:, ["date", "variant_id", "qivix"]].copy()
    if pd.api.types.is_datetime64_any_dtype(out["date"]):
        out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    else:
        out["date"] = pd.to_datetime(
            out["date"].astype(str), format="%Y%m%d", errors="coerce")
    out["variant_id"] = out["variant_id"].astype(str)
    out["qivix"] = pd.to_numeric(out["qivix"], errors="coerce")
    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=["date", "qivix"])
    out = out.drop_duplicates(["date", "variant_id"], keep="last")
    start_ts, end_ts = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    out = out[(out["date"] >= start_ts) & (out["date"] <= end_ts)]
    return out.sort_values(["date", "variant_id"]).reset_index(drop=True)


def variant_series(df) -> dict:
    """qivix 长表 -> {variant_id: date 索引的 qivix Series}。"""
    out = {}
    for vid, sub in df.groupby("variant_id", sort=False):
        out[str(vid)] = sub.set_index("date")["qivix"].sort_index()
    return out


# ---------------------------------------------------------------- metrics


def _round_or_none(value, digits=4):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)


def report_kpis(report):
    """从 ivix_compare.json 提取总体指标；结构不符时返回 None。"""
    if not isinstance(report, dict):
        return None
    overall = report.get("overall_default_vs_official")
    if not isinstance(overall, dict):
        return None
    try:
        n = int(overall.get("n"))
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    out = {k: _round_or_none(overall.get(k), 6)
           for k in ("pearson", "mae", "rmse", "mean_diff")}
    out["n"] = n
    if out["pearson"] is None and out["mae"] is None:
        return None
    return out


def load_report(path):
    """读取报告 JSON；缺失或不可解析时返回 None（由页面自行计算）。"""
    path = Path(path)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _align(series, dates):
    """把 Series 对齐到 dates；缺失处为 None（不填充）。"""
    vals = series.reindex(dates)
    return [None if pd.isna(v) else round(float(v), 4) for v in vals.tolist()]


# ---------------------------------------------------------------- payload


def build_payload(official_df, qivix_df, report=None) -> dict:
    """Pure: 构建页面数据。

    Raises ``ValueError``（友好中文，不写 HTML）当官方窗口内无数据、qivix
    缺少 default 变体或两侧没有任何可比日期。
    """
    off = window_official(official_df)
    if off.empty:
        raise ValueError(
            f"官方 iVIX 在 {OFFICIAL_START.isoformat()} 至 "
            f"{OFFICIAL_END.isoformat()} 窗口内无数据")

    qiv = _coerce_qivix(qivix_df)
    series_map = variant_series(qiv)
    if DEFAULT_VARIANT not in series_map:
        raise ValueError("qivix 数据缺少 default 变体，无法对照")

    dates = sorted(set(off["date"].tolist())
                   | {d for s in series_map.values() for d in s.index.tolist()})
    if not dates:
        raise ValueError("官方与复现没有任何可比日期")
    date_index = pd.DatetimeIndex(dates)

    off_series = off.set_index("date")["close"].sort_index()
    official_vals = _align(off_series, date_index)
    variant_vals = {vid: _align(s, date_index) for vid, s in series_map.items()}
    default_vals = variant_vals[DEFAULT_VARIANT]

    diff = []
    for ov, dv in zip(official_vals, default_vals):
        diff.append(None if ov is None or dv is None
                    else round(float(dv) - float(ov), 4))

    overlay_order = [v for v in OVERLAY_VARIANTS if v in variant_vals]
    overlay_order += [v for v in variant_vals
                      if v != DEFAULT_VARIANT and v not in overlay_order]

    kpis = report_kpis(report)
    kpi_source = "report" if kpis is not None else "computed"
    if kpis is None:
        off_pd = pd.Series([np.nan if v is None else v for v in official_vals],
                           index=date_index, dtype="float64")
        def_pd = pd.Series([np.nan if v is None else v for v in default_vals],
                           index=date_index, dtype="float64")
        m = ivc.metrics(def_pd, off_pd)
        kpis = {k: _round_or_none(m.get(k), 6)
                for k in ("pearson", "mae", "rmse", "mean_diff")}
        kpis["n"] = int(m.get("n") or 0)

    n_aligned = sum(1 for ov, dv in zip(official_vals, default_vals)
                    if ov is not None and dv is not None)

    return {
        "window": {"start": OFFICIAL_START.isoformat(),
                   "end": OFFICIAL_END.isoformat()},
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
        "official": official_vals,
        "variants": variant_vals,
        "diff": diff,
        "default_variant": DEFAULT_VARIANT,
        "overlay_order": overlay_order,
        "events": [dict(e) for e in EVENTS],
        "missing_days": list(MISSING_DAYS),
        "kpis": kpis,
        "kpi_source": kpi_source,
        "n_official": int(len(off)),
        "n_aligned": int(n_aligned),
        "variants_present": list(series_map.keys()),
    }


# ---------------------------------------------------------------- render


def _inline_vendor(vendor) -> str:
    js_path = Path(vendor) / VENDOR_JS
    if not js_path.exists():
        raise SystemExit(f"缺少 vendor 文件 {js_path}（需要 ECharts 全本地内联）")
    js = js_path.read_text(encoding="utf-8").replace("</script", "<\\/script")
    return js


def render_html(payload, out, vendor=DEFAULT_VENDOR):
    """把数据与内联 ECharts 写入单文件 HTML；返回 (path, bytes)。"""
    data_js = json.dumps(payload, ensure_ascii=False,
                         separators=(",", ":")).replace("</", "<\\/")
    html = HTML.replace("__ECHARTS__", _inline_vendor(vendor))
    html = html.replace("__DATA__", data_js)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out, len(html)


# ---------------------------------------------------------------- CLI


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="官方 iVIX vs 参数化复现 qivix 的对照主图（单文件 HTML）")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR 或 ./data）")
    ap.add_argument("--official", default=str(DEFAULT_OFFICIAL),
                    help="官方 iVIX parquet")
    ap.add_argument("--qivix", default=None,
                    help="复现结果 parquet（默认 <data-dir>/qivix_ts.parquet）")
    ap.add_argument("--report", default=None,
                    help="对照报告 JSON（默认 <data-dir>/reports/ivix_compare.json）")
    ap.add_argument("--out", default=None,
                    help="输出 HTML（默认 <data-dir>/dashboard/ivix_compare.html）")
    ap.add_argument("--vendor", default=str(DEFAULT_VENDOR),
                    help="ECharts vendor 目录")
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else DATA
    official_path = Path(args.official)
    qivix_path = Path(args.qivix) if args.qivix else data_dir / "qivix_ts.parquet"
    report_path = (Path(args.report) if args.report
                   else data_dir / "reports" / "ivix_compare.json")
    out = Path(args.out) if args.out else data_dir / "dashboard" / "ivix_compare.html"

    if not official_path.exists():
        raise SystemExit(f"找不到官方 iVIX parquet：{official_path}")
    if not qivix_path.exists():
        raise SystemExit(f"找不到复现结果 parquet：{qivix_path}")

    official_df = pd.read_parquet(official_path)
    qivix_df = pd.read_parquet(qivix_path)
    report = load_report(report_path)

    try:
        payload = build_payload(official_df, qivix_df, report=report)
    except ValueError as exc:
        raise SystemExit(f"iVIX 对照页生成失败：{exc}")

    out, size = render_html(payload, out, vendor=args.vendor)
    k = payload["kpis"]
    print("wrote", out, f"{size/1024:.1f} KB")
    print(f"窗口 {payload['window']['start']} → {payload['window']['end']} · "
          f"官方 {payload['n_official']} 日 · 对齐 {payload['n_aligned']} 日 · "
          f"指标来源 {payload['kpi_source']}")
    print(f"n={k['n']} Pearson={k['pearson']} MAE={k['mae']} "
          f"RMSE={k['rmse']} 均值差={k['mean_diff']}")
    return 0


HTML = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=5,viewport-fit=cover">
<meta name="theme-color" content="#0e1116">
<title>官方 iVIX vs 参数化复现</title>
<style>
  :root{
    --bg:#0e1116; --card:#151b24; --card2:#111722; --line:rgba(255,255,255,.07);
    --txt:#e8eef7; --dim:#8b98a9; --dim2:#63707f; --accent:#39d3c3;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html,body{margin:0;padding:0;width:100%;max-width:100%;background:var(--bg);
    color:var(--txt);overflow-x:hidden;
    font-family:system-ui,-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
  body{padding:13px 12px calc(18px + env(safe-area-inset-bottom))}
  .wrap{width:100%;max-width:820px;margin:0 auto;min-width:0}
  header{margin-bottom:11px}
  .eyebrow{font-size:11px;letter-spacing:.13em;color:var(--dim2);text-transform:uppercase;margin-bottom:5px}
  h1{font-size:20px;line-height:1.15;margin:0;font-weight:650;letter-spacing:-.01em}
  h1 span{color:var(--accent)}
  .sub{font-size:12.5px;color:#b9c7d8;margin-top:7px;line-height:1.55;font-variant-numeric:tabular-nums}
  .sub b{color:#fff;font-weight:600}
  .kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(98px,1fr));
    gap:8px;margin-bottom:11px}
  .kpi{background:linear-gradient(180deg,var(--card),var(--card2));
    border:1px solid var(--line);border-radius:12px;padding:9px 10px;min-width:0}
  .kpi .k{font-size:10.5px;color:var(--dim2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .kpi .v{font-size:18px;font-weight:650;line-height:1.15;margin-top:3px;
    font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
  .kpi .u{font-size:10px;color:var(--dim2);font-weight:400;margin-left:2px}
  .card{background:linear-gradient(180deg,var(--card),var(--card2));
    border:1px solid var(--line);border-radius:15px;overflow:hidden;margin-bottom:11px}
  .card-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px 0}
  .card-hd .t{font-size:12.5px;font-weight:600;color:#dce6f2}
  .card-hd .t em{font-style:normal;color:var(--dim2);font-weight:400;font-size:11.5px;margin-left:5px}
  .hint{font-size:11px;color:var(--dim2);white-space:nowrap}
  .chart{width:100%;height:60vh;min-height:350px;max-height:560px}
  .fallback{display:none;padding:14px;font-size:12px;line-height:1.6;color:#e6c98a;
    background:rgba(230,201,138,.08);border-top:1px solid rgba(230,201,138,.18)}
  .meta{display:flex;flex-wrap:wrap;gap:6px;padding:11px 12px;font-size:11.5px;color:var(--dim)}
  .tag{background:#1a2230;border:1px solid var(--line);border-radius:6px;
    padding:3px 6px;font-variant-numeric:tabular-nums;max-width:100%;overflow-wrap:anywhere}
  .tag i{color:var(--accent);font-style:normal}
  footer{font-size:11px;color:var(--dim2);line-height:1.7;padding:0 2px}
  footer p{margin:0 0 4px}
  @media (min-width:560px){ .chart{height:50vh} }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="eyebrow">SSE 50ETF OPTION · iVIX</div>
    <h1>官方 iVIX <span>vs</span> 参数化复现</h1>
    <div class="sub" id="sub">--</div>
  </header>

  <div class="kpis" id="kpis"></div>

  <div class="card">
    <div class="card-hd">
      <div class="t">iVIX 对照 <em>官方 vs default</em></div>
      <div class="hint">点击图例叠加变体</div>
    </div>
    <div id="chart" class="chart"></div>
    <div id="fallback" class="fallback">当前环境未能加载图表脚本，仅保留下方说明。</div>
  </div>

  <div class="card"><div class="meta" id="meta"></div></div>

  <footer>
    <p>官方算法细节未公开，本复现不代表官方口径；日线数据无买一卖一报价。</p>
    <p id="missNote">缺失日：—</p>
    <p>差值带 = 复现 default − 官方；仅在两线同日均有观测时计算，缺失处留空（不填充）。iVIX 单位为百分数，差值单位为 pp。</p>
  </footer>
</div>
<script>__ECHARTS__</script>
<script>
window.__errors = [];
window.onerror = function(msg, src, line, col){
  window.__errors.push(String(msg) + ' @' + String(src || '') + ':' + line);
  return false;
};
var DATA = __DATA__;
var SERIES_OFFICIAL = '官方 iVIX';
var SERIES_DEFAULT = '复现 default';
var SERIES_DIFF = '差值 (复现−官方)';
var OVERLAY_COLORS = {settle:'#8b98a9', roll3:'#7aa2f7', roll14:'#bb9af7',
  rate_implied:'#e0af68', trunc_zero:'#9ece6a'};

function fmt(v, d){
  if(v === null || v === undefined || isNaN(v)) return '—';
  return Number(v).toFixed(d);
}
function signed(v, d){
  if(v === null || v === undefined || isNaN(v)) return '—';
  var n = Number(v);
  return (n > 0 ? '+' : '') + n.toFixed(d);
}
function node(tag, cls, text){
  var el = document.createElement(tag);
  if(cls) el.className = cls;
  if(text !== undefined) el.textContent = text;
  return el;
}
function renderKpis(){
  var box = document.getElementById('kpis');
  var items = [
    ['样本数', fmt(DATA.kpis.n, 0), '', '同日对齐的观测天数'],
    ['相关系数', fmt(DATA.kpis.pearson, 4), '', 'Pearson r'],
    ['MAE', fmt(DATA.kpis.mae, 2), 'pt', '平均绝对差异'],
    ['RMSE', fmt(DATA.kpis.rmse, 2), 'pt', '均方根差异'],
    ['均值差', signed(DATA.kpis.mean_diff, 2), 'pt', '复现 − 官方']
  ];
  items.forEach(function(it){
    var card = node('div', 'kpi');
    card.title = it[3];
    card.appendChild(node('div', 'k', it[0]));
    var v = node('div', 'v', it[1]);
    if(it[2]) v.appendChild(node('span', 'u', it[2]));
    card.appendChild(v);
    box.appendChild(card);
  });
}

function nearestIndex(dates, target, dir){
  var lo = 0, hi = dates.length - 1, res = null;
  while(lo <= hi){
    var mid = (lo + hi) >> 1;
    if(dates[mid] === target) return mid;
    if(dates[mid] < target){ if(dir < 0) res = mid; lo = mid + 1; }
    else { if(dir > 0) res = mid; hi = mid - 1; }
  }
  return res;
}
function eventAreas(){
  var out = [];
  DATA.events.forEach(function(ev){
    var s = nearestIndex(DATA.dates, ev.start, 1);
    var e = nearestIndex(DATA.dates, ev.end, -1);
    if(s === null || e === null || s > e) return;
    out.push([
      {name:ev.name, xAxis:DATA.dates[s], itemStyle:{color:ev.color},
       label:{show:true, position:'insideTop', color:'#c3cfdd', fontSize:10,
              align:ev.label_align || 'center',
              offset:ev.label_offset || [0, 0], formatter:ev.name}},
      {xAxis:DATA.dates[e]}
    ]);
  });
  return out;
}
function buildOption(){
  var selected = {};
  selected[SERIES_OFFICIAL] = true;
  selected[SERIES_DEFAULT] = true;
  selected[SERIES_DIFF] = true;
  DATA.overlay_order.forEach(function(v){ selected[v] = false; });

  var series = [
    {name:SERIES_OFFICIAL, type:'line', data:DATA.official, showSymbol:false,
     lineStyle:{width:2, color:'#f2f6fc'}, itemStyle:{color:'#f2f6fc'},
     connectNulls:false, z:5,
     markArea:{silent:true, data:eventAreas()}},
    {name:SERIES_DEFAULT, type:'line', data:DATA.variants[DATA.default_variant],
     showSymbol:false, lineStyle:{width:2, type:'dashed', color:'#39d3c3'},
     itemStyle:{color:'#39d3c3'}, connectNulls:false, z:6},
    {name:SERIES_DIFF, type:'line', xAxisIndex:1, yAxisIndex:1, data:DATA.diff,
     showSymbol:false, connectNulls:false, z:2,
     lineStyle:{width:1, color:'#e6c98a'},
     itemStyle:{color:'#e6c98a'},
     areaStyle:{color:'#e6c98a', opacity:0.16},
     markLine:{silent:true, symbol:'none', label:{show:false},
       lineStyle:{color:'rgba(255,255,255,.16)', type:'dashed'},
       data:[{yAxis:0}]}}
  ];
  DATA.overlay_order.forEach(function(v){
    var color = OVERLAY_COLORS[v] || '#9aa7b8';
    series.push({name:v, type:'line', data:DATA.variants[v], showSymbol:false,
      lineStyle:{width:1, color:color}, itemStyle:{color:color},
      connectNulls:false, z:4, emphasis:{focus:'series'}});
  });

  return {
    animation:false,
    backgroundColor:'transparent',
    textStyle:{color:'#b9c7d8'},
    grid:[
      {left:46, right:18, top:24, height:'52%', containLabel:false},
      {left:46, right:18, top:'68%', height:'16%', containLabel:false}
    ],
    legend:{bottom:2, type:'plain', itemWidth:14, itemHeight:8, itemGap:10,
      textStyle:{color:'#b9c7d8', fontSize:11}, inactiveColor:'#4a5564',
      selected:selected},
    axisPointer:{link:[{xAxisIndex:'all'}]},
    tooltip:{
      trigger:'axis', axisPointer:{type:'line', lineStyle:{color:'rgba(255,255,255,.2)'}},
      backgroundColor:'rgba(17,23,34,.96)', borderColor:'rgba(255,255,255,.12)',
      textStyle:{color:'#e8eef7', fontSize:12}, confine:true,
      formatter:function(ps){
        if(!ps || !ps.length) return '';
        var html = '<div style="font-size:11px;color:#8b98a9;margin-bottom:4px">'
          + ps[0].axisValue + '</div>';
        ps.forEach(function(p){
          var v = p.value;
          if(v === null || v === undefined) return;
          var val = p.seriesName === SERIES_DIFF
            ? signed(v, 2) : fmt(v, 2);
          html += '<div style="display:flex;justify-content:space-between;gap:14px;line-height:1.55">'
            + '<span>' + p.marker + p.seriesName + '</span>'
            + '<b style="font-variant-numeric:tabular-nums">' + val + '</b></div>';
        });
        return html;
      }
    },
    xAxis:[
      {type:'category', gridIndex:0, data:DATA.dates, boundaryGap:false,
       axisLine:{lineStyle:{color:'rgba(255,255,255,.16)'}},
       axisTick:{show:false}, axisLabel:{show:false}},
      {type:'category', gridIndex:1, data:DATA.dates, boundaryGap:false,
       axisLine:{lineStyle:{color:'rgba(255,255,255,.16)'}},
       axisTick:{show:false},
       axisLabel:{color:'#8b98a9', fontSize:10, hideOverlap:true,
         formatter:function(v){ return String(v).slice(0, 7); }}}
    ],
    yAxis:[
      {type:'value', gridIndex:0, name:'iVIX', scale:true, nameGap:10,
       nameTextStyle:{color:'#8b98a9', fontSize:10, align:'left'},
       axisLabel:{color:'#8b98a9', fontSize:10},
       splitLine:{lineStyle:{color:'rgba(255,255,255,.06)'}}},
      {type:'value', gridIndex:1, name:'差值 pp', scale:false, nameGap:10,
       splitNumber:2, nameTextStyle:{color:'#8b98a9', fontSize:10, align:'left'},
       axisLabel:{color:'#8b98a9', fontSize:9,
         formatter:function(v){ return fmt(v, 1); }},
       splitLine:{lineStyle:{color:'rgba(255,255,255,.05)'}}}
    ],
    dataZoom:[{type:'inside', xAxisIndex:[0, 1], throttle:60}],
    series:series
  };
}

(function(){
  document.title = '官方 iVIX vs 参数化复现 · ' +
    DATA.window.start + '→' + DATA.window.end;
  renderKpis();
  document.getElementById('sub').innerHTML =
    '窗口 <b>' + DATA.window.start + ' → ' + DATA.window.end + '</b>' +
    ' · 官方 <b>' + DATA.n_official + '</b> 日' +
    ' · 同日对齐 <b>' + DATA.kpis.n + '</b> 日' +
    ' · 指标来源 <b>' +
    (DATA.kpi_source === 'report' ? 'reports/ivix_compare.json' : '页面内计算') +
    '</b>';
  var meta = document.getElementById('meta');
  meta.appendChild(node('span', 'tag', '对齐 ' + DATA.n_aligned + ' 日'));
  meta.appendChild(node('span', 'tag', '变体 ' + DATA.variants_present.join(' / ')));
  meta.appendChild(node('span', 'tag', 'default 差值带'));
  document.getElementById('missNote').textContent =
    '缺失日：' + DATA.missing_days.join(' / ') +
    ' 因数据源行权价覆盖缺口跳过，不填充。';

  var el = document.getElementById('chart');
  if(!window.echarts){
    el.style.display = 'none';
    document.getElementById('fallback').style.display = 'block';
    window.__ready = true;
    return;
  }
  var chart = echarts.init(el, null, {renderer:'canvas'});
  chart.setOption(buildOption(), true);
  window.__ready = true;
  var timer = null;
  window.addEventListener('resize', function(){
    clearTimeout(timer);
    timer = setTimeout(function(){ chart.resize(); }, 80);
  });
})();
</script>
</body>
</html>
'''


if __name__ == "__main__":
    sys.exit(main())
