"""录制 HybridMind 国赛视频 v3 的实机片段（CDP screencast）。

用法：
    python scripts/record_demo_v3.py --only paper agent
    python scripts/record_demo_v3.py --only graph,survey,tracking,writing
    python scripts/record_demo_v3.py --only all --out-dir D:/.../scratch/video_v3

需要本地服务：http://127.0.0.1:8031（可用 --base 指定）。脚本只操作无头 Edge，
不会动用户的桌面鼠标；编码到固定 1920×1080 / 25 fps / 精确时长。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from record_demo_v2 import CDP, TYPING_JS, find_browser  # noqa: E402

DEFAULT_WORK = ROOT.parent / "scratch" / "video_v3"
BASE = "http://127.0.0.1:8031"
FPS = 25
PORT = 9337

HELPERS_JS = r"""
(() => {
  if (window.__demoReady) return true;
  const c = document.createElement('div');
  c.id = '__demo_cursor';
  c.innerHTML = '<svg width="26" height="28" viewBox="0 0 26 28"><path d="M3 2 L22 14 L13.5 15.5 L18.5 25 L14 26.8 L9.2 17.1 L3 22 Z" fill="#ffffff" stroke="#10161f" stroke-width="1.8"/></svg>';
  Object.assign(c.style, {
    position: 'fixed', left: '0px', top: '0px', width: '26px', height: '28px',
    zIndex: '2147483647', pointerEvents: 'none', opacity: '0.96',
    transform: 'translate(-100px, -100px)',
    transition: 'transform 0.5s cubic-bezier(.2,.7,.2,1)',
    filter: 'drop-shadow(0 2px 3px rgba(0,0,0,.55))'
  });
  document.documentElement.appendChild(c);
  window.__demoReady = true;
  window.__demoCursorTo = (x, y) => { c.style.transform = `translate(${x}px, ${y}px)`; };
  window.__demoFind = (sel, txt) => {
    const list = Array.from(document.querySelectorAll(sel));
    return list.find(e => {
      if (txt && !((e.innerText || e.textContent || '').includes(txt))) return false;
      const r = e.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.bottom >= 0 && r.top <= innerHeight;
    }) || list.find(e => {
      if (txt && !((e.innerText || e.textContent || '').includes(txt))) return false;
      const r = e.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    }) || null;
  };
  window.__demoClick = async (sel, txt = '', scrollWait = 450, cursorWait = 420) => {
    const el = window.__demoFind(sel, txt);
    if (!el) return 'NOT_FOUND ' + sel + ' ' + txt;
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'smooth'});
    await new Promise(r => setTimeout(r, scrollWait));
    const b = el.getBoundingClientRect();
    window.__demoCursorTo(Math.max(0, b.left + b.width * 0.55 - 3), Math.max(0, b.top + b.height * 0.55 - 2));
    await new Promise(r => setTimeout(r, cursorWait));
    el.click();
    return 'clicked ' + (el.innerText || el.tagName || '').trim().slice(0, 36);
  };
  window.__demoFocus = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return 'NOT_FOUND';
    const b = el.getBoundingClientRect();
    window.__demoCursorTo(Math.max(0, b.left + b.width * 0.55), Math.max(0, b.top + b.height * 0.55));
    el.focus();
    return 'focused';
  };
  window.__demoScrollPage = (y, ms = 1000) => new Promise(resolve => {
    const max = Math.max(0, document.documentElement.scrollHeight - innerHeight);
    const target = Math.max(0, Math.min(max, y));
    const start = window.scrollY;
    const t0 = performance.now();
    const step = (now) => {
      const p = Math.min(1, (now - t0) / Math.max(80, ms));
      const e = p < .5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      window.scrollTo(0, start + (target - start) * e);
      if (p < 1) requestAnimationFrame(step); else resolve('scroll ' + Math.round(target));
    };
    requestAnimationFrame(step);
  });
  window.__demoScrollToSel = (sel, offset = 0, ms = 1000, idx = 0) => {
    const nodes = document.querySelectorAll(sel);
    const el = nodes[idx] || nodes[0];
    if (!el) return Promise.resolve('NOT_FOUND ' + sel);
    return window.__demoScrollPage(el.getBoundingClientRect().top + window.scrollY + offset, ms);
  };
  window.__demoScrollEl = (sel, targetTop, ms = 900) => new Promise(resolve => {
    const el = document.querySelector(sel);
    if (!el) return resolve('NOT_FOUND ' + sel);
    const max = Math.max(0, el.scrollHeight - el.clientHeight);
    const target = Math.max(0, Math.min(max, targetTop));
    const start = el.scrollTop;
    const t0 = performance.now();
    const step = (now) => {
      const p = Math.min(1, (now - t0) / Math.max(80, ms));
      const e = p < .5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      el.scrollTop = start + (target - start) * e;
      if (p < 1) requestAnimationFrame(step); else resolve('scrollEl ' + Math.round(target));
    };
    requestAnimationFrame(step);
  });
  window.__demoWait = (ms) => new Promise(r => setTimeout(r, ms));
  return true;
})();
"""


def js(cdp: CDP, expression: str, await_promise: bool = True):
    r = cdp.send("Runtime.evaluate", {"expression": expression, "awaitPromise": await_promise, "returnByValue": True})
    res = r.get("result", {})
    if res.get("exceptionDetails"):
        text = res.get("exceptionDetails", {}).get("text", "")
        print(f"  [JS exception] {text[:500]}", flush=True)
        return None
    return res.get("result", {}).get("value")


def wait_js(cdp: CDP, expr: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(cdp, expr):
            return True
        cdp.collect(0.3)
    print(f"  [wait timeout] {expr[:140]}", flush=True)
    return False


def load_page(cdp: CDP, url: str, ready: str, timeout: float = 30.0) -> None:
    js(cdp, "window.__demoReady = false; window.scrollTo(0,0); true", False)
    cdp.send("Page.navigate", {"url": url})
    time.sleep(0.6)
    wait_js(cdp, "document.readyState === 'complete'", timeout=20)
    if ready:
        wait_js(cdp, ready, timeout=timeout)
    wait_js(cdp, "document.fonts ? document.fonts.ready.then(() => true) : true", timeout=8)
    cdp.collect(0.5)


def encode_exact(frames: list[tuple[float, bytes]], out: Path, duration: float, fps: int = FPS) -> None:
    """把不等间隔的 screencast 帧按时间戳映射为精确 duration 秒的恒定帧率视频。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    work = out.parent / (out.stem + "_frames")
    if work.exists():
        shutil.rmtree(work)
    base = work / "seq"
    base.mkdir(parents=True, exist_ok=True)
    if not frames:
        raise RuntimeError("没有收到任何 screencast 帧")
    start = frames[0][0]
    total_frames = max(1, int(round(duration * fps)))
    seq = 0
    last_name = None
    for i, (ts, data) in enumerate(frames):
        next_ts = frames[i + 1][0] if i + 1 < len(frames) else start + duration
        end_frame = int(round((min(next_ts, start + duration) - start) * fps))
        name = work / f"f{i:05d}.jpg"
        name.write_bytes(data)
        last_name = name
        while seq < min(total_frames, end_frame):
            target = base / f"s{seq:05d}.jpg"
            try:
                os.link(name, target)
            except OSError:
                shutil.copyfile(name, target)
            seq += 1
    # 最后一帧要覆盖到精确时长（若它的时间戳较早）
    while seq < total_frames and last_name is not None:
        target = base / f"s{seq:05d}.jpg"
        try:
            os.link(last_name, target)
        except OSError:
            shutil.copyfile(last_name, target)
        seq += 1
    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps), "-i", "seq/s%05d.jpg",
        "-r", str(fps), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "20",
        "-preset", "medium", "-movflags", "+faststart", str(out.resolve()),
    ]
    result = subprocess.run(cmd, cwd=str(work), capture_output=True)
    if result.returncode != 0:
        print(result.stderr.decode("utf-8", "ignore")[-1500:], flush=True)
        raise RuntimeError("ffmpeg encoding failed")
    shutil.rmtree(work, ignore_errors=True)


def record(cdp: CDP, out_dir: Path, name: str, url: str, duration: float,
           ready: str, actions: list[tuple[float, str]]) -> None:
    out = out_dir / "clips" / f"{name}.mp4"
    print(f"\n== {name} ({duration:.0f}s) {url}", flush=True)
    cdp.frames.clear()
    load_page(cdp, url, ready)
    js(cdp, HELPERS_JS, False)
    cdp.send("Page.startScreencast", {
        "format": "jpeg", "quality": 90, "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1,
    })
    t0 = time.time()
    for at, expr in actions:
        delay = at - (time.time() - t0)
        if delay > 0:
            cdp.collect(delay)
        elapsed = time.time() - t0
        value = js(cdp, expr)
        print(f"  t={elapsed:5.1f}s  {str(value)[:130]}", flush=True)
    remain = duration - (time.time() - t0)
    if remain > 0:
        cdp.collect(remain)
    elapsed = time.time() - t0
    cdp.send("Page.stopScreencast")
    encode_exact(cdp.frames, out, duration)
    print(f"  saved {out} ({len(cdp.frames)} frames, clip {elapsed:.1f}s wall, {out.stat().st_size // 1024} KB)", flush=True)


def build_actions(which: str) -> list[tuple[float, str]]:
    if which == "home_intro":
        return [
            (0.8, "window.__demoCursorTo(390, 160); 'ok'"),
            (3.0, "window.__demoScrollPage(150, 12000)"),
            (17.0, "window.__demoScrollPage(240, 7000)"),
        ]
    if which == "home_scroll":
        return [
            (0.8, "window.__demoScrollToSel('.home-section', -80, 5000, 0)"),
            (11.0, "window.__demoScrollToSel('.home-section', -80, 5000, 1)"),
            (18.0, "window.__demoScrollPage(500, 4000)"),
            (24.0, "window.__demoScrollToSel('.home-proof', -80, 5000)"),
            (31.0, "window.__demoScrollPage((document.documentElement.scrollHeight-innerHeight)*0.86, 4500)"),
        ]
    if which == "paper":
        return [
            (0.8, "window.__demoCursorTo(450, 120); 'ok'"),
            (1.5, "window.__demoClick('#outline-list button', 'Scaled Dot-Product Attention', 500, 450)"),
            (4.3, "window.__demoClick('.reader-mode', '双语对照', 350, 400)"),
            (8.0, "window.__demoScrollEl('#bilingual-scroll', 160, 900)"),
            (12.0, "window.__demoClick('.bi-row[data-chunk=\"S7\"] .inline-cite', '', 500, 450)"),
            (19.5, "window.__demoClick('.rail-tab', '公式', 450, 420)"),
            (23.0, "window.__demoCursorTo(260, 340); 'ok'"),
            (26.5, "window.__demoClick('.formula-card .formula-detail summary', '', 350, 400)"),
            (30.0, "window.__demoCursorTo(175, 400); 'ok'"),
            (35.0, "window.__demoClick('.formula-jump', '定位原文', 450, 420)"),
            (43.0, "window.__demoCursorTo(760, 400); 'ok'"),
            (46.0, "window.__demoClick('.reader-mode', '页图', 350, 400)"),
            (51.0, "window.__demoCursorTo(900, 540); 'ok'"),
        ]
    if which == "agent":
        q = json.dumps("Attention Is All You Need 的 PageRank 排名第一吗？", ensure_ascii=False)
        typing = TYPING_JS % q
        return [
            (0.8, "window.__demoClick('#input', '', 350, 400)"),
            (1.8, typing + "; 'typing'"),
            (13.0, "window.__demoScrollToSel('#plan-list', -120, 1500)"),
            (22.0, "window.__demoScrollToSel('.thinking-panel', -100, 900)"),
            (29.0, "window.__demoScrollToSel('#thread', -140, 1100)"),
            (35.0, "window.__demoCursorTo(1350, 520); 'ok'"),
            (39.0, "(async()=>{const t=document.getElementById('thread'); t.scrollTop=t.scrollHeight; return 'bottom';})()"),
            (44.0, "window.__demoCursorTo(1260, 700); 'ok'"),
        ]
    if which == "graph":
        return [
            (0.8, "window.__demoCursorTo(500, 350); 'ok'"),
            (2.0, "window.__demoClick('#rank-list li', 'Attention Is All You Need', 500, 450)"),
            (8.0, "window.__demoCursorTo(900, 470); 'ok'"),
            (10.5, "window.__demoClick('#rank-list li:nth-child(2)', '', 350, 400)"),
            (16.0, "window.__demoScrollToSel('.future-section, #future-list', -100, 2000)"),
            (21.0, "window.__demoCursorTo(1280, 760); 'ok'"),
        ]
    if which == "survey":
        return [
            (0.8, "window.__demoCursorTo(600, 400); 'ok'"),
            (2.0, "window.__demoScrollEl('#survey-content', 520, 2200)"),
            (7.0, "window.__demoScrollEl('#survey-content', 1100, 2200)"),
            (12.0, "window.__demoCursorTo(1650, 650); 'ok'"),
            (15.5, "window.__demoClick('.cite-btn', '', 350, 400)"),
            (19.0, "window.__demoScrollEl('#survey-sources', 150, 900)"),
        ]
    if which == "tracking":
        return [
            (0.8, "window.__demoCursorTo(330, 270); 'ok'"),
            (2.0, "window.__demoClick('.watchlist-item', 'RAG', 450, 400)"),
            (7.0, "window.__demoCursorTo(760, 270); 'ok'"),
            (10.0, "window.__demoScrollPage(260, 1500)"),
            (15.0, "window.__demoScrollPage(520, 1700)"),
            (21.0, "window.__demoClick('#recommend-btn', '', 400, 500)"),
            (28.0, "window.__demoScrollEl('#recommend-results', 160, 900)"),
            (35.0, "window.__demoScrollPage((document.documentElement.scrollHeight-innerHeight)*0.62, 2000)"),
            (42.0, "window.__demoCursorTo(1350, 600); 'ok'"),
        ]
    if which == "writing":
        return [
            (0.8, "window.__demoCursorTo(500, 350); 'ok'"),
            (1.5, "window.__demoClick('#outline-example', '', 350, 400)"),
            (3.0, "window.__demoClick('#outline-run', '', 350, 400)"),
            (4.5, "(async()=>{for(let i=0;i<120;i++){if(document.getElementById('form-status').textContent.includes('已完成')) return 'outline ready'; await new Promise(r=>setTimeout(r,250));} return 'timeout';})()"),
            (7.0, "window.__demoScrollPage(document.querySelector('#result-outline').getBoundingClientRect().top + window.scrollY - 120, 1600)"),
            (12.0, "window.__demoClick('.writing-tab[data-tab=\"chart\"]', '', 350, 400)"),
            (14.5, "window.__demoClick('#chart-example', '', 350, 400)"),
            (16.0, "window.__demoClick('#chart-run', '', 350, 450)"),
            (17.5, "(async()=>{for(let i=0;i<120;i++){if(document.getElementById('form-status').textContent.includes('已完成')) return 'chart ready'; await new Promise(r=>setTimeout(r,250));} return 'timeout';})()"),
            (21.0, "window.__demoScrollPage(document.querySelector('#result-chart').getBoundingClientRect().top + window.scrollY - 130, 1700)"),
            (27.0, "window.__demoScrollPage(document.querySelector('#result-chart').getBoundingClientRect().top + window.scrollY + 340, 1400)"),
            (34.0, "window.__demoClick('.writing-tab[data-tab=\"translate\"]', '', 350, 400)"),
            (38.0, "window.__demoCursorTo(900, 500); 'ok'"),
        ]
    raise KeyError(which)


SEGMENTS = {
    "home_intro": (BASE + "/", 27.0, "document.title.includes('HybridMind') && document.querySelector('.home-hero') !== null"),
    "home_scroll": (BASE + "/", 40.0, "document.title.includes('HybridMind') && document.querySelector('.home-proof') !== null"),
    "paper": (BASE + "/paper?paper=attention_1706.03762v7", 70.0, "document.querySelectorAll('#outline-list button').length >= 20 && document.querySelector('.reader-mode') !== null"),
    "agent": (BASE + "/agent", 55.0, "document.getElementById('input') !== null && document.getElementById('planner-chip').textContent.toLowerCase().includes('calling')"),
    "graph": (BASE + "/graph", 28.0, "document.querySelectorAll('#rank-list li').length >= 5 && document.querySelectorAll('#graph-svg g').length > 5"),
    "survey": (BASE + "/survey", 27.0, "document.querySelector('#survey-content').innerText.length > 500"),
    "tracking": (BASE + "/tracking", 50.0, "document.querySelectorAll('#watchlist-list article.watchlist-item').length >= 2"),
    "writing": (BASE + "/writing", 45.0, "document.getElementById('outline-example') !== null && document.getElementById('outline-topic') !== null"),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(DEFAULT_WORK))
    ap.add_argument("--only", default="all")
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    work = Path(args.out_dir)
    (work / "clips").mkdir(parents=True, exist_ok=True)
    picks = list(SEGMENTS) if args.only == "all" else [s.strip() for s in args.only.split(",") if s.strip()]
    for p in picks:
        if p not in SEGMENTS:
            raise SystemExit(f"unknown segment: {p}")
    browser = find_browser()
    profile = Path.home() / "AppData" / "Local" / "Temp" / "hybridmind_record_v3_profile"
    proc = subprocess.Popen(
        [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio",
         "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
         "--disable-backgrounding-occluded-windows", "--autoplay-policy=no-user-gesture-required",
         f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}",
         "--window-size=1920,1080", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = None
        import httpx
        for _ in range(60):
            try:
                targets = httpx.get(f"http://127.0.0.1:{PORT}/json", timeout=2).json()
                pages = [t for t in targets if t.get("type") == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            time.sleep(0.4)
        if not ws_url:
            raise SystemExit("连不上 headless Edge 调试端口")
        import websocket
        ws = websocket.create_connection(ws_url, timeout=30, max_size=2 ** 26)
        cdp = CDP(ws)
        cdp.send("Page.enable")
        cdp.send("Emulation.setDeviceMetricsOverride", {"width": 1920, "height": 1080, "deviceScaleFactor": 1, "mobile": False})
        for p in picks:
            url, duration, ready = SEGMENTS[p]
            url = url.replace(BASE, args.base.rstrip("/"))
            record(cdp, work, p, url, duration, ready, build_actions(p))
        ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
