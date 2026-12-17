# Plan R 国赛版进展

> 更新时间：2026-12-15（D1–D11）
> 参赛者：张云迪（商洛学院） · 作品：HybridMind

## 0. 当前硬约束

| 项 | 要求 |
| --- | --- |
| 国赛报名 | **张云迪本人已确认报名并缴费**（2026-12-14 晚通过对话确认）；官网页面报名期为 2026-12-10–12-21 |
| 作品提交 | **2026-12-27 15:00 截止**，逾期不补、提交后不可修改；交接说明中的 15:00 以官方通知/个人中心为准 |
| 官方页面 | <https://m.saikr.com/vse/2026AIDMX> |
| 提交形态 | 完整 Web 前端 + Agent 后端/API；PDF 联动阅读、图谱可视化、可视化 Copilot |
| 材料 | GitHub/Gitee（Public 或评审可访问）、README、完整 Git 历史、`.env` 模板、5–8 分钟 ≥1080p 视频、≤30 页技术文档 PDF、评审期在线演示 |
| 红线 | API Key 不进公开仓库；作品提交后不可修改 |
| 最终表单 | 截图确认 Step 3 为三项：①完整作品文件（网盘链接）②作品介绍文档（在线链接，含 7 项要求）③演示视频（B 站/抖音等公开视频链接，不能网盘） |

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
- **报名已确认**：张云迪本人 2026-12-14 说明「已经报名并缴费」；浏览器无登录态不再作为阻塞项。
- **官方测试集结论**：报名群/官网没有找到组委会 `pdf/` 原目录；已通过公开源准备可复现替代件：
  - `1706.03762v1` / `v7`：arXiv 下载；
  - `1706.03762v1_img_surrogate.pdf`：由 v1 逐页 150 dpi 栅格化，15 页、文本层为 0，用于 OCR 测试；
  - `UnderstandingDeepLearning_02_15_24_C.pdf`：公开镜像的 2024-02-15 版，**541 页**，用于长文档测试（当前解析为 2406 块、约 12.9 s）；官方 `_02_09_26_C` 原文件仍未找到。
- 官网国赛报名/提交时间与交接说明的差异已记录：报名截止以个人中心为准，提交截止按 12/27 15:00 严控。

## 2. D1 + D2 + D3 已完成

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

Agent 事件协议：`plan → tool_call → tool_result → plan_update → synthesis_start → token → done`，异常会走 `error`，不静默断流。

已注册工具：

| 工具 | 作用 | 当前实现 |
| --- | --- | --- |
| `list_papers` | 列论文与索引状态 | 20 篇清单 + 解析缓存 |
| `search_corpus` | 跨论文混合检索 | 合并 20 篇 chunk；BM25 中英索引 + Dense 英文语义 + RRF，返回论文/页码/章节/原文 |
| `read_section` | 按章节或页码读原文 | 返回连续片段，保留 chunk id 与 bbox |
| `read_outline` | 读取章节标题树 | D5：Paper.outline，并按 chunk.section 聚合页码与 chunk 数 |
| `read_references` | 读取结构化 References | D5：序号/标签、页码、年份、arXiv id、URL、原文；支持分页/关键词/arxiv_only |
| `graph_neighbors` | 查询本地引用图谱的施引/被引关系 | D6：71 条边，可按含金量/应付式过滤、带正文上下文 |
| `citation_context` | 查询「谁在什么章节、哪句话里引用了谁」 | D6：正文上下文 + 含金量 + 应付式标记，可指定 target |
| `graph_rank` | 图算法挖核心基石论文 | D6：PageRank / degree / in_degree / out_degree / betweenness，带排序理由 |
| `future_work` | 抽取 Future Work / Limitations 句子 | D6：默认读语义聚类缓存，合并同义方向并按时间线排除疑似已解决方向；D7：附 arXiv 最新候选 |
| `arxiv_search` | 实时检索 arXiv | D7：Atom API、关键词 AND/OR、同义扩展、2024+ 日期过滤，返回摘要与链接 |
| `recommend_papers` | 按论文推荐近年相关论文 | D7：优先读缓存，标题+摘要 IDF 检索 + 向量相似度重排，可 refresh 实时 |
| `download_arxiv` | 下载 arXiv PDF 并解析入上传库 | D7：合法 id 校验、PDF 最大 80 MB、`with_ocr=False`，不改 20 篇 manifest |
| `arxiv_status` | 查看 arXiv 缓存状态 | D7：生成时间、推荐论文数、Future Work 聚类与候选数 |
| `survey` | 生成引用图谱驱动的领域自动综述 | D8：结合 PageRank/中心性、主题社区、Future Work 与 2024+ 候选，输出 6 节正文与 [E#] 来源 |
| `compare_versions` | 对比摘要/章节/长度，判断版本新旧 | v1↔v7 摘要相似度 0.9662，输出可复算 |
| `check_repo` | 查 GitHub stars/license/更新/README/tests/CI | 论文中自动找链接，结果进程内缓存 |
| `csv_to_tikz` | CSV → pgfplots TikZ 代码 | 自动识别标签列/数值列，bar/line |
| `csv_to_mermaid` | CSV → Mermaid xychart-beta | 同上，含坐标轴范围 |
| `read_tables` | 读取论文表格（Markdown） | pdfplumber 懒抽取，可按页过滤 |
| `csv_to_matplotlib` | CSV → Matplotlib 脚本 + 图注 | D10：确定性图注、支持中英文、服务端 PNG 预览；数值不交给模型 |
| `paper_framework` | 本地语料 → 论文框架草稿 | D10：章节要点、原文证据、待补充项、本地参考文献候选；不补造文献 |
| `academic_translate` | 整段学术翻译 | D10：保留段落/Markdown/公式/引用标记，en-zh / zh-en |

Agent API：

- `GET /agent`：前端 Agent 工作台（Task Plan / 工具调用 / Guardrails / 流式答案 / 证据卡片）；
- `GET /api/agent/health`：论文数、工具名（D8 起 19 个）、规划器模式、合成模型；
- `GET /api/agent/tools`：工具 JSON Schema（可直接用于 Function Calling）；
- `POST /api/agent/ask`：一次返回 plan/trace/终稿；
- `POST /api/agent/stream`：SSE 流式事件。

验证结果（2026-12-14）：`96` 项单测全绿；`/api/health`、`/`、`/paper`、`/agent`、`/api/papers` 均 200；`/api/agent/ask` 已用真实 20 篇语料和 DeepSeek Function Calling 跑通：模型自主调用 `search_corpus → list_papers → read_section`，最终回答带 `[E#]` 引用且 `guardrails.citation_valid=true`。本地浏览器已验证 `/agent` 的 Task Plan、4 次工具调用、流式答案、证据卡片、CSV→TikZ 代码块与 Guardrails 阻断。

### 2.3 D2：Function Calling 与图谱/Future Work

- `OpenAICompatProvider.generate` 增加 tools/tool_choice 与 tool_calls 解析；
- 新增 `FunctionCallingRuntime`：最多 3 轮、每轮最多 4 个工具调用，模型看到工具结果后可继续检索/读章节；云端不可用或模型不调用工具时自动回退规则规划；证据合成仍走 `EvidenceSynthesizer` 的 [E#] 校验；
- 新增 `app/graph/references.py` 与 `scripts/build_citation_graph.py`：从本地 PDF References 段抽取语料内引用边；D5 改为逐条结构化匹配后为 71 条边、19 节点；`data/papers/citation_edges.json` 可随仓库提交；
- 新增 `graph_neighbors` / `future_work` 工具；图谱结果也会转成可引用证据，避免「工具返回了但答案看不见」；
- 新增 `AGENT_PLANNER=auto|function_calling|rule` 配置，`auto` 时云端可用走 Function Calling；
- 真实调用验证：`graph_neighbors` 能回答「BERT 被哪些库内论文引用」；`future_work` 能返回 LoRA 的未来工作候选；工具结果和最终答案均带论文/页码/边信息。

### 2.4 D3：版本、GitHub、CSV 工具与 Agent 工作台

- `compare_versions`：抽象/章节/长度差异，v1↔v7 摘要相似度 0.9662，识别 41.0→41.8 BLEU 等修改；
- `check_repo`：从论文发现 GitHub 链接或直接查仓库，返回 stars/license/pushed_at/README/tests/CI；LoRA 真实查询为 microsoft/LoRA（13970 stars、MIT）；
- `csv_to_tikz` / `csv_to_mermaid`：数据可复算的 pgfplots / xychart-beta 代码，自动识别标签列与数值列，支持 bar/line，标签安全转义；
- Guardrails：输入注入/越狱/密钥/系统提示词阻断（中英文规则），模型调用前直接安全拒答；引用校验新增 `refused/grounded/missing_citations`；工具返回内容明确视为不可信数据；
- 证据合成器支持版本差异、GitHub、CSV 代码结果，CSV 代码块保留换行并作为高优先级证据；
- 新增 `/agent` 前端：Task Plan、工具调用、Guardrails、token 流式答案、[E#] 证据卡片、错误提示；支持示例问题与 `?ask=`；
- 真实调用验证：CSV→TikZ 成功生成并流式展示代码块；Attention v1/v7 差异回答引用摘要/章节；LoRA 仓库检查回答“现有证据不足以判断可复现”且引用校验通过；
- 浏览器验证：/agent 首页、真实提问（BERT 预训练任务）、CSV→TikZ、Guardrails 阻断均通过。

### 2.5 D4：OCR、表格与标题树

- 新增 `app/rag/ocr.py`：RapidOCR（ONNX Runtime CPU），对文本层 < 20 字符且含图像的页做 OCR，bbox 换算回 PDF point；
- `parse_pdf` 支持 `with_ocr/with_tables`：OCR 行按原页顺序合并，默认 OCR 开启，表格默认关闭以免拖慢旧评测；
- 新增 `app/rag/tables.py`：pdfplumber 抽表，输出结构化 rows + Markdown；
- `Paper` 新增 `outline / tables / ocr_pages`；标题树优先读 PDF 书签，无书签时用字号/编号/常见章节名启发式；
- `read_tables` 工具（D4 新增）支持按页读取表格；
- `/api/paper/{name}/meta` 返回 outline/tables_count/ocr_pages；上传 PDF 时启用表格抽取；
- 20 份语料解析缓存已刷新（chunk 数不变，仍 2670 块），补齐 outline；
- 官方替代件：15 页扫描件逐页 OCR 完成（**74 个 chunk、31,302 字符、ocr_pages=15**）；541 页长书 2406 块、约 20.3 s（标题树来自 181 条书签，无空白页 OCR）。
- 已知限制：CPU 上 RapidOCR 慢（单页约 40–90 s）；表格合并单元格/跨页结构会丢失；BERT 等无书签论文的标题树是启发式，需人工复核。

### 2.6 与省赛基线的边界

D5 之前，省赛 115 题评测数字（3 篇、63 页、328 块）作为 BM25 冻结基线保留。D5 接入 Dense+RRF 后检索实现发生变化，按约定在同一判分口径下重跑了 local/cloud/gated 三组（`--router rule`），新数字见 2.7；语料 chunk 仍为 2670，标题树/锚点口径未改。

### 2.7 D5：References 结构化、章节树接口与 Dense+RRF

**References 与章节结构**

- 新增 `app/rag/references.py`：定位最后一个 References/Bibliography 标题，截到下一个章节标题；支持 `[n]` 编号、`[ADG+16]` 字符标签、无编号悬挂缩进；按 PDF block 合并同一视觉行并处理双栏；每条保存 index/label/page/bbox/raw/year/arxiv_id/url。
- `Paper` 新增 `references`；`parse_pdf` 解析时写入；`scripts/build_paper_structure.py` 只刷新缓存中的 references，不重切 chunk、不重译文。20 篇语料共 **1403 条 References**，chunk 仍 **2670**，中文索引仍 **2670/2670**。
- 章节树沿用 `Paper.outline`；新增 `read_outline`、`read_references` 两个 Agent 工具（D5 结束时共 12 个，D6 起 14 个，D7 起 18 个，D8 起 19 个）和 `/api/paper/{name}/outline`、`/api/paper/{name}/references`；`/api/paper/{name}/meta` 增加 `references_count`；证据合成支持这两类工具结果。
- 引用图改为按结构化条目逐条匹配：**71 条边 / 19 节点**（D4 为整段文本匹配的 66 条）；新增 5 条真实引用、无删除；边中记录 mentions / reference_indices / reference_pages / reference_labels。

**Dense+RRF**

- 新增 `app/rag/embedding.py`：fastembed + `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`（384 维，约 0.22 GB，ONNX CPU），向量按 chunk 文本 SHA1 缓存到 `data/papers/.cache/embeddings/`；模型/依赖不可用时自动回退 BM25，评测 summary 记录请求/实际模式、模型与回退次数。
- `Retriever` 支持 `bm25 / dense / hybrid`；hybrid 中 BM25 索引英文原文 + 建库期中文译文，Dense 只索引英文原文；RRF 为 `w_b/(RRF_K+rank_b) + w_d/(RRF_K+rank_d)`，默认 `RRF_K=60, RRF_BM25_WEIGHT=6.0, RRF_DENSE_WEIGHT=1.0`。
- 101 道可答题、以 `source_chunk` 为唯一相关片段的检索消融：

  | 模式 | hit@1 | hit@5 | hit@10 | MRR | page hit@1 | page hit@5 |
  | --- | --- | --- | --- | --- | --- | --- |
  | BM25（双语索引） | 0.782 | 0.941 | 0.950 | 0.852 | 0.881 | 0.960 |
  | Dense（英文原文） | 0.485 | 0.762 | 0.881 | 0.594 | 0.624 | 0.891 |
  | Hybrid + RRF（默认） | 0.752 | 0.950 | 0.970 | 0.832 | 0.842 | 0.980 |

  Dense 单独较弱；保守的 BM25 权重让 hybrid 的 chunk hit@5/@10 与 page hit@5 略优于纯 BM25（page hit@5 96.0%→98.0%，101 道可答题中仅 2 道未命中），但 top-1/MRR 仍略低。权重在同一消融集上选择，后续需换更独立的语义改写题集复核。

**115 题重跑（hybrid 检索，`--router rule`）**

| 策略 | 准确率 | 证据召回 | 引用有效 | 误拒率 | 云端占比 | 千次成本 | 平均延迟 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 全本地 1.5B | 71.3% | 69.3% | 100% | 14.9% | 0% | ¥0.00 | 13.94 s |
| 全云端 DeepSeek | 89.6% | 93.1% | 100% | 6.9% | 100% | ¥1.65 | 0.73 s |
| 证据门控路由 | 85.2% | 89.1% | 100% | 1.0% | 28.7% | ¥0.43 | 7.17 s |

- 云端准确率与旧 BM25 基线相同（89.6%），证据召回 91.1%→93.1%、误拒率 7.9%→6.9%；本地准确率 73.0%→71.3%（2 题）、证据召回保持 69.3%、误拒率 17.8%→14.9%。
- 门控组 85.2%（旧 87.8%），证据召回 89.1%（旧 90.1%），锚定率 87.8%（旧 86.1%），false refusal 1.0%（旧 4.0%），云端占比 28.7%（旧 32.2%），千次成本 ¥0.43（旧 ¥0.51）。
- 与全云端比：准确率低 4.3 个百分点（5 道题）；对 101 道可答题做 1 万次成对 bootstrap，准确率差 −4.95pp，95% CI [−11.88, +0.99] 覆盖 0。
- 门控信号仍有效但变弱：用本地模式结果按 gate_pass 分组，101 道可答题中校验通过 79 条（78.2%）、本地实际答对率 **81.0%**；未通过 22 条（21.8%）、本地实际答对率 **18.2%**；两组差 **62.8 个百分点**（旧 74.5）。实际 gated 重跑 escalated 33/115（28.7%）。
- D5 结束时单测 **107 项全绿**（D5 新增 11 项）；D6 后为 129 项，D7 后为 143 项，D8 后为 153 项，D9 后为 166 项，D10 后为 **187 项**；D12 后为 **221 项**。D11 技术文档与作品介绍已重写；D12（2026-12-16）已覆盖部署 ModelScope 国赛版。

### 2.8 D6：引用含金量/被引上下文与 Future Work 语义去重

**被引上下文与引用含金量**

- 新增 `app/graph/citation_context.py`：不改 chunk、不改 References 条目，按数字编号 `[8]`、字符标签 `[DCLT18]`、作者-年份 `Devlin et al., 2019`、双作者 `Izacard and Grave, 2020` 在施引论文正文定位引用标记，取完整句子并记录论文/chunk/页码/章节。处理了 PDF 断词（如 `Raf- fel` → `Raffel`）和 `2019a/2019b`。
- D6 顺手修了 D5 的一个实际 bug：`app/rag/references.py` 取年份时会把 `abs/1910.10683` 的 `1910` 当成出版年，导致引用上下文与时间线错位；现在先掩掉 arXiv 号与 URL 再取年份，并已重跑 `scripts/build_paper_structure.py`（仍 1403 条）与引用图。
- 71 条引用边：**67 条有正文上下文、共 167 个上下文句**；**9 条应付式引用**（4 条仅列入参考文献、5 条仅引言/相关工作顺带一提）。标签分布：实质引用 38、背景引用 29、仅参考文献 4；平均含金量 67.17，≥65 分 40 条。
- 含金量 = `0.55×章节权重 + 0.20×提及次数 + 0.10×上下文长度 + 0.15×目标 PageRank`（0–100）；章节权重：方法/实验 1.0、讨论/结论 0.75、其他 0.5、引言/相关工作 0.35。分项写入 `quality.factors`，可解释、可复算。
- `CitationGraph` 载入并保留边的 `contexts / quality / perfunctory / sections / reference_*`；`node_info` 增加入度/出度；`neighbors` 支持 `min_quality`、`exclude_perfunctory`、`with_contexts`。新增 Agent 工具 `citation_context`、`graph_rank`（PageRank/degree/in_degree/out_degree/betweenness + 排序理由），工具总数 **14**。
- API：`GET /api/graph`（含 `citation_stats`）、`GET /api/graph/rank`、`GET /api/citation/context`；前端新增 `/graph`（19 节点/71 边 SVG 力导向图，节点/边点击、含金量滑杆、隐藏应付式、排序榜、Future Work 面板），并在 `/paper`、`/agent` 顶栏加入口。
- 当前 PageRank 前五：Attention 0.2410、BERT 0.1445、RoBERTa 0.0805、T5 0.0772、RAG 0.0545。

**Future Work 语义去重与时间线**

- 新增 `app/tools/future.py`：在 D2 规则抽取基础上收紧章节句式（方法/贡献句不再混入 Future Work），并按 `base_arxiv` 只保留最新版本（Attention v1/v7 不会重复）。
- `scripts/build_future_work.py` 预计算 `data/papers/future_work.json`：38 条候选 → 语义聚类（阈值 0.72）**34 组**，合并 4 组同义方向（LoRA 内部 2 条、Lost-in-the-Middle↔ReAct 解码方向、RAG↔RAG Survey 未来方向、RoBERTa↔T5 多任务微调方向）。没有 embedding 时退回词面 Jaccard，不阻塞工具。
- 时间线：把每组与**更晚**论文标题+摘要比较，≥0.62 标记为疑似已解决并在 `future_work` 工具默认排除。当前 20 篇语料 **0 组达到 0.62**；每组保留 `nearest_later`（最近后续论文+相似度，最高 0.549），并在 UI/证据中明确标注「未达排除阈值」，不把低置信度相似硬说成已解决。
- 配置新增 `FUTURE_SIMILARITY_THRESHOLD=0.72`、`FUTURE_RESOLVED_THRESHOLD=0.62`；Agent 工具与 `/api/future-work`、`/api/graph` 的 Future Work 面板都读同一份缓存。

**验证与评测口径**

- D6 结束时单测 **129 项全绿**（D6 新增 22 项）：年份子串、数字/字符/作者-年份/双作者引用、断词、应付式判定、图谱过滤、排序工具、证据合成、语义聚类、时间线、缓存、版本去重、D6 数据产物；D7 后为 143 项，D8 后为 153 项，D9 后为 166 项，D10 后为 187 项。
- `/graph` 已在 Edge 中验证：节点点击（BERT）、边点击（RAG→BERT 显示 3 个 Methods/Introduction 上下文与 94.0 分）、Future Work 面板与筛选均正常。
- Agent 真实 Function Calling 验证（DeepSeek）：RoBERTa→BERT 问题调用 `citation_context`/`graph_neighbors` 等，回答含金量 91.2、substantive、4 处上下文；Future Work 重复方向问题调用 `future_work`，正确给出 F22（Lost-in-the-Middle↔ReAct）与 F23（RAG↔RAG Survey）为跨论文重复、F12 为 LoRA 单篇内部重复；两次 `citation_valid=true`、`grounded=true`。证据合成已修复「search 同 chunk 去重掉 Future Work 证据」的问题，并按同簇多条优先保留。
- **D6 未改 chunk、检索、判分与 115 题评测链路**，因此 115 题三组数字继续沿用 D5 重跑结果（本地 71.3% / 云端 89.6% / 门控 85.2%）；后续若 D7+ 触及检索/判分，再按约定重跑三组。

### 2.9 D7：arXiv 自动检索、推荐、最新进展与下钻下载

- 新增 `app/tools/arxiv.py`：
  - arXiv Atom API 检索（无需 API Key，约 3 秒限速、超时重试），解析标题/作者/年份/摘要/分类/abs/pdf 链接；
  - 用户检索用轻量分词 + 领域同义扩展（`RAG→retrieval-augmented/generation`、`LoRA→low-rank/adaptation`、`joint→jointly/end-to-end` 等），默认 AND 精确检索，空结果自动回退 OR；
  - 论文推荐：标题+摘要的 IDF 检索词 → arXiv 2024+ → 向量相似度重排 → 排除已在语料中的工作；
  - PDF 下载/解析：只接受合法 arXiv id，最大 80 MB，`with_ocr=False`，解析进 `data/papers/uploads/`，不修改 20 篇 manifest；
  - Agent 新增 4 个工具 `arxiv_search`、`recommend_papers`、`download_arxiv`、`arxiv_status`（共 18 个）。
- `scripts/build_arxiv_tracking.py` 生成 `data/papers/arxiv_tracking.json`（2026-12-15 快照）：
  - 19 篇独立工作各 3 条推荐，共 **57 条**；34 组 Future Work 各取 2024+ 候选，最终 **85 条**；
  - Future Work 最新进展的过滤链：源论文短主题短语（≤3 词）优先限定方向 → Future Work 方向词 + 同义扩展 → 具体词命中门槛（有主题短语 1 个、无短语 2 个）→ arXiv 主类别白名单（cs.CL/LG/AI/IR/AR/DC/NE/stat.ML）→ 向量相似度排序；
  - F1/F2/F28 三组未达到门槛，**latest 留空**；这是为了避免把视频/指静脉/物理等跨领域弱相关论文凑成「最新进展」。
- `future_work` 工具与 `/api/arxiv/future` 会给每组附 `external_latest`（最多 3 条，带相似度/年份/链接）；`/graph` 与 `/tracking` 两个页面都展示这份候选。外部候选只作最新进展，不参与 D6 的 `resolved_by` 自动排除——避免仅凭摘要相似度就断言「已解决」。
- 新页面 `/tracking`：实时检索、按论文推荐、Future Work 最新进展、下载并解析（进入上传库，可跳 `/paper` 精读）；API：`/api/arxiv/search`、`/api/arxiv/recommend`、`/api/arxiv/future`、`/api/arxiv/status`、`/api/arxiv/download`。
- 验证：
  - 单测 **143 项全绿**（D7 新增 14 项）：Atom 解析、id 校验、词面/同义分组检索、日期过滤、推荐排除语料与排序、缓存优先、下载工具、证据合成、规则规划、缓存产物。
  - 真实 API 冒烟：`RAG joint training` 返回 2508.18168（2025，Improving End-to-End Training of RAG Models via Joint Stochastic Approximation）等；`/api/arxiv/recommend?paper=lora_2106.09685` 返回缓存 3 条（相似度 0.86/0.77/0.73）。
  - Agent 真实 Function Calling：`arxiv_search` 能给出 2024+ RAG joint training 外部候选并标注「外部候选/最新进展」；`recommend_papers` 能为 LoRA 推荐近年论文；两次 `citation_valid=true`、`grounded=true`。
  - 下载实测：`2607.11940` 下载并解析 15 页 / 86 块，出现在上传库；测试后已清理该演示文件。
  - **D7 未改 chunk、检索、判分与 115 题链路**，115 题三组数字继续沿用 D5 重跑结果。

### 2.10 D8：引用图谱驱动的自动综述与交付前检查

- 新增 `app/tools/survey.py`：
  - 基于本地引用图 + D6/D7 缓存，生成 6 节领域综述：语料与图谱概览、奠基论文、主题社区、Future Work 开放方向、2024+ 外部最新进展、范围与局限；共 **10 条 [E#] 来源**（1 条统计、5 条核心论文、主题社区/Future Work/外部候选/局限各 1 条）。
  - 对 19 节点图做无向化贪心模块度社区发现，得到 3 个主题社区（T1 基础模型/长上下文/高效适配 10 篇、T2 检索增强生成 6 篇、T3 推理与工具使用 3 篇）；社区名称按语料 `group` 标签启发式命名，并明确注明不是人工标注。
  - Future Work：34 组中 0 组达到 0.62 的自动解决阈值；优先展示 5 个有 2024+ 外部候选的开放方向；F1/F2/F28 仍留空，并注明是过滤链保守而非「无人研究」。
  - 外部候选按年份/相似度选 5 条；所有外部结果只作为「最新进展候选」，不进入 D6 的 `resolved_by`。
- Agent 新增 `survey` 工具后，D8 时共有 **19 个工具**（D10 起 22 个），规划器新增 `survey` 意图；synthesizer 支持综述工具证据，并新增 `citation_source_map()` 把 AI 综述稿重排后的 `[E#]` 映射回 `/survey` 右侧来源卡片。
- 新页面 `/survey`：结构化正文、10 条来源卡片、复制 Markdown、AI 综述稿（`POST /api/survey/ai`）；新增 `GET /api/survey`，页面提供 `top_k / max_future / max_external` 参数。
- 真实 DeepSeek 调用验证：`/api/survey/ai` 生成中文综述，`citation_valid=true`、`invalid_refs=[]`、`grounded=true`；引用映射回 10 条综述来源。浏览器点击 `AI 综述稿` 验证通过。
- 新增 `scripts/check_delivery.py`：按比赛要求与 Plan R 检查 D1–D8 记录、语料/图谱/缓存数字、19 工具、153 项测试、文档同步、.env/密钥/PDF/模型合规、18 个考察点覆盖情况；`--final` 作为最终提交门禁。
- 验证：
  - 单测 **153 项全绿**（D8 新增 10 项）：综述结构与引用闭合、缺失缓存、主题社区、工具注册、规则规划、综述证据、AI 引用映射、真实数据产物数字。
  - `compileall` 与 `node --check survey.js/tracking.js` 通过；`/api/survey` 返回 19 节点/71 边、34 组 Future Work、3 个主题。
  - **D8 未改 chunk、检索、判分与 115 题链路**，三组数字继续沿用 D5 重跑结果。

### 2.11 D9：版式阅读联动与科研入口

- **根路径入口**：`/` 改为科研首页，展示语料统计、19 个工具（D10 起 22 个）、引用图谱示意、六大模块入口；旧算术路由实验保留在 `/legacy`。D9 首页统计由 `/api/survey` + `/api/agent/health` 读取，失败时静态兜底。
- **标题树/References 侧栏**：新增 `app/rag/reading.py` 与 `GET /api/paper/{name}/reading`；标题树优先 PDF 书签，少于 3 条时回退 chunk 章节；侧栏可切 References 并筛选。
- **引用↔References 双向跳转**：正文引用按数字组、范围、字符标签与作者-年份定位，返回 UTF-16 字符偏移；点击正文标记跳 References 并高亮，References 的「定位」跳回 chunk 与标记。
- **中英对照与划词翻译**：`/paper` 新增双语对照模式（chunk 级英中两列共享滚动）；选中文字后点击“翻译所选”，调用 `POST /api/translate`。云端可用时优先云端，否则本地 Ollama；输出清理提示词回显，进程内缓存 256 条。
- **错误边界与 Agent 面板**：新增 `common.js` 全局错误提示；Agent 回答支持标题/列表，补充 survey/read_outline/read_references 等工具摘要与“生成引用图谱综述”示例。
- 验证：
  - D9 新增 13 项测试，合计 **166 项全绿**：数字/范围/标签/作者-年份引用、UTF-16 偏移、双语与缺失译文、标题树回退、References 链接、翻译清洗/假模型、首页与 `/legacy` 路由、reading/translate API 参数校验。
  - `compileall`、`node --check`（common / paper / home / agent / survey / tracking / graph）通过。
  - 浏览器验证：标题树侧栏、双语切换、References 定位（跳回 `S17` 页 3 的 `[1]`）、划词翻译弹窗与科研首页均正常。
  - **D9 未改 chunk、检索、判分与 115 题链路**，三组数字继续沿用 D5 重跑结果。

### 2.12 D10：CSV→Matplotlib + Caption、论文框架与学术翻译

- **CSV→Matplotlib + Figure Caption**：`app/tools/data_viz.py` 新增 `csv_to_matplotlib`。图注由 CSV 可复算的统计生成（行数、最高/最低、首尾变化），支持中英文、图注编号与主题短语；不写显著性/因果。Matplotlib 脚本直接序列化解析后的 labels/values，不使用 `eval`；服务端用 Agg 渲染 PNG，`POST /api/visualize/csv` 返回代码、图注与 data URL。服务端不执行用户提供的代码。
- **论文框架生成**：新增 `app/tools/writing.py`、`paper_framework` 与 `POST /api/writing/outline`。从 20 篇本地语料检索主题，先做查询词二次过滤与参考文献列表过滤，再按引言/相关工作/方法/实验/讨论/结论组织写作要点、原文证据与“待补充”；参考文献候选只列本地真实论文。每个来源带论文名、页码、chunk、章节与摘录。
- **学术翻译**：`app/rag/translate.py` 新增整段学术翻译 prompt 与输出清理；`academic_translate` 与 `POST /api/writing/translate` 支持 en-zh / zh-en，最多 6000 字符，保留段落、Markdown、公式、数字和引用标记；云端优先、本地兜底，并有独立进程内缓存。D9 划词翻译链路保持不变。
- **`/writing` 写作工作台**：三个页签（论文框架 / 学术翻译 / CSV→图表），展示来源卡片、待补充项、Markdown、PNG 预览、图注与可复制代码；首页、`/paper`、`/agent`、`/graph`、`/tracking`、`/survey` 已加入口。
- **Agent 集成**：工具总数 **22 个**；规则规划器新增 visualization（CSV 数据存在时路由到图表工具）、writing（`paper_framework`）与 translation（`academic_translate`）分支；synthesizer 支持框架来源、翻译与 Matplotlib 图注证据；纯生成型工具输出不强制 [E#]，与原文证据混用时仍强制。
- 验证：
  - D10 新增 21 项测试，合计 **187 项全绿**：图注统计、Matplotlib 代码与 PNG、CSV 图表证据、规划器 CSV 抽取、框架章节/过滤/缺口/来源、写作工具、学术翻译清洗与假模型、翻译规划器、生成型证据 Guardrail、`/writing` 路由与 API 校验。
  - `compileall`、`node --check`（含 writing.js）通过；真实 API 返回 22 个工具；框架接口返回来源/章节/缺口；真实 DeepSeek 学术翻译保留 RAG 与术语；浏览器三页签跑通。
  - **D10 未改 chunk、检索、判分与 115 题链路**，三组数字继续沿用 D5 重跑结果。

### 2.13 D11：国赛文档定稿与交付前审计

- **README 定稿**：按国赛要求补充参赛信息、交付物、界面预览、D10 能力、187 项测试、22 个工具、已知局限与复现命令；新增 5 张本地运行截图（`ui_home.png`、`ui_paper_reading.png`、`ui_graph.png`、`ui_survey.png`、`ui_writing.png`）。
- **技术文档 PDF 重写**：`docs/tech/part1–3.html` 重写为六模块技术文档，含 AI 选型理由/集成/优化、Prompt 调优、技术创新点/应用创新点、115 题/检索/图谱/D10 验证、18 个考察点自检与限制；`build_doc.py` 更新目录与标题；D11 首版 23 页，D12 更新部署状态后 25 页，增补公式/关注列表/并发验证后 **27 页（≤30 页，v1.2）**。
- **作品介绍**：新增 `docs/国赛作品介绍.md`（7 项要求、GitHub 在线链接源）与 `docs/HybridMind_作品介绍.pdf`（D11 初版 12 页，D13 紧凑重排后 8 页），说明省赛二等奖/全国第 53 名与“基于本人省赛作品优化”。
- **视频脚本**：新增 `docs/tech/video_script_v3.md`（约 7 分钟，六模块全流程 + 诚实边界），供 D12 重录。
- **Docker 重测**：本机 Docker Desktop 服务未启动，`docker info` 失败，本轮未能重建镜像；已在技术文档/D11 记录中如实标注，最终部署前需重测。
- **交付前审计**：D11 收尾 strict 检查为 **PASS=60 / WARN=0 / FAIL=0 / PENDING=6**；保留 M1 公式、M4 关注列表/定时刷新、官方精确测试件、在线演示、演示视频与 D12 提交记录等待补项。
- **未部署**：按用户要求，本轮未部署 ModelScope；在线演示更新留给用户确认后的 D12。

### 2.14 D12：ModelScope 国赛版覆盖部署（2026-12-16）

- 将部署快照推到原省赛 Space 的 `master` 分支（此前 `git push` 看似成功但页面不更新，根因是 Space 用 `master`、曾推 `main`）；保留原有 Space 地址与密文变量，没有上传 `.env`。
- 第一次构建 `f016c44` 后，`/api/papers` 20 篇、`/api/agent/health` 22 工具、主要页面 200；但 `/api/graph` 500，Space 运行日志为 `ModuleNotFoundError: No module named 'scipy'`（`networkx.pagerank` 依赖 scipy）。
- `requirements.txt` 增加 `scipy>=1.13,<2.0`，以 `058a6ef` 再次部署；第二次构建后 `/api/graph` 200（19 节点 / 71 边）、`/api/graph/rank` 200、`/api/survey` 6 节。
- 真实 Function Calling 测试（BERT 引用含金量问题）：200，`planner=function_calling`、`deepseek-chat`、8 条 citations、0 errors、约 51 秒。`/api/visualize/csv` 生成 line 图，`/api/writing/outline` 7 节。
- 浏览器打开 <https://modelscope.cn/studios/hanyue0/hybridmind> 显示国赛首页；<https://hanyue0-hybridmind.ms.show/graph> 显示 19/71 引用图谱。
- D12 文档同步：技术文档 v1.2（27 页，含公式/关注列表/并发验证与 18 点自检）、README/PlanR/提交清单/检查脚本已更新；D12 公式/关注列表/缓存后全量 221 项测试通过。最终门禁 `--final --run-tests` 为 **PASS=67 / WARN=1 / FAIL=0 / PENDING=0**（唯一 WARN：官方 img 原文件未公开，使用同版 150dpi 替代件）。
- 本轮仍不包含 fastembed 模型；Dense 不可用时回退 BM25。详细记录见 `国赛\部署验证记录.md`。
- 用户已提交 9 段配音；**最终版国赛视频已生成**：5:38.38 / 1920×1080 / 25 fps / H.264+AAC / 约 27.2 MiB，102 条字幕已烧录、9 段原声已合入；无声 7:45 预制版保留为制作源素材。其后用户完成网盘上传，并于 2026-12-17 21:57 完成最终 Step 3 提交（见 2.16）。

### 2.15 D12：公式 KaTeX、arXiv 关注列表、并发缓存（2026-12-16）

- **公式**：新增 `app/rag/formulas.py` 从 chunk 文本抽取公式候选并做 Unicode→LaTeX 归一化；`/paper` 左侧新增「公式」页签，离线 KaTeX 0.16.47 渲染，保留页码、chunk、source_text 与「定位原文」；`/api/paper/{name}/formulas` 与 `/reading` 的 `formulas` 同源。Attention v7 抽取 15 条（主公式 page 4 / S22）；未改 chunk、检索与判分。
- **关注列表/定时刷新**：新增 `app/tracking/watchlist.py`、`app/web/watchlist_routes.py`，`/api/arxiv/watchlist*` 与 `/tracking` 关注列表；到期判定 `next_refresh_at <= now`、手动/到期刷新、失败保留旧候选与 `last_error`、后台线程或 CLI `scripts/refresh_watchlist.py --due-only`。默认 2 个关注主题、12 条缓存候选；当前 arXiv 实时拉取被限流（429），首次实时刷新作为已知网络限制记录。
- **并发**：`/api/paper/{name}/reading` 增加 32 项 LRU 缓存（按 `.chunks.json`/`.zh.json` 的 mtime+size 签名失效）；冷访问 20 篇 22.296 s；暖缓存 20/32 并发 p95 359.72/697.51 ms、400/400 成功、全生命周期 Working Set 峰值 178.8 MiB。详见 `docs/性能验证_D12.md`。
- **官方测试件**：取得 udlbook 官方 release v5.0.3 的 541 页 `UnderstandingDeepLearning_02_09_26_C.pdf`（解析 2410 块 / 181 大纲项 / 22 s）；v1/v7 为 arXiv 原版；`1706.03762v1_img.pdf` 官方原文件仍未公开，使用 150dpi 无文本层替代件，详见 `docs/官方测试件_D12.md`。
- **测试**：新增 `tests/test_formulas.py` 11 项、`tests/test_watchlist.py` 23 项；全量 **221 项通过**（另有 187 项历史总计）。
- **国赛视频**：`scripts/build_video_v3.py` 生成标题/问题/结果/边界/尾卡并拼装；`scripts/record_demo_v3.py` 录制首页、论文公式、Agent、图谱、综述、关注列表、写作等 8 段真实界面（1920×1080）。2026-12-17 收到用户 9 段配音后，按实际语速重新剪辑为 **5:38.38**、1920×1080/25 fps，102 条中文字幕烧录并合入原声，最终版 `国赛/视频/HybridMind_国赛演示视频_最终版.mp4`；无声 7:45 预制版保留为制作源素材。D12 执行记录见 `国赛/12_D12执行记录.md`。
- **2026-12-17 优化轮 · P1-2（考察点三档表述）**：新增 `docs/考察点三档自评.md`，把“已覆盖”明确为“有功能入口或验证证据”，实现完整度自评为**完整实现 7 项 / 部分实现 11 项 / 整项未实现 0 项**，并列出未实现/待补子项；`scripts/check_delivery.py` 的报告新增“实现完整度”列与三档统计（不改变 PASS 计数）；技术文档附录 A、README、计划进展同步口径。另修正检查矩阵 M6 中“公式渲染仍待补”的旧文字。
- **公开视频**：用户 2026-12-17 19:09 提供已公开的 B 站链接 <https://www.bilibili.com/video/BV15AmRz2Ems/>（标题「HybridMind｜科研智能体，答案有出处｜传智杯国赛演示」；无登录 API 可读，页面时长显示 339 s）。随后用户上传网盘并于 2026-12-17 21:57 完成 Step 3；以官方状态页截图/HTML 为回执，不以视频链接替代回执（见 2.16）。

### 2.16 D13：上传版本去重、独立跨论文评测、三档自评（2026-12-17）

- **P1-2 三档自评**：`docs/考察点三档自评.md` 把“已覆盖”限定为“有功能入口/证据”，18 项自评为完整实现 7 / 部分实现 11 / 整项未实现 0；`scripts/check_delivery.py` 报告新增实现完整度列、三档统计与未实现子项指针；README、技术文档附录 A、作品介绍同步。此前“公式渲染仍待补”的 M6 旧描述已纠正。技术文档升至 **v1.4（D1–D13，22 页，≤30）**；作品介绍重排为 **8 页**。
- **P2-1 独立跨论文评测**：新增 `data/eval_cross.jsonl`（17 题：10 comparison + 7 single_fact，覆盖 15 个论文条目，27 条 gold source 全带原文 quote）、`app/eval/run_eval_cross.py`、`tests/test_cross_eval.py`(5)。三组结果单列于 `docs/跨论文对比评测_D13.md`：local 11/17=64.7%、cloud 16/17=94.1%、gated 11/17=64.7%；gold 证据检索覆盖 17/17；local 的数字/多事实错误 6 题全部通过门禁（false accept），gated 只升级 2/17。未改原 115 题、chunk、检索与判分，不混报。
- **P1-1 上传同源版本去重**：新增 `app/upload_versions.py`、上传冲突弹窗与 API `decision=keep_both|replace|cancel`；先解析临时文件、检测同源（arXiv id 优先/标题回退），给出已有版本、推荐建议与摘要/章节差异；用户选择前不落盘。内置语料原件不可 replace，不静默覆盖；上传件写唯一名与 sidecar 元数据。`tests/test_upload_versions.py` 12 项；真实 v1 PDF 在临时目录集成验证：先冲突且无文件写入、保留两版后 `1706.03762v1` 入库、再次上传时可显式替换上传件；内置语料与真实 uploads 目录未变。
- **P2-2 答辩准备包**：`国赛/答辩/` 下 `01_架构讲解稿.md`（3/5分钟版）、`02_现场演示路径.md`（预热、演示顺序、网络/云端故障兜底，生成时为 D12，已同步线上 D13）、`03_预问预答30题.md`、`04_Prompt审计与AI协同.md` 已生成；不改变产品或评测数字。
- **PDF 版式重排**：取消正文每章强制另起一页，保留封面/摘要/目录的独立页；目录压缩到一页，表格允许跨页并重复表头，架构图和代码块允许自然分页，长图不缩放。技术文档 28→**22 页**、作品介绍 12→**8 页**；仍 ≤30 页，内容与数字未删。
- **测试与验证**：全量 **238 项通过**（221+17）；`node --check paper.js`、`py_compile` 通过。最终视频仍为 5:38.38 不再修改；B 站已公开 <https://www.bilibili.com/video/BV15AmRz2Ems/>（公开 API 可读）。
- **部署准备**：把 app 的 D13 代码与数据同步到隔离的 ModelScope staging 仓库并推送 `master@1eedcde`（原线上 `master@d48a20f7`）。该平台需用户在 Space 管理页点击“重新部署/确认”，截至本文档同步时公网尚未更新；不把推送写成已上线。
- **D13 线上验证（2026-12-17 22:46）**：公网已更新到 D13。8 个页面全部 200；`/api/health` status=ok/cloud_ready=true/router=learned/retrieval=hybrid/Dense 模型加载；`/api/agent/health` 22 工具、planner=function_calling；20 篇语料、图谱 19 节点/71 边、综述 6 节/10 条 evidence、关注 2 主题/12 条缓存/到期 0/scheduler 运行、公式 15 条；`/paper` 含 `id="version-modal"`，`paper.js` 含 `renderVersionConflict` 且引用为 `?v=9`，旧 v8 引用消失。记录：`国赛/部署验证/deployment_verification_d13_online.json`。
- **最终提交完成**：2026-12-17 21:57 通过官方 Step 3 提交（`https://submit.zenloria.cn/`），官方状态页显示 AI大模型创新应用挑战赛·国赛作品收集“已提交 1/1”、已缴费。提交字段：①百度网盘 `https://pan.baidu.com/s/1BlVKXPaU4ULLMxakT1GTtA?pwd=t4xx`；②公开 GitHub 作品介绍 `docs/国赛作品介绍.md`；③ B 站视频 <https://www.bilibili.com/video/BV15AmRz2Ems/>；并按官方要求勾选原创与授权确认。平台没有单独回执编号，以状态页截图/HTML/文本为证（见 `国赛/提交回执/00_提交回执.md`）；已提交不等于获奖，不把提交写成成绩。

## 3. 当前缺口与边界（2026-12-17 更新）

- OCR/表格/标题树已有基础实现；D12 已接入公式候选/离线 KaTeX（Attention v7 15 条），但公式是文本抽取候选，复杂分式/上下标仍以页图为准；DPR/Longformer/Lost 等无书签论文的标题树仍主要靠字号启发式；
- 引用含金量/被引上下文已在 D6 接入，但仍是确定性规则：跨 chunk 被切断的引用句、表格内引用、跨页引用未专门处理；FiD 的 References 仍被合并成 1 条（D5 旧问题），其 6 条边的上下文主要靠作者-年份兜底，当前有 4 条 reference_only；
- Future Work 语义聚类已在 D6 接入，但当前 20 篇语料只合并了 4 组、时间线高置信度已解决 0 组；D7 的 arXiv 候选只是 latest，不会自动改 `resolved_by`。换更大更新语料或换 embedding 模型后需重校 0.72 / 0.62 阈值；
- arXiv 追踪保留 2026-12-15 缓存快照，需重跑 `scripts/build_arxiv_tracking.py` 刷新；F1/F2/F28 三组 latest 为空；外部检索依赖网络，演示时优先用缓存；D12 已实现 arXiv 关注列表/到期刷新（2 主题/12 条缓存候选，线上 scheduler 运行），本机首次实时刷新遇 HTTP 429，错误按规则记录；
- D10 已完成 CSV→Matplotlib + Caption、论文框架、整段学术翻译与 `/writing`；D12 已完成公式候选/离线 KaTeX、32 项阅读缓存以及 `/reading` 20/32 并发与内存压测（暖缓存 0 错误、峰值 Working Set 178.8 MiB，单进程 CPU-only 范围）；D13 新增 17 题小样本跨论文诊断（给定目标论文路由，非完整开放检索），其 gated 出现 6 个 false accept，现有门禁不能当跨论文正确性判定；
- D13 已实现上传入口 v1/v7 同源版本提醒与差异/选择；仅在能识别 arXiv id 或完整标题时触发，内置原件不可替换，未知版本号不臆造；未做上传件自动进入 Agent 的 20 篇 manifest；
- D13 之后仍未做：完整跨论文评测集、Future Work 手工“已解决”正例、OCR 进度恢复与 arXiv 缓存新鲜化、标准开源推广数据等；`docs/考察点三档自评.md` §3 列出全部子项；
- D10 限制：论文框架的章节归类依赖 PDF 章节名，跨论文主题会出现部分章节“待补充”；图注只写可复算统计，图表只支持单数值列 bar/line，CSV 仅粘贴输入；学术翻译为模型生成、最长 6000 字符，仍需人工核对术语与公式；
- 自动综述是完全本地的图谱/缓存汇总，AI 综述稿依赖云端模型；阅读引用匹配是确定性规则，双语为块级对齐；局部图谱与外部候选的边界仍需人工复核；
- References 解析是确定性启发式：编号/标签与悬挂缩进已覆盖 1403 条，个别断词、双栏/跨页排版仍需人工抽检（D5 已记录）；
- 最终提交表单已确认：作品网盘链接、作品介绍在线链接（7 项要求）、B 站/抖音公开视频链接；D11 文档已定稿，提交前仍不得漏项（D12）。

## 4. 复现命令

```bash
python scripts/fetch_papers.py
python scripts/build_paper_index.py --workers 4
python scripts/build_paper_structure.py     # D5：References 结构化进缓存（不改 chunk）
python scripts/audit_corpus.py --require-zh
python scripts/build_citation_graph.py      # D6：71 条边 + 被引上下文/含金量
python scripts/build_future_work.py         # D6：Future Work 语义聚类与时间线
python scripts/build_arxiv_tracking.py      # D7：arXiv 推荐 + Future Work 最新进展（需外网）
python scripts/build_embedding_cache.py     # D5：预建 Dense 向量缓存（首次需下载模型）
python scripts/bench_retrieval.py           # D5：BM25 / Dense / RRF 检索消融
python scripts/fetch_official_fixtures.py   # 可选：准备 OCR/长文档替代件
python scripts/build_doc.py                 # D11：技术文档 PDF（HTML + Edge print）
python scripts/build_intro.py               # D11：作品介绍 PDF
python -m unittest discover -s tests -t .   # 221 项
python scripts/check_delivery.py --final --run-tests --report   # 最终门禁；官方 img WARN 保留，勿加 --strict
```

> 115 题三组评测复现（`.env` 的 `ROUTER_MODE` 当前可能被实验改成 `learned`，
> 要与本文冻结基线对比时用 `--router rule` 显式固定规则路由）：
>
> ```bash
> python -m app.eval.run_eval_rag --mode local --router rule
> python -m app.eval.run_eval_rag --mode cloud --router rule
> python -m app.eval.run_eval_rag --mode gated --router rule
> ```
>
> D5 默认 `RETRIEVAL_MODE=hybrid`（RRF_K=60、RRF_BM25_WEIGHT=6.0、RRF_DENSE_WEIGHT=1.0）；
> 评测 summary 会记录请求/实际检索模式、Dense 模型与回退次数。

API 冒烟可在本地启动后执行：

```bash
curl http://127.0.0.1:8000/api/agent/health
curl -X POST http://127.0.0.1:8000/api/agent/ask \
  -H "Content-Type: application/json" \
  -d "{\"question\":\"RAG 论文用了多少篇 Wikipedia 文档？\"}"
# D6
curl "http://127.0.0.1:8000/api/graph?rank_method=pagerank"
curl "http://127.0.0.1:8000/api/graph/rank?method=pagerank&top_k=5"
curl "http://127.0.0.1:8000/api/citation/context?paper=roberta_1907.11692&target=bert_1810.04805"
curl "http://127.0.0.1:8000/api/future-work?limit=5"
# D7
curl "http://127.0.0.1:8000/api/arxiv/status"
curl "http://127.0.0.1:8000/api/arxiv/search?query=RAG%20joint%20training&max_results=5"
curl "http://127.0.0.1:8000/api/arxiv/recommend?paper=lora_2106.09685&limit=3"
curl "http://127.0.0.1:8000/api/arxiv/future?limit=5"
curl -X POST http://127.0.0.1:8000/api/arxiv/download \
  -H "Content-Type: application/json" \
  -d "{\"arxiv_id\":\"2607.11940\"}"
# D8
curl "http://127.0.0.1:8000/api/survey?top_k=5&max_future=5&max_external=5"
curl -X POST http://127.0.0.1:8000/api/survey/ai \
  -H "Content-Type: application/json" \
  -d "{\"top_k\":5,\"max_future\":5,\"max_external\":5}"
# D9
curl "http://127.0.0.1:8000/api/paper/attention_1706.03762v7/reading"
curl -X POST http://127.0.0.1:8000/api/translate \
  -H "Content-Type: application/json" \
  -d "{\"text\":\"Attention is all you need.\",\"direction\":\"en-zh\",\"paper\":\"attention_1706.03762v7\"}"
# D10
curl -X POST http://127.0.0.1:8000/api/writing/outline \
  -H "Content-Type: application/json" \
  -d "{\"topic\":\"RAG retrieval\",\"language\":\"zh\",\"max_sources\":8}"
curl -X POST http://127.0.0.1:8000/api/writing/translate \
  -H "Content-Type: application/json" \
  -d "{\"text\":\"Retrieval-augmented generation combines retrieval and generation.\",\"direction\":\"en-zh\"}"
curl -X POST http://127.0.0.1:8000/api/visualize/csv \
  -H "Content-Type: application/json" \
  -d "{\"csv_text\":\"model,accuracy\\nBERT,0.71\\nRoBERTa,0.80\",\"chart_type\":\"bar\"}"
```
