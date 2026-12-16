"""HybridMind 国赛演示视频 v3：渲染静态卡片并按 7:45 时间轴拼装无声版。

实时片段由 ``scripts/record_demo_v3.py`` 录到 ``--work`` 目录。

用法：
    python scripts/build_video_v3.py cards  --work D:/.../scratch/video_v3
    python scripts/build_video_v3.py assemble --work D:/.../scratch/video_v3
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORK = ROOT.parent / "scratch" / "video_v3"
FPS = 25

BASE_CSS = r"""
* { margin: 0; padding: 0; box-sizing: border-box; }
html, body { width: 1920px; height: 1080px; overflow: hidden; }
body {
  background: radial-gradient(1400px 800px at 18% -12%, #16233a 0%, #0a0e14 58%);
  color: #e6edf3;
  font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
  display: flex; flex-direction: column; justify-content: center;
  padding: 92px 120px; position: relative;
}
.chapter { position: absolute; top: 58px; left: 120px; font-size: 24px; letter-spacing: 3px; color: #4f8cff; font-weight: 600; }
.chapter span { color: #55637a; margin-right: 16px; letter-spacing: 1px; }
h1 { font-size: 72px; font-weight: 700; line-height: 1.28; letter-spacing: 1px; }
h2 { font-size: 40px; font-weight: 600; color: #b8c6d6; margin-top: 18px; }
.hl { color: #4f8cff; }
.local { color: #22c55e; }
.cloud { color: #4f8cff; }
.warn { color: #f5a524; }
.red { color: #ff5b5b; }
.row { display: flex; gap: 30px; align-items: stretch; }
.card {
  background: #10161f; border: 1px solid #1e2a38; border-radius: 20px;
  padding: 32px 38px;
}
.card h3 { font-size: 27px; font-weight: 600; margin-bottom: 18px; letter-spacing: 1px; color: #c7d4e2; }
.metric { display: flex; justify-content: space-between; align-items: baseline; gap: 22px; padding: 14px 0; border-bottom: 1px solid #1a2532; }
.metric:last-child { border-bottom: 0; }
.metric span { font-size: 24px; color: #8494a7; }
.metric b { font-size: 40px; font-weight: 700; }
table { width: 100%; border-collapse: collapse; font-size: 25px; }
th { text-align: left; font-weight: 500; color: #8494a7; padding: 10px 14px; border-bottom: 2px solid #24313f; font-size: 21px; }
td { padding: 13px 14px; border-bottom: 1px solid #1a2532; }
td.n { text-align: right; font-variant-numeric: tabular-nums; }
tr.mark td { background: rgba(79, 140, 255, 0.12); color: #fff; }
.note { margin-top: 26px; font-size: 24px; color: #8494a7; line-height: 1.6; }
.flow { display: flex; align-items: stretch; gap: 14px; margin-top: 54px; }
.flowbox { flex: 1; background: #0e1620; border: 1px solid #2b3d52; border-radius: 16px; padding: 25px 18px; text-align: center; }
.flowbox b { display: block; font-size: 29px; font-weight: 600; margin-bottom: 9px; color: #e6edf3; }
.flowbox span { font-size: 21px; color: #8494a7; }
.flowbox.good { border-color: #2f9e5f; background: rgba(34, 197, 94, 0.07); }
.flowbox.bad { border-color: #3d7fd6; background: rgba(79, 140, 255, 0.07); }
.flowarrow { display: flex; align-items: center; font-size: 34px; color: #45566b; }
.boundary-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; margin-top: 38px; }
.boundary { background: #10161f; border: 1px solid #1e2a38; border-radius: 16px; padding: 24px 28px; min-height: 135px; }
.boundary b { display: block; font-size: 25px; color: #b8c6d6; margin-bottom: 8px; }
.boundary span { display: block; font-size: 22px; color: #8494a7; line-height: 1.55; }
.endwrap { text-align: center; display: flex; flex-direction: column; align-items: center; gap: 22px; }
"""


def card_html(body: str) -> str:
    return (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        f"<style>{BASE_CSS}</style></head><body>{body}</body></html>"
    )


def cards() -> list[tuple[str, str, float]]:
    title = """
<div style="text-align:center; display:flex; flex-direction:column; align-items:center; gap:22px">
  <div style="font-size:25px;letter-spacing:9px;color:#4f8cff">2026 第九届传智杯 · AI 大模型创新应用挑战赛</div>
  <div style="font-size:132px;font-weight:800;letter-spacing:7px;margin-top:22px">HybridMind</div>
  <div style="font-size:44px;color:#b8c6d6">可验证的科研智能体</div>
  <div style="width:560px;height:2px;background:#2b3d52;margin:18px 0"></div>
  <div style="font-size:26px;color:#8494a7">B 组 · 商洛学院 · 张云迪</div>
</div>
"""

    problem = """
<div class="chapter"><span>01</span>问题与定位</div>
<h1>答得流畅，<br>不如<span class="hl">答得出处</span>。</h1>
<div class="flow">
  <div class="flowbox"><b>本地 1.5B</b><span>先作答</span></div>
  <div class="flowarrow">→</div>
  <div class="flowbox"><b>三类锚点</b><span>数字 · 术语 · 译文</span></div>
  <div class="flowarrow">→</div>
  <div class="flowbox good"><b>证据校验</b><span>站得住 → 本地保留</span></div>
  <div class="flowarrow">→</div>
  <div class="flowbox bad"><b>按证据升级</b><span>站不住 → 云端</span></div>
</div>
<div class="note">每条结论都能回到原文的 <span class="hl">页码、行、chunk</span>　·　115 题：门控准确率 <span class="hl">85.2%</span>，云端只占 <span class="hl">28.7%</span></div>
"""

    results = """
<div class="chapter"><span>02</span>结果与验证</div>
<h1>结果可复算，<span class="hl">过程可追溯</span>。</h1>
<div class="row" style="margin-top:32px">
  <div class="card" style="flex:1.25">
    <h3>115 道题 · 同一判分口径</h3>
    <table>
      <tr><th>策略</th><th style="text-align:right">准确率</th><th style="text-align:right">云端占比</th><th style="text-align:right">千次成本</th></tr>
      <tr><td>全本地 1.5B</td><td class="n">71.3%</td><td class="n">0%</td><td class="n">¥0.00</td></tr>
      <tr><td>全云端 DeepSeek</td><td class="n">89.6%</td><td class="n">100%</td><td class="n">¥1.65</td></tr>
      <tr class="mark"><td>证据门控路由</td><td class="n hl">85.2%</td><td class="n">28.7%</td><td class="n">¥0.43</td></tr>
    </table>
    <div class="note" style="font-size:22px;margin-top:16px">误拒率 <span class="local">1.0%</span> · 101 道可答题 hybrid chunk hit@5 <span class="hl">0.950</span></div>
  </div>
  <div class="card" style="flex:0.85">
    <h3>可复核的工程证据</h3>
    <div class="metric"><span>单元测试</span><b>221</b></div>
    <div class="metric"><span>节点 / 引用边</span><b>19 / 71</b></div>
    <div class="metric"><span>32 并发 · 80 请求</span><b class="local">0 错误</b></div>
    <div class="metric"><span>峰值 Working Set</span><b>178.8 <small style="font-size:24px;color:#8494a7">MiB</small></b></div>
  </div>
</div>
<div class="note">20 份论文 · 19 篇独立工作 · 518 页 · 2670 个片段 · 22 个工具 · 公式 15 条候选 · 预热缓存后 p95 697.51 ms</div>
"""

    boundary = """
<div class="chapter"><span>03</span>边界</div>
<h1>它<span class="warn">不完美</span>，<br>但边界可以说明。</h1>
<div class="boundary-grid">
  <div class="boundary"><b>官方扫描件</b><span>组委会 pdf/ 未下发；官方 1706.03762v1_img.pdf 原文件未公开，用同版 150dpi 无文本层替代件验证 OCR。</span></div>
  <div class="boundary"><b>公式</b><span>确定性候选 + LaTeX 归一化；复杂分式与上下标仍以页图为准，不冒充完整数学 OCR。</span></div>
  <div class="boundary"><b>并发压测</b><span>单进程、热缓存、CPU-only；20/32 并发 0 错误，不外推到多 worker、GPU 或长时间 soak。</span></div>
  <div class="boundary"><b>评测口径</b><span>115 题只覆盖 3 篇旧语料；门控准确率比全云端低 4.3 个百分点，95% CI 覆盖 0。</span></div>
</div>
<div class="note">这些边界写进 README、27 页技术文档、性能报告与交付前检查报告。</div>
"""

    end = """
<div class="endwrap">
  <div style="font-size:22px;letter-spacing:8px;color:#4f8cff">HYBRIDMIND · 国赛演示视频</div>
  <div style="font-size:108px;font-weight:800;letter-spacing:5px;margin-top:16px">HybridMind</div>
  <div style="font-size:38px;color:#b8c6d6;margin-bottom:18px">可验证的科研工作流</div>
  <div style="width:640px;height:1px;background:#2b3d52;margin:8px 0 18px"></div>
  <div style="font-size:30px;color:#8494a7;line-height:1.8">代码仓库　<span style="color:#c7d4e2">github.com/hanyue0/hybridmind</span><br>在线演示　<span style="color:#c7d4e2">hanyue0-hybridmind.ms.show</span></div>
  <div style="font-size:56px;font-weight:600;margin-top:24px">谢谢观看</div>
</div>
"""

    return [
        ("01_title", card_html(title), 8.0),
        ("03_problem", card_html(problem), 40.0),
        ("12_summary_results", card_html(results), 35.0),
        ("13_summary_boundary", card_html(boundary), 25.0),
        ("14_end", card_html(end), 15.0),
    ]


def ffmpeg() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def find_browser() -> str:
    for path in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(path).exists():
            return path
    found = shutil.which("msedge") or shutil.which("chrome")
    if found:
        return found
    raise SystemExit("找不到 Edge/Chrome")


def render_cards(work: Path) -> None:
    card_dir = work / "cards"
    frame_dir = work / "frames"
    card_dir.mkdir(parents=True, exist_ok=True)
    frame_dir.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    for name, html, _ in cards():
        html_path = card_dir / f"{name}.html"
        html_path.write_text(html, encoding="utf-8")
        png = frame_dir / f"{name}.png"
        subprocess.run(
            [
                browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                "--force-device-scale-factor=1", "--window-size=1920,1080",
                "--virtual-time-budget=2500", f"--screenshot={png}",
                html_path.resolve().as_uri(),
            ],
            capture_output=True, timeout=120,
        )
        print(f"card {name}: {'OK' if png.exists() else 'MISSING'}  {png.stat().st_size if png.exists() else 0} bytes")


# name, kind, seconds。live 名称对应 record_demo_v3.py 的输出。
TIMELINE = [
    ("01_title", "card", 8.0),
    ("home_intro", "live", 27.0),
    ("03_problem", "card", 40.0),
    ("home_scroll", "live", 40.0),
    ("paper", "live", 70.0),
    ("agent", "live", 55.0),
    ("graph", "live", 28.0),
    ("survey", "live", 27.0),
    ("tracking", "live", 50.0),
    ("writing", "live", 45.0),
    ("12_summary_results", "card", 35.0),
    ("13_summary_boundary", "card", 25.0),
    ("14_end", "card", 15.0),
]


def assemble(work: Path, out: Path) -> None:
    ff = ffmpeg()
    clips = work / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    pieces: list[Path] = []
    for name, kind, seconds in TIMELINE:
        if kind == "card":
            png = work / "frames" / f"{name}.png"
            if not png.exists():
                raise SystemExit(f"缺少卡片：{png}")
            clip = clips / f"{name}.mp4"
            subprocess.run(
                [
                    ff, "-hide_banner", "-loglevel", "error", "-y",
                    "-loop", "1", "-i", str(png), "-t", str(seconds),
                    "-r", str(FPS), "-vf", "scale=1920:1080,setsar=1",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-pix_fmt", "yuv420p", str(clip),
                ],
                capture_output=True, timeout=300, check=True,
            )
        else:
            clip = clips / f"{name}.mp4"
            if not clip.exists():
                raise SystemExit(f"缺少实时片段：{clip}")
        pieces.append(clip)
        print(f"piece {name}: {seconds:.1f}s ({kind})")

    listing = work / "concat.txt"
    listing.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in pieces) + "\n", encoding="utf-8")
    total = sum(seconds for _, _, seconds in TIMELINE)
    out.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            ff, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(listing),
            "-vf", f"fps={FPS},fade=t=in:st=0:d=0.6,fade=t=out:st={total - 0.8:.1f}:d=0.8",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out),
        ],
        capture_output=True, timeout=1800,
    )
    if result.returncode != 0:
        print(result.stderr.decode("utf-8", "ignore")[-3000:])
        raise SystemExit("ffmpeg 拼装失败")
    print(f"\n无声成片：{out}\n总时长约 {int(total // 60)}:{int(total % 60):02d}，{out.stat().st_size // 1024} KB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["cards", "assemble"])
    ap.add_argument("--work", default=str(DEFAULT_WORK))
    ap.add_argument("--out", default=str(ROOT.parent / "国赛" / "视频" / "HybridMind_国赛演示视频_无声版_1920x1080.mp4"))
    args = ap.parse_args()
    work = Path(args.work)
    if args.action == "cards":
        render_cards(work)
    else:
        assemble(work, Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
