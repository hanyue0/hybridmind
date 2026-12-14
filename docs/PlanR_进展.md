# Plan R 国赛版进展

> 更新时间：2026-12-14 晚（D1–D4）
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
| `search_corpus` | 跨论文 BM25 中英检索 | 合并 20 篇 chunk，返回论文/页码/章节/原文 |
| `read_section` | 按章节或页码读原文 | 返回连续片段，保留 chunk id 与 bbox |
| `graph_neighbors` | 查询本地引用图谱的施引/被引关系 | 66 条语料内引用边，PageRank 可解释 |
| `future_work` | 抽取 Future Work / Limitations 句子 | 带论文、页码、chunk、抽取依据 |
| `compare_versions` | 对比摘要/章节/长度，判断版本新旧 | v1↔v7 摘要相似度 0.9662，输出可复算 |
| `check_repo` | 查 GitHub stars/license/更新/README/tests/CI | 论文中自动找链接，结果进程内缓存 |
| `csv_to_tikz` | CSV → pgfplots TikZ 代码 | 自动识别标签列/数值列，bar/line |
| `csv_to_mermaid` | CSV → Mermaid xychart-beta | 同上，含坐标轴范围 |
| `read_tables` | 读取论文表格（Markdown） | pdfplumber 懒抽取，可按页过滤 |

Agent API：

- `GET /agent`：前端 Agent 工作台（Task Plan / 工具调用 / Guardrails / 流式答案 / 证据卡片）；
- `GET /api/agent/health`：论文数、10 个工具名、规划器模式、合成模型；
- `GET /api/agent/tools`：工具 JSON Schema（可直接用于 Function Calling）；
- `POST /api/agent/ask`：一次返回 plan/trace/终稿；
- `POST /api/agent/stream`：SSE 流式事件。

验证结果（2026-12-14）：`96` 项单测全绿；`/api/health`、`/`、`/paper`、`/agent`、`/api/papers` 均 200；`/api/agent/ask` 已用真实 20 篇语料和 DeepSeek Function Calling 跑通：模型自主调用 `search_corpus → list_papers → read_section`，最终回答带 `[E#]` 引用且 `guardrails.citation_valid=true`。本地浏览器已验证 `/agent` 的 Task Plan、4 次工具调用、流式答案、证据卡片、CSV→TikZ 代码块与 Guardrails 阻断。

### 2.3 D2：Function Calling 与图谱/Future Work

- `OpenAICompatProvider.generate` 增加 tools/tool_choice 与 tool_calls 解析；
- 新增 `FunctionCallingRuntime`：最多 3 轮、每轮最多 4 个工具调用，模型看到工具结果后可继续检索/读章节；云端不可用或模型不调用工具时自动回退规则规划；证据合成仍走 `EvidenceSynthesizer` 的 [E#] 校验；
- 新增 `app/graph/references.py` 与 `scripts/build_citation_graph.py`：从本地 PDF References 段抽取语料内引用边，66 条边、19 节点；`data/papers/citation_edges.json` 可随仓库提交；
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
- `read_tables` 工具（第 10 个工具）支持按页读取表格；
- `/api/paper/{name}/meta` 返回 outline/tables_count/ocr_pages；上传 PDF 时启用表格抽取；
- 20 份语料解析缓存已刷新（chunk 数不变，仍 2670 块），补齐 outline；
- 官方替代件：15 页扫描件逐页 OCR 完成（**74 个 chunk、31,302 字符、ocr_pages=15**）；541 页长书 2406 块、约 20.3 s（标题树来自 181 条书签，无空白页 OCR）。
- 已知限制：CPU 上 RapidOCR 慢（单页约 40–90 s）；表格合并单元格/跨页结构会丢失；BERT 等无书签论文的标题树是启发式，需人工复核。

### 2.6 与省赛基线的边界

省赛 115 题评测数字（3 篇、63 页、328 块、本地 73.0% / 云端 89.6% / 门控 87.8%）**本轮未改动**：扩容只是增加国赛演示/图谱语料，没有替换原检索或判分实现。README 已注明这是省赛评测基线，避免把新增 20 篇混进旧数字。

## 3. 当前缺口（D5 起继续）

- 公式 LaTeX 抽取/KaTeX 渲染与参考文献结构尚未接入（D5/D6）；OCR/表格/标题树已有基础实现；
- Dense 混合检索 + RRF 尚未接入（M4）；
- 引用图目前是 References 的确定性规则抽取（66 边），尚无引用含金量、跨页引用上下文与 Future Work 去重（D6/D7）；
- CSV→Matplotlib + Caption、arXiv 追踪/推荐、论文框架生成、学术翻译尚未实现（D8/D10）；
- 中英联动、标题树与图谱可视化尚未实现（D6/D9）；
- 最终提交表单已确认：作品网盘链接、作品介绍在线链接（7 项要求）、B 站/抖音公开视频链接；提交前不得漏项（D11/D12）。

## 4. 复现命令

```bash
python scripts/fetch_papers.py
python scripts/build_paper_index.py --workers 4
python scripts/audit_corpus.py --require-zh
python scripts/build_citation_graph.py
python scripts/fetch_official_fixtures.py   # 可选：准备 OCR/长文档替代件
python -m unittest discover -s tests -t .   # 96 项
```

API 冒烟可在本地启动后执行：

```bash
curl http://127.0.0.1:8000/api/agent/health
curl -X POST http://127.0.0.1:8000/api/agent/ask \
  -H "Content-Type: application/json" \
  -d "{\"question\":\"RAG 论文用了多少篇 Wikipedia 文档？\"}"
```
