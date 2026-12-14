# Plan R 国赛版进展

> 更新时间：2026-12-14 晚（D1 提前启动）
> 参赛者：张云迪（商洛学院） · 作品：HybridMind

## 0. 当前硬约束

| 项 | 要求 |
| --- | --- |
| 国赛报名 | 官网赛氪页面写 **2026-12-10–12-21**；需在个人中心确认已报名/缴费 |
| 作品提交 | **2026-12-27 15:00 截止**，逾期不补、提交后不可修改；交接说明中的 15:00 以官方通知/个人中心为准 |
| 官方页面 | <https://m.saikr.com/vse/2026AIDMX> |
| 提交形态 | 完整 Web 前端 + Agent 后端/API；PDF 联动阅读、图谱可视化、可视化 Copilot |
| 材料 | GitHub/Gitee（Public 或评审可访问）、README、完整 Git 历史、`.env` 模板、5–8 分钟 ≥1080p 视频、≤30 页技术文档 PDF、评审期在线演示 |
| 红线 | API Key 不进公开仓库；作品提交后不可修改 |

六个命题模块（2026-12-14 20:xx 在赛氪页面复核，与 `01_国赛赛题与评分要求.md` 一致）：

1. PDF 文件管理与细粒度解析：CRUD、内容语义去重、扫描件 OCR、541 页长文档、标题树/公式/表格/参考文献结构；
2. 抗幻觉知识问答：单篇精准问答 + 原文锚点、多篇跨文献对比；
3. 版式感知阅读与双向联动翻译：单双栏原生渲染、标题树、引用↔References 双向跳转、中英对比联动滚动、划词/整篇翻译；
4. 论文自动检索、追踪与智能推荐：下钻下载、引用含金量、arXiv 追踪、GitHub 复现性、个性化推荐；
5. 局域引用图谱挖掘与学术综述：20 篇引用网络、PageRank/Centrality、自动综述、Future Work 去重；
6. 学术写作辅助与数据可视化 Copilot：无幻觉框架、TikZ/Graphviz/Mermaid/Matplotlib、CSV→图表 + Caption、学术翻译。

> 点数复核：官方 4.2 评分表实际列出 **18 个考察点**（5+3+3+2+3+2），交接说明中的「15 项」按笔误处理；六维权重仍为 35/25/10/10/10/10。后续自评与文档统一用官方 18 项。

## 1. D1 官方复核结果

- **六大模块已复核**：来源为赛氪赛道详情页，页面正文确认六个模块及 35/25/10/10/10/10 六维评分表；其中 Agent 决策与工具调用相关的总分权重最高。
- **报名状态未能代查**：本机浏览器已连接，但赛氪页面顶部显示「登录/注册」，没有登录态；无法替选手确认缴费/报名。**请张云迪本人在 12/21 前登录赛氪个人中心确认**。
- **官方测试集仍缺**：在 `AMC-传智` 和桌面文件中未找到官方 `pdf/` 目录。D1 先用 arXiv 下载了 `1706.03762v1` 与 `v7` 作为版本对替代；`1706.03762v1_img.pdf` 与 541 页 `UnderstandingDeepLearning_02_09_26_C.pdf` 仍需从报名群/官网获取，或后续用自建扫描件/公开长书做近似测试。
- 官网国赛报名/提交时间与交接说明的差异已记录：报名截止以个人中心为准，提交截止按 12/27 15:00 严控。

## 2. D1 已完成

### 2.1 语料扩容到 20 份 PDF

- 单一清单：`data/papers/corpus.json`（20 条，19 篇独立工作）。
- 下载：`python scripts/fetch_papers.py`（已下载 20/20；`--only`、`--force`、`--list` 可用）。
- 解析结果：20 份 PDF、**518 页、2670 个片段**；缓存见 `data/papers/*.chunks.json`（不入 git）。
- 版本对：`attention_1706.03762v1` 与 `attention_1706.03762v7` 同时保留，后续图谱按 `base_arxiv=1706.03762` 归并。
- 中文索引：`python scripts/build_paper_index.py` 支持 4 个并发批次（可用 `--workers` 调整）、断点续跑；**2670/2670 块（100%）** 已全部落盘，从零全量重建约 ¥2.9（20 篇、一次性）。
- 核验脚本：`scripts/audit_corpus.py`，只读本地缓存，不产生 API 费用；`--require-zh` 已通过。

### 2.2 Agent / Tools / Graph 骨架

新增模块：

```
app/agent/         规划器、执行器、证据合成、SSE 事件协议
app/tools/         ToolRegistry（OpenAI Function Calling 兼容）+ list_papers/search_corpus/read_section
app/graph/         CitationGraph + PageRank/Centrality 骨架，支持多版本归并
app/corpus.py      语料清单读取与校验
```

Agent 事件协议：`plan → tool_call → tool_result → synthesis_start → token → done`，异常会走 `error`，不静默断流。

已注册工具：

| 工具 | 作用 | 当前实现 |
| --- | --- | --- |
| `list_papers` | 列论文与索引状态 | 20 篇清单 + 解析缓存 |
| `search_corpus` | 跨论文 BM25 中英检索 | 合并 20 篇 chunk，返回论文/页码/章节/原文 |
| `read_section` | 按章节或页码读原文 | 返回连续片段，保留 chunk id 与 bbox |

Agent API：

- `GET /api/agent/health`：论文数、工具名、合成模型；
- `GET /api/agent/tools`：工具 JSON Schema（可直接用于 Function Calling）；
- `POST /api/agent/ask`：一次返回 plan/trace/终稿；
- `POST /api/agent/stream`：SSE 流式事件。

验证结果（2026-12-14）：`62` 项单测全绿；`/api/health`、`/`、`/paper`、`/api/papers` 均 200；`/api/agent/ask` 用真实 20 篇语料回答「RAG 论文用了多少篇 Wikipedia 文档？」并返回 `[E#]` 引用，`guardrails.citation_valid=true`。

### 2.3 与省赛基线的边界

省赛 115 题评测数字（3 篇、63 页、328 块、本地 73.0% / 云端 89.6% / 门控 87.8%）**本轮未改动**：扩容只是增加国赛演示/图谱语料，没有替换原检索或判分实现。README 已注明这是省赛评测基线，避免把新增 20 篇混进旧数字。

## 3. 当前缺口（D2 起继续）

- Agent 仍是规则规划器（D2 接入 Function Calling / 多步工具循环，并补 read_section 的动态参数）；
- Dense 混合检索 + RRF 尚未接入（M4）；
- 引用图只有数据结构和算法，尚无 References 解析/边抽取（D6）；
- 扫描件 OCR、表格、标题树、公式尚未接入（D3/D4）；
- 版本差异、GitHub 复现性、CSV→TikZ/Mermaid 尚未实现（D8/D10）；
- 前端 Agent 思考过程面板、中英联动、图谱可视化尚未实现（D6/D7/D9）；
- 官方 `v1_img` 与 541 页测试书仍未拿到；官方报名状态待本人确认。

## 4. 复现命令

```bash
python scripts/fetch_papers.py
python scripts/build_paper_index.py --workers 4
python scripts/audit_corpus.py --require-zh
python -m unittest discover -s tests -t .
```

API 冒烟可在本地启动后执行：

```bash
curl http://127.0.0.1:8000/api/agent/health
curl -X POST http://127.0.0.1:8000/api/agent/ask \
  -H "Content-Type: application/json" \
  -d "{\"question\":\"RAG 论文用了多少篇 Wikipedia 文档？\"}"
```
