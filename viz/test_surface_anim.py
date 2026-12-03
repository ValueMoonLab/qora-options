"""IV 曲面动画的 Playwright E2E 测试 harness。

用法: python3 viz/test_surface_anim.py [--url URL] [--shots-dir DIR]

默认打开仓库内 examples/surface_anim.html（file:// 绝对路径），
截图与报告写入 ./data/test_shots。可用环境变量 PLAYWRIGHT_CHROMIUM 指定 chromium 可执行文件。
"""
import argparse
import json
import os
import pathlib
import time

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

REPO = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_URL = (REPO / "examples" / "surface_anim.html").as_uri()
DEFAULT_SHOTS = pathlib.Path("./data/test_shots")
CH = os.environ.get("PLAYWRIGHT_CHROMIUM", "")



def launch(p, extra_args):
    kw = dict(headless=True, args=extra_args)
    if CH:
        kw["executable_path"] = CH
    return p.chromium.launch(**kw)


def ink(path, thr=22):
    im = np.asarray(Image.open(path).convert("RGB"), dtype=np.int16)
    h, w, _ = im.shape
    c = np.concatenate([im[:6, :6].reshape(-1, 3), im[:6, -6:].reshape(-1, 3),
                        im[-6:, :6].reshape(-1, 3), im[-6:, -6:].reshape(-1, 3)])
    bg = np.median(c, axis=0)
    m = (np.abs(im - bg).max(axis=2) > thr)
    ys, xs = np.where(m)
    return dict(img=[w, h], ink=int(m.sum()),
                bbox=[int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
                margin=int(min(xs.min(), ys.min(), w - 1 - xs.max(), h - 1 - ys.max())),
                fill=round(float(m.mean()) * 100, 2))


def main():
    _ap = argparse.ArgumentParser(description="IV 曲面动画 E2E 测试")
    _ap.add_argument("--url", default=DEFAULT_URL, help="被测页面 URL")
    _ap.add_argument("--shots-dir", default=str(DEFAULT_SHOTS), help="截图/报告输出目录")
    ARGS = _ap.parse_args()
    URL = ARGS.url
    SH = pathlib.Path(ARGS.shots_dir)
    SH.mkdir(parents=True, exist_ok=True)
    R = {}

    with sync_playwright() as p:
        # ---------- main run (WebGL on) ----------
        br = launch(p, [
            "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--hide-scrollbars"])
        ctx = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1)
        pg = ctx.new_page()
        errs, cerrs = [], []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: cerrs.append(m.text) if m.type == "error" else None)
        t0 = time.time()
        pg.goto(URL, wait_until="load")
        pg.wait_for_function("window.__ready === true", timeout=20000)
        R["load_s"] = round(time.time() - t0, 2)
        pg.wait_for_timeout(1000)

        R["webgl"] = pg.evaluate("(()=>{const c=document.createElement('canvas');return !!(c.getContext('webgl')||c.getContext('experimental-webgl'));})()")
        R["chart3d_display"] = pg.evaluate("getComputedStyle(document.getElementById('chart3d')).display")
        R["fallback_display"] = pg.evaluate("getComputedStyle(document.getElementById('fallback')).display")
        R["default_playing"] = pg.evaluate("window.__playing")

        # 1) date advances on its own
        d1 = pg.evaluate("window.__frameDate")
        time.sleep(3.0)
        d2 = pg.evaluate("window.__frameDate")
        R["frame_date_t0"] = d1; R["frame_date_t3"] = d2; R["dates_differ"] = d1 != d2

        # observed rate at 4fps / 8fps
        pg.evaluate("window.__setSpeed(4)"); n0 = pg.evaluate("window.__ticks"); t = time.time()
        time.sleep(4.0); n1 = pg.evaluate("window.__ticks"); R["fps_at_4"] = round((n1 - n0) / (time.time() - t), 2)
        pg.evaluate("window.__setSpeed(8)"); n0 = pg.evaluate("window.__ticks"); t = time.time()
        time.sleep(3.0); n1 = pg.evaluate("window.__ticks"); R["fps_at_8"] = round((n1 - n0) / (time.time() - t), 2)
        pg.evaluate("window.__setSpeed(4)")

        # sync cost of one frame update (setOption path)
        R["frame_ms_sync"] = pg.evaluate("""(()=>{const t0=performance.now();
            for(let i=0;i<60;i++) window.__setFrame(i);
            return +((performance.now()-t0)/60).toFixed(2);})()""")

        # 2) screenshots 2 frames apart
        pg.wait_for_timeout(800)
        pg.screenshot(path=f"{SH}/anim_frame1.png")
        R["shot1_date"] = pg.evaluate("window.__frameDate")
        pg.wait_for_timeout(1400)
        pg.screenshot(path=f"{SH}/anim_frame2.png")
        R["shot2_date"] = pg.evaluate("window.__frameDate")

        # 3) pause holds
        pg.click("#play"); pg.wait_for_timeout(200)
        R["playing_after_pause"] = pg.evaluate("window.__playing")
        pa = pg.evaluate("window.__frameDate"); time.sleep(2.0); pb = pg.evaluate("window.__frameDate")
        R["paused_a"] = pa; R["paused_b"] = pb; R["pause_holds"] = pa == pb
        R["play_icon_after_pause"] = pg.evaluate("document.getElementById('playIco').textContent")
        # resume
        pg.click("#play"); pg.wait_for_timeout(600)
        R["resume_moves"] = pg.evaluate("window.__frameDate") != pb

        # 4) switch underlying (all 5)
        err0 = len(errs)
        seen = []
        for i in range(5):
            pg.click(".pill:nth-child(%d)" % (i + 1)); pg.wait_for_timeout(450)
            seen.append(pg.evaluate("document.querySelector('.pill.on').dataset.u"))
        R["pills_clicked"] = seen
        R["errors_on_switch"] = len(errs) - err0
        R["chart_meta_after_switch"] = pg.evaluate("document.getElementById('meta').innerText.replace(/\\n/g,' ')")
        R["axis_after_switch"] = pg.evaluate("(()=>({z: DATA.zrange[document.querySelector('.pill.on').dataset.u], ids: c3d.getOption().zAxis3D[0].min+'/'+c3d.getOption().zAxis3D[0].max}))()")

        # 5) slider
        pg.evaluate("(()=>{const s=document.getElementById('slider');s.value='45';s.dispatchEvent(new Event('input',{bubbles:true}));})()")
        pg.wait_for_timeout(350)
        R["slider_idx"] = pg.evaluate("window.__frameIdx"); R["slider_date"] = pg.evaluate("window.__frameDate")

        # 6) axis-name ink test: hide names -> ink must drop if names rendered
        pg.evaluate("window.__setPlaying(false); window.__setFrame(30)"); pg.wait_for_timeout(400)
        pg.locator("#chart3d").screenshot(path=f"{SH}/ink_with_names.png")
        pg.evaluate("c3d.setOption({xAxis3D:{name:''},yAxis3D:{name:''},zAxis3D:{name:''}})"); pg.wait_for_timeout(500)
        pg.locator("#chart3d").screenshot(path=f"{SH}/ink_no_names.png")
        pg.evaluate("c3d.setOption({xAxis3D:{name:'|Δ|'},yAxis3D:{name:'DTE'},zAxis3D:{name:'IV %'}})")
        aw, an = ink(f"{SH}/ink_with_names.png"), ink(f"{SH}/ink_no_names.png")
        R["axis_name_ink_px"] = aw["ink"] - an["ink"]
        R["chart_bbox"] = aw["bbox"]; R["chart_margin_px"] = aw["margin"]; R["chart_fill_pct"] = aw["fill"]

        # 7) DOM / layout
        R["scrollWidth"] = pg.evaluate("document.documentElement.scrollWidth")
        R["clientWidth"] = pg.evaluate("document.documentElement.clientWidth")
        R["widest_child"] = pg.evaluate("""(()=>{let m=0;document.querySelectorAll('body *').forEach(e=>{const r=e.getBoundingClientRect();if(r.right>m)m=r.right});return Math.round(m);})()""")
        R["canvas_count"] = pg.evaluate("document.querySelectorAll('canvas').length")
        R["canvas_sizes"] = pg.evaluate("[...document.querySelectorAll('canvas')].map(c=>c.width+'x'+c.height)")
        R["pageerrors"] = errs
        R["console_errors"] = cerrs[:5] if cerrs else []
        R["window_onerror"] = pg.evaluate("window.__errors")
        R["ctrl_line"] = pg.evaluate("document.querySelector('.ctrl-meta').innerText.replace(/\\n/g,' | ')")
        br.close()

        # ---------- fallback run (WebGL disabled) ----------
        br2 = launch(p, ["--disable-webgl", "--disable-3d-apis", "--disable-gpu", "--hide-scrollbars"])
        c2 = br2.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=1)
        pg2 = c2.new_page()
        e2 = []
        pg2.on("pageerror", lambda e: e2.append(str(e)))
        pg2.goto(URL); pg2.wait_for_function("window.__ready", timeout=20000)
        pg2.wait_for_timeout(900)
        R["fb_webgl"] = pg2.evaluate("(()=>{try{const c=document.createElement('canvas');return !!(c.getContext('webgl')||c.getContext('experimental-webgl'));}catch(e){return false;}})()")
        R["fb_3d_display"] = pg2.evaluate("getComputedStyle(document.getElementById('chart3d')).display")
        R["fb_note_display"] = pg2.evaluate("getComputedStyle(document.getElementById('fallback')).display")
        R["fb_note_text"] = pg2.evaluate("document.getElementById('fallback').innerText")
        R["fb_line_canvas"] = pg2.evaluate("document.querySelectorAll('#line canvas').length")
        R["fb_anim_still_runs"] = pg2.evaluate("(()=>{const a=window.__frameDate;return a;})()")
        pg2.wait_for_timeout(1500)
        R["fb_anim_still_runs"] = R["fb_anim_still_runs"] != pg2.evaluate("window.__frameDate")
        R["fb_scrollWidth"] = pg2.evaluate("document.documentElement.scrollWidth")
        R["fb_pageerrors"] = e2
        pg2.screenshot(path=f"{SH}/anim_nowebgl.png", full_page=False)
        br2.close()

    # ---------- image math ----------
    a = np.asarray(Image.open(f"{SH}/anim_frame1.png").convert("L"), dtype=np.float64)
    b = np.asarray(Image.open(f"{SH}/anim_frame2.png").convert("L"), dtype=np.float64)
    R["brightness_1"] = round(float(a.mean()), 2)
    R["brightness_2"] = round(float(b.mean()), 2)
    R["pixel_diff_pct"] = round(float((np.abs(a - b) > 8).mean() * 100), 3)
    R["pixel_diff_pct_strict"] = round(float((np.abs(a - b) > 16).mean() * 100), 3)
    R["img_size"] = [int(a.shape[1]), int(a.shape[0])]
    R["html_kb"] = round(pathlib.Path(URL.replace("file://", "")).stat().st_size / 1024, 1)
    R["png_kb"] = [round(pathlib.Path(f"{SH}/anim_frame{n}.png").stat().st_size / 1024, 1) for n in (1, 2)]
    print(json.dumps(R, ensure_ascii=False, indent=2))
    json.dump(R, open(f"{SH}/final_report.json", "w"), ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main()
