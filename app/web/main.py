"""Web 层：论文精读演示界面 + 只读统计。

两个入口并存：
- ``/api/chat``：改造前的通用问答（算术题演示、旧评测仍在用），行为一行未改；
- ``/api/paper/*``：新增的论文精读入口，多出检索、锚点、证据校验三块数据。

刻意保持极简——所有逻辑在 ``app.rag.qa`` 与 ``app.pipeline`` 里，
这一层只负责把「路由决策 + 证据锚点」这两件事可视化。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import tempfile
import threading
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..agent import (
    AgentRuntime,
    EvidenceSynthesizer,
    FunctionCallingRuntime,
    RuleBasedPlanner,
)
from ..config import ROOT, settings
from ..corpus import manifest_by_name
from ..graph import CitationGraph
from ..pipeline import HybridPipeline, Ledger
from ..providers import OpenAICompatProvider, ProviderError, build_local_provider
from ..rag.anchor import extract_anchors, verify_anchors
from ..rag.formulas import extract_formulas, formula_stats
from ..rag.indexer import build_zh_index, load_chunks, load_zh
from ..rag.parser import parse_pdf, render_page_png
from ..rag.prompt import build_messages
from ..rag.qa import PaperQA, PaperStore
from ..rag.reading import build_reading_data
from ..rag.translate import (
    ACADEMIC_MAX_CHARS,
    clean_academic_text,
    clean_translation_text,
    translate_academic_text,
    translate_text,
)
from ..schemas import ChatRequest, ChatResponse
from ..upload_versions import (
    choose_compare_target,
    classify_version_relation,
    compare_uploaded_with_existing,
    extract_upload_identity,
    find_version_candidates,
    format_diff_headline,
    paper_front_text,
    read_upload_metadata,
    recommendation_text,
    remove_uploaded_paper,
    unique_upload_stem,
    write_upload_metadata,
)
from ..tools import (
    CorpusIndex,
    ToolError,
    build_corpus_registry,
    register_arxiv_tools,
    register_data_viz_tools,
    register_insight_tools,
    register_repo_tools,
    register_survey_tools,
    register_table_tools,
    register_version_tools,
    register_writing_tools,
)
from ..tools.data_viz import make_matplotlib, parse_csv, render_chart_png
from ..tools.survey import citation_source_map
from ..tools.writing import build_paper_framework
from .watchlist_routes import attach_watchlist_routes

STATIC_DIR = Path(__file__).parent / "static"
PAPER_DIR = ROOT / "data" / "papers"
UPLOAD_DIR = PAPER_DIR / "uploads"
IMAGE_CACHE = PAPER_DIR / ".cache"
PAPER_META = manifest_by_name()

# 建索引是一项分钟级任务，不能占着一次 HTTP 请求（托管平台的网关通常 60 秒就断）。
# 这里用一个进程内字典记录进度，前端轮询 —— 单实例部署，够用且无需引入任务队列。
INDEX_JOBS: dict = {}
TRANSLATION_CACHE: dict = {}
ACADEMIC_TRANSLATION_CACHE: dict = {}
TRANSLATION_LOCK = threading.Lock()

app = FastAPI(title="HybridMind", version=__version__)
attach_watchlist_routes(app)
ledger = Ledger()

pipeline = HybridPipeline(
    local=build_local_provider(settings),
    cloud=OpenAICompatProvider(
        settings.cloud_base_url,
        settings.cloud_api_key,
        settings.cloud_model,
        settings.price_of(settings.cloud_model),
        timeout_s=settings.timeout_s,
    ),
    settings=settings,
    ledger=ledger,
)

store = PaperStore(PAPER_DIR)
# 论文场景用单独的模型文件（18 维，含检索特征）；算术题那份 14 维模型不受影响
paper_settings = replace(settings, router_model_path=settings.router_model_path_paper)
paper_pipeline = HybridPipeline(
    local=build_local_provider(paper_settings),
    cloud=OpenAICompatProvider(
        settings.cloud_base_url,
        settings.cloud_api_key,
        settings.cloud_model,
        settings.price_of(settings.cloud_model),
        timeout_s=max(settings.timeout_s, 120),
    ),
    settings=paper_settings,
    ledger=ledger,
)
qa = PaperQA(paper_pipeline, store, top_k=5)

# D12：论文精读数据（双语 + 引用 + 公式候选）按文件签名缓存，避免并发/重复
# 打开同一篇论文时反复扫描 chunk。签名包含 chunks/zh 的 mtime+size，
# 上传或重新翻译后缓存自动失效。
_READING_CACHE: "OrderedDict[str, tuple[tuple, dict]]" = OrderedDict()
_READING_CACHE_LOCK = threading.Lock()
_READING_CACHE_MAX = 32


def _reading_cache_signature(name: str) -> tuple:
    stamps = []
    for suffix in (".chunks.json", ".zh.json"):
        try:
            path = store.resolve(name, suffix)
            stat = path.stat()
            stamps.extend([stat.st_mtime_ns, stat.st_size])
        except OSError:
            stamps.extend([0, 0])
    return (name, *stamps)


def _reading_payload(name: str) -> dict:
    """缓存 /reading 的构建结果；返回 dict 直接用于 JSON 序列化（只读）。"""
    signature = _reading_cache_signature(name)
    with _READING_CACHE_LOCK:
        hit = _READING_CACHE.get(name)
        if hit is not None and hit[0] == signature:
            _READING_CACHE.move_to_end(name)
            return hit[1]
    paper = store.load(name)
    meta = PAPER_META.get(name, {})
    payload = build_reading_data(paper, store.zh_map(name), meta)
    with _READING_CACHE_LOCK:
        _READING_CACHE[name] = (signature, payload)
        _READING_CACHE.move_to_end(name)
        while len(_READING_CACHE) > _READING_CACHE_MAX:
            _READING_CACHE.popitem(last=False)
    return payload

# 离线 KaTeX 字体的 MIME（Windows 的 mimetypes 默认不认 woff2/woff/ttf）。
for _font_ext, _font_mime in ((".woff2", "font/woff2"), (".woff", "font/woff"), (".ttf", "font/ttf")):
    mimetypes.add_type(_font_mime, _font_ext)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class PaperAsk(BaseModel):
    paper: str
    question: str
    mode: str = "auto"
    k: int = 5


class AgentAsk(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)


class ArxivDownloadRequest(BaseModel):
    arxiv_id: str = Field(..., min_length=4, max_length=32)
    force: bool = False


class SurveyRequest(BaseModel):
    top_k: int = Field(5, ge=1, le=10)
    max_future: int = Field(5, ge=1, le=10)
    max_external: int = Field(5, ge=1, le=10)


class TranslateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1600)
    direction: str = "en-zh"
    paper: str = ""


class AcademicTranslateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=ACADEMIC_MAX_CHARS)
    direction: str = "en-zh"
    paper: str = ""


class VisualizeRequest(BaseModel):
    csv_text: str = Field(..., min_length=1, max_length=20000)
    label_column: str = ""
    value_column: str = ""
    chart_type: str = "auto"
    title: str = Field("", max_length=200)
    x_label: str = Field("", max_length=120)
    y_label: str = Field("", max_length=120)
    caption_hint: str = Field("", max_length=200)
    figure_number: int = Field(1, ge=1, le=999)
    caption_language: str = "zh"


class WritingOutlineRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=300)
    language: str = "zh"
    paper: str = ""
    max_sources: int = Field(8, ge=3, le=12)


AGENT_LOCK = threading.Lock()
_AGENT_BUNDLE = None


def get_agent_bundle() -> tuple[AgentRuntime | FunctionCallingRuntime, CorpusIndex]:
    """懒加载 20 篇语料的 Agent；首次请求才建全局 BM25 索引与引用图。"""
    global _AGENT_BUNDLE
    if _AGENT_BUNDLE is None:
        with AGENT_LOCK:
            if _AGENT_BUNDLE is None:
                index = CorpusIndex(store)
                registry = build_corpus_registry(index)
                graph = CitationGraph.from_files()
                register_insight_tools(registry, index, graph)
                register_survey_tools(registry, index, graph)
                register_version_tools(registry, index)
                register_repo_tools(registry, index)
                register_data_viz_tools(registry)
                register_table_tools(registry, index)
                register_arxiv_tools(registry, index, upload_dir=UPLOAD_DIR)
                register_writing_tools(
                    registry,
                    index,
                    provider=paper_pipeline.cloud if settings.cloud_ready else paper_pipeline.local,
                )
                use_function_calling = (
                    settings.agent_planner in ("auto", "function_calling")
                    and settings.cloud_ready
                )
                if use_function_calling:
                    runtime = FunctionCallingRuntime(
                        registry,
                        provider=paper_pipeline.cloud,
                        synthesizer=EvidenceSynthesizer(paper_pipeline.cloud),
                    )
                else:
                    runtime = AgentRuntime(
                        registry,
                        planner=RuleBasedPlanner(registry.names()),
                        synthesizer=EvidenceSynthesizer(
                            paper_pipeline.cloud if settings.cloud_ready else None
                        ),
                    )
                _AGENT_BUNDLE = (runtime, index)
    return _AGENT_BUNDLE


def _safe_paper(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name or ""):
        raise HTTPException(status_code=400, detail="非法的论文名")
    for base in (PAPER_DIR, UPLOAD_DIR):
        if (base / f"{name}.pdf").exists():
            return name
    raise HTTPException(status_code=404, detail=f"论文 {name} 不存在")


def _pdf_path(name: str) -> Path:
    for base in (PAPER_DIR, UPLOAD_DIR):
        candidate = base / f"{name}.pdf"
        if candidate.exists():
            return candidate
    raise HTTPException(status_code=404, detail=f"论文 {name} 不存在")


@app.get("/")
def home_page() -> FileResponse:
    """D9：科研产品首页；旧版算术问答保留在 /legacy。"""
    return FileResponse(STATIC_DIR / "home.html")


@app.get("/legacy")
def legacy_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/paper")
def paper_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "paper.html")


@app.get("/agent")
def agent_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "agent.html")


@app.get("/graph")
def graph_page() -> FileResponse:
    """D6：引用图谱与 Future Work 时间线页面。"""
    return FileResponse(STATIC_DIR / "graph.html")


@app.get("/tracking")
def tracking_page() -> FileResponse:
    """D7：arXiv 检索、推荐与追踪页面。"""
    return FileResponse(STATIC_DIR / "tracking.html")


@app.get("/survey")
def survey_page() -> FileResponse:
    """D8：基于引用图谱与 Future Work 的自动综述页面。"""
    return FileResponse(STATIC_DIR / "survey.html")


@app.get("/writing")
def writing_page() -> FileResponse:
    """D10：论文框架、学术翻译与 CSV→Matplotlib 图表工作台。"""
    return FileResponse(STATIC_DIR / "writing.html")


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "version": __version__,
        "local_model": settings.local_model,
        "cloud_model": settings.cloud_model,
        "cloud_ready": settings.cloud_ready,
        "theta_local": settings.theta_local,
        "tau_confidence": settings.tau_confidence,
        "escalation": settings.enable_escalation,
        "router_mode": settings.router_mode,
        "retrieval_mode": settings.retrieval_mode,
        "dense_model": settings.dense_model,
    }


@app.get("/api/stats")
def stats() -> dict:
    return ledger.snapshot()


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    messages = [message.model_dump() for message in request.messages]
    try:
        return pipeline.answer(messages, mode=request.mode)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/chat/stream")
def chat_stream(request: ChatRequest) -> StreamingResponse:
    """旧版首页用的 SSE 接口：逐字回放答案。

    4.13 那次 RAG 重构时这个路由被漏掉了，而 static/app.js 一直在调它——线上首页因此
    一直返回 404。补回来，并在 scripts/final_audit.py 之外用接口冒烟测过。
    """
    messages = [message.model_dump() for message in request.messages]

    def event_source():
        try:
            for event in pipeline.answer_stream(messages, mode=request.mode):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except ProviderError as exc:
            yield "data: " + json.dumps({"type": "error", "detail": str(exc)}, ensure_ascii=False) + "\n\n"
        except Exception as exc:  # 兜底：任何异常都要让前端知道，而不是静默断流
            yield "data: " + json.dumps({"type": "error", "detail": f"服务端异常：{exc}"}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------- 论文精读 ----------------


@app.get("/api/graph")
def citation_graph(rank_method: str = "pagerank") -> dict:
    """D6：19 节点 / 71 边的引用图，边带含金量、上下文与应付式标记。"""
    graph = CitationGraph.from_files()
    payload = graph.to_dict(rank_method=rank_method)
    rows = graph.edges()
    payload["citation_stats"] = {
        "with_contexts": sum(1 for row in rows if row.get("intext_mentions")),
        "perfunctory": sum(1 for row in rows if row.get("perfunctory")),
        "high_quality": sum(1 for row in rows if float(row.get("quality_score") or 0.0) >= 65),
        "avg_quality": round(
            sum(float(row.get("quality_score") or 0.0) for row in rows) / max(1, len(rows)), 2
        ),
        "labels": {
            label: sum(1 for row in rows if row.get("quality_label") == label)
            for label in sorted({str(row.get("quality_label") or "") for row in rows})
        },
    }
    return payload


@app.get("/api/graph/rank")
def citation_graph_rank(method: str = "pagerank", top_k: int = 5) -> dict:
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute("graph_rank", {"method": method, "top_k": top_k})
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/citation/context")
def citation_context(
    paper: str,
    target: str = "",
    direction: str = "references",
    limit: int = 6,
    min_quality: float | None = None,
    exclude_perfunctory: bool = False,
) -> dict:
    runtime, _ = get_agent_bundle()
    arguments = {
        "paper": paper,
        "direction": direction,
        "limit": limit,
        "exclude_perfunctory": exclude_perfunctory,
    }
    if target:
        arguments["target"] = target
    if min_quality is not None:
        arguments["min_quality"] = min_quality
    result = runtime.registry.execute("citation_context", arguments)
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/future-work")
def future_work(
    paper: str = "",
    limit: int = 8,
    exclude_resolved: bool = True,
    semantic_dedup: bool = True,
) -> dict:
    runtime, _ = get_agent_bundle()
    arguments = {
        "limit": limit,
        "exclude_resolved": exclude_resolved,
        "semantic_dedup": semantic_dedup,
    }
    if paper:
        arguments["paper"] = paper
    result = runtime.registry.execute("future_work", arguments)
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/arxiv/search")
def arxiv_search_endpoint(
    query: str,
    max_results: int = 10,
    mode: str = "and",
    year_from: int = settings.arxiv_year_from,
    sort_by: str = "relevance",
) -> dict:
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute(
        "arxiv_search",
        {
            "query": query,
            "max_results": max_results,
            "mode": mode,
            "year_from": year_from,
            "sort_by": sort_by,
        },
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/arxiv/recommend")
def arxiv_recommend(
    paper: str,
    limit: int = 5,
    year_from: int | None = None,
    refresh: bool = False,
) -> dict:
    runtime, _ = get_agent_bundle()
    arguments = {"paper": paper, "limit": limit, "refresh": refresh}
    if year_from is not None:
        arguments["year_from"] = year_from
    result = runtime.registry.execute("recommend_papers", arguments)
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/arxiv/future")
def arxiv_future(limit: int = 12, exclude_resolved: bool = True) -> dict:
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute(
        "future_work",
        {"limit": limit, "exclude_resolved": exclude_resolved, "semantic_dedup": True},
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/arxiv/status")
def arxiv_status() -> dict:
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute("arxiv_status", {})
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.post("/api/arxiv/download")
def arxiv_download(request: ArxivDownloadRequest) -> dict:
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute(
        "download_arxiv", {"arxiv_id": request.arxiv_id, "force": request.force}
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    return result.data


@app.get("/api/survey")
def survey_endpoint(
    top_k: int = 5,
    max_future: int = 5,
    max_external: int = 5,
) -> dict:
    """D8：引用图谱 + Future Work + arXiv 缓存的结构化自动综述（不调用模型）。"""
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute(
        "survey",
        {"top_k": top_k, "max_future": max_future, "max_external": max_external},
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    payload = dict(result.data)
    payload["ai_available"] = bool(settings.cloud_ready)
    payload["ai_model"] = settings.cloud_model if settings.cloud_ready else ""
    return payload


@app.post("/api/survey/ai")
def survey_ai(request: SurveyRequest) -> dict:
    """在结构化综述上再用云端模型写一版中文综述；保留 [E#] 引用校验。"""
    if not settings.cloud_ready:
        raise HTTPException(status_code=400, detail="未配置云端密钥，无法生成 AI 综述稿")
    runtime, _ = get_agent_bundle()
    result = runtime.registry.execute(
        "survey",
        {
            "top_k": request.top_k,
            "max_future": request.max_future,
            "max_external": request.max_external,
        },
    )
    if not result.ok:
        raise HTTPException(status_code=400, detail=result.error)
    survey = result.data
    synthesizer = EvidenceSynthesizer(paper_pipeline.cloud, max_evidence=10)
    question = (
        "请基于 survey 工具返回的结构化证据，生成一篇简洁的中文领域综述。"
        "先给领域概览，再讲核心论文、主题社区、开放方向与 2024+ 外部最新候选；"
        "外部候选必须标注为候选，不得写成已经验证的结论；所有事实都附 [E#] 来源。"
    )
    final = None
    for event in synthesizer.stream_answer(
        question,
        [{"step_id": "survey", "tool": "survey", "ok": True, "data": survey}],
        max_tokens=1600,
    ):
        if event.get("type") == "result":
            final = event
        elif event.get("type") == "error":
            raise HTTPException(status_code=502, detail=event.get("detail") or "综述生成失败")
    if not final or not final.get("answer"):
        raise HTTPException(status_code=502, detail="综述生成失败：模型没有返回内容")
    citation_map = citation_source_map(final.get("citations") or [], survey.get("evidence") or [])
    return {
        "survey": survey,
        "answer": final.get("answer", ""),
        "model": final.get("model", ""),
        "usage": final.get("usage") or {},
        "guardrails": final.get("guardrails") or {},
        "citations": final.get("citations") or [],
        "citation_map": citation_map,
    }


@app.get("/api/papers")
def papers() -> dict:
    items = []
    uploaded_meta = {str(m.get("name") or ""): m for m in read_upload_metadata(UPLOAD_DIR)}
    for base in (PAPER_DIR, UPLOAD_DIR):
        if not base.exists():
            continue
        for pdf in sorted(base.glob("*.pdf")):
            name = pdf.stem
            try:
                meta = store.load(name)
                pages, chunks = meta.n_pages, len(meta.chunks)
            except Exception:  # 损坏的 PDF 不该让列表接口挂掉
                pages, chunks = None, None
            zh = store.zh_map(name)
            meta = PAPER_META.get(name, {})
            if base == UPLOAD_DIR and name in uploaded_meta:
                meta = uploaded_meta[name]
            items.append(
                {
                    "name": name,
                    "title": meta.get("title", name),
                    "year": meta.get("year"),
                    "group": meta.get("group", ""),
                    "pages": pages,
                    "chunks": chunks,
                    "uploaded": base == UPLOAD_DIR,
                    "indexed_zh": bool(zh),
                    "zh_coverage": round(len(zh) / max(1, chunks or 1), 3),
                }
            )
    return {"papers": items}


# ---------------- Agent（D1 骨架） ----------------


@app.get("/api/agent/health")
def agent_health() -> dict:
    runtime, index = get_agent_bundle()
    return {
        "status": "ok",
        "papers": len(index.available_names()),
        "tools": runtime.registry.names(),
        "planner": runtime.planner_mode,
        "synthesis_model": settings.cloud_model if settings.cloud_ready else "extractive-fallback",
    }


@app.get("/api/agent/tools")
def agent_tools() -> dict:
    runtime, _ = get_agent_bundle()
    return {
        "tools": runtime.registry.describe(),
        "function_calling": runtime.registry.openai_tools(),
    }


@app.post("/api/agent/ask")
def agent_ask(req: AgentAsk) -> dict:
    """非流式入口：便于命令行/单测查看完整 plan、trace 与终稿。"""
    runtime, _ = get_agent_bundle()
    return runtime.run(req.question)


@app.post("/api/agent/stream")
def agent_stream(req: AgentAsk) -> StreamingResponse:
    """流式入口：plan / tool_call / tool_result / token / done。"""
    runtime, _ = get_agent_bundle()

    def event_source():
        try:
            for event in runtime.stream(req.question):
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        except Exception as exc:  # 与论文问答一致：任何异常都要让前端知道
            yield "data: " + json.dumps(
                {"type": "error", "stage": "agent", "detail": f"服务端异常：{exc}"},
                ensure_ascii=False,
            ) + "\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/paper/ask")
def paper_ask(req: PaperAsk) -> dict:
    name = _safe_paper(req.paper)
    try:
        result = qa.ask(name, req.question, mode=req.mode, k=req.k)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return result.to_dict()


@app.post("/api/paper/ask/stream")
def paper_ask_stream(req: PaperAsk) -> StreamingResponse:
    name = _safe_paper(req.paper)

    def event_source():
        try:
            # 门控、升级、锚点、校验全部在 PaperQA.ask_stream 里，
            # 这一层只负责把事件转成 SSE——保证流式与非流式走同一套判据
            for event in qa.ask_stream(name, req.question, mode=req.mode, k=req.k):
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        except ProviderError as exc:
            yield "data: " + json.dumps(
                {"type": "error", "detail": str(exc)}, ensure_ascii=False
            ) + "\n\n"
        except Exception as exc:  # 兜底：任何异常都要让前端知道，而不是静默断流
            yield "data: " + json.dumps(
                {"type": "error", "detail": f"服务端异常：{exc}"}, ensure_ascii=False
            ) + "\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/paper/{name}/page/{page}.png")
def paper_page(name: str, page: int, dpi: int = 110) -> Response:
    name = _safe_paper(name)
    pdf = _pdf_path(name)
    # 缓存目录可能只读（托管平台的镜像层），写不进去就每次现渲染，不能因此 500
    cached = IMAGE_CACHE / f"{name}_p{page}_{dpi}.png"
    try:
        IMAGE_CACHE.mkdir(parents=True, exist_ok=True)
        if cached.exists():
            return Response(content=cached.read_bytes(), media_type="image/png")
        cached.write_bytes(render_page_png(pdf, page, dpi=dpi))
        return Response(content=cached.read_bytes(), media_type="image/png")
    except OSError:
        return Response(content=render_page_png(pdf, page, dpi=dpi), media_type="image/png")


@app.get("/api/paper/{name}/meta")
def paper_meta(name: str) -> dict:
    name = _safe_paper(name)
    paper = store.load(name)
    pdf = _pdf_path(name)
    import pymupdf

    doc = pymupdf.open(str(pdf))
    sizes = [[round(p.rect.width, 2), round(p.rect.height, 2)] for p in doc]
    doc.close()
    return {
        "name": name,
        "pages": paper.n_pages,
        "page_sizes": sizes,
        "indexed_zh": bool(store.zh_map(name)),
        "outline": paper.outline,
        "references_count": len(paper.references),
        "tables_count": len(paper.tables),
        "ocr_pages": paper.ocr_pages,
        "chunks": [
            {"id": c.id, "page": c.page, "section": c.section, "bbox": list(c.bbox)}
            for c in paper.chunks
        ],
    }


@app.get("/api/paper/{name}/reading")
def paper_reading(name: str) -> dict:
    """D9：双语段落、标题树与正文引用↔References 映射。"""
    name = _safe_paper(name)
    return _reading_payload(name)


@app.get("/api/paper/{name}/formulas")
def paper_formulas(name: str) -> dict:
    """D12：从 chunk 文本确定性抽取公式候选；只读，不改 chunk/检索/判分。"""
    name = _safe_paper(name)
    paper = store.load(name)
    meta = PAPER_META.get(name, {})
    formulas = extract_formulas(paper.chunks)
    return {
        "name": name,
        "title": meta.get("title", name),
        "pages": paper.n_pages,
        "count": len(formulas),
        "formulas": formulas,
        "stats": formula_stats(formulas, paper.chunks),
        "notes": [
            "公式候选由确定性规则从 chunk 文本抽取，不修改 chunk、不改检索/判分。",
            "PDF 文本流可能丢失分式或上下标；latex 为归一化结果，请以原文页图与 source_text 核对。",
        ],
    }


@app.post("/api/translate")
def translate_selection(request: TranslateRequest) -> dict:
    """D9：划词翻译；云端可用优先，否则使用本地模型，并做进程内缓存。"""
    direction = str(request.direction or "en-zh")
    if direction not in ("en-zh", "zh-en"):
        raise HTTPException(status_code=400, detail="direction 只能是 en-zh 或 zh-en")
    try:
        source = clean_translation_text(request.text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    key = (direction, source, request.paper)
    with TRANSLATION_LOCK:
        cached = TRANSLATION_CACHE.get(key)
    if cached:
        return {**cached, "cached": True}

    use_cloud = bool(settings.cloud_ready)
    provider = paper_pipeline.cloud if use_cloud else paper_pipeline.local
    title = PAPER_META.get(request.paper, {}).get("title", "") if request.paper else ""
    try:
        result = translate_text(provider, source, direction=direction, paper_title=title)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"翻译失败：{exc}") from exc
    result.update(
        {
            "cached": False,
            "provider": "cloud" if use_cloud else "local",
            "paper": request.paper,
        }
    )
    with TRANSLATION_LOCK:
        if len(TRANSLATION_CACHE) >= 256:
            TRANSLATION_CACHE.clear()
        TRANSLATION_CACHE[key] = dict(result)
    return result


@app.post("/api/writing/translate")
def academic_translate(request: AcademicTranslateRequest) -> dict:
    """D10：整段/多段学术翻译，保留段落与 Markdown 结构。"""
    direction = str(request.direction or "en-zh")
    if direction not in ("en-zh", "zh-en"):
        raise HTTPException(status_code=400, detail="direction 只能是 en-zh 或 zh-en")
    # 学术翻译允许更长文本，并保留换行与 Markdown 结构。
    try:
        source = clean_academic_text(request.text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    key = ("academic", direction, source, request.paper)
    with TRANSLATION_LOCK:
        cached = ACADEMIC_TRANSLATION_CACHE.get(key)
    if cached:
        return {**cached, "cached": True}

    use_cloud = bool(settings.cloud_ready)
    provider = paper_pipeline.cloud if use_cloud else paper_pipeline.local
    title = PAPER_META.get(request.paper, {}).get("title", "") if request.paper else ""
    try:
        result = translate_academic_text(
            provider,
            source,
            direction=direction,
            paper_title=title,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"学术翻译失败：{exc}") from exc
    result.update(
        {
            "cached": False,
            "provider": "cloud" if use_cloud else "local",
            "paper": request.paper,
        }
    )
    with TRANSLATION_LOCK:
        if len(ACADEMIC_TRANSLATION_CACHE) >= 64:
            ACADEMIC_TRANSLATION_CACHE.clear()
        ACADEMIC_TRANSLATION_CACHE[key] = dict(result)
    return result


@app.post("/api/writing/outline")
def writing_outline(request: WritingOutlineRequest) -> dict:
    """D10：确定性论文框架（检索本地语料，不编造文献与结果）。"""
    try:
        _, index = get_agent_bundle()
        return build_paper_framework(
            index,
            topic=request.topic,
            language=request.language,
            paper=request.paper,
            max_sources=request.max_sources,
        )
    except ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/visualize/csv")
def visualize_csv(request: VisualizeRequest) -> dict:
    """D10：CSV → Matplotlib 脚本 + 确定性图注 + PNG 预览。"""
    if request.chart_type not in ("auto", "bar", "line"):
        raise HTTPException(status_code=400, detail="chart_type 只能是 auto / bar / line")
    if request.caption_language not in ("zh", "en"):
        raise HTTPException(status_code=400, detail="caption_language 只能是 zh 或 en")
    try:
        parsed = parse_csv(
            request.csv_text,
            value_column=request.value_column or None,
            label_column=request.label_column or None,
        )
        result = make_matplotlib(
            parsed,
            chart_type=request.chart_type,
            title=request.title,
            x_label=request.x_label,
            y_label=request.y_label,
            caption_hint=request.caption_hint,
            figure_number=request.figure_number,
            caption_language=request.caption_language,
        )
        png = render_chart_png(
            parsed,
            chart_type=request.chart_type,
            title=request.title,
            x_label=request.x_label,
            y_label=request.y_label,
        )
    except ToolError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"图表渲染失败：{exc}") from exc
    result["image_data_url"] = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    return result


@app.get("/api/paper/{name}/outline")
def paper_outline(name: str) -> dict:
    """D5：返回章节标题树与结构化 References 概览。"""
    name = _safe_paper(name)
    paper = store.load(name)
    meta = PAPER_META.get(name, {})
    return {
        "name": name,
        "title": meta.get("title", name),
        "outline": paper.outline,
        "references_count": len(paper.references),
        "outline_count": len(paper.outline),
    }


@app.get("/api/paper/{name}/references")
def paper_references(
    name: str,
    limit: int = 50,
    offset: int = 0,
    query: str = "",
    arxiv_only: bool = False,
) -> dict:
    """D5：分页读取结构化 References（不返回整段 PDF 文本）。"""
    name = _safe_paper(name)
    paper = store.load(name)
    rows = list(paper.references)
    needle = (query or "").strip().lower()
    if needle:
        rows = [row for row in rows if needle in str(row.get("raw") or "").lower()]
    if arxiv_only:
        rows = [row for row in rows if row.get("arxiv_id")]
    start = max(0, offset)
    end = start + max(1, min(limit, 200))
    meta = PAPER_META.get(name, {})
    return {
        "name": name,
        "title": meta.get("title", name),
        "total": len(paper.references),
        "filtered": len(rows),
        "offset": start,
        "count": len(rows[start:end]),
        "references": rows[start:end],
    }


@app.post("/api/paper/{name}/index")
def paper_index(name: str, background: BackgroundTasks, limit: int = 0) -> dict:
    """给论文补中文索引（上传的 PDF 靠这个才能用中文检索）。

    分钟级任务放到后台执行、前端轮询进度：一次 HTTP 请求撑不到 1–2 分钟，
    托管平台的网关会先断掉连接。失败不影响英文提问（BM25 仍能命中英文原文）。
    """
    name = _safe_paper(name)
    if not settings.cloud_ready:
        raise HTTPException(status_code=400, detail="未配置云端密钥，无法生成中文索引")

    zh = load_zh(PAPER_DIR, name)
    pending = [c["id"] for c in load_chunks(PAPER_DIR, name) if not zh.get(c["id"])]
    total = len(pending[: limit or None]) if limit else len(pending)
    if total == 0:
        return {"status": "done", "name": name, "total": 0, "done": 0, "cost_cny": 0.0}

    INDEX_JOBS[name] = {"status": "running", "done": 0, "total": total, "cost_cny": 0.0}

    def run() -> None:
        try:
            result = build_zh_index(
                PAPER_DIR, name, pipeline.cloud, limit=limit or None,
                progress=lambda done, tot: INDEX_JOBS[name].update(done=done, total=tot),
            )
            store.invalidate(name)
            INDEX_JOBS[name] = {"status": "done", **result}
        except Exception as exc:  # 后台任务异常不能让整个服务挂掉
            INDEX_JOBS[name] = {"status": "error", "detail": str(exc),
                                **{k: v for k, v in INDEX_JOBS.get(name, {}).items() if k in ("done", "total")}}

    background.add_task(run)
    return {"status": "started", "name": name, "total": total}


@app.get("/api/paper/{name}/index/status")
def paper_index_status(name: str) -> dict:
    name = _safe_paper(name)
    return INDEX_JOBS.get(name, {"status": "idle"})


@app.post("/api/paper/upload")
async def paper_upload(file: UploadFile = File(...), decision: str = Form("")) -> dict:
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只支持 PDF")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_.\-]+", "_", Path(file.filename).stem)[:60] or "upload"
    decision = (decision or "").strip().lower()
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="hybridmind_upload_", suffix=".pdf", delete=False) as temp:
            temp.write(data)
            temp_path = Path(temp.name)
        try:
            paper = parse_pdf(temp_path, name=stem, with_tables=True)
        except Exception as exc:  # 损坏/加密/非真正 PDF 给用户可读错误，不生成库条目
            raise HTTPException(status_code=400, detail=f"PDF 解析失败：{exc}") from exc

        front_text = paper_front_text(paper)
        identity = extract_upload_identity(file.filename or f"{stem}.pdf", front_text)
        upload_metas = read_upload_metadata(UPLOAD_DIR)
        candidates = find_version_candidates(identity, front_text, PAPER_META.values(), upload_metas)
        relation = classify_version_relation(identity.get("version_number"), candidates) if candidates else {}
        incoming_title = candidates[0]["title"] if candidates else stem

        if decision == "cancel":
            return {"status": "cancelled", "message": "已取消上传；没有修改论文库。"}

        if candidates and decision not in ("keep_both", "replace"):
            compare_meta = choose_compare_target(candidates)
            diff = None
            if compare_meta:
                try:
                    diff = compare_uploaded_with_existing(paper, store.load(compare_meta["name"]))
                except Exception:
                    diff = None
            payload = {
                "status": "version_conflict",
                "incoming": {
                    "filename": file.filename or "",
                    "name": stem,
                    "title": incoming_title,
                    "version": identity.get("version_label"),
                    "version_number": identity.get("version_number"),
                    "base_arxiv": identity.get("base_arxiv", ""),
                },
                "existing": candidates,
                "relation": relation.get("relation"),
                "recommendation": recommendation_text(
                    str(relation.get("relation")),
                    str(identity.get("version_label")),
                    candidates,
                    bool(relation.get("can_replace")),
                ),
                "recommended_action": relation.get("recommended_action"),
                "can_replace": bool(relation.get("can_replace")),
                "replace_targets": relation.get("replace_targets", []),
                "same_version_exists": bool(relation.get("same_version_exists")),
                "differences": (
                    {"against": compare_meta, "headline": format_diff_headline(diff), "diff": diff}
                    if compare_meta and diff else None
                ),
            }
            return payload

        if decision == "replace":
            if not candidates or not relation.get("can_replace"):
                raise HTTPException(
                    status_code=409,
                    detail="未执行替换：该操作只替换本次上传创建的同源上传版本；内置语料原件受保护，或本次不是更新版本。",
                )
            for old_name in relation.get("replace_targets", []):
                remove_uploaded_paper(UPLOAD_DIR, old_name)
                store._papers.pop(old_name, None)
                store.invalidate(old_name)
                INDEX_JOBS.pop(old_name, None)
                _READING_CACHE.pop(old_name, None)

        target_stem = unique_upload_stem(stem, UPLOAD_DIR, read_upload_metadata(UPLOAD_DIR), extra_taken=PAPER_META.keys())
        target = UPLOAD_DIR / f"{target_stem}.pdf"
        target.write_bytes(data)
        paper.name = target_stem
        paper.path = str(target)
        (UPLOAD_DIR / f"{target_stem}.chunks.json").write_text(
            json.dumps(paper.to_dict(), ensure_ascii=False), encoding="utf-8"
        )
        upload_meta = {
            "name": target_stem,
            "title": incoming_title,
            "base_arxiv": identity.get("base_arxiv", ""),
            "arxiv": (
                f"{identity['base_arxiv']}{identity['version_label']}"
                if identity.get("base_arxiv") and identity.get("version_number") is not None
                else identity.get("base_arxiv", "")
            ),
            "version": identity.get("version_label") if identity.get("version_number") is not None else "",
            "version_number": identity.get("version_number"),
            "source": "upload",
        }
        write_upload_metadata(UPLOAD_DIR, target_stem, upload_meta)
        for stale_name in {stem, target_stem}:
            store._papers.pop(stale_name, None)
            store.invalidate(stale_name)
            INDEX_JOBS.pop(stale_name, None)
            _READING_CACHE.pop(stale_name, None)
        return {
            "status": "ok",
            "name": target_stem,
            "pages": paper.n_pages,
            "chunks": len(paper.chunks),
            "outline": len(paper.outline),
            "references": len(paper.references),
            "tables": len(paper.tables),
            "ocr_pages": paper.ocr_pages,
            "note": "已解析（含 OCR / 标题树 / 表格）。中文检索需要建库（云端逐块翻译），在此之前英文提问可直接用。",
            "resolution": decision if candidates else "",
            "base_arxiv": identity.get("base_arxiv", ""),
            "version": identity.get("version_label"),
        }
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
