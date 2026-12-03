"""Build an animated IV surface page from a merged etf_option_iv parquet.

用法: python3 viz/build_surface_anim.py [--src FILE] [--out HTML]
          [--vendor DIR] [--days N] [--inline-vendor]

默认读 $QORA_DATA_DIR/etf_option_iv.parquet，写 $QORA_DATA_DIR/dashboard/surface_anim.html，
HTML 内 <script src="vendor/..."> 为相对路径。--inline-vendor 可把两个 js 内联成单文件。
"""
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

from surface_grid import (NAMES, DELTAS, prepare_calls, grid_rows,
                          atm30_from_rows)
from snapshot_util import add_snapshot_argument, parse_snapshot_arg, capture_snapshot

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
DEFAULT_SRC = DATA / "etf_option_iv.parquet"
DEFAULT_OUT = DATA / "dashboard" / "surface_anim.html"

_ap = argparse.ArgumentParser(description="生成 IV 曲面动画 HTML")
_ap.add_argument("--src", default=str(DEFAULT_SRC), help="合并后的 parquet")
_ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出 HTML")
_ap.add_argument("--vendor", default=str(Path(__file__).resolve().parent / "vendor"),
                 help="echarts vendor 目录（默认 viz/vendor）")
_ap.add_argument("--days", type=int, default=60, help="回放交易日数（默认 60）")
_ap.add_argument("--inline-vendor", action="store_true",
                 help="把 vendor 内联进 HTML，生成单文件零依赖")
add_snapshot_argument(_ap)
args = _ap.parse_args()

SRC, OUT, VENDOR = Path(args.src), Path(args.out), Path(args.vendor)
if not SRC.exists():
    raise SystemExit(f"找不到合并文件 {SRC}，请先运行 scripts/merge_iv.py")

df = pd.read_parquet(SRC)
dates = sorted(df.date.unique())[-args.days:]
date_labels = [str(pd.Timestamp(d).to_pydatetime().date()) for d in dates]

# partial 日集合（数据不全）与 qc 标记行数：只对回放窗口内日期统计 qc，
# 供 datebox 角标与 tooltip 展示。曲面/散点是插值网格，无法逐点设 opacity，
# 因此选择「payload 带 qc 计数 + 角标/tooltip 标注」这一最小侵入且真实可见方案。
partial_dates = []
if "partial" in df.columns:
    pmask = df["partial"].fillna(False).astype(bool)
    partial_dates = sorted({str(pd.Timestamp(d).to_pydatetime().date())
                            for d in df.loc[pmask, "date"].unique()})

qc_counts = {}
if "qc_flag" in df.columns:
    qflag = df["qc_flag"].fillna("").astype(str).str.strip()
    qdf = df[qflag.ne("")]
    window = set(date_labels)
    if len(qdf):
        for (qday, qu), qn in qdf.groupby(["date", "underlying"], observed=True).size().items():
            ds = str(pd.Timestamp(qday).to_pydatetime().date())
            if ds in window:
                qc_counts.setdefault(ds, {})[str(qu)] = int(qn)

sub = prepare_calls(df, dates)

frames, atm = [], {u: [] for u in NAMES}
zmin = {u: 1e9 for u in NAMES}; zmax = {u: -1e9 for u in NAMES}
rowcounts, valid_tot, cell_tot, global_dte = [], 0, 0, []

for day_ts in dates:
    day = pd.Timestamp(day_ts).to_pydatetime().date()
    frame = {'date': str(day), 'series': {}}
    for u in NAMES:
        s = sub[(sub.date == day_ts) & (sub.underlying == u)]
        rows = grid_rows(s, day)
        frame['series'][u] = {'rows': rows}
        rowcounts.append(len(rows))
        for r in rows:
            global_dte.append(r['dte'])
            for v in r['iv']:
                cell_tot += 1
                if v is not None:
                    valid_tot += 1
                    zmin[u] = min(zmin[u], v); zmax[u] = max(zmax[u], v)
        # ATM30: |delta|=0.50 column, interpolate across expiries to 30 DTE
        # (clamped to nearest expiry when 30d is outside the listed coverage)
        atm[u].append(atm30_from_rows(rows))
    frames.append(frame)

dte_lo, dte_hi = min(global_dte), max(global_dte)
zr = {u: [float(np.floor(zmin[u]) - 1), float(np.ceil(zmax[u]) + 1)] for u in NAMES}

payload = {
    'dates': date_labels,
    'deltas': DELTAS, 'names': NAMES, 'zrange': zr,
    'dteAxis': [dte_lo, dte_hi], 'atm': atm, 'frames': frames,
    'partialDates': partial_dates,
    'qcDates': sorted(qc_counts.keys()),
    'qcCounts': qc_counts,
}
data_js = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))

HTML = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=5,viewport-fit=cover">
<meta name="theme-color" content="#0e1116">
<title>IV 曲面 60 日动画 · ETF 期权</title>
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
  header{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;margin-bottom:10px}
  .eyebrow{font-size:11px;letter-spacing:.13em;color:var(--dim2);text-transform:uppercase;margin-bottom:5px}
  h1{font-size:20px;line-height:1.15;margin:0;font-weight:650;letter-spacing:-.01em}
  h1 span{color:var(--accent)}
  .datebox{text-align:right;flex:0 0 auto}
  .datebox .d{font-size:22px;line-height:1;font-weight:650;font-variant-numeric:tabular-nums;
    letter-spacing:-.02em;color:#fff}
  .datebox .l{font-size:11px;color:var(--dim2);margin-top:5px}
  .datebox .flag{font-size:10px;line-height:1.25;color:#e6a23c;margin-top:4px;font-weight:600}
  .datebox .qc{font-size:10px;line-height:1.25;color:#d9a441;margin-top:2px}
  .pills{display:grid;grid-template-columns:repeat(5,1fr);gap:5px;margin:0 0 10px}
  .pill{padding:7px 2px;border-radius:10px;border:1px solid var(--line);
    background:#161d27;color:#a9b6c7;font-weight:500;transition:.18s;cursor:pointer;
    display:flex;flex-direction:column;align-items:center;gap:3px;min-width:0}
  .pill b{font-weight:650;color:#cbd6e4;font-size:11px;letter-spacing:.01em;
    font-variant-numeric:tabular-nums}
  .pill i{font-style:normal;font-size:10px;line-height:1;color:#7f8d9e;white-space:nowrap;
    overflow:hidden;text-overflow:ellipsis;max-width:100%}
  .pill.on i{color:#9fe9df}
  .pill.on{background:linear-gradient(160deg,#1d3b3a,#173029);border-color:rgba(57,211,195,.5);color:#eafffb;
    box-shadow:0 0 0 1px rgba(57,211,195,.12),0 6px 18px -10px rgba(57,211,195,.7)}
  .pill.on b{color:var(--accent)}
  .card{background:linear-gradient(180deg,var(--card),var(--card2));border:1px solid var(--line);
    border-radius:15px;overflow:hidden;margin-bottom:11px}
  .card-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px 0}
  .card-hd .t{font-size:12.5px;font-weight:600;color:#dce6f2}
  .card-hd .t em{font-style:normal;color:var(--dim2);font-weight:400;font-size:11.5px;margin-left:5px}
  .hint{font-size:11px;color:var(--dim2);white-space:nowrap}
  #chart3d{width:100%;height:58vh;min-height:280px;max-height:520px}
  #fallback{display:none;padding:14px;font-size:12px;line-height:1.6;color:#e6c98a;
    background:rgba(230,201,138,.08);border-top:1px solid rgba(230,201,138,.18)}
  .meta{display:flex;flex-wrap:wrap;gap:6px;padding:0 12px 11px;font-size:11.5px;color:var(--dim)}
  .tag{background:#1a2230;border:1px solid var(--line);border-radius:6px;padding:3px 6px;font-variant-numeric:tabular-nums}
  .tag i{color:var(--accent);font-style:normal}
  .tag.warn{background:rgba(230,162,60,.12);border-color:rgba(230,162,60,.4);color:#e6b25a}
  .tag.warn i{color:#ffd28a}
  /* controls */
  .ctrl{padding:10px 12px 11px}
  .ctrl-row{display:flex;align-items:center;gap:9px}
  .play{flex:0 0 auto;width:38px;height:38px;border-radius:11px;border:1px solid rgba(57,211,195,.45);
    background:linear-gradient(160deg,#1d3b3a,#17292a);color:#eafffb;font-size:13px;line-height:1;
    display:flex;align-items:center;justify-content:center;cursor:pointer;padding:0}
  .play:active{transform:scale(.96)}
  .play .ico{display:block;font-size:14px}
  .sliderwrap{flex:1 1 auto;min-width:0}
  input[type=range]{-webkit-appearance:none;appearance:none;width:100%;height:22px;background:transparent;
    margin:0;display:block;cursor:pointer}
  input[type=range]::-webkit-slider-runnable-track{height:4px;border-radius:3px;
    background:linear-gradient(90deg,rgba(57,211,195,.75) 0%,rgba(57,211,195,.75) var(--p,0%),#232c38 var(--p,0%),#232c38 100%)}
  input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:14px;height:14px;border-radius:50%;
    background:#e9fffb;border:2px solid #39d3c3;margin-top:-5px;box-shadow:0 2px 8px rgba(0,0,0,.5)}
  input[type=range]::-moz-range-track{height:4px;border-radius:3px;background:#232c38}
  input[type=range]::-moz-range-thumb{width:12px;height:12px;border-radius:50%;background:#e9fffb;border:2px solid #39d3c3}
  .speeds{display:flex;gap:4px;flex:0 0 auto}
  .sp{font-size:11px;padding:7px 7px;border-radius:8px;border:1px solid var(--line);background:#161d27;
    color:#8b98a9;cursor:pointer;line-height:1;font-variant-numeric:tabular-nums;min-width:31px}
  .sp.on{background:#1b3130;border-color:rgba(57,211,195,.45);color:#d9fbf6}
  .ctrl-meta{display:flex;justify-content:space-between;gap:8px;margin-top:7px;font-size:11px;color:var(--dim2);
    font-variant-numeric:tabular-nums}
  .ctrl-meta b{color:#b9c7d8;font-weight:600}
  #line{width:100%;height:150px}
  .legend{display:flex;align-items:center;gap:8px;padding:0 12px 11px;font-size:11px;color:var(--dim2);
    font-variant-numeric:tabular-nums}
  .bar{flex:1;height:6px;border-radius:3px;
    background:linear-gradient(90deg,#440154,#414487,#2a788e,#22a884,#7ad151,#fde725)}
  footer{font-size:11px;color:var(--dim2);line-height:1.65;padding:0 2px}
  @media (min-width:560px){ #chart3d{height:52vh} }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="eyebrow">ETF OPTION · 60-DAY SURFACE</div>
      <h1>IV 曲面<span> 60 日回放</span></h1>
    </div>
    <div class="datebox">
      <div class="d" id="dateBig">----</div>
      <div class="l" id="dateSub">--</div>
      <div class="flag" id="dateFlag" style="display:none">该日数据不全</div>
      <div class="qc" id="dateQc" style="display:none"></div>
    </div>
  </header>

  <div class="pills" id="pills"></div>

  <div class="card">
    <div class="card-hd">
      <div class="t" id="title3d">IV 曲面 <em id="sub3d"></em></div>
      <div class="hint">拖动旋转</div>
    </div>
    <div id="chart3d"></div>
    <div id="fallback">当前环境不支持 WebGL，3D 曲面已隐藏。下方 ATM30 IV 走势与播放控制仍可正常使用。</div>
    <div class="meta" id="meta"></div>
    <div class="legend"><span id="legMin">--</span><div class="bar"></div><span id="legMax">--</span></div>
  </div>

  <div class="card ctrl">
    <div class="ctrl-row">
      <button class="play" id="play" aria-label="播放或暂停"><span class="ico" id="playIco">❚❚</span></button>
      <div class="sliderwrap">
        <input type="range" id="slider" min="1" max="60" value="1" step="1" aria-label="进度">
      </div>
      <div class="speeds">
        <button class="sp" data-s="2">2fps</button>
        <button class="sp on" data-s="4">4fps</button>
        <button class="sp" data-s="8">8fps</button>
      </div>
    </div>
    <div class="ctrl-meta">
      <span>第 <b id="idxTxt">1</b> / 60 帧 · <b id="dateTxt">--</b></span>
      <span id="playTxt">播放中</span>
    </div>
  </div>

  <div class="card">
    <div class="card-hd">
      <div class="t">ATM30 IV 走势 <em>最近 60 个交易日</em></div>
      <div class="hint" id="lineHint">--</div>
    </div>
    <div id="line"></div>
  </div>

  <footer>数据：etf_option_iv.parquet。取 call 侧 IV&gt;0、0.02&lt;Δ&lt;0.99 的报价，按 Δ 排序去重后线性插值到 |Δ| 0.10–0.90（步长 0.05，17 点）；每个交易日取 DTE 20–240 天的到期月（按第 4 个周三计，通常 4 个），报价未覆盖的格留空。ATM30 = |Δ|0.50 的 IV 跨期限插值到 30 天。Z 轴与配色在 60 日内固定，便于跨日比较。</footer>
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
var DELTAS = DATA.deltas, ND = DATA.frames.length;
var SHORT = {'510050':'上证50','510300':'沪深300','510500':'中证500','588000':'科创50','588080':'科创板'};
var CUR = '510050', IDX = 0, PLAYING = true, SPEED = 4, TIMER = null;
var c3d = null, cline = null, webgl = true;
window.__frameIdx = 0;
window.__frameDate = DATA.dates[0];
window.__playing = true;
window.__ticks = 0;

/* Optional deep-link: file://...surface_anim.html#day=2026-12-02&u=510050
   opens that frame/underlying and pauses. No hash => original autoplay. */
function parseHash(){
  var out = {};
  var h = (window.location.hash || '').replace(/^#/, '');
  if(!h) return out;
  h.split('&').forEach(function(kv){
    if(!kv) return;
    var i = kv.indexOf('=');
    var k = i >= 0 ? kv.slice(0, i) : kv;
    var v = i >= 0 ? kv.slice(i + 1) : '';
    try{ out[decodeURIComponent(k)] = decodeURIComponent(v); }catch(e){ out[k] = v; }
  });
  return out;
}

function qcCount(day, u){
  var m = DATA.qcCounts || {}, row = m[day];
  return (row && row[u]) ? row[u] : 0;
}

function lerpColor(a,b,t){
  function hx(h){return [parseInt(h.slice(1,3),16),parseInt(h.slice(3,5),16),parseInt(h.slice(5,7),16)];}
  var A=hx(a),B=hx(b);
  return 'rgb('+A.map(function(v,i){return Math.round(v+(B[i]-v)*t);}).join(',')+')';
}
function hasWebGL(){
  try{
    var c=document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl')||c.getContext('experimental-webgl')));
  }catch(e){ return false; }
}

/* ---------- data ---------- */
var PTS = {};
function pts(u, fi){
  var k = u + '|' + fi;
  if(PTS[k]) return PTS[k];
  var rows = DATA.frames[fi].series[u].rows, arr = [];
  for(var i=0;i<rows.length;i++){
    var r = rows[i];
    for(var j=0;j<DELTAS.length;j++){
      var v = r.iv[j];
      if(v!==null && v!==undefined && isFinite(v)) arr.push([DELTAS[j], r.dte, v]);
    }
  }
  PTS[k] = arr;
  return arr;
}

/* ---------- pills ---------- */
function buildPills(){
  var box = document.getElementById('pills');
  Object.keys(DATA.names).forEach(function(u){
    var b = document.createElement('button');
    b.className = 'pill'; b.dataset.u = u;
    b.innerHTML = '<b>'+u+'</b><i>'+SHORT[u]+'</i>';
    b.onclick = function(){ pick(u); };
    box.appendChild(b);
  });
}

/* ---------- 3D ---------- */
function init3d(){
  var el = document.getElementById('chart3d');
  if(!window.echarts || !window.echarts.graphic || !hasWebGL()){
    webgl = false;
    el.style.display = 'none';
    document.getElementById('fallback').style.display = 'block';
    return;
  }
  c3d = echarts.init(el, null, {renderer:'canvas'});
  var z = DATA.zrange[CUR];
  c3d.setOption(base3d(z), true);
}

function base3d(z){
  return {
    backgroundColor:'transparent',
    animation:false,
    visualMap:{show:false, dimension:2, min:z[0], max:z[1],
      inRange:{color:['#440154','#3e4989','#26828e','#1f9e89','#6ece58','#b5de2b','#fde725']}},
    tooltip:{backgroundColor:'rgba(14,17,22,.94)', borderColor:'rgba(57,211,195,.35)',
      textStyle:{color:'#e8eef7', fontSize:12},
      formatter:function(p){
        var v = p.value;
        var nq = qcCount(DATA.dates[IDX], CUR);
        return '|Δ| '+Number(v[0]).toFixed(2)+'<br>DTE '+v[1]+' 天<br>IV '+Number(v[2]).toFixed(2)+'%'
          + (nq>0 ? '<br><span style="color:#e6b25a">qc 标记 '+nq+' 行</span>' : '');
      }},
    xAxis3D:{type:'value', name:'|Δ|', min:0.05, max:0.95, nameGap:12,
      nameTextStyle:{color:'#9fadbe', fontSize:11},
      axisLine:{lineStyle:{color:'#2b3542'}},
      axisLabel:{color:'#8b98a9', fontSize:11, formatter:function(v){return Number(v).toFixed(1);}},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    yAxis3D:{type:'value', name:'DTE', min:DATA.dteAxis[0]-10, max:DATA.dteAxis[1]+10, nameGap:12,
      nameTextStyle:{color:'#9fadbe', fontSize:11},
      axisLine:{lineStyle:{color:'#2b3542'}},
      axisLabel:{color:'#8b98a9', fontSize:11},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    zAxis3D:{type:'value', name:'IV %', min:z[0], max:z[1], nameGap:10,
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
    series:[{type:'surface', name:'IV', data:[], shading:'color', wireframe:{show:false},
      itemStyle:{opacity:0.97}, emphasis:{itemStyle:{color:'#ffffff'}}}]
  };
}

function draw3d(){
  if(!c3d) return;
  c3d.setOption({series:[{data: pts(CUR, IDX)}]}, false, true);
}

/* ---------- line chart (ATM30) ---------- */
function lineOption(u){
  var v = DATA.atm[u];
  return {
    animation:false,
    backgroundColor:'transparent',
    grid:{left:38, right:12, top:12, bottom:22},
    tooltip:{trigger:'axis', backgroundColor:'rgba(14,17,22,.94)',
      borderColor:'rgba(57,211,195,.35)', textStyle:{color:'#e8eef7', fontSize:12},
      formatter:function(p){
        var it = p[0];
        var di = (it.dataIndex!=null) ? it.dataIndex : DATA.dates.indexOf(it.axisValue);
        var nq = (di>=0) ? qcCount(DATA.dates[di], CUR) : 0;
        return it.axisValue + '<br>ATM30 IV <b>' + (it.value==null?'--':it.value.toFixed(2)+'%') + '</b>'
          + (nq>0 ? '<br><span style="color:#e6b25a">qc 标记 '+nq+' 行</span>' : '');
      }},
    xAxis:{type:'category', data:DATA.dates, boundaryGap:false,
      axisLine:{lineStyle:{color:'#2b3542'}}, axisTick:{show:false},
      axisLabel:{color:'#8b98a9', fontSize:10, interval:14,
        formatter:function(v){return String(v).slice(5);}}},
    yAxis:{type:'value', scale:true,
      axisLine:{show:false}, axisTick:{show:false},
      axisLabel:{color:'#8b98a9', fontSize:10},
      splitLine:{lineStyle:{color:'#1b232e'}}},
    series:[{
      type:'line', data:v, smooth:0.25, symbol:'none', connectNulls:true,
      lineStyle:{width:1.8, color:'#39d3c3'},
      areaStyle:{color:{type:'linear', x:0,y:0,x2:0,y2:1,
        colorStops:[{offset:0,color:'rgba(57,211,195,.28)'},{offset:1,color:'rgba(57,211,195,0)'}]}},
      markLine:{silent:true, symbol:'none', animation:false,
        label:{show:true, position:'end', color:'#e9fffb', fontSize:10,
          formatter:function(p){return p.name;}, backgroundColor:'rgba(57,211,195,.22)',
          padding:[2,4], borderRadius:3},
        lineStyle:{color:'#39d3c3', width:1, type:'solid'},
        data:[{xAxis:0, name:DATA.dates[0]}]}
    }]
  };
}

function drawLine(full){
  if(!cline) return;
  if(full){ cline.setOption(lineOption(CUR), true); return; }
  cline.setOption({series:[{markLine:{data:[{xAxis:IDX, name:DATA.dates[IDX]}]}}]});
}

/* ---------- frame ---------- */
function setFrame(fi, fromSlider){
  IDX = ((fi % ND) + ND) % ND;
  window.__frameIdx = IDX;
  window.__frameDate = DATA.dates[IDX];
  window.__ticks++;
  var d = DATA.dates[IDX];
  document.getElementById('dateBig').textContent = d.slice(5);
  document.getElementById('dateSub').textContent = d.slice(0,4) + ' · 第 ' + (IDX+1) + '/60 日';
  var isPartial = (DATA.partialDates || []).indexOf(d) >= 0;
  document.getElementById('dateFlag').style.display = isPartial ? 'block' : 'none';
  var nqDay = qcCount(d, CUR), qcEl = document.getElementById('dateQc');
  if(nqDay > 0){
    qcEl.textContent = '⚠ ' + nqDay + ' 行质检标记';
    qcEl.style.display = 'block';
  }else{
    qcEl.style.display = 'none';
  }
  document.getElementById('dateTxt').textContent = d;
  document.getElementById('idxTxt').textContent = String(IDX+1);
  var sl = document.getElementById('slider');
  sl.value = String(IDX+1);
  sl.style.setProperty('--p', ((IDX)/(ND-1)*100).toFixed(2) + '%');
  var rows = DATA.frames[IDX].series[CUR].rows;
  var nv = 0, cs = 0;
  rows.forEach(function(r){ r.iv.forEach(function(v){ cs++; if(v!==null&&v!==undefined) nv++; }); });
  document.getElementById('meta').innerHTML =
    '<span class="tag">到期月 <i>'+rows.length+'</i></span>' +
    '<span class="tag">DTE <i>'+(rows.length?rows[0].dte+'–'+rows[rows.length-1].dte:'--')+'</i> 天</span>' +
    '<span class="tag">Δ 网格 <i>0.10–0.90</i></span>' +
    '<span class="tag">有效点 <i>'+nv+'/'+cs+'</i></span>' +
    (nqDay>0 ? '<span class="tag warn">qc 标记 <i>'+nqDay+'</i></span>' : '') +
    '<span class="tag">IV 轴 <i>'+DATA.zrange[CUR][0].toFixed(0)+'–'+DATA.zrange[CUR][1].toFixed(0)+'%</i></span>';
  draw3d();
  drawLine(false);
}

/* ---------- play ---------- */
function tick(){
  setFrame(IDX + 1);
}
function startTimer(){
  if(TIMER) clearInterval(TIMER);
  TIMER = setInterval(tick, Math.round(1000/SPEED));
}
function setPlaying(p){
  PLAYING = p;
  window.__playing = p;
  document.getElementById('playIco').textContent = p ? '❚❚' : '▶';
  document.getElementById('playTxt').textContent = p ? '播放中' : '已暂停';
  document.getElementById('playTxt').style.color = p ? '' : '#e6c98a';
  if(p) startTimer(); else if(TIMER){ clearInterval(TIMER); TIMER = null; }
}

function pick(u){
  CUR = u;
  document.querySelectorAll('.pill').forEach(function(b){ b.classList.toggle('on', b.dataset.u === u); });
  document.getElementById('sub3d').textContent = DATA.names[u];
  document.getElementById('lineHint').textContent = DATA.names[u];
  document.getElementById('legMin').textContent = DATA.zrange[u][0].toFixed(0) + '%';
  document.getElementById('legMax').textContent = DATA.zrange[u][1].toFixed(0) + '%';
  if(c3d){
    var z = DATA.zrange[u];
    c3d.setOption({visualMap:{min:z[0], max:z[1]}, zAxis3D:{min:z[0], max:z[1]}});
  }
  drawLine(true);           // re-init series for new underlying
  setFrame(IDX);            // repaint 3D + meta for this frame
}

/* ---------- boot ---------- */
document.getElementById('play').onclick = function(){ setPlaying(!PLAYING); };
document.getElementById('slider').oninput = function(e){
  var v = parseInt(e.target.value, 10) - 1;
  setFrame(v, true);
};
document.querySelectorAll('.sp').forEach(function(b){
  b.onclick = function(){
    SPEED = parseInt(b.dataset.s, 10);
    document.querySelectorAll('.sp').forEach(function(x){ x.classList.toggle('on', x === b); });
    if(PLAYING) startTimer();
  };
});
window.__setSpeed = function(s){ SPEED = s; if(PLAYING) startTimer(); };
window.__setFrame = setFrame;
window.__setPlaying = setPlaying;

buildPills();
document.getElementById('slider').max = String(ND);
document.getElementById('legMin').textContent = DATA.zrange[CUR][0].toFixed(0) + '%';
document.getElementById('legMax').textContent = DATA.zrange[CUR][1].toFixed(0) + '%';
init3d();
if(window.echarts) cline = echarts.init(document.getElementById('line'), null, {renderer:'canvas'});
var HASH = parseHash();
var startU = (HASH.u && DATA.names[HASH.u]) ? HASH.u : '510050';
pick(startU);
if(HASH.day){
  var hi = DATA.dates.indexOf(HASH.day);
  if(hi >= 0) setFrame(hi);
}
setPlaying(!(HASH.u || HASH.day));
window.__snapshotDay = HASH.day || null;
window.__snapshotU = (HASH.u && DATA.names[HASH.u]) ? HASH.u : null;
window.__ready = true;
window.addEventListener('resize', function(){
  setTimeout(function(){ if(c3d) c3d.resize(); if(cline) cline.resize(); }, 60);
});
</script>
</body>
</html>
'''

def _script_tags():
    if args.inline_vendor:
        chunks = []
        for name in ("echarts.min.js", "echarts-gl.min.js"):
            js = VENDOR / name
            if not js.exists():
                raise SystemExit(f"--inline-vendor 需要 {js}")
            chunks.append("<script>" + js.read_text(encoding="utf-8") + "</script>")
        return "\n".join(chunks)
    return ('<script src="vendor/echarts.min.js"></script>\n'
            '<script src="vendor/echarts-gl.min.js"></script>')

def _ensure_vendor_beside_out():
    """Copy vendor js next to OUT so the relative src resolves for snapshots."""
    if args.inline_vendor:
        return
    target = OUT.parent / "vendor"
    if target.resolve() == VENDOR.resolve():
        return
    target.mkdir(parents=True, exist_ok=True)
    for name in ("echarts.min.js", "echarts-gl.min.js"):
        src = VENDOR / name
        if not src.exists():
            raise SystemExit(f"缺少 vendor 文件 {src}（或加 --inline-vendor）")
        dst = target / name
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)

_external = ('<script src="vendor/echarts.min.js"></script>\n'
             '<script src="vendor/echarts-gl.min.js"></script>')
html = HTML.replace('__DATA__', data_js)
html = html.replace(_external, _script_tags())
html = (html.replace('60 日回放', f'{args.days} 日回放')
            .replace('最近 60 个交易日', f'最近 {args.days} 个交易日'))
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(html, encoding="utf-8")
print('wrote', OUT, f'{len(html)/1024:.1f} KB')
if not args.inline_vendor and VENDOR.resolve() != (OUT.resolve().parent / "vendor"):
    print(f'提示: HTML 输出在 {OUT.parent}；请把 vendor 目录（echarts.min.js / echarts-gl.min.js）'
          f'放到 HTML 同级，或加 --inline-vendor 生成单文件零依赖。')
print('frames', len(frames), dates[0], '->', dates[-1])
print('rows/frame hist', {k: rowcounts.count(k) for k in sorted(set(rowcounts))})
print('cells', valid_tot, '/', cell_tot, f'{100*valid_tot/cell_tot:.1f}%')
print('dte axis', dte_lo, dte_hi)
for u in NAMES:
    av = [x for x in atm[u] if x is not None]
    print(' ', u, 'z', zr[u], 'atm30 n', len(av), round(min(av),2), round(max(av),2))

if args.snapshot:
    try:
        snap_day, snap_u = parse_snapshot_arg(args.snapshot)
    except ValueError as exc:
        raise SystemExit(str(exc))
    snap_label = f"{snap_day[:4]}-{snap_day[4:6]}-{snap_day[6:]}"
    if snap_label not in date_labels:
        raise SystemExit(
            f"快照日期 {snap_day} 不在当前回放窗口（{date_labels[0]}..{date_labels[-1]}）；"
            f"请加大 --days 或换日期")
    if snap_u not in NAMES:
        raise SystemExit(f"未知标的 {snap_u}；可选: {', '.join(NAMES)}")
    snap_frame = frames[date_labels.index(snap_label)]
    if not snap_frame["series"].get(snap_u, {}).get("rows"):
        raise SystemExit(f"{snap_day} 标的 {snap_u} 无有效曲面数据，无法截图")
    snap_png = DATA / "snapshots" / f"snapshot_{snap_day}_{snap_u}.png"
    _ensure_vendor_beside_out()
    snap_url = OUT.resolve().as_uri() + f"#day={snap_label}&u={snap_u}"
    capture_snapshot(snap_url, snap_png, viewport=(390, 844), device_scale_factor=2)
    print("wrote", snap_png)
