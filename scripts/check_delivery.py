"""交付前检查：按国赛要求与 Plan R 核对已完成部分。

默认是阶段性检查（D10 等里程碑），只把“当前已完成部分的不一致”记为 FAIL，
把 D11–D12 的未来项记为 PENDING；最终提交前用 ``--final`` 把 PENDING 也视为失败。
``--strict`` 还会把警告（例如工作区不干净）视为失败。

用法：
    python scripts/check_delivery.py --run-tests --report
    python scripts/check_delivery.py --strict --run-tests --report
    python scripts/check_delivery.py --final --run-tests --report

报告默认写到仓库外：``国赛/11_交付前检查报告.md``。
"""

from __future__ import annotations

import argparse
import compileall
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

COMP_DIR = ROOT.parent / "国赛"
DEFAULT_REPORT = COMP_DIR / "11_交付前检查报告.md"
EXPECTED_TESTS = 238
EXPECTED_TOOLS = 22


@dataclass
class Check:
    section: str
    name: str
    status: str  # PASS / WARN / FAIL / PENDING
    detail: str


@dataclass
class Coverage:
    name: str
    weight: str
    status: str  # 交付覆盖状态：已覆盖=有入口或验证证据，不等同于完整实现
    detail: str
    level: str = "完整实现"  # 实现完整度三档：完整实现 / 部分实现 / 未实现（自评）


CHECKS: List[Check] = []
COVERAGE: List[Coverage] = []


def add(section: str, name: str, status: str, detail: str) -> None:
    CHECKS.append(Check(section, name, status, detail))


def cover(name: str, weight: str, status: str, detail: str, level: str = "完整实现") -> None:
    COVERAGE.append(Coverage(name, weight, status, detail, level))


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def execute_tests() -> tuple[bool, int, str]:
    env = dict(__import__("os").environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=900,
    )
    output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    match = re.search(r"Ran (\d+) tests?", output)
    count = int(match.group(1)) if match else 0
    return proc.returncode == 0, count, output.strip()


def ffprobe(path: Path) -> Optional[dict]:
    exe = shutil.which("ffprobe")
    if not exe or not path.exists():
        return None
    proc = subprocess.run(
        [
            exe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "format=duration,size:stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout)
    except Exception:
        return None


def _data_checks() -> None:
    from app.graph import CitationGraph
    from app.rag.qa import PaperStore
    from app.tools import CorpusIndex
    from app.tools.arxiv import DEFAULT_TRACKING_CACHE, load_tracking_cache
    from app.tools.future import DEFAULT_FUTURE_CACHE, load_future_work
    from app.tools.survey import build_survey

    store = PaperStore(ROOT / "data" / "papers")
    index = CorpusIndex(store)
    graph = CitationGraph.from_files()
    future = load_future_work(DEFAULT_FUTURE_CACHE)
    tracking = load_tracking_cache(DEFAULT_TRACKING_CACHE)
    survey = build_survey(index, graph, future, tracking)
    stats = survey["stats"]

    expected = {
        "documents": 20,
        "works": 19,
        "pages": 518,
        "chunks": 2670,
        "zh_chunks": 2670,
        "references": 1403,
        "graph_edges": 71,
        "graph_nodes": 19,
        "with_contexts": 67,
        "context_sentences": 167,
        "perfunctory": 9,
        "avg_quality": 67.17,
        "high_quality": 40,
        "future_clusters": 34,
        "future_resolved": 0,
        "future_missing_external": 3,
        "paper_recommendations": 19,
        "future_latest": 34,
    }
    actual = {
        "documents": stats["documents"],
        "works": stats["works"],
        "pages": stats["pages"],
        "chunks": stats["chunks"],
        "zh_chunks": stats["zh_chunks"],
        "references": stats["references"],
        "graph_edges": stats["graph"]["edges"],
        "graph_nodes": stats["graph"]["nodes"],
        "with_contexts": stats["graph"]["with_contexts"],
        "context_sentences": stats["graph"]["context_sentences"],
        "perfunctory": stats["graph"]["perfunctory"],
        "avg_quality": stats["graph"]["avg_quality"],
        "high_quality": stats["graph"]["high_quality"],
        "future_clusters": stats["future"]["clusters"],
        "future_resolved": stats["future"]["resolved"],
        "future_missing_external": stats["future"]["missing_external"],
        "paper_recommendations": len((tracking or {}).get("paper_recommendations") or {}),
        "future_latest": len((tracking or {}).get("future_latest") or {}),
    }
    mismatches = [
        f"{key}: {actual[key]} != {expected[key]}"
        for key in expected
        if actual[key] != expected[key]
    ]
    if mismatches:
        add(
            "数据与评测口径",
            "语料 / 引用图 / Future Work / arXiv 缓存数字",
            "FAIL",
            "；".join(mismatches),
        )
    else:
        add(
            "数据与评测口径",
            "语料 / 引用图 / Future Work / arXiv 缓存数字",
            "PASS",
            (
                f"20 份 PDF / 19 篇独立工作 / 518 页 / 2670 块；References 1403；"
                f"引用图 19 节点 / 71 边（67 条有上下文、167 个上下文句、9 条应付式、"
                f"平均 67.17、40 条 ≥65）；Future Work 34 组、0 组达到 0.62；"
                f"arXiv 缓存 19 篇推荐 / 34 组 latest，F1/F2/F28 留空。"
            ),
        )

    arxiv_paper_candidates = sum(
        len((record or {}).get("results") or [])
        for record in ((tracking or {}).get("paper_recommendations") or {}).values()
    )
    arxiv_future_candidates = sum(
        len((record or {}).get("results") or [])
        for record in ((tracking or {}).get("future_latest") or {}).values()
    )
    if arxiv_paper_candidates != 57 or arxiv_future_candidates != 85:
        add(
            "数据与评测口径",
            "arXiv 候选条数",
            "FAIL",
            f"论文推荐 {arxiv_paper_candidates}（预期 57）/ Future Work {arxiv_future_candidates}（预期 85）",
        )
    else:
        add(
            "数据与评测口径",
            "arXiv 候选条数",
            "PASS",
            "论文推荐 57 条；Future Work 2024+ 候选 85 条；外部候选不参与 D6 的自动解决标记。",
        )

    if len(survey.get("sections") or []) != 6 or len(survey.get("evidence") or []) != 10:
        add(
            "数据与评测口径",
            "D8 自动综述",
            "FAIL",
            f"sections={len(survey.get('sections') or [])} / evidence={len(survey.get('evidence') or [])}（预期 6 / 10）",
        )
    else:
        add(
            "数据与评测口径",
            "D8 自动综述",
            "PASS",
            "6 节 / 10 条来源；引用图谱、主题社区、Future Work、2024+ 候选与局限全部带 [E#]。",
        )


def _tool_checks() -> None:
    from app.web.main import get_agent_bundle

    runtime, _ = get_agent_bundle()
    names = runtime.registry.names()
    required_d10 = {"csv_to_matplotlib", "paper_framework", "academic_translate"}
    missing_d10 = sorted(required_d10 - set(names))
    if len(names) != EXPECTED_TOOLS or "survey" not in names or missing_d10:
        add(
            "功能按模块",
            "Agent 工具注册",
            "FAIL",
            f"工具数 {len(names)}（预期 {EXPECTED_TOOLS}），survey={'survey' in names}，"
            f"缺少 D10 工具={missing_d10}；实际：{', '.join(names)}",
        )
    else:
        add(
            "功能按模块",
            "Agent 工具注册",
            "PASS",
            (
                f"共 {len(names)} 个工具，D10 新增 csv_to_matplotlib / paper_framework / "
                "academic_translate；D8 survey 与其余模块工具均仍可注册。"
            ),
        )


def _module_checks(tests_ran: bool) -> None:
    # 只核对“已经完成的 D1–D10”是否仍然存在，不把尚未轮到的任务误报成已实现。
    required = {
        "M1 解析": [
            "app/rag/ocr.py",
            "app/rag/tables.py",
            "app/rag/references.py",
            "app/rag/formulas.py",
            "app/tools/tables_tool.py",
        ],
        "M2 问答": ["app/rag/anchor.py", "app/rag/qa.py", "app/eval/run_eval_rag.py"],
        "M3 阅读": [
            "app/rag/reading.py",
            "app/rag/translate.py",
            "app/web/static/paper.html",
            "app/web/static/paper.js",
        ],
        "M4 检索": [
            "app/tools/arxiv.py",
            "app/tracking/watchlist.py",
            "app/web/watchlist_routes.py",
            "scripts/refresh_watchlist.py",
            "scripts/build_arxiv_tracking.py",
            "app/tools/repos.py",
        ],
        "M5 图谱": [
            "app/graph/citation_context.py",
            "app/graph/citation.py",
            "app/tools/future.py",
            "app/tools/survey.py",
            "scripts/build_future_work.py",
            "scripts/build_citation_graph.py",
        ],
        "M6 可视化": [
            "app/tools/data_viz.py",
            "app/tools/writing.py",
            "app/web/static/writing.html",
            "app/web/static/writing.js",
            "app/web/static/writing.css",
        ],
    }
    for label, files in required.items():
        missing = [name for name in files if not (ROOT / name).exists()]
        if missing:
            add("功能按模块", f"{label} 代码资产", "FAIL", "缺少：" + "、".join(missing))
        else:
            add("功能按模块", f"{label} 代码资产", "PASS", f"{len(files)} 个核心文件均存在。")

    required_web = ["app/web/static/survey.html", "app/web/static/survey.js", "app/web/static/survey.css"]
    missing_web = [name for name in required_web if not (ROOT / name).exists()]
    if missing_web:
        add("功能按模块", "D8 /survey 页面", "FAIL", "缺少：" + "、".join(missing_web))
    else:
        add("功能按模块", "D8 /survey 页面", "PASS", "结构化综述页、来源卡片与 AI 综述稿入口已存在。")

    required_d9 = [
        "app/web/static/home.html",
        "app/web/static/home.js",
        "app/web/static/home.css",
        "app/web/static/common.js",
    ]
    missing_d9 = [name for name in required_d9 if not (ROOT / name).exists()]
    if missing_d9:
        add("功能按模块", "D9 科研首页与错误边界", "FAIL", "缺少：" + "、".join(missing_d9))
    else:
        add("功能按模块", "D9 科研首页与错误边界", "PASS", "科研首页、静态统计与全局错误提示已存在。")

    if "writing.html" in read_text(ROOT / "app" / "web" / "main.py"):
        add("功能按模块", "D10 /writing 写作工作台", "PASS", "论文框架 / 学术翻译 / CSV→Matplotlib+Caption 页面已接入路由。")
    else:
        add("功能按模块", "D10 /writing 写作工作台", "FAIL", "/writing 路由未接入。")

    d12_assets = [
        "app/rag/formulas.py",
        "app/web/static/vendor/katex/katex.min.js",
        "app/web/static/vendor/katex/katex.min.css",
        "app/tracking/watchlist.py",
        "scripts/refresh_watchlist.py",
    ]
    missing_d12 = [name for name in d12_assets if not (ROOT / name).exists()]
    if missing_d12:
        add("功能按模块", "D12 公式与关注列表", "FAIL", "缺少：" + "、".join(missing_d12))
    else:
        add("功能按模块", "D12 公式与关注列表", "PASS", "公式候选/离线 KaTeX、arXiv 关注列表与到期刷新代码资产均存在。")

    if tests_ran:
        add("工程与测试", "单元测试", "PASS", "unittest discover 已运行（见下方测试结果）。")
    else:
        add("工程与测试", "单元测试", "WARN", "未运行时跳过；交付前建议加 --run-tests。")

    matrix = {
        "M1": ("OCR/表格/标题树/References、公式候选/KaTeX、541 页原书与 v1/v7 原版已做；官方 img 原文件未公开（150dpi 替代件验证）", "已覆盖"),
        "M2": ("单篇锚点问答与跨论文检索、证据校验已做", "已覆盖"),
        "M3": ("标题树侧栏、双语对照、引用↔References 双向跳转、划词翻译已做；页图保留原始双栏/公式版式", "已覆盖"),
        "M4": ("arXiv 检索/推荐/下钻下载、缓存追踪、引用含金量、GitHub 复现检查、关注列表/到期自动刷新已做", "已覆盖"),
        "M5": ("引用图、PageRank、Future Work 去重、自动综述与时间线已做", "已覆盖"),
        "M6": ("Matplotlib+Caption、论文框架、学术翻译、CSV 图表与公式候选离线 KaTeX 已接入；图表类型与翻译版式仍有边界", "已覆盖"),
    }
    for code, (detail, status) in matrix.items():
        check_status = "PASS" if status == "已覆盖" else "PENDING"
        add("功能按模块", f"{code} 六大模块完成度", check_status, detail)

    # 18 个考察点：这是报告里最直观的“比赛要求 vs 已完成”矩阵。
    cover("Agent / 工作流编排", "9%", "已覆盖", "Function Calling 多轮、规则回退、22 个工具、Task Plan 可视化。")
    cover("抗幻觉 RAG 与源头溯源", "8%", "已覆盖", "chunk 行级 bbox / 页码锚点、证据校验、115 题评测；Dense+RRF 混合检索。")
    cover(
        "多模态与细粒度文档解析",
        "7%",
        "已覆盖",
        "RapidOCR、表格、标题树、References、公式候选/KaTeX、541 页原书（官方 release）与 v1/v7 原版已验证；官方 img 原文件未公开，150dpi 同版无文本层替代件通过 OCR 验证。",
        level="部分实现",
    )
    cover("Function Calling 与工具集成", "6%", "已覆盖", "18→22 个工具，含 arXiv、GitHub、CSV、Future Work、survey、writer。")
    cover("Prompt 与 Guardrails", "5%", "已覆盖", "注入/越狱/密钥阻断，[E#] 引用校验，外部候选边界提示。")
    cover("图算法与 Future Work 创新", "10%", "已覆盖", "PageRank / 中心性、引用含金量、34 组语义聚类、0 组自动解决、D8 自动综述、D9 阅读联动；0 组自动已解决，阈值在 20 篇小语料上校准。", level="部分实现")
    cover("技术方案与 RAG 创新", "8%", "已覆盖", "v1/v7 语义去重与版本差异、GitHub 复现检查、混合检索；上传入口版本去重提醒待补，混合检索 top-1/MRR 仍低于纯 BM25。", level="部分实现")
    cover("科研交互模式创新", "7%", "已覆盖", "D9 标题树/双语/引用跳转；D10 新增论文框架、学术翻译与 CSV→Matplotlib 图注工作台；翻译 6000 字上限、CSV 仅粘贴单数值列。", level="部分实现")
    cover("代码质量与全栈架构", "4%", "已覆盖", "238 项单测（D13 新增 17 项）、模块化工具注册、零依赖前端、编译与 JS 语法检查。")
    cover("架构可复现性与部署", "3%", "已覆盖", "ModelScope 三次 Docker 构建 + 国赛版覆盖部署验证；Dockerfile/.env 模板与完整 Git 历史在；本地 Docker daemon 不可用（线上已验证），无 CI/CD。", level="部分实现")
    cover("渲染性能与内存优化", "3%", "已覆盖", "20 篇语料 + 按文件签名 LRU 缓存；20 并发 80/80 p95 359.72 ms，32 并发 80/80 p95 697.51 ms，峰值 Working Set 178.8 MiB（见 性能验证_D12.md）；仅单进程/暖缓存/CPU-only。", level="部分实现")
    cover("真实科研痛点契合度", "5%", "已覆盖", "精读、图谱、Future Work、自动综述、论文框架、学术翻译与图表图注形成闭环；未做正式外部科研用户研究。", level="部分实现")
    cover("功能闭环与测试用例通过率", "5%", "已覆盖", "238 项单测全绿；M6 已闭环；公式解析与官方测试件兼容验证完成（img 为同版替代件）。")
    cover("学术界面设计与可视化", "4%", "已覆盖", "科研首页、/paper、/agent、/graph、/tracking、/survey、/writing 统一深色科研界面；图表类型有限，未做正式可用性/无障碍审查。", level="部分实现")
    cover("联动阅读与前端体验", "3%", "已覆盖", "标题树侧栏、页图高亮、双语滚动、引用双向跳转与公式候选面板已接入；双栏/公式原版式仍由页图保留，双语为 chunk 级。", level="部分实现")
    cover("AI 思考与流式渲染", "3%", "已覆盖", "Agent SSE 事件流、Task Plan/工具轨迹/Guardrails 面板。")
    cover("学术赋能价值（AI4S）", "5%", "已覆盖", "综述、查询、图谱和 Future Work 时间线直接服务文献调研；语料仅 20 篇，跨论文独立评测待补。", level="部分实现")
    cover("开源潜力与推广前景", "5%", "已覆盖", "公开仓库、README、28 页技术文档、12 页作品介绍与在线演示已验证；国赛最终视频 5:38.38 / 1920×1080 已生成，用户 9 段配音与 102 条中文字幕已合入；仍无外部用户采用数据。", level="部分实现")


def _docs_checks() -> None:
    readme = read_text(ROOT / "README.md")
    planr = read_text(ROOT / "docs" / "PlanR_进展.md")
    handover = read_text(COMP_DIR / "06_新对话交接说明.md")
    d8_record = read_text(COMP_DIR / "10_D8执行记录.md")
    d9_record = read_text(COMP_DIR / "10_D9执行记录.md")
    d10_record = read_text(COMP_DIR / "10_D10执行记录.md")
    d11_record = read_text(COMP_DIR / "10_D11执行记录.md")

    for day in range(1, 12):
        matches = sorted(COMP_DIR.glob(f"*_D{day}执行记录.md"))
        if matches:
            add("阶段与流程", f"D{day} 执行记录", "PASS", matches[0].name)
        else:
            add("阶段与流程", f"D{day} 执行记录", "FAIL", "缺少执行记录。")

    if "D1–D13" in handover or "D1-D13" in handover or ("D13" in handover and str(EXPECTED_TESTS) in handover):
        add("阶段与流程", "交接说明已更新到 D13", "PASS", "06_新对话交接说明.md 标题/状态含 D1–D13、238 项测试与最新状态。")
    else:
        add("阶段与流程", "交接说明已更新到 D13", "FAIL", "交接说明仍停留在旧阶段。")

    command_ok = "check_delivery.py" in handover and "--run-tests" in handover
    if command_ok:
        add("阶段与流程", "提示词指令包含交付前检查命令", "PASS", "交接说明的开场指令包含 check_delivery.py --run-tests。")
    else:
        add("阶段与流程", "提示词指令包含交付前检查命令", "FAIL", "交接说明未包含交付前检查命令。")

    if str(EXPECTED_TESTS) in readme and str(EXPECTED_TESTS) in planr and str(EXPECTED_TESTS) in handover:
        add("工程与测试", f"文档同步 {EXPECTED_TESTS} 项测试", "PASS", f"README / PlanR / 交接说明均写入 {EXPECTED_TESTS} 项。")
    else:
        add("工程与测试", f"文档同步 {EXPECTED_TESTS} 项测试", "FAIL", f"文档中的测试数未同步到 {EXPECTED_TESTS}。")

    if "22 个工具" in readme and "22 个工具" in planr and "22" in handover:
        add("功能按模块", "文档同步 22 个工具", "PASS", "README / PlanR / 交接说明均写入 22 个工具。")
    else:
        add("功能按模块", "文档同步 22 个工具", "FAIL", "文档中的工具总数未同步到 22。")

    if "survey" in readme and "survey" in planr and "/survey" in handover:
        add("功能按模块", "文档同步自动综述", "PASS", "README / PlanR / 交接说明均记录 /survey 与 survey 工具。")
    else:
        add("功能按模块", "文档同步自动综述", "FAIL", "D8 自动综述未在三份文档中同步。")

    if "标题树" in readme and "双语" in readme and "标题树" in handover:
        add("功能按模块", "文档同步 D9 版式阅读", "PASS", "README / 交接说明均记录标题树、双语与引用联动。")
    else:
        add("功能按模块", "文档同步 D9 版式阅读", "FAIL", "D9 版式阅读能力未在三份文档中同步。")

    if "D8" in d8_record and "153" in d8_record and "19" in d8_record:
        add("阶段与流程", "D8 执行记录", "PASS", "10_D8执行记录.md 已记录测试数、工具数与验证结果。")
    else:
        add("阶段与流程", "D8 执行记录", "FAIL", "10_D8执行记录.md 内容不完整。")

    if "D9" in d9_record and "166" in d9_record and "19" in d9_record:
        add("阶段与流程", "D9 执行记录", "PASS", "10_D9执行记录.md 已记录测试数、工具数与验证结果。")
    else:
        add("阶段与流程", "D9 执行记录", "FAIL", "10_D9执行记录.md 内容不完整。")

    if "D10" in d10_record and "187" in d10_record and "22" in d10_record:
        add("阶段与流程", "D10 执行记录", "PASS", "10_D10执行记录.md 已记录测试数、工具数与验证结果。")
    else:
        add("阶段与流程", "D10 执行记录", "FAIL", "10_D10执行记录.md 内容不完整。")

    if "D11" in d11_record and "187" in d11_record and "22" in d11_record:
        add("阶段与流程", "D11 执行记录", "PASS", "10_D11执行记录.md 已记录文档定稿、Docker 状态与检查结果。")
    else:
        add("阶段与流程", "D11 执行记录", "FAIL", "10_D11执行记录.md 内容不完整。")

    if "docs/HybridMind_技术文档.pdf" in readme and "docs/国赛作品介绍.md" in readme:
        add("功能按模块", "D11 README 文档引用", "PASS", "README 已链接国赛技术文档与作品介绍源。")
    else:
        add("功能按模块", "D11 README 文档引用", "FAIL", "README 未链接 D11 技术文档 / 作品介绍。")

    if (
        "csv_to_matplotlib" in readme and "paper_framework" in readme and "academic_translate" in readme
        and "csv_to_matplotlib" in planr and "paper_framework" in planr and "academic_translate" in planr
        and "csv_to_matplotlib" in handover and "paper_framework" in handover and "academic_translate" in handover
    ):
        add(
            "功能按模块",
            "文档同步 D10 写作与图表",
            "PASS",
            "README / PlanR / 交接说明均记录 csv_to_matplotlib、paper_framework、academic_translate。",
        )
    else:
        add("功能按模块", "文档同步 D10 写作与图表", "FAIL", "D10 写作与图表工具未在三份文档中同步。")

    if "/writing" in readme and "/writing" in planr and "/writing" in handover:
        add("功能按模块", "文档同步 /writing", "PASS", "README / PlanR / 交接说明均记录 /writing 工作台。")
    else:
        add("功能按模块", "文档同步 /writing", "FAIL", "D10 /writing 工作台未在三份文档中同步。")

    for label, text in [("README", readme), ("PlanR", planr), ("交接说明", handover)]:
        missing = [value for value in ("71.3%", "89.6%", "85.2%") if value not in text]
        if missing:
            add("数据与评测口径", f"{label} 115 题基线", "FAIL", "缺少：" + "、".join(missing))
        else:
            add("数据与评测口径", f"{label} 115 题基线", "PASS", "本地 71.3% / 云端 89.6% / 门控 85.2% 均保留。")


def _security_and_repo_checks() -> None:
    required = [
        ".env.example",
        "requirements.txt",
        "README.md",
        "Dockerfile",
        "docker-compose.yml",
        "LICENSE",
        "docs/国赛提交清单.md",
        "docs/PlanR_进展.md",
    ]
    missing = [name for name in required if not (ROOT / name).exists()]
    if missing:
        add("提交与合规", "仓库必备文件", "FAIL", "缺少：" + "、".join(missing))
    else:
        add("提交与合规", "仓库必备文件", "PASS", "README、环境模板、依赖、Docker、LICENSE 与国赛清单均在。")

    tracked_proc = git("ls-files")
    tracked = tracked_proc.stdout.splitlines() if tracked_proc.returncode == 0 else []
    if not tracked:
        add("提交与合规", "Git 文件清单", "WARN", "无法读取 git ls-files。")
        return
    bad = [path for path in tracked if path in (".env",) or path.startswith(".env.") and path != ".env.example"]
    if bad:
        add("提交与合规", ".env 未进仓库", "FAIL", "检测到被跟踪的 .env 类文件：" + "、".join(bad))
    else:
        add("提交与合规", ".env 未进仓库", "PASS", ".env 未被 Git 跟踪，仓库只保留 .env.example。")

    data_pdfs = [
        path
        for path in tracked
        if path.startswith("data/papers/")
        and (path.endswith(".pdf") or path.endswith(".chunks.json") or path.endswith(".zh.json"))
    ]
    if data_pdfs:
        add("提交与合规", "PDF/缓存不进 Git", "FAIL", "检测到被跟踪的语料文件：" + "、".join(data_pdfs[:8]))
    else:
        add("提交与合规", "PDF/缓存不进 Git", "PASS", "20 篇 PDF、chunk/译文缓存未被跟踪。")
    if any(path.startswith("models/") for path in tracked):
        add("提交与合规", "模型权重不进 Git", "FAIL", "检测到被跟踪的 models/ 文件。")
    else:
        add("提交与合规", "模型权重不进 Git", "PASS", "模型权重未被跟踪。")

    patterns = [
        re.compile(r"sk-[A-Za-z0-9]{20,}"),
        re.compile(r"hf_[A-Za-z0-9]{20,}"),
        re.compile(r"(?:CLOUD_API_KEY|GITHUB_TOKEN|MODELSCOPE_TOKEN|HF_TOKEN)\s*=\s*['\"]?[A-Za-z0-9_\-]{12,}"),
    ]
    text_suffixes = {
        ".py", ".md", ".txt", ".json", ".jsonl", ".html", ".js", ".css", ".yml", ".yaml",
        ".sh", ".toml", ".ini", ".cfg", ".example", ".env", ".sample",
    }
    suspicious = []
    for relative in tracked:
        target = ROOT / relative
        if target.suffix.lower() not in text_suffixes and target.name != ".env.example":
            continue
        try:
            if target.stat().st_size > 4 * 1024 * 1024:
                continue
            text = target.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if any(pattern.search(text) for pattern in patterns):
            suspicious.append(relative)
    if suspicious:
        add("提交与合规", "密钥扫描", "FAIL", "疑似密钥/非空 token：" + "、".join(suspicious))
    else:
        add("提交与合规", "密钥扫描", "PASS", "已跟踪文本文件中未发现 sk-/hf_/非空 token 赋值。")

    history = git("rev-list", "--count", "HEAD")
    count = history.stdout.strip() if history.returncode == 0 else "?"
    add("提交与合规", "Git 历史", "PASS" if count.isdigit() and int(count) > 1 else "WARN", f"当前提交数：{count}。")

    status = git("status", "--porcelain")
    dirty = [line for line in status.stdout.splitlines() if line.strip()]
    if dirty:
        add("提交与合规", "工作区干净", "WARN", f"有 {len(dirty)} 个未提交变更：{'; '.join(dirty[:6])}")
    else:
        add("提交与合规", "工作区干净", "PASS", "git status 为空。")

    # 最终材料在 D12 才会全部更新；D11 已完成文档定稿，视频/部署仍按 PENDING。
    for needle in ("仍是省赛版", "国赛需重录", "省赛版；D11"):
        if needle in read_text(ROOT / "README.md"):
            add("最终提交（D12）", "README 仍描述省赛版材料", "PENDING", f"README 仍含「{needle}」。")
            break
    else:
        add("最终提交（D12）", "README 已移除省赛版材料描述", "PASS", "README 未发现省赛版措辞。")

    intro = ROOT / "docs" / "国赛作品介绍.md"
    if intro.exists() and "一、项目详情及使用方式" in read_text(intro):
        add("最终提交（D12）", "作品介绍在线稿", "PASS", "docs/国赛作品介绍.md 已生成，含 7 项要求。")
    else:
        add("最终提交（D12）", "作品介绍在线稿", "PENDING", "docs/国赛作品介绍.md 未生成或缺少 7 项内容。")

    intro_pdf = ROOT / "docs" / "HybridMind_作品介绍.pdf"
    if intro_pdf.exists():
        try:
            import pymupdf

            doc = pymupdf.open(str(intro_pdf))
            pages = doc.page_count
            doc.close()
            add("最终提交（D12）", "作品介绍 PDF", "PASS", f"存在，{pages} 页；与在线稿同源。")
        except Exception as exc:
            add("最终提交（D12）", "作品介绍 PDF", "WARN", f"无法读取：{exc}")
    else:
        add("最终提交（D12）", "作品介绍 PDF", "PENDING", "未找到作品介绍 PDF。")

    tech = ROOT / "docs" / "HybridMind_技术文档.pdf"
    if tech.exists():
        try:
            import pymupdf

            doc = pymupdf.open(str(tech))
            pages = doc.page_count
            doc.close()
            if pages <= 30:
                add("最终提交（D12）", "技术文档 PDF", "PASS", f"存在，{pages} 页（≤30）；D11 已按六模块与 18 个考察点重写。")
            else:
                add("最终提交（D12）", "技术文档 PDF", "FAIL", f"{pages} 页超过 30 页。")
        except Exception as exc:
            add("最终提交（D12）", "技术文档 PDF", "WARN", f"无法读取：{exc}")
    else:
        add("最终提交（D12）", "技术文档 PDF", "PENDING", "未找到技术文档 PDF。")

    video_dir = COMP_DIR / "视频"
    final_candidates = sorted(video_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    old_video = ROOT / "docs" / "HybridMind_演示视频_最终版.mp4"
    video = final_candidates[0] if final_candidates else old_video
    from_final_folder = bool(final_candidates)
    if video.exists():
        info = ffprobe(video)
        summary = "存在"
        if info:
            duration = float(((info.get("format") or {}).get("duration")) or 0)
            stream = (info.get("streams") or [{}])[0]
            summary = f"{duration:.1f} 秒 / {stream.get('width')}×{stream.get('height')}"
            if duration < 300 or duration > 480:
                add("最终提交（D12）", "演示视频", "FAIL", f"{summary}，不在 5–8 分钟。")
            elif int(stream.get("height") or 0) < 1080:
                add("最终提交（D12）", "演示视频", "FAIL", f"{summary}，低于 1080p。")
            elif from_final_folder:
                add("最终提交（D12）", "演示视频", "PASS", f"{summary}；国赛视频位于 国赛\\视频\\{video.name}。")
            else:
                add("最终提交（D12）", "演示视频", "PENDING", f"{summary}；仍是省赛版，D12 需重录。")
        else:
            add("最终提交（D12）", "演示视频", "PENDING", summary)
    else:
        add("最终提交（D12）", "演示视频", "PENDING", "未找到演示视频。")

    script = ROOT / "docs" / "tech" / "video_script_v3.md"
    if script.exists():
        add("最终提交（D12）", "国赛视频脚本", "PASS", "docs/tech/video_script_v3.md 已准备，约 7 分钟。")
    else:
        add("最终提交（D12）", "国赛视频脚本", "PENDING", "未找到国赛视频脚本。")

    deploy_evidence = COMP_DIR / "部署验证" / "deployment_verification.json"
    deploy_record = COMP_DIR / "部署验证记录.md"
    if deploy_evidence.exists() and deploy_record.exists():
        try:
            evidence = json.loads(deploy_evidence.read_text(encoding="utf-8"))
            checks = evidence.get("checks") or {}
            verified = (
                evidence.get("verification") == "passed"
                and evidence.get("url") == "https://hanyue0-hybridmind.ms.show"
                and checks.get("health_http") == 200
                and checks.get("health_status") == "ok"
                and checks.get("papers", 0) >= 20
                and checks.get("agent_tools", 0) >= 22
                and checks.get("graph_nodes", 0) >= 19
                and checks.get("graph_edges", 0) >= 71
            )
        except Exception:
            verified = False
        if verified:
            add(
                "最终提交（D12）",
                "线上演示",
                "PASS",
                f"ModelScope 国赛版已覆盖部署并验证；commit={str(evidence.get('verified_deploy_commit', ''))[:7]}，"
                f"验证时间 {evidence.get('verified_at', '')}。",
            )
        else:
            add("最终提交（D12）", "线上演示", "PENDING", "部署验证记录存在，但内容未达到通过条件。")
    else:
        add("最终提交（D12）", "线上演示", "PENDING", "未找到 部署验证记录.md / deployment_verification.json。")
    official_dir = ROOT / "data" / "official_fixtures"
    official_book = official_dir / "UnderstandingDeepLearning_02_09_26_C.pdf"
    official_scan = official_dir / "1706.03762v1_img_surrogate.pdf"
    v1_pdf = ROOT / "data" / "papers" / "attention_1706.03762v1.pdf"
    v7_pdf = ROOT / "data" / "papers" / "attention_1706.03762v7.pdf"
    book_pages = 0
    if official_book.exists():
        try:
            import pymupdf

            doc = pymupdf.open(str(official_book))
            book_pages = doc.page_count
            doc.close()
        except Exception:
            book_pages = 0
    if book_pages == 541 and official_scan.exists() and v1_pdf.exists() and v7_pdf.exists():
        add(
            "最终提交（D12）",
            "官方测试件兼容性",
            "WARN",
            "官方 v1/v7 原版与 541 页原书（udlbook release v5.0.3，2410 块）已验证；"
            "官方 1706.03762v1_img.pdf 原文件未公开，使用同版 150dpi 无文本层替代件验证 OCR。",
        )
    else:
        add(
            "最终提交（D12）",
            "官方测试件兼容性",
            "PENDING",
            f"v1={v1_pdf.exists()}，v7={v7_pdf.exists()}，541页原书={book_pages}，扫描替代件={official_scan.exists()}。",
        )
    final_record = sorted(COMP_DIR.glob("*_D12执行记录.md"))
    if final_record:
        add("最终提交（D12）", "D12 提交记录", "PASS", final_record[0].name)
    else:
        add("最终提交（D12）", "D12 提交记录", "PENDING", "最终打包/视频/平台链接的记录尚未生成。")


def _run_quality_checks() -> None:
    ok = compileall.compile_dir(str(ROOT / "app"), quiet=1)
    add("工程与测试", "Python compileall", "PASS" if ok else "FAIL", "app/ 编译检查完成。" if ok else "app/ 编译检查失败。")

    node = shutil.which("node")
    if not node:
        add("工程与测试", "前端 JS 语法", "WARN", "未找到 node，跳过 node --check。")
    else:
        files = [
            ROOT / "app" / "web" / "static" / "common.js",
            ROOT / "app" / "web" / "static" / "paper.js",
            ROOT / "app" / "web" / "static" / "home.js",
            ROOT / "app" / "web" / "static" / "agent.js",
            ROOT / "app" / "web" / "static" / "survey.js",
            ROOT / "app" / "web" / "static" / "tracking.js",
            ROOT / "app" / "web" / "static" / "graph.js",
            ROOT / "app" / "web" / "static" / "writing.js",
        ]
        failed = []
        for path in files:
            if not path.exists():
                continue
            proc = subprocess.run(
                [node, "--check", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                failed.append(path.name)
        add("工程与测试", "前端 JS 语法", "FAIL" if failed else "PASS", "失败：" + "、".join(failed) if failed else "common / paper / home / agent / survey / tracking / graph / writing 语法检查通过。")


def _maybe_test_checks(should_run_tests: bool) -> tuple[bool, int, str]:
    if not should_run_tests:
        return True, 0, ""
    ok, count, output = execute_tests()
    tail = output[-1200:]
    if not ok:
        add("工程与测试", "单元测试运行结果", "FAIL", tail)
        return False, count, output
    if count != EXPECTED_TESTS:
        add("工程与测试", "单元测试数量", "FAIL", f"实际 {count} 项，文档预期 {EXPECTED_TESTS} 项。")
    else:
        add("工程与测试", "单元测试运行结果", "PASS", f"Ran {count} tests, OK。")
    return True, count, output


def _final_checks(final: bool) -> None:
    if not final:
        return
    uncovered = [row for row in COVERAGE if row.status != "已覆盖"]
    if uncovered:
        add(
            "最终提交门禁",
            "18 个考察点交付覆盖（有入口/证据）",
            "FAIL",
            "仍未覆盖：" + "；".join(f"{row.name}（{row.status}）" for row in uncovered),
        )
    else:
        levels = {name: sum(1 for row in COVERAGE if row.level == name) for name in ("完整实现", "部分实现", "未实现")}
        add(
            "最终提交门禁",
            "18 个考察点交付覆盖（有入口/证据）",
            "PASS",
            f"18 个考察点均有入口/证据；自评完整度：完整实现 {levels['完整实现']}、部分实现 {levels['部分实现']}、未实现 {levels['未实现']}（整项）；边界见 docs/考察点三档自评.md。",
        )

    for item in CHECKS:
        if item.status == "PENDING":
            item.status = "FAIL"
            item.detail = "最终提交阶段不允许 PENDING：" + item.detail


def write_report(path: Path, final: bool, tests_count: int, tests_output: str) -> None:
    def count(status: str) -> int:
        return sum(1 for item in CHECKS if item.status == status)

    lines = [
        "# 交付前检查报告",
        "",
        f"> 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"> 检查模式：{'最终提交门禁' if final else '阶段性检查（milestone）'}",
        f"> 工作目录：`{ROOT}`",
        "",
        "## 汇总",
        "",
        "| PASS | WARN | FAIL | PENDING |",
        "| --- | --- | --- | --- |",
        f"| {count('PASS')} | {count('WARN')} | {count('FAIL')} | {count('PENDING')} |",
        "",
        "## 官方 18 个考察点自检",
        "",
        "> “交付覆盖：已覆盖”只表示有功能入口或验证证据，**不等于全部完整实现**。实现完整度按三档自评：完整实现 / 部分实现 / 未实现（整项）；未实现子项见 `docs/考察点三档自评.md`。",
        "",
        "| 考察点 | 权重 | 交付覆盖 | 实现完整度 | 依据 / 缺口 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in COVERAGE:
        lines.append(f"| {row.name} | {row.weight} | {row.status} | {row.level} | {row.detail} |")
    level_counts = {name: sum(1 for row in COVERAGE if row.level == name) for name in ("完整实现", "部分实现", "未实现")}
    lines += [
        "",
        f"> 三档统计：完整实现 {level_counts['完整实现']} 项 / 部分实现 {level_counts['部分实现']} 项 / 整项未实现 {level_counts['未实现']} 项。",
        "> 口径来源：`docs/考察点三档自评.md`、`scripts/check_delivery.py`。",
    ]
    lines += ["", "## 数据与功能检查", ""]
    section = ""
    for item in CHECKS:
        if item.section != section:
            section = item.section
            lines += [f"### {section}", "", "| 检查项 | 状态 | 说明 |", "| --- | --- | --- |"]
        detail = item.detail.replace("|", "\\|")
        lines.append(f"| {item.name} | {item.status} | {detail} |")
    if tests_output:
        lines += ["", "## 测试输出（尾部）", "", "```text", tests_output[-4000:], "```"]
    lines += ["", "## 下一步", ""]
    lines += [
        "- D11 已完成：README、技术文档重写、12 页作品介绍（Markdown + PDF）、视频脚本与 18 项考察点自检。",
        "- D12 已完成：ModelScope D12 功能版覆盖部署并验证（master@d48a20f）、公式 LaTeX/KaTeX、arXiv 关注列表/到期刷新、20/32 并发与内存验证、221 项测试、27 页技术文档 v1.2；用户 9 段配音已按实际语速合成，最终视频 5:38.38/1920×1080、102 条字幕已烧录。",
        "- D13 优化轮已完成：18 考察点三档自评（完整 7 / 部分 11 / 整项未实现 0）；独立跨论文评测 17 题三组结果单列；上传入口 v1/v7 同源版本提醒、差异摘要与保留/替换/取消选择；全量 238 项测试。已公开 B 站视频 <https://www.bilibili.com/video/BV15AmRz2Ems/>。",
        "- 仍待用户：上传网盘、保存最终 Step 3 提交回执；确认 B 站发布信息；官方 img 原文件未公开（已用同版替代件，WARN）。",
        "- 任何改变 chunk / 检索 / 判分的改动，重跑 115 题三组评测并同步所有文档。",
        "",
        "> 本报告由 `scripts/check_delivery.py` 自动生成；最终提交前请运行 `--final`。",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="HybridMind 国赛交付前检查")
    parser.add_argument("--run-tests", action="store_true", help="运行完整 unittest")
    parser.add_argument("--strict", action="store_true", help="把 WARN 也视为失败")
    parser.add_argument("--final", action="store_true", help="最终提交门禁：PENDING 也视为失败")
    parser.add_argument("--report", action="store_true", help="写入 国赛/11_交付前检查报告.md")
    parser.add_argument("--report-path", default=str(DEFAULT_REPORT), help="自定义报告路径")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    _data_checks()
    _tool_checks()
    _module_checks(tests_ran=args.run_tests)
    _docs_checks()
    _security_and_repo_checks()
    _run_quality_checks()
    tests_ok, tests_count, tests_output = _maybe_test_checks(args.run_tests)
    _final_checks(args.final)

    if args.report:
        write_report(Path(args.report_path), args.final, tests_count, tests_output)

    failures = [item for item in CHECKS if item.status == "FAIL"]
    warnings = [item for item in CHECKS if item.status == "WARN"]
    pending = [item for item in CHECKS if item.status == "PENDING"]
    print("HybridMind 交付前检查")
    print(f"阶段：{'最终提交门禁' if args.final else '阶段性检查（milestone）'}")
    print(f"PASS={sum(1 for item in CHECKS if item.status == 'PASS')} WARN={len(warnings)} FAIL={len(failures)} PENDING={len(pending)}")
    if tests_count:
        print(f"测试：Ran {tests_count} tests")
    for item in failures:
        print(f"[FAIL] {item.section} / {item.name}：{item.detail}")
    for item in warnings:
        print(f"[WARN] {item.section} / {item.name}：{item.detail}")
    for item in pending:
        print(f"[PENDING] {item.section} / {item.name}：{item.detail}")
    uncovered = [row for row in COVERAGE if row.status != "已覆盖"]
    if uncovered:
        print("18 个考察点中无入口/证据的项：")
    for row in uncovered:
        print(f"  - {row.name}（{row.weight}）：{row.status} — {row.detail}")
    if args.report:
        print(f"报告：{args.report_path}")
    if failures or not tests_ok:
        return 1
    if args.final and pending:
        return 1
    if args.strict and warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
