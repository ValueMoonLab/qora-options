#!/usr/bin/env python3
"""移动端优先看板：卡片布局 + 内联 SVG（无 CDN 依赖）。

用法: python3 scripts/build_mobile.py [--out HTML]

读取 $QORA_DATA_DIR 下的日文件、VRP 与台账（ledger/journal/trades.csv）。
台账文件缺失时对应板块显示“暂无记录”，绝不编造。
"""
import argparse
import glob
import os
from pathlib import Path

import pandas as pd

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
OUT = DATA / "dashboard" / "index.html"
DASH = DATA / "dashboard"
LEDGER = DATA / "ledger.csv"
JOURNAL = DATA / "journal.csv"
TRADES = DATA / "trades.csv"


def build():
    """构建并写出看板 HTML（数据来自 QORA_DATA_DIR）。"""

    def _read_optional(path, **kw):
        try:
            if not os.path.exists(path):
                return None
            d = pd.read_csv(path, **kw)
            return d if len(d) else None
        except Exception:
            return None

    def _read_parquet_optional(path, required):
        """读 parquet 并校验必需列；文件/列缺失或异常时返回 None（绝不编造）。"""
        try:
            if not os.path.exists(path):
                return None
            d = pd.read_parquet(path)
        except Exception:
            return None
        if d is None or d.empty or any(c not in d.columns for c in required):
            return None
        return d

    FEE, SLIP = 4.6, 0.003
    NM = {"510050": "上证50ETF", "510300": "沪深300ETF", "510500": "中证500ETF",
          "588000": "科创50ETF", "588080": "科创50ETF(深)"}
    C = ["#2f6df6", "#e8710a", "#0a7d32", "#c0392b", "#7b4fd6"]

    _fs = sorted(glob.glob(str(DATA / "etf_option_iv" / "iv_*.parquet")))
    if not _fs:
        raise SystemExit(f"未找到日文件: {DATA}/etf_option_iv/iv_*.parquet（先运行 scripts/etf_iv_fetch.py）")
    _vrp = DATA / "etf_iv_vrp.parquet"
    if not _vrp.exists():
        raise SystemExit(f"未找到 {_vrp}（先运行 scripts/iv_vrp.py）")
    df = pd.concat([pd.read_parquet(f) for f in _fs], ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    last = df.date.max()
    v = pd.read_parquet(_vrp)
    v["date"] = pd.to_datetime(v["date"])
    L = v[v.date == v.date.max()].set_index("underlying")


    def _kpi_card(title, rows, note=""):
        if not rows:
            return (f'<div class="card"><div class="hd"><b>{title}</b></div>'
                    f'<div class="kv"><span>暂无数据</span></div></div>')
        note_html = f'<div class="op2">{note}</div>' if note else ""
        return (f'<div class="card"><div class="hd"><b>{title}</b></div>'
                f'<div class="kv">{"".join(rows)}</div>{note_html}</div>')

    # 今日 KPI 四卡：各数据源独立降级，缺失即“暂无数据”。取各文件自身 max(date)。
    _ts = _read_parquet_optional(DATA / "vrp_ts.parquet", ["date", "underlying"])
    iv_rows, vrp_rows, band_rows = [], [], []
    if _ts is not None:
        _ts = _ts.copy()
        _ts["date"] = pd.to_datetime(_ts["date"])
        latest = _ts[_ts.date == _ts.date.max()].set_index("underlying")
        latest = latest[~latest.index.duplicated(keep="last")]
        for u in NM:
            if u not in latest.index:
                continue
            r = latest.loc[u]
            if "iv30" in latest.columns:
                iv = r.get("iv30")
                if pd.notna(iv):
                    iv_rows.append(f'<span>{NM[u]} <b>{float(iv)*100:.1f}%</b></span>')
            if "vrp20_pct" in latest.columns:
                pct = r.get("vrp20_pct")
                if pd.notna(pct):
                    v2 = r.get("vrp20") if "vrp20" in latest.columns else None
                    vtxt = ""
                    if v2 is not None and pd.notna(v2):
                        vcls = "g" if float(v2) > 0 else "r"
                        vtxt = f' · VRP <b class="{vcls}">{float(v2)*100:+.1f}</b>'
                    vrp_rows.append(f'<span>{NM[u]} <b>{float(pct)*100:.0f}</b>{vtxt}</span>')
                    p25 = r.get("vrp20_p25") if "vrp20_p25" in latest.columns else None
                    p75 = r.get("vrp20_p75") if "vrp20_p75" in latest.columns else None
                    if p25 is not None and p75 is not None and pd.notna(p25) and pd.notna(p75):
                        band_rows.append(f'{NM[u]} {float(p25)*100:+.1f}~{float(p75)*100:+.1f}')

    sk_rows = []
    _sk = _read_parquet_optional(DATA / "skew_metrics.parquet", ["date", "underlying", "skew_25d"])
    if _sk is not None:
        _sk = _sk.copy()
        _sk["date"] = pd.to_datetime(_sk["date"])
        latest = _sk[_sk.date == _sk.date.max()].set_index("underlying")
        latest = latest[~latest.index.duplicated(keep="last")]
        for u in NM:
            if u not in latest.index:
                continue
            val = latest.loc[u].get("skew_25d")
            if pd.notna(val):
                cls = "r" if float(val) > 0 else "g"
                sk_rows.append(f'<span>{NM[u]} <b class="{cls}">{float(val)*100:+.1f}</b></span>')

    ss_rows = []
    _be = _read_parquet_optional(DATA / "etf_iv_skew_by_expiry.parquet",
                                 ["date", "underlying", "dte", "atm_iv"])
    if _be is not None:
        _be = _be.copy()
        _be["date"] = pd.to_datetime(_be["date"])
        latest = _be[_be.date == _be.date.max()]
        for u in NM:
            g = latest[(latest.underlying == u) & latest.atm_iv.notna()].dropna(subset=["dte"])
            g = g.sort_values("dte")
            if g.dte.nunique() < 2:
                continue
            near, far = g.iloc[0], g.iloc[-1]
            slope = float(far.atm_iv) - float(near.atm_iv)
            cls = "g" if slope > 0 else "r"
            ss_rows.append(f'<span>{NM[u]} <b class="{cls}">{slope*100:+.1f}</b></span>')

    vrp_note = "分位=近 250 日 vrp20 分位（≥60 样本，0~100）"
    if band_rows:
        vrp_note += "；P25~P75：" + " · ".join(band_rows)
    kpi_cards = (
        _kpi_card("今日 IV30", iv_rows, "各标的 30 天恒定到期 ATM IV")
        + _kpi_card("VRP 分位", vrp_rows, vrp_note)
        + _kpi_card("偏斜 25Δ", sk_rows, "skew_25d = IV25Δput − IV25Δcall（百分点）；正=认沽更贵")
        + _kpi_card("曲面陡度", ss_rows, "远月 − 近月 ATM IV（百分点）；正=远月更贵（contango）")
    )
    cmp_entry = ""
    if (DASH / "ivix_compare.html").exists():
        cmp_entry = (
            '<a class="card entry" href="ivix_compare.html">'
            '<div class="hd"><b>QVIX 对照</b><span class="tag t-hold">查看</span></div>'
            '<div class="kv"><span>官方 iVIX vs 参数化复现</span></div></a>'
        )


    def svg_lines(h, w=340, ht=170):
        h = h.dropna(how="all")
        if h.empty:
            return "<svg viewBox='0 0 340 170'></svg>"
        lo, hi = float(h.min().min()), float(h.max().max())
        rng = (hi - lo) or 1
        n = len(h)
        parts = []
        for i, col in enumerate(h.columns):
            pts = [(28 + j / max(n - 1, 1) * (w - 40), ht - 22 - (float(y) - lo) / rng * (ht - 40))
                   for j, y in enumerate(h[col]) if pd.notna(y)]
            if len(pts) < 2:
                continue
            d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            parts.append(f"<polyline points='{d}' fill='none' stroke='{C[i%5]}' stroke-width='1.6'/>")
        grid = "".join(f"<line x1='28' y1='{ht-22-i*(ht-40)/3:.0f}' x2='{w-12}' y2='{ht-22-i*(ht-40)/3:.0f}' stroke='#eee'/>" for i in range(4))
        lab = (f"<text x='2' y='18' font-size='9' fill='#999'>{hi:.0%}</text>"
               f"<text x='2' y='{ht-18}' font-size='9' fill='#999'>{lo:.0%}</text>")
        return f"<svg viewBox='0 0 {w} {ht}' style='width:100%;height:auto'>{grid}{''.join(parts)}{lab}</svg>"


    def svg_bars(items, w=340):
        ht = 34 * len(items) + 16
        mx = max(abs(x[1]) for x in items) or 1
        rows = []
        for i, (nm, val) in enumerate(items):
            y = 10 + i * 34
            bw = abs(val) / mx * (w - 160)
            x = 110 if val >= 0 else 110 - bw
            col = "#0a7d32" if val > 0 else "#c0392b"
            rows.append(f"<text x='2' y='{y+12}' font-size='11' fill='#333'>{nm}</text>"
                        f"<rect x='{x:.0f}' y='{y}' width='{bw:.0f}' height='16' fill='{col}' rx='3'/>"
                        f"<text x='{x+bw+6:.0f}' y='{y+12}' font-size='10' fill='#666'>{val:+.1f}</text>")
        return (f"<svg viewBox='0 0 {w} {ht}' style='width:100%;height:auto'>"
                f"<line x1='110' y1='0' x2='110' y2='{ht}' stroke='#ddd'/>{''.join(rows)}</svg>")


    h = df[df.iv.between(0, 3)].groupby(["date", "underlying"]).iv.median().unstack()
    h = h[[c for c in NM if c in h.columns]].tail(250)

    cards, bars = [], []
    for i, u in enumerate(NM):
        if u not in L.index:
            continue
        ip = (v[v.underlying == u].atm30 <= L.atm30[u]).mean() * 100
        rp = (v[v.underlying == u].vrp20 <= L.vrp20[u]).mean() * 100
        tag = ("卖波动", "t-sell") if rp > 80 else (("买保护", "t-buy") if rp < 20 else ("观望", "t-hold"))
        cards.append(f"""<div class="card"><div class="hd"><i style="background:{C[i%5]}"></i><b>{NM[u]}</b>
    <span class="tag {tag[1]}">{tag[0]}</span></div>
    <div class="kv"><span>IV <b>{L.atm30[u]*100:.1f}%</b></span><span>分位 <b>{ip:.0f}</b></span>
    <span>VRP <b class="{'g' if L.vrp20[u] > 0 else 'r'}">{L.vrp20[u]*100:+.1f}</b></span></div></div>""")
        bars.append([NM[u].replace("ETF", ""), round(float(L.vrp20[u] * 100), 1)])

    pos, tot = [], {"g": 0, "f": 0, "s": 0, "n": 0, "m": 0}
    LED = LEDGER
    STRAT = {"cc": "备兑卖认购", "sp": "现金担保卖认沽", "strangle": "卖出宽跨"}
    _led = _read_optional(LED)
    if _led is not None:
        for _, r in _led.iterrows():
            g = float(r.premium); f = ((1.3 + 0.3) * int(r.lots) + max(3.0 * int(r.lots), 5.0)) * 2; s = g * SLIP * 2
            n = g - f - s; m = float(r.strike) * 10000 * int(r.lots) * 0.12
            code = str(r.contract)
            cp = "认购" if code[6] == "C" else "认沽"
            y, mo = 2000 + int(code[7:9]), int(code[9:11])
            per = float(r.price) * 10000
            spot = float(r.spot) if "spot" in r and pd.notna(r.spot) else None
            shares = int(r.lots) * 10000
            cap = spot * shares if spot is not None else None
            ret = n / cap * 100 if cap else None
            if spot is not None:
                op3 = (f"同时持有 {shares:,} 份 {NM.get(str(r.underlying), r.underlying)} @ {spot:.3f}"
                       f"（{cap:,.0f} 元）")
                cap_cell, ret_cell = f"{cap:,.0f}", f"{ret:.2f}%"
            else:
                op3 = f"同时持有 {shares:,} 份 {NM.get(str(r.underlying), r.underlying)}（缺 spot，成本未计）"
                cap_cell, ret_cell = "—", "—"
            pos.append(f"""<div class="card"><div class="hd"><b>卖出 {int(r.lots)} 张 {NM.get(str(r.underlying), r.underlying)}</b>
    <span class="tag t-hold">{STRAT.get(str(r.strategy), r.strategy)}</span></div>
    <div class="op">到期 {y}年{mo}月 · 行权价 {float(r.strike):.2f} · {cp}</div>
    <div class="op2">{code} · 每张 {per:,.0f} 元 · IV {float(r.iv)*100:.1f}% · Delta {float(r.delta):.2f}</div>
    <div class="op3">{op3}</div>
    <div class="kv"><span>毛权利金 <b>{g:,.0f}</b></span><span>手续费 <b class="r">-{f:,.0f}</b></span><span>滑点 <b class="r">-{s:,.0f}</b></span></div>
    <div class="kv"><span>净收入 <b class="g">{n:,.0f}</b></span><span>总资金 <b>{cap_cell}</b></span><span>净/总资金 <b>{ret_cell}</b></span></div></div>""")
            if cap is not None:
                tot["cap"] = tot.get("cap", 0) + cap
            tot["g"] += g; tot["f"] += f; tot["s"] += s; tot["n"] += n; tot["m"] += m


    JR = JOURNAL
    jitems = []
    _j = _read_optional(JR)
    if _j is not None:
        j = _j.fillna("")
        for _, x in j.iloc[::-1].iterrows():
            jitems.append(
                f'<div class="jitem"><div class="jhd"><span class="jk">{x.kind}</span>'
                f'<span class="jt">{x.ts}</span></div>'
                f'<div class="jtg">{x.target}</div>'
                f'<div class="jd">{x.detail}</div>'
                f'<div class="jr"><b>理由</b>{x.reason}</div>'
                f'<div class="je">{x.evidence}</div></div>'
            )
    journal_html = ''.join(jitems) if jitems else '<div class="card">暂无记录</div>'

    hero = '<div class="hero"><div class="lbl">当前无持仓</div></div>'
    if _led is not None:
        r0 = _led.iloc[0]
        code = str(r0.contract)
        cp = "认购" if code[6] == "C" else "认沽"
        yy, mm = 2000 + int(code[7:9]), int(code[9:11])
        sp0 = float(r0.spot) if "spot" in r0 and pd.notna(r0.spot) else None
        sh = int(r0.lots) * 10000
        be = float(r0.strike) - float(r0.price)
        g0 = float(r0.premium); n0 = g0 - ((1.3 + 0.3) * int(r0.lots) + max(3.0 * int(r0.lots), 5.0)) * 2 - g0 * SLIP * 2
        if sp0 is not None:
            act2 = f"同时持有 {sh:,} 份 @ {sp0:.3f}，成本 {sp0*sh:,.0f} 元"
            lvls = (f'<div class="lvls"><div><span>现价</span><b>{sp0:.3f}</b></div>'
                    f'<div><span>保本</span><b>{be:.3f}</b></div>'
                    f'<div><span>行权</span><b>{float(r0.strike):.3f}</b></div>'
                    f'<div><span>净收入</span><b>{n0:,.0f}</b></div></div>')
        else:
            act2 = f"同时持有 {sh:,} 份（缺 spot，成本未计）"
            lvls = (f'<div class="lvls"><div><span>保本</span><b>{be:.3f}</b></div>'
                    f'<div><span>行权</span><b>{float(r0.strike):.3f}</b></div>'
                    f'<div><span>净收入</span><b>{n0:,.0f}</b></div></div>')
        hero = f"""<div class="hero"><div class="lbl">当前操作 · 备兑开仓</div>
    <div class="act">卖出 {int(r0.lots)} 张 {NM.get(str(r0.underlying), r0.underlying)} {yy}年{mm}月 {float(r0.strike):.2f} {cp}</div>
    <div class="act2">{act2}</div>
    {lvls}</div>"""
    else:
        tp = TRADES
        _tp = _read_optional(tp)
        if _tp is not None:
            real = float(_tp.net.sum())
            hero = (f'<div class="hero"><div class="lbl">当前无持仓 · 已平仓</div>'
                    f'<div class="act">本轮已实现 {real:+.0f} 元</div></div>')
        else:
            hero = '<div class="hero"><div class="lbl">暂无持仓记录</div></div>'

    legend = " ".join(f"<span class='lg'><i style='background:{C[i%5]}'></i>{NM[c]}</span>"
                      for i, c in enumerate(h.columns))

    html = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
    <title>波动率看板 {last.date()}</title><style>
    *{{box-sizing:border-box;-webkit-tap-highlight-color:transparent}}
    body{{margin:0;background:#f5f6f8;color:#1a1a1a;font:16px/1.5 -apple-system,"PingFang SC","Noto Sans CJK SC",sans-serif}}
    .wrap{{max-width:520px;margin:0 auto;padding:16px 14px 48px}}
    h1{{font-size:20px;margin:8px 0 2px}} .sub{{color:#8a8a8a;font-size:12px;margin-bottom:14px}}
    .hero{{background:#1a1a1a;color:#fff;border-radius:14px;padding:16px;margin-bottom:14px}}
    .hero .big{{font-size:28px;font-weight:700;letter-spacing:-.5px}}
    .hero .lbl{{font-size:12px;opacity:.65}}
    .act{{font-size:17px;font-weight:600;margin-top:8px;line-height:1.45}}
    .act2{{font-size:12px;opacity:.72;margin-top:5px}}
    .lvls{{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,.16)}}
    .lvls span{{font-size:10px;opacity:.55;display:block;margin-bottom:2px}}
    .lvls b{{font-size:15px;font-weight:600}}
    .jitem{{padding:12px 0;border-bottom:1px solid #f0f0f0}}
    .jitem:last-child{{border-bottom:none}}
    .jhd{{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}}
    .jk{{font-size:11px;font-weight:600;color:#fff;background:#111;padding:2px 8px;border-radius:10px}}
    .jt{{font-size:11px;color:#999}}
    .jtg{{font-size:13px;font-weight:600;color:#111;margin-bottom:4px}}
    .jd{{font-size:13px;color:#333;line-height:1.5}}
    .jr{{font-size:12px;color:#666;margin-top:6px;line-height:1.5}}
    .jr b{{color:#111;margin-right:4px}}
    .je{{font-size:11px;color:#999;margin-top:4px;line-height:1.45}}
    .hero .row{{display:flex;gap:18px;margin-top:12px}}
    .card{{background:#fff;border-radius:12px;padding:12px 14px;margin-bottom:10px}}
    a.card{{display:block;color:inherit;text-decoration:none}}
    .card.entry .tag{{margin-left:auto}}
    .card .hd{{display:flex;align-items:center;gap:8px;font-size:15px}}
    .card .hd i{{width:8px;height:8px;border-radius:50%;display:inline-block}}
    .kv{{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:7px;font-size:13px;color:#666}}
    .kv b{{color:#111;font-size:14px}}
    .op{{font-size:14px;color:#111;margin-top:6px;font-weight:500}}
    .op2{{font-size:11px;color:#999;margin-top:2px}}
    .op3{{font-size:13px;color:#444;margin-top:8px;padding-top:8px;border-top:1px dashed #eee}}
    .tag{{margin-left:auto;font-size:11px;padding:2px 8px;border-radius:20px}}
    .t-sell{{background:#fdeaea;color:#c0392b}} .t-buy{{background:#e8f5e9;color:#0a7d32}} .t-hold{{background:#f0f0f0;color:#666}}
    .g{{color:#0a7d32!important}} .r{{color:#c0392b!important}}
    h2{{font-size:13px;color:#8a8a8a;font-weight:500;margin:18px 0 8px;letter-spacing:.5px}}
    .lg{{font-size:11px;color:#666;margin-right:10px;display:inline-flex;align-items:center;gap:4px}}
    .lg i{{width:8px;height:8px;border-radius:2px;display:inline-block}}
    .note{{font-size:11px;color:#9a9a9a;line-height:1.7;margin-top:14px}}
    </style></head><body><div class="wrap">
    <h1>ETF 期权波动率看板</h1><div class="sub">{last.date()} · 每日 15:35 自动更新</div>
    {hero}
    <h2>今日 KPI</h2>{kpi_cards}{cmp_entry}
    <h2>各标的</h2>{''.join(cards)}
    <h2>中位 IV 走势 · 近 250 日</h2><div class="card">{legend}{svg_lines(h)}</div>
    <h2>VRP · 期权比实际波动贵多少</h2><div class="card">
    <div class="kv" style="margin:0 0 6px"><span>绿=贵（适合卖）</span><span>红=便宜（适合买）</span></div>{svg_bars(bars)}</div>
    <h2>模拟持仓</h2>{''.join(pos) if pos else '<div class="card">暂无持仓</div>'}
    <div class="note">成本：经手费 1.3 + 结算费 0.3 + 佣金 3 元/张/边（最低 5 元/笔），滑点 {SLIP*100:.1f}%/边；保证金按名义 12% 估算。<br>
    数据来源上交所期权风险指标，IV 为交易所模型值。仅供研究，不构成投资建议。</div>
    <h2>操作记录 · 每一步都有理由</h2><div class="card jwrap">{journal_html}</div>
    </div></body></html>"""
    Path(OUT).parent.mkdir(parents=True, exist_ok=True)
    Path(OUT).write_text(html, encoding="utf-8")
    print(f"{OUT} {len(html)//1024}KB 净收益 {tot['n']:,.0f}")

def cli():
    global OUT
    ap = argparse.ArgumentParser(description="生成移动端波动率看板 HTML")
    ap.add_argument("--out", default=str(OUT),
                    help="输出 HTML（默认 $QORA_DATA_DIR/dashboard/index.html）")
    OUT = ap.parse_args().out
    build()


if __name__ == "__main__":
    cli()
