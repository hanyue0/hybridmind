"""独立的跨论文对比评测（P2-1）。

与 `run_eval_rag.py` 分开统计：
- 原始 115 题只覆盖 3 篇旧语料，不被修改；
- 本文件读取 `data/eval_cross.jsonl`，题目由 10 道跨论文对比 + 7 道新增论文事实题组成；
- 使用已有 `CorpusIndex` 的 per-paper 混合检索，每篇目标论文取 top-k，合并成上下文；
- 数据里 `papers` 是问题点名的比较对象（相当于多文档 QA 的文档路由），不读取 gold chunk 做检索；
- 答案评分使用预先人工核对的 required_facts（规范化后必须全部命中），不使用 LLM 当裁判；
- 证据命中按锚点映射回原始（paper, chunk_id）后与人工标注的 gold_sources 比对。

运行：
    python -m app.eval.run_eval_cross --eval-set cross --mode local  --out data/results/rag_cross_local.json
    python -m app.eval.run_eval_cross --eval-set cross --mode cloud  --out data/results/rag_cross_cloud.json
    python -m app.eval.run_eval_cross --eval-set cross --mode gated  --out data/results/rag_cross_gated.json
"""

from __future__ import annotations

import argparse
import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ..config import ROOT, settings
from ..pipeline import HybridPipeline
from ..providers import ProviderError
from ..rag.anchor import extract_anchors, verify_anchors
from ..rag.parser import Chunk
from ..rag.prompt import build_messages
from ..tools import CorpusIndex
from . import metrics_rag
from .run_eval_rag import build_pipeline, load_dataset

DEFAULT_DATASET = ROOT / "data" / "eval_cross.jsonl"
DEFAULT_PER_PAPER_K = 8
CROSS_SYSTEM_SUFFIX = (
    " 如果问题涉及多篇论文或模型，请分别给出每个对象的数字或结论，"
    "并为每个结论标注对应片段编号。"
)


def normalize_fact(text: str) -> str:
    """只用于 required_facts 的确定性匹配，不去改变原始回答。

    保留数字、拉丁字母、中文字与百分号，空白/标点/大小写差异不影响匹配；
    乘号按 x 处理，使 `3×`、`3x` 等价。
    """
    value = unicodedata.normalize("NFKC", text or "").lower().replace("×", "x")
    return re.sub(r"[^0-9a-z\u4e00-\u9fff%]+", "", value)


def facts_match(answer: str, required_facts: Sequence[Sequence[str]]) -> bool:
    """每题 required_facts 的每个组至少命中一个别名，才算答案正确。"""
    haystack = normalize_fact(answer)
    if not haystack:
        return False
    return all(any(normalize_fact(alias) in haystack for alias in group) for group in required_facts)


def _make_context(index: CorpusIndex, item: dict, per_paper_k: int):
    """用问题点名的论文作为过滤范围，各取 top-k 合并成编号 S1..Sn 的上下文。"""
    hits = []
    for paper in item["papers"]:
        hits.extend(index.search(item["question"], k=per_paper_k, paper=paper))
    # 去重并保留各论文之间的稳定顺序（按本地检索分数交替并无必要；保持收集顺序便于复现）
    seen = set()
    unique = []
    for hit in hits:
        key = (hit.paper, hit.chunk_id)
        if key not in seen:
            seen.add(key)
            unique.append(hit)

    chunks: List[Chunk] = []
    zh: Dict[str, str] = {}
    source = {}
    for number, hit in enumerate(unique, start=1):
        sid = f"S{number}"
        chunks.append(
            Chunk(
                id=sid,
                page=hit.page,
                text=hit.text,
                bbox=tuple(hit.bbox),
                section=f"{hit.paper} · {hit.section}".strip(" ·"),
            )
        )
        zh[sid] = index.store.zh_map(hit.paper).get(hit.chunk_id, "")
        source[sid] = {
            "paper": hit.paper,
            "chunk_id": hit.chunk_id,
            "page": hit.page,
            "score": round(float(hit.score), 4),
        }
    return unique, chunks, zh, source


def _anchors_for_result(anchors, source: dict) -> List[dict]:
    rows = []
    for anchor in anchors:
        row = dict(source.get(anchor.chunk_id, {}))
        rows.append(
            {
                **row,
                "s_num": anchor.chunk_id,
                "page": anchor.page,
                "method": anchor.method,
                "score": round(anchor.score, 3),
                "quote": (anchor.quote or "")[:500],
            }
        )
    return rows


def _gold_keys(item: dict) -> set:
    return {(g["paper"], g["chunk_id"]) for g in item.get("gold_sources", [])}


def _gold_group_coverage(item: dict, present) -> tuple[int, int]:
    """gold_sources 按论文分组：同一论文的多个可接受来源命中任一即可。"""
    grouped: Dict[str, set] = {}
    for g in item.get("gold_sources", []):
        grouped.setdefault(g["paper"], set()).add(g["chunk_id"])
    have = set(present)
    hit = sum(1 for paper, ids in grouped.items() if any((paper, cid) in have for cid in ids))
    return hit, len(grouped)


def _sum_usage(a, b) -> dict:
    return {
        "prompt_tokens": int(getattr(a, "prompt_tokens", 0) + getattr(b, "prompt_tokens", 0)),
        "completion_tokens": int(getattr(a, "completion_tokens", 0) + getattr(b, "completion_tokens", 0)),
        "cost_cny": round(float(getattr(a, "cost_cny", 0.0) + getattr(b, "cost_cny", 0.0)), 6),
    }


def run(mode: str, dataset: Path, limit: Optional[int] = None,
        per_paper_k: int = DEFAULT_PER_PAPER_K) -> Dict:
    """运行 17 题独立跨论文集，返回 summary + records。"""
    items = load_dataset(dataset)
    if limit:
        items = items[:limit]
    pipeline = build_pipeline()
    index = CorpusIndex()
    records: List[dict] = []

    for order, item in enumerate(items, 1):
        question = item["question"]
        started = time.perf_counter()
        hits, chunks, zh, source = _make_context(index, item, per_paper_k)
        messages = build_messages(question, chunks)
        messages[0]["content"] = messages[0]["content"] + CROSS_SYSTEM_SUFFIX
        gold_keys = _gold_keys(item)
        retrieval_groups_hit, gold_groups_total = _gold_group_coverage(
            item, [(hit.paper, hit.chunk_id) for hit in hits]
        )
        retrieval_hit = retrieval_groups_hit == gold_groups_total and gold_groups_total > 0
        context_meta = [
            {
                "s_num": f"S{i}",
                "paper": hit.paper,
                "chunk_id": hit.chunk_id,
                "page": hit.page,
                "score": round(float(hit.score), 4),
            }
            for i, hit in enumerate(hits, start=1)
        ]

        try:
            if mode == "gated":
                local = pipeline.answer(messages, mode="local", route_text=question)
                local_anchors = extract_anchors(local.answer, chunks, zh)
                local_report = verify_anchors(local.answer, local_anchors, chunks, zh)
                if local_report.gate_pass:
                    final = local
                    anchors = local_anchors
                    report = local_report
                    route = "local"
                    escalated = False
                    usage = {
                        "prompt_tokens": local.usage.prompt_tokens,
                        "completion_tokens": local.usage.completion_tokens,
                        "cost_cny": local.usage.cost_cny,
                    }
                    gate_reason = "本地答案通过证据门禁（有锚点、引用编号有效、数字可溯）"
                else:
                    cloud = pipeline.answer(messages, mode="cloud", route_text=question)
                    anchors = extract_anchors(cloud.answer, chunks, zh)
                    report = verify_anchors(cloud.answer, anchors, chunks, zh)
                    final = cloud
                    route = "cloud"
                    escalated = True
                    usage = _sum_usage(local.usage, cloud.usage)
                    why = []
                    if not local_anchors:
                        why.append("本地答案找不到锚点")
                    if local_report.invalid_refs:
                        why.append("引用编号无效")
                    if local_report.missing_numbers:
                        why.append("数字不可溯")
                    gate_reason = "本地未通过证据门禁（" + "；".join(why or ["锚点不足"]) + "）→ 升级云端"
            else:
                final = pipeline.answer(messages, mode=mode, route_text=question)
                anchors = extract_anchors(final.answer, chunks, zh)
                report = verify_anchors(final.answer, anchors, chunks, zh)
                route = "cloud" if mode == "cloud" else "local"
                escalated = False
                gate_reason = ""
                usage = {
                    "prompt_tokens": final.usage.prompt_tokens,
                    "completion_tokens": final.usage.completion_tokens,
                    "cost_cny": final.usage.cost_cny,
                }
            answer = final.answer
            answer_anchors = _anchors_for_result(anchors, source)
            anchor_groups_hit, _ = _gold_group_coverage(
                item, [(a.get("paper"), a.get("chunk_id")) for a in answer_anchors]
            )
            evidence_hit = anchor_groups_hit == gold_groups_total and gold_groups_total > 0
            correct = facts_match(answer, item.get("required_facts", []))
            records.append(
                {
                    "id": item["id"],
                    "type": item.get("type", "unknown"),
                    "question": question,
                    "answer": item.get("answer", ""),
                    "required_facts": item.get("required_facts", []),
                    "prediction": answer,
                    "correct": correct,
                    "papers": item.get("papers", []),
                    "gold_sources": [
                        {"paper": g["paper"], "chunk_id": g["chunk_id"], "page": g["page"]}
                        for g in item.get("gold_sources", [])
                    ],
                    "retrieval_hit": retrieval_hit,
                    "retrieval_groups_hit": retrieval_groups_hit,
                    "gold_groups_total": gold_groups_total,
                    "evidence_hit": evidence_hit,
                    "anchor_groups_hit": anchor_groups_hit,
                    "anchors": answer_anchors,
                    "n_anchors": len(answer_anchors),
                    "citation_valid": report.citation_valid,
                    "number_ok": report.number_ok,
                    "term_ok": report.term_ok,
                    "refused": metrics_rag.is_refusal(answer),
                    "gate_pass": report.gate_pass,
                    "gate_reason": gate_reason,
                    "route": route,
                    "escalated": escalated,
                    "answerable": item.get("answerable", True),
                    "model": getattr(final, "model", ""),
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "cost_cny": usage["cost_cny"],
                    "prompt_tokens": usage["prompt_tokens"],
                    "completion_tokens": usage["completion_tokens"],
                    "retrieval": context_meta,
                    "error": None,
                }
            )
            print(
                f"[{order}/{len(items)}] {item['id']} {'OK' if correct else 'MISS'} "
                f"retr={'OK' if retrieval_hit else 'MISS'} anchor={'OK' if evidence_hit else 'MISS'} "
                f"route={route} {records[-1]['latency_ms']:.0f}ms",
                flush=True,
            )
        except Exception as exc:  # ProviderError 或测试中的单题异常：记录后继续
            records.append(
                {
                    **item,
                    "prediction": "",
                    "correct": False,
                    "retrieval_hit": retrieval_hit,
                    "retrieval_groups_hit": retrieval_groups_hit,
                    "gold_groups_total": gold_groups_total,
                    "evidence_hit": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
            print(f"[{order}/{len(items)}] {item['id']} ERROR {exc}", flush=True)

    scored = [r for r in records if r.get("error") is None]
    summary = metrics_rag.summarize(scored)
    if scored:
        summary["retrieval_hit_rate"] = round(sum(bool(r.get("retrieval_hit")) for r in scored) / len(scored), 4)
        summary["anchor_gold_hit_rate"] = round(sum(bool(r.get("evidence_hit")) for r in scored) / len(scored), 4)
        total_groups = sum(int(r.get("gold_groups_total", 0)) for r in scored)
        summary["retrieval_group_recall"] = round(
            sum(int(r.get("retrieval_groups_hit", 0)) for r in scored) / max(1, total_groups), 4
        )
        summary["anchor_group_recall"] = round(
            sum(int(r.get("anchor_groups_hit", 0)) for r in scored) / max(1, total_groups), 4
        )
    summary.update(
        {
            "mode": mode,
            "dataset": dataset.name,
            "n_total": len(records),
            "n_scored": len(scored),
            "per_paper_k": per_paper_k,
            "retrieval_mode": settings.retrieval_mode,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scoring": "normalized required_facts (all groups must hit); anchors mapped to gold paper/chunk",
        }
    )
    return {"summary": summary, "records": records}


def _print_summary(summary: dict) -> None:
    print("\n| 指标 | 值 |")
    print("| --- | --- |")
    for key in (
        "n_scored", "accuracy", "evidence_recall", "retrieval_hit_rate", "retrieval_group_recall",
        "anchor_gold_hit_rate", "anchor_group_recall",
        "citation_valid_rate", "number_consistency", "term_consistency", "anchored_rate",
        "refusal_rate", "false_refusal_rate", "cloud_ratio", "total_cost_cny", "cost_per_1k_cny",
        "avg_latency_ms",
    ):
        print(f"| {key} | {summary.get(key)} |")
    print("\n分题型：")
    for t, b in (summary.get("by_type") or {}).items():
        print(f"  {t}: n={b['n']} 准确率={b['accuracy']:.1%} 证据召回={b['evidence_recall']:.1%}")


def rescore_result(result: dict, dataset: Path) -> dict:
    """按当前 gold required_facts 重新判分已有预测，不重新调用模型。

    用于补充等价中文/英文表述的别名之后复算指标；证据与预测文本保持原样。
    """
    items = {row["id"]: row for row in load_dataset(dataset)}
    for record in result.get("records", []):
        item = items.get(record.get("id"))
        if not item or record.get("error") is not None:
            continue
        record["required_facts"] = item["required_facts"]
        record["answer"] = item["answer"]
        record["type"] = item["type"]
        record["correct"] = facts_match(record.get("prediction", ""), item["required_facts"])

    scored = [r for r in result.get("records", []) if r.get("error") is None]
    old = result.get("summary", {})
    summary = metrics_rag.summarize(scored)
    for key in (
        "mode", "dataset", "n_total", "n_scored", "per_paper_k", "retrieval_mode", "timestamp", "scoring",
    ):
        if key in old:
            summary[key] = old[key]
    if scored:
        summary["retrieval_hit_rate"] = round(sum(bool(r.get("retrieval_hit")) for r in scored) / len(scored), 4)
        summary["anchor_gold_hit_rate"] = round(sum(bool(r.get("evidence_hit")) for r in scored) / len(scored), 4)
        total_groups = sum(int(r.get("gold_groups_total", 0)) for r in scored)
        summary["retrieval_group_recall"] = round(
            sum(int(r.get("retrieval_groups_hit", 0)) for r in scored) / max(1, total_groups), 4
        )
        summary["anchor_group_recall"] = round(
            sum(int(r.get("anchor_groups_hit", 0)) for r in scored) / max(1, total_groups), 4
        )
    result["summary"] = summary
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="HybridMind 独立跨论文对比评测")
    parser.add_argument("--eval-set", choices=["cross"], default="cross")
    parser.add_argument("--mode", choices=["local", "cloud", "gated"], default="gated")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--k", type=int, default=DEFAULT_PER_PAPER_K, help="每篇目标论文取 top-k")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    result = run(args.mode, args.dataset, args.limit, args.k)
    if args.out:
        out = args.out
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = ROOT / "data" / "results" / f"rag_cross_{settings.router_mode}_{settings.retrieval_mode}_{args.mode}_{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    _print_summary(result["summary"])
    print(f"\n结果已写入 {out}")


if __name__ == "__main__":
    main()
