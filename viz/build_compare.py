#!/usr/bin/env python3
"""同日双标的 IV 曲面对比页 + ΔIV 色差曲面。

用法: python3 viz/build_compare.py --day YYYYMMDD --a 510050 --b 510300
          [--src FILE] [--out HTML] [--vendor DIR] [--inline-vendor] [--snapshot]

默认读 $QORA_DATA_DIR/etf_option_iv.parquet，写 $QORA_DATA_DIR/dashboard/compare.html。
网格与插值约定与 viz/build_surface_anim.py 完全一致（共享 viz/surface_grid.py）。
ΔIV = A - B 只在两标的同一 (dte, delta) 网格点都有非 null 观测时计算，否则 null
（不把缺失当 0）。vendor 用相对路径 <script src="vendor/...">，构建时保证
out 同级有 vendor 目录可解析；--inline-vendor 内联成单文件。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import surface_grid
from surface_grid import NAMES, DELTAS
from snapshot_util import capture_snapshot

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
DEFAULT_SRC = DATA / "etf_option_iv.parquet"
DEFAULT_OUT = DATA / "dashboard" / "compare.html"
DEFAULT_VENDOR = _HERE / "vendor"


def parse_day(raw):
    s = str(raw).strip()
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"--day 应为 8 位 YYYYMMDD，收到: {raw!r}")
    return s


def load_merged(src):
    src = Path(src)
    if not src.exists():
        raise SystemExit(f"找不到合并文件 {src}，请先运行 scripts/merge_iv.py")
    df = pd.read_parquet(src)
    if "date" in df.columns:
        df = df.copy()
        df["date"] = pd.to_datetime(df["date"])
    return df


def extract_rows(df, day, underlying):
    """Pure: interpolated DELTAS grid for one (day, underlying); [] if no usable quotes."""
    day_ts = pd.Timestamp(day)
    sub = surface_grid.prepare_calls(df, [day_ts])
    s = sub[sub["underlying"] == underlying]
    if len(s) == 0:
        return []
    return surface_grid.grid_rows(s, day_ts.date())


def diff_iv(rows_a, rows_b):
    """Pure: ΔIV = A - B on the shared (dte, delta) grid.

    Returns rows sorted by DTE over the union of both sides' DTEs, each with the
    17-point DELTAS grid. A cell is the difference only when BOTH sides are
    non-null; otherwise it is None. Missing values are never coerced to 0.
    """
    by_dte_a = {r["dte"]: r["iv"] for r in rows_a}
    by_dte_b = {r["dte"]: r["iv"] for r in rows_b}
    out = []
    for dte in sorted(set(by_dte_a) | set(by_dte_b)):
        va = by_dte_a.get(dte)
        vb = by_dte_b.get(dte)
        vals = []
        for i in range(len(DELTAS)):
            av = None if va is None else va[i]
            bv = None if vb is None else vb[i]
            if av is None or bv is None:
                vals.append(None)
            else:
                vals.append(round(float(av) - float(bv), 2))
        out.append({"dte": dte, "iv": vals})
    return out


def grid_points(rows):
    """Pure: rows -> [[delta, dte, value], ...] for non-null cells (ECharts GL)."""
    pts = []
    for r in rows:
        for j, v in enumerate(r["iv"]):
            if v is not None:
                pts.append([DELTAS[j], r["dte"], v])
    return pts


def _range_from_rows(*row_sets):
    lo, hi = 1e9, -1e9
    for rows in row_sets:
        for r in rows:
            for v in r["iv"]:
                if v is not None:
                    lo = min(lo, v)
                    hi = max(hi, v)
    if lo > hi:
        return None
    return [float(np.floor(lo) - 1), float(np.ceil(hi) + 1)]


def build_payload(df, day, a, b):
    """Pure: validate inputs and build the compare payload.

    Raises ``ValueError`` (friendly, no HTML written) when the day is absent or
    either underlying has no usable observation that day.
    """
    day = parse_day(day)
    if a not in NAMES:
        raise ValueError(f"未知标的 A={a}；可选: {', '.join(NAMES)}")
    if b not in NAMES:
        raise ValueError(f"未知标的 B={b}；可选: {', '.join(NAMES)}")
    if a == b:
        raise ValueError("--a 与 --b 必须是两个不同标的")

    available = sorted({pd.Timestamp(d).strftime("%Y%m%d")
                        for d in pd.to_datetime(df["date"]).unique()})
    if day not in available:
        tail = ", ".join(available[-6:]) if available else "（空）"
        raise ValueError(f"{day} 无数据；最近可用日期: {tail}")

    day_df = df[df["date"] == pd.Timestamp(day)]
    rows_a = extract_rows(day_df, day, a)
    if not rows_a:
        raise ValueError(
            f"{day} 标的 {a} 无有效 call 观测"
            f"（iv>0.002、0.02<Δ<0.99、DTE {surface_grid.DTE_MIN}-{surface_grid.DTE_MAX}）")
    rows_b = extract_rows(day_df, day, b)
    if not rows_b:
        raise ValueError(
            f"{day} 标的 {b} 无有效 call 观测"
            f"（iv>0.002、0.02<Δ<0.99、DTE {surface_grid.DTE_MIN}-{surface_grid.DTE_MAX}）")

    if _range_from_rows(rows_a) is None:
        raise ValueError(f"{day} 标的 {a} 无落在 Δ 0.10–0.90 网格内的观测")
    if _range_from_rows(rows_b) is None:
        raise ValueError(f"{day} 标的 {b} 无落在 Δ 0.10–0.90 网格内的观测")

    zrange = _range_from_rows(rows_a, rows_b)

    rows_diff = diff_iv(rows_a, rows_b)
    dvals = [abs(v) for r in rows_diff for v in r["iv"] if v is not None]
    dmax = max(1.0, float(np.ceil(max(dvals)))) if dvals else 1.0
    all_dte = sorted({r["dte"] for r in rows_a} | {r["dte"] for r in rows_b})

    return {
        "day": day,
        "dayLabel": f"{day[:4]}-{day[4:6]}-{day[6:]}",
        "a": a, "b": b,
        "nameA": NAMES[a], "nameB": NAMES[b],
        "deltas": DELTAS,
        "dteAxis": [all_dte[0] - 10, all_dte[-1] + 10],
        "series": {a: rows_a, b: rows_b, "diff": rows_diff},
        "zrange": zrange,
        "diffRange": [-dmax, dmax],
        "overlap": sum(1 for r in rows_diff for v in r["iv"] if v is not None),
    }


def _script_tags(inline_vendor, vendor):
    if inline_vendor:
        chunks = []
        for name in ("echarts.min.js", "echarts-gl.min.js"):
            js = Path(vendor) / name
            if not js.exists():
                raise SystemExit(f"--inline-vendor 需要 {js}")
            chunks.append("<script>" + js.read_text(encoding="utf-8") + "</script>")
        return "\n".join(chunks)
    return ('<script src="vendor/echarts.min.js"></script>\n'
            '<script src="vendor/echarts-gl.min.js"></script>')


def _ensure_local_vendor(vendor, out):
    """Copy vendor js next to the HTML so the relative src resolves from dashboard/."""
    vendor = Path(vendor)
    target = Path(out).parent / "vendor"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("echarts.min.js", "echarts-gl.min.js"):
        src = vendor / name
        if not src.exists():
            raise SystemExit(f"缺少 vendor 文件 {src}（或改用 --inline-vendor）")
        dst = target / name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)


HTML = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=5,viewport-fit=cover">
<meta name="theme-color" content="#0e1116">
<title>IV 曲面对比 · ETF 期权</title>
<style>
  :root{
    --bg:#0e1116; --card:#151b24; --card2:#111722; --line:rgba(255,255,255,.07);
    --txt:#e8eef7; --dim:#8b98a9; --dim2:#63707f; --accent:#39d3c3;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html,body{margin:0;padding:0;background:var(--bg);color:var(--txt);
    font-family:system-ui,-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif;
    overflow-x:hidden;width:100%}
  body{padding:13px 12px calc(18px + env(safe-area-inset-bottom))}
  .wrap{width:100%;max-width:760px;margin:0 auto}
  header{margin-bottom:10px}
  .eyebrow{font-size:11px;letter-spacing:.13em;color:var(--dim2);text-transform:uppercase;margin-bottom:5px}
  h1{font-size:20px;line-height:1.15;margin:0;font-weight:650;letter-spacing:-.01em}
  h1 span{color:var(--accent)}
  .sub{font-size:13px;color:#b9c7d8;margin-top:7px;font-variant-numeric:tabular-nums}
  .sub b{color:#fff;font-weight:600}
  .card{background:linear-gradient(180deg,var(--card),var(--card2));border:1px solid var(--line);
    border-radius:15px;overflow:hidden;margin-bottom:11px}
  .card-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px 0}
  .card-hd .t{font-size:12.5px;font-weight:600;color:#dce6f2}
  .card-hd .t em{font-style:normal;color:var(--dim2);font-weight:400;font-size:11.5px;margin-left:5px}
  .hint{font-size:11px;color:var(--dim2);white-space:nowrap}
  .chart{width:100%;height:46vh;min-height:260px;max-height:420px}
  .fallback{display:none;padding:14px;font-size:12px;line-height:1.6;color:#e6c98a;
    background:rgba(230,201,138,.08);border-top:1px solid rgba(230,201,138,.18)}
  .legend{display:flex;align-items:center;gap:8px;padding:0 12px 11px;font-size:11px;color:var(--dim2);
    font-variant-numeric:tabular-nums}
  .bar{flex:1;height:6px;border-radius:3px}
  .bar.viridis{background:linear-gradient(90deg,#440154,#414487,#2a788e,#22a884,#7ad151,#fde725)}
  .bar.diverging{background:linear-gradient(90deg,#2b6cb0,#63b3ed,#cbd5e0,#feb2b2,#e53e3e)}
  .meta{display:flex;flex-wrap:wrap;gap:6px;padding:0 12px 11px;font-size:11.5px;color:var(--dim)}
  .tag{background:#1a2230;border:1px solid var(--line);border-radius:6px;padding:3px 6px;font-variant-numeric:tabular-nums}
  .tag i{color:var(--accent);font-style:normal}
  footer{font-size:11px;color:var(--dim2);line-height:1.65;padding:0 2px}
  @media (min-width:560px){ .chart{height:42vh} }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="eyebrow">ETF OPTION · CROSS-SECTION</div>
    <h1>IV 曲面对比<span> · ΔIV</span></h1>
    <div class="sub" id="daySub">--</div>
  </header>

  <div class="card">
    <div class="card-hd"><div class="t" id="tA">IV 曲面</div><div class="hint">拖动旋转</div></div>
    <div id="chartA" class="chart"></div>
    <div id="fbA" class="fallback">当前环境不支持 WebGL，已隐藏该曲面。</div>
    <div class="legend"><span id="legA0">--</span><div class="bar viridis"></div><span id="legA1">--</span></div>
  </div>

  <div class="card">
    <div class="card-hd"><div class="t" id="tB">IV 曲面</div><div class="hint">拖动旋转</div></div>
    <div id="chartB" class="chart"></div>
    <div id="fbB" class="fallback">当前环境不支持 WebGL，已隐藏该曲面。</div>
    <div class="legend"><span id="legB0">--</span><div class="bar viridis"></div><span id="legB1">--</span></div>
  </div>

  <div class="card">
    <div class="card-hd"><div class="t">ΔIV 色差 <em>A − B</em></div><div class="hint">蓝负 / 红正</div></div>
    <div id="chartD" class="chart"></div>
    <div id="fbD" class="fallback">当前环境不支持 WebGL，已隐藏该曲面。</div>
    <div class="legend"><span id="legD0">--</span><div class="bar diverging"></div><span id="legD1">--</span></div>
  </div>

  <div class="card">
    <div class="meta" id="meta"></div>
  </div>

  <footer>取 call 侧 IV&gt;0、0.02&lt;Δ&lt;0.99 的报价，按 (date, 标的, 到期, Δ) 去重后线性插值到 |Δ| 0.10–0.90（步长 0.05，17 点）；DTE 20–240 天，未覆盖的格留空。ΔIV = A − B，仅在两标的同一 (DTE, Δ) 网格点均有观测时计算，缺失处留空（不按 0 处理）。IV 单位为百分数。</footer>
</div>

<script src="vendor/echarts.min.js"></script>
<script src="vendor/echarts-gl.min.js"></script>
<script>
window.__errors = [];
window.onerror = function(msg, src, line, col, err){
  window.__errors.push(String(msg) + ' @' + String(src||'') + ':' + line);
  return false;
};
var DATA = __DATA__;
var VIRIDIS = ['#440154','#482878','#3e4989','#31688e','#26828e','#1f9e89','#35b779','#6ece58','#b5de2b','#fde725'];
var DIVERGING = ['#2b6cb0','#63b3ed','#cbd5e0','#feb2b2','#e53e3e'];
var DELTAS = DATA.deltas;

function hasWebGL(){
  try{
    var c=document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl')||c.getContext('experimental-webgl')));
  }catch(e){ return false; }
}
function pts(rows){
  var arr=[];
  for(var i=0;i<rows.length;i++){
    var r=rows[i];
    for(var j=0;j<DELTAS.length;j++){
      var v=r.iv[j];
      if(v!==null && v!==undefined && isFinite(v)) arr.push([DELTAS[j], r.dte, v]);
    }
  }
  return arr;
}
function makeOption(zmin, zmax, colors, kind){
  var zname = kind==='diff' ? 'ΔIV pp' : 'IV %';
  return {
    backgroundColor:'transparent',
    animation:false,
    visualMap:{show:false, dimension:2, min:zmin, max:zmax,
      inRange:{color:colors}},
    tooltip:{backgroundColor:'rgba(14,17,22,.94)', borderColor:'rgba(57,211,195,.35)',
      textStyle:{color:'#e8eef7', fontSize:12},
      formatter:function(p){
        var v=p.value, z=Number(v[2]);
        var ztxt = kind==='diff' ? ((z>0?'+':'')+z.toFixed(2)+' pp') : (z.toFixed(2)+'%');
        return '|Δ| '+Number(v[0]).toFixed(2)+'<br>DTE '+v[1]+' 天<br>'
          +(kind==='diff'?'ΔIV ':'IV ')+ztxt;
      }},
    xAxis3D:{type:'value', name:'|Δ|', min:0.05, max:0.95, nameGap:12,
      nameTextStyle:{color:'#9fadbe', fontSize:11},
      axisLine:{lineStyle:{color:'#2b3542'}},
      axisLabel:{color:'#8b98a9', fontSize:11, formatter:function(v){return Number(v).toFixed(1);}},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    yAxis3D:{type:'value', name:'DTE', min:DATA.dteAxis[0], max:DATA.dteAxis[1], nameGap:12,
      nameTextStyle:{color:'#9fadbe', fontSize:11},
      axisLine:{lineStyle:{color:'#2b3542'}},
      axisLabel:{color:'#8b98a9', fontSize:11},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    zAxis3D:{type:'value', name:zname, min:zmin, max:zmax, nameGap:10,
      nameTextStyle:{color:'#9fadbe', fontSize:11},
      axisLine:{lineStyle:{color:'#2b3542'}},
      axisLabel:{color:'#8b98a9', fontSize:11},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    grid3D:{boxWidth:92, boxDepth:74, boxHeight:62, environment:'#0e1116',
      axisPointer:{show:false},
      light:{main:{intensity:1.15, shadow:true, shadowQuality:'low', alpha:42, beta:28},
             ambient:{intensity:0.45}},
      viewControl:{projection:'perspective', autoRotate:false, distance:230,
        alpha:34, beta:26, minAlpha:-10, maxAlpha:80,
        rotateSensitivity:1.4, zoomSensitivity:1.2, panSensitivity:0}},
    series:[{type:'surface', name:(kind==='diff'?'ΔIV':'IV'), data:[],
      shading:'color', wireframe:{show:false},
      itemStyle:{opacity:0.97}, emphasis:{itemStyle:{color:'#ffffff'}}}]
  };
}
function initChart(id, rows, zmin, zmax, colors, kind, fb){
  var el=document.getElementById(id);
  if(!window.echarts || !window.echarts.graphic || !hasWebGL()){
    el.style.display='none';
    document.getElementById(fb).style.display='block';
    return null;
  }
  var c=echarts.init(el, null, {renderer:'canvas'});
  var opt=makeOption(zmin, zmax, colors, kind);
  opt.series[0].data=pts(rows);
  c.setOption(opt, true);
  return c;
}

document.title = DATA.dayLabel + ' · ' + DATA.nameA + ' vs ' + DATA.nameB + ' · IV 对比';
document.getElementById('daySub').innerHTML =
  DATA.dayLabel + ' · <b>' + DATA.nameA + '</b> vs <b>' + DATA.nameB + '</b>';
document.getElementById('tA').innerHTML = 'IV 曲面 <em>'+DATA.nameA+'</em>';
document.getElementById('tB').innerHTML = 'IV 曲面 <em>'+DATA.nameB+'</em>';
document.getElementById('legA0').textContent = DATA.zrange[0].toFixed(0)+'%';
document.getElementById('legA1').textContent = DATA.zrange[1].toFixed(0)+'%';
document.getElementById('legB0').textContent = DATA.zrange[0].toFixed(0)+'%';
document.getElementById('legB1').textContent = DATA.zrange[1].toFixed(0)+'%';
document.getElementById('legD0').textContent = DATA.diffRange[0].toFixed(1)+' pp';
document.getElementById('legD1').textContent = '+'+DATA.diffRange[1].toFixed(1)+' pp';
document.getElementById('meta').innerHTML =
  '<span class="tag">日期 <i>'+DATA.dayLabel+'</i></span>' +
  '<span class="tag">ΔIV 重叠点 <i>'+DATA.overlap+'</i></span>' +
  '<span class="tag">IV 轴 <i>'+DATA.zrange[0].toFixed(0)+'–'+DATA.zrange[1].toFixed(0)+'%</i></span>' +
  '<span class="tag">ΔIV 轴 <i>'+DATA.diffRange[0].toFixed(1)+'…+'+DATA.diffRange[1].toFixed(1)+' pp</i></span>';

var charts=[];
charts.push(initChart('chartA', DATA.series[DATA.a], DATA.zrange[0], DATA.zrange[1], VIRIDIS, 'iv', 'fbA'));
charts.push(initChart('chartB', DATA.series[DATA.b], DATA.zrange[0], DATA.zrange[1], VIRIDIS, 'iv', 'fbB'));
charts.push(initChart('chartD', DATA.series.diff, DATA.diffRange[0], DATA.diffRange[1], DIVERGING, 'diff', 'fbD'));
window.__ready = true;
window.addEventListener('resize', function(){
  setTimeout(function(){ charts.forEach(function(c){ if(c) c.resize(); }); }, 60);
});
</script>
</body>
</html>
'''

_EXTERNAL = ('<script src="vendor/echarts.min.js"></script>\n'
             '<script src="vendor/echarts-gl.min.js"></script>')


def render_html(payload, *, inline_vendor, vendor, out):
    data_js = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    html = HTML.replace("__DATA__", data_js)
    html = html.replace(_EXTERNAL, _script_tags(inline_vendor, vendor))
    if not inline_vendor:
        _ensure_local_vendor(vendor, out)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out, len(html)


def main(argv=None):
    ap = argparse.ArgumentParser(description="同日双标的 IV 曲面对比 + ΔIV 色差曲面")
    ap.add_argument("--day", required=True, help="交易日 YYYYMMDD")
    ap.add_argument("--a", required=True, help="标的 A（如 510050）")
    ap.add_argument("--b", required=True, help="标的 B（如 510300）")
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="合并后的 parquet")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出 HTML")
    ap.add_argument("--vendor", default=str(DEFAULT_VENDOR), help="echarts vendor 目录")
    ap.add_argument("--inline-vendor", action="store_true",
                    help="把 vendor 内联进 HTML，生成单文件零依赖")
    ap.add_argument("--snapshot", action="store_true",
                    help="生成后整页截图到 $QORA_DATA_DIR/snapshots/")
    args = ap.parse_args(argv)

    df = load_merged(args.src)
    try:
        payload = build_payload(df, args.day, args.a, args.b)
    except ValueError as exc:
        raise SystemExit(f"对比页生成失败：{exc}")

    out, size = render_html(payload, inline_vendor=args.inline_vendor,
                            vendor=args.vendor, out=args.out)
    print("wrote", out, f"{size/1024:.1f} KB")
    print(f"day {payload['day']} · {payload['nameA']}({payload['a']}) vs "
          f"{payload['nameB']}({payload['b']})")
    print(f"ΔIV 重叠点 {payload['overlap']}；IV 轴 {payload['zrange']}；"
          f"ΔIV 轴 {payload['diffRange']}")

    if args.snapshot:
        snap = DATA / "snapshots" / (
            f"snapshot_compare_{payload['day']}_{payload['a']}_{payload['b']}.png")
        capture_snapshot(Path(out).resolve().as_uri(), snap,
                         viewport=(390, 844), device_scale_factor=2, full_page=True)
        print("wrote", snap)
    return 0


if __name__ == "__main__":
    sys.exit(main())
