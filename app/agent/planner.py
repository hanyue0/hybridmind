"""任务规划器（D1：可解释规则版）。

这一版刻意不用大模型，先把「意图识别 → 步骤 → 工具参数」的协议与
审计结构跑通。D2 接入 Function Calling 时，模型只负责产出同构的
``AgentPlan``，执行器、SSE 协议与前端都不需要改。

规则版覆盖的意图：
- qa / compare：跨论文检索，比较类问题拆成两个子检索；
- listing：列论文；
- graph / survey / discovery / visualization / reproduction：先保留检索兜底，
  专用工具在 D6/D8/D10 逐步注册（规划器会自动感知可用工具）。
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional

from .models import AgentPlan, PlanStep

INTENTS = (
    "qa",
    "compare",
    "listing",
    "graph",
    "survey",
    "discovery",
    "visualization",
    "reproduction",
)

_SURVEY_HINTS = ("综述", "survey", "研究现状", "研究全景", "领域总结", "文献回顾")
_GRAPH_HINTS = ("图谱", "引用网络", "pagerank", "centrality", "基石", "future work", "未来工作")
_DISCOVERY_HINTS = ("检索", "追踪", "推荐", "下载", "arxiv", "最新论文", "关注")
_VIS_HINTS = ("csv", "图表", "图注", "caption", "tikz", "mermaid", "matplotlib", "可视化", "柱状图", "折线图")
_REPRO_HINTS = ("github", "代码复现", "复现性", "复现代码", "仓库")
_LISTING_HINTS = ("哪些论文", "论文列表", "语料库", "库里有什么", "有哪些文献", "已收录")


def classify_intent(question: str) -> str:
    text = (question or "").lower()
    if any(hint in text for hint in _VIS_HINTS):
        return "visualization"
    if any(hint in text for hint in _SURVEY_HINTS):
        return "survey"
    if any(hint in text for hint in _GRAPH_HINTS):
        return "graph"
    if any(hint in text for hint in _DISCOVERY_HINTS):
        return "discovery"
    if any(hint in text for hint in _REPRO_HINTS):
        return "reproduction"
    if any(hint in text for hint in _LISTING_HINTS):
        return "listing"
    if any(hint in text for hint in ("对比", "比较", "区别", "差异", "演进", "变化", " vs ")):
        return "compare"
    return "qa"


def comparison_queries(question: str) -> List[str]:
    """尽量从「对比 A 与 B 的……」中拆出两个子查询；拆不出就返回原句。"""
    text = (question or "").strip()
    pattern = re.compile(r"(?:对比|比较)\s*(.+?)\s*(?:与|和|vs\.?|VS\.?)\s*(.+?)(?:的|之间|差异|区别|$)")
    match = pattern.search(text)
    if match:
        left, right = match.group(1).strip(" ，。"), match.group(2).strip(" ，。")
        if left and right and left != right:
            tail = "的差异 对比 原文证据" if "差异" in text or "区别" in text else " 方法 原文"
            return [left + tail, right + tail]
    for sep in (" vs ", " VS ", " vs. "):
        if sep in text:
            left, right = text.split(sep, 1)
            if left.strip() and right.strip():
                return [left.strip(), right.strip()]
    return [text]


class RuleBasedPlanner:
    def __init__(self, available_tools: Optional[Iterable[str]] = None) -> None:
        self.available_tools = set(available_tools or [])

    def _has(self, name: str) -> bool:
        return name in self.available_tools

    def plan(self, question: str) -> AgentPlan:
        question = (question or "").strip()
        intent = classify_intent(question)
        steps: List[PlanStep] = []
        counter = 1

        def add_tool(title: str, tool: str, arguments: dict, expected: str) -> None:
            nonlocal counter
            steps.append(
                PlanStep(
                    step_id=f"s{counter}",
                    title=title,
                    kind="tool",
                    tool=tool,
                    arguments=arguments,
                    expected_output=expected,
                )
            )
            counter += 1

        if intent == "listing" and self._has("list_papers"):
            add_tool("列出语料库论文", "list_papers", {}, "论文标题、年份与索引状态")
            reasoning = "用户询问语料库范围，先调用 list_papers 获取可引用的文献清单。"
        elif intent == "survey" and self._has("survey"):
            add_tool(
                "生成引用图谱领域综述",
                "survey",
                {"top_k": 5, "max_future": 5, "max_external": 5},
                "带 [E#] 来源的领域综述草稿（概览 / 核心论文 / 主题社区 / 开放方向 / 外部候选 / 局限）",
            )
            reasoning = (
                "用户要求自动综述；调用 survey 汇总引用图谱、主题社区、Future Work 与"
                " 2024+ arXiv 候选，再用统一证据合成生成带引用的综述。"
            )
        elif intent == "graph" and self._has("future_work") and any(
            hint in question.lower() for hint in ("future work", "未来工作", "未来方向", "展望")
        ):
            add_tool(
                "抽取并去重 Future Work",
                "future_work",
                {"limit": 8},
                "跨论文去重后的未来方向、页码与疑似已被解决的时间线证据",
            )
            reasoning = (
                "用户询问未来方向；调用 future_work，默认读取语义聚类缓存并排除"
                "疑似已被更晚论文解决的方向。"
            )
        elif intent == "graph" and self._has("graph_rank"):
            add_tool(
                "图排序找核心基石论文",
                "graph_rank",
                {"method": "pagerank", "top_k": 5},
                "PageRank/中心性排名与库内被引次数",
            )
            reasoning = "用户询问领域核心文献；调用 graph_rank 用图算法排序并给出理由。"
        elif (
            intent == "discovery"
            and self._has("arxiv_search")
            and any(
                hint in question.lower()
                for hint in ("arxiv", "最新", "追踪", "推荐", "下载", "抓取", "外部", "关注")
            )
        ):
            arxiv_match = re.search(r"\b(\d{4}\.\d{4,5}(?:v\d+)?)\b", question)
            if arxiv_match and self._has("download_arxiv") and any(
                hint in question for hint in ("下载", "抓取", "入库", "导入")
            ):
                add_tool(
                    "下载 arXiv 论文并解析",
                    "download_arxiv",
                    {"arxiv_id": arxiv_match.group(1)},
                    "下载到上传库并返回页数/片段数",
                )
                reasoning = "用户给出 arXiv id 并要求下载；调用 download_arxiv 入上传库。"
            else:
                add_tool(
                    "检索 arXiv 最新论文",
                    "arxiv_search",
                    {"query": question, "max_results": 8, "year_from": 2024},
                    "近年 arXiv 候选论文、作者、年份与链接",
                )
                reasoning = "用户询问最新论文/自动检索；调用 arxiv_search 获取外部候选。"
        elif self._has("search_corpus"):
            queries = comparison_queries(question) if intent == "compare" else [question]
            for i, query in enumerate(queries, start=1):
                title = "跨论文检索证据" if len(queries) == 1 else f"检索对比对象 {i}/{len(queries)}"
                add_tool(title, "search_corpus", {"query": query, "k": 6}, "带论文、页码、章节的原文片段")
            if intent == "compare" and len(queries) == 2:
                reasoning = "比较类问题拆成两个子查询分别检索，再用证据片段做逐项对照。"
            elif intent == "qa":
                reasoning = "先做跨论文检索，拿到可定位的原文片段后再合成答案。"
            else:
                reasoning = (
                    f"意图识别为 {intent}；当前 D1 语料工具可先给出证据，"
                    "专用工具将在后续迭代注册并自动加入计划。"
                )
        else:
            reasoning = "当前没有可用检索工具，直接进入答案合成。"

        steps.append(
            PlanStep(
                step_id=f"s{counter}",
                title="基于证据合成答案",
                kind="synthesis",
                tool=None,
                arguments={"question": question},
                expected_output="只用证据作答，并逐句标注 [E#] 编号",
            )
        )
        return AgentPlan(goal=question, intent=intent, reasoning=reasoning, steps=steps)
