# HybridMind · AI4S 科研文献智能体

> 2026 第九届传智杯 · AI 大模型创新应用挑战赛（个人赛 · B 组）参赛作品
> 参赛者：张云迪（商洛学院）

**一句话**：HybridMind 把 20 篇论文变成一条可验证的科研工作流——本地先答、证据校验决定是否升级云端；每条结论可回指原文，每个综述观点带 `[E#]` 来源；D10 把论文框架、学术翻译与 CSV→Matplotlib 图注也接进同一工作台。

> **国赛版（2026-12-15，D1–D11 文档定稿，代码 D1–D10）**：语料 **20 份 PDF / 19 篇独立工作 / 518 页 / 2670 块**；Agent 已有 DeepSeek Function Calling 多轮工具循环、**22 个工具**、本地引用图、Guardrails、`/agent` 工作台；M3 已接入 RapidOCR 扫描件、pdfplumber 表格、PDF 书签/字号标题树、1403 条结构化 References；M4 已接入轻量 ONNX Dense + RRF 混合检索；D6 为 71 条引用边补上**被引上下文、引用含金量、应付式引用标记**，并新增 **Future Work 语义聚类与时间线过滤**、`/graph` 图谱页；D7 新增 **arXiv 自动检索、论文推荐、Future Work 最新进展与下钻下载**、`/tracking` 页面；D8 新增 **基于引用图谱的自动综述生成**（6 节 / 10 条 [E#] 来源，可用 DeepSeek 生成 AI 综述稿）、`/survey` 页面与 `scripts/check_delivery.py` 交付前检查；D9 新增 **科研首页、标题树侧栏、双语对照与划词翻译、正文引用↔References 双向跳转**；D10 新增 **论文框架、学术翻译与 CSV→Matplotlib + Figure Caption 工作台**（`/writing`）。详见 [`docs/PlanR_进展.md`](docs/PlanR_进展.md)。
> **D12 更新（2026-12-16）**：公式候选抽取 + 离线 KaTeX、arXiv 关注列表/到期自动刷新、论文精读 LRU 缓存、20/32 并发压测 0 错误；**221** 项单元测试。
> **D13 更新（2026-12-17）**：**238** 项单元测试；上传入口 v1/v7 同源版本冲突提醒（差异摘要 + 保留两版/用新版替换/取消，内置原件不覆盖）；独立跨论文评测 17 题（local 64.7% / cloud 94.1% / gated 64.7%，门禁 false accept 已披露）；18 考察点三档自评（完整 7 / 部分 11 / 整项未实现 0）；技术文档与作品介绍紧凑重排为 **22 / 8 页**（v1.4）；公开视频 <https://www.bilibili.com/video/BV15AmRz2Ems/>。
> **国赛 Step 3 已提交（2026-12-17 21:57，Asia/Shanghai）**：官方提交平台显示“已提交 1/1”，状态为已提交/已缴费；三项分别提交了已上传的百度网盘作品包、公开 GitHub 作品介绍文档、B 站公开视频。回执截图、状态页文本与 HTML 存档在 `国赛/提交回执/`，本仓库未写虚构回执编号。平台允许截止前覆盖、以最后一次为准；当前未再修改。
> 下方「实测结果」是 **3 篇 / 115 题**同一判分口径下的最新重跑结果；D5 检索改为混合检索后三组策略均已重跑（见 [`docs/PlanR_进展.md`](docs/PlanR_进展.md) 第 2.7 节）。
> 最终提交表单三字段与打包检查见 [`docs/国赛提交清单.md`](docs/国赛提交清单.md)。

## 参赛信息

| 项目 | 内容 |
| --- | --- |
| 赛事 | 2026 第九届传智杯 · AI 大模型创新应用挑战赛 |
| 组别 | 个人赛 · B 组（普通本科） |
| 参赛者 | 张云迪 |
| 所在院校 | 商洛学院 |
| 作品 | HybridMind：AI4S 科研文献智能体（在本人省赛作品基础上扩展） |
| 代码仓库 | <https://github.com/hanyue0/hybridmind> |

## 交付物

| 交付物 | 位置 | 说明 |
| --- | --- | --- |
| 在线演示 | <https://hanyue0-hybridmind.ms.show> | **2026-12-17 22:46 验证已上线 D13**（ModelScope `master@1eedcde`）：8 个页面 200、22 工具、20 篇语料、19/71 图谱、6 节/10 条来源综述、15 条公式；`/paper` 含 `version-modal` 且加载 `paper.js?v=9`。原 D12 地址不变。 |
| 技术文档 | [`docs/HybridMind_技术文档.pdf`](docs/HybridMind_技术文档.pdf) | D11 重写、D12 增补公式/关注列表/并发验证，D13 增补三档自评/上传去重/跨论文评测并紧凑重排（v1.4），22 页（≤30 页）；含 AI 选型、集成、Prompt 调优、创新点与 18 项自检 |
| 作品介绍 | [`docs/HybridMind_作品介绍.pdf`](docs/HybridMind_作品介绍.pdf) / [`docs/国赛作品介绍.md`](docs/国赛作品介绍.md) | 重写并紧凑重排，8 页；覆盖表单 7 项要求，Markdown 可作在线链接源 |
| 演示视频 | `国赛/视频/HybridMind_国赛演示视频_最终版.mp4`（交付工作区，不入 Git）；公开视频 <https://www.bilibili.com/video/BV15AmRz2Ems/> | **最终版已生成：5:38.38、1920×1080、25 fps、H.264 + AAC、约 27.2 MiB**；用户录制的 9 段配音已合入，102 条字幕已烧录，音频与字幕同名源文件在 `国赛/视频/`；旧 5:04 省赛视频留档于 `docs/HybridMind_演示视频_最终版.mp4` |
| 评测复现 | `scripts/check_delivery.py` / [`docs/PlanR_进展.md`](docs/PlanR_进展.md) | 最新 `--final --run-tests --report`：**PASS=67 / WARN=1 / FAIL=0 / PENDING=0**；唯一 WARN 是官方 img 原文件未公开（同版替代件） |
| 代码仓库 | 本仓库 | **238** 项单元测试（旧 22 + 论文 26 + D1 14 + D2 9 + D3 18 + D4 7 + D5 11 + D6 22 + D7 14 + D8 10 + D9 13 + D10 21 + D12 34 + D13 17） |

## 界面预览

| 科研首页 | 论文精读 |
| --- | --- |
| ![科研首页](docs/figures/ui_home.png) | ![论文精读](docs/figures/ui_paper_reading.png) |
| **引用图谱** | **自动综述** |
| ![引用图谱](docs/figures/ui_graph.png) | ![自动综述](docs/figures/ui_survey.png) |

**写作与图表工作台**（CSV→Matplotlib + Figure Caption）：

![写作工作台](docs/figures/ui_writing.png)

> 截图来自 D10/D11 本地运行；技术文档与作品介绍使用同一批图片。

## 实测结果

**D5 重跑（hybrid 检索、`--router rule`）**：3 篇公开论文（63 页、328 个片段）、115 道中文题（44 数字定位 / 57 事实抽取 / 14 不可答），同一判分口径下：

| 策略 | 准确率 | 证据召回 | 引用有效 | 误拒率 | 云端占比 | 千次成本 | 平均延迟 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 全本地 1.5B | 71.3% | 69.3% | 100% | 14.9% | 0% | ¥0.00 | 13.94 s |
| 全云端 DeepSeek | **89.6%** | 93.1% | 100% | 6.9% | 100% | ¥1.65 | 0.73 s |
| **证据门控路由** | 85.2% | 89.1% | 100% | **1.0%** | **28.7%** | **¥0.43** | 7.17 s |

**准确率比全云端低 4.3 个百分点（5 道题；可答题 95% CI [−11.9, +1.0] 覆盖 0），云端调用少 71%，成本降 74%，误拒率 1.0%，锚定率最高（87.8%）。**

D5 检索从 BM25 换成 hybrid 后：chunk hit@5 0.941→0.950、page hit@5 96.0%→98.0%，云端准确率不变、证据召回 91.1%→93.1%；本地/门控端到端准确率受小样本与生成随机性影响，较旧基线差 2–3 道题。完整消融与复现命令见 [`docs/PlanR_进展.md`](docs/PlanR_进展.md) 第 2.7 节；若要复现 D4 的 BM25 冻结基线，设置 `RETRIEVAL_MODE=bm25`（或评测加 `--retrieval-mode bm25`）。

**D6（引用含金量 / 被引上下文 / Future Work 语义去重）**：D6 没有改 chunk、检索或判分口径，因此上面 115 题三组数字继续有效。新增的图谱与 Future Work 结果：

- 71 条引用边中 **67 条**在正文里定位到了引用句，共 **167 个上下文**；**9 条**被判为应付式引用（4 条只在参考文献列表出现，5 条只在引言/相关工作被顺带提一句）。含金量标签：实质引用 38 条、背景引用 29 条、仅参考文献 4 条，平均 67.2 分；PageRank 前五仍为 Attention / BERT / RoBERTa / T5 / RAG。
- Future Work：从 19 篇独立工作抽到 **38 条候选**，语义聚类（阈值 0.72）得到 **34 组**，合并了 4 组同义方向（LoRA 内部 2 条、Lost-in-the-Middle↔ReAct 的解码方向、RAG↔RAG Survey 的未来方向、RoBERTa↔T5 的多任务微调方向）。与更晚论文比对的「已解决」阈值为 0.62，当前 20 篇语料中 **0 组**达到高置信度；每组都保留最近后续论文与相似度（最高 0.549，GPT-3↔LoRA），不会把「低置信度相似」硬说成已解决。
- 新页面 `/graph` 可视化 19 节点 / 71 边，支持节点/边点击、含金量滑杆、隐藏应付式引用、PageRank/度中心性/介数排行榜，以及 Future Work 时间线面板。Agent 新增 `citation_context`、`graph_rank` 两个工具，共 14 个。

**D7（arXiv 自动检索 / 推荐 / 最新进展 / 下钻下载）**：同样没有改 chunk、检索与判分，115 题数字继续有效。本轮新增：

- `app/tools/arxiv.py`：arXiv Atom API 检索（无需 API Key，约 3 秒限速）、按论文标题+摘要的 IDF 检索词与向量重排推荐、PDF 下载与解析入上传库。
- `scripts/build_arxiv_tracking.py` 生成 `data/papers/arxiv_tracking.json`：**19 篇独立工作各 3 条推荐（57 条）**；**34 组 Future Work 各取 2024 年后候选**，按「源论文短主题短语 + 方向词 + 具体词命中 + arXiv 类别白名单」过滤后保留 **85 条**；F1/F2/F28 没有达到门槛的候选，因此如实留空。
- 检索词：用户查询用轻量分词 + 同义扩展（RAG→retrieval-augmented/generation，LoRA→low-rank/adaptation，joint→jointly/end-to-end 等），默认 AND 精确检索、空结果自动退回 OR。实测「RAG joint training」能命中 2025 年 *Improving End-to-End Training of Retrieval-Augmented Generation Models via Joint Stochastic Approximation*。
- Agent 新增 4 个工具：`arxiv_search`、`recommend_papers`、`download_arxiv`、`arxiv_status`（D7 结束时共 18 个，D8 起 19 个）；`future_work` 工具会给每组 Future Work 附加 `external_latest`（只作候选，不宣称已解决）。
- 新页面 `/tracking`：实时检索、按论文推荐、Future Work 最新进展、下载并解析（进入上传库，不修改 20 篇 manifest）。API：`/api/arxiv/search`、`/api/arxiv/recommend`、`/api/arxiv/future`、`/api/arxiv/status`、`/api/arxiv/download`。
- 下载实测：`2607.11940` 下载并解析为 15 页 / 86 块，出现在上传库；测试后已清理该演示文件。

**D8（引用图谱驱动的自动综述）**：同样没有改 chunk、检索与判分，115 题数字继续有效。本轮新增：

- `app/tools/survey.py`：把 D6 的引用图谱/含金量/被引上下文、D7 的 Future Work 语义聚类与 arXiv 缓存汇总成 6 节综述（语料概览、核心论文、主题社区、开放方向、外部最新进展、范围与局限），共 10 条 `[E#]` 来源；外部候选只标为「最新进展候选」。
- 引用图分社区：19 节点图得到 3 个主题社区（T1 基础模型/长上下文/高效适配 10 篇、T2 检索增强生成 6 篇、T3 推理与工具使用 3 篇）；社区名由语料 `group` 标签启发式命名，明确标注非人工标注。
- 综述事实：34 组 Future Work 中 0 组达到 0.62 的自动解决阈值；F1/F2/F28 仍没有达到门槛的 2024+ 候选；外部候选仅作最新进展，不进入 `resolved_by`。
- Agent 新增 `survey` 工具（共 **19 个**），规则规划器新增 `survey` 意图；证据合成支持综述来源，AI 综述稿会把重排后的 `[E#]` 映射回综述来源卡片。
- 新页面 `/survey`：结构化综述正文、右侧 10 条来源卡片、`复制 Markdown`、`AI 综述稿`（调用云端模型并做引用校验）。API：`GET /api/survey`、`POST /api/survey/ai`。
- 交付前检查：`scripts/check_delivery.py` 核对语料/图谱/缓存数字、238 项测试、22 个工具、文档同步与密钥/仓库合规，并生成 `国赛/11_交付前检查报告.md`。
- 真实浏览器验证：`/survey` 加载正常；点击 `AI 综述稿` 后用 DeepSeek 生成成功，Guardrails `citation_valid=true`，AI 引用可映射回右侧来源卡片。

**D9（版式阅读与科研入口）**：不改 chunk、检索与判分，115 题数字继续有效。本轮新增：

- 根路径 `/` 改为科研产品首页，展示 20 篇语料、19 个工具（D10 起 22 个）、引用图谱与六大模块入口；旧算术路由实验移到 `/legacy`。首页统计从 `/api/survey` 与 `/api/agent/health` 读取，失败时保留静态兜底。
- `/paper` 三栏布局新增**阅读导航**：标题树优先用 PDF 书签，书签过少时回退到 chunk 章节；点击标题切换页图或定位双语段落。
- 新增 `GET /api/paper/{name}/reading`：返回全部 chunk 的英文/中文、标题树、结构化 References，以及带 UTF-16 字符偏移的引用标记（数字编号、数字范围/列表、字符标签、作者-年份）。
- **引用↔References 双向跳转**：双语正文中的 `[8]`/`[1, 2]`/`[DCLT18]` 可点开 References 并高亮；References 卡片的「定位」可跳回对应 chunk 与引用标记。
- **中英对照与划词翻译**：双语视图共享滚动容器；选中英文或中文后出现“翻译所选”，调用 `POST /api/translate`（云端可用时优先云端，否则本地 Ollama；进程内缓存）并做输出清理。
- 新增 `common.js` 全局错误边界；Agent 答案渲染支持标题与列表，补充 survey/read_outline/read_references 等工具摘要；各科研页面 logo 均可回首页。
- 验证：D9 新增 13 项测试，合计 **166 项全绿**；浏览器验证标题树、双语切换、References 定位、划词翻译弹窗与科研首页。

**D10（CSV→Matplotlib + Caption / 论文框架 / 学术翻译）**：同样不改 chunk、检索与判分，115 题数字继续有效。本轮新增：

- **CSV→Matplotlib + Figure Caption**：`app/tools/data_viz.py` 新增 `csv_to_matplotlib`；图注只陈述可由 CSV 复算的事实（行数、最高/最低、首尾变化），支持中英文图注与图注编号。脚本直接嵌入解析后的 labels/values，不放 `eval`；服务端用 Agg 渲染 PNG，供 `/api/visualize/csv` 与 `/writing` 预览下载。
- **论文框架生成**：新增 `app/tools/writing.py` 与 `paper_framework` 工具；从本地 20 篇语料检索，做查询词/参考文献列表二次过滤，按引言、相关工作、方法、实验、讨论、结论组织写作要点、原文证据与“待补充”项；参考文献候选只列本地真实论文，不补造条目。`POST /api/writing/outline` 返回结构、Markdown 与来源。
- **学术翻译**：`app/rag/translate.py` 新增学术翻译 prompt 与输出清理，保留段落、Markdown、公式、数字和引用标记；`academic_translate` 工具与 `POST /api/writing/translate` 支持 en-zh / zh-en（最多 6000 字符，云端优先、本地兜底）。
- **`/writing` 工作台**：三个页签分别承载论文框架、学术翻译与 CSV→图表；论文框架展示来源卡片/待补充项/可复制 Markdown，图表页展示 PNG、图注与可复制代码。首页与各科研页面已加入口；Agent 规则规划器可路由 visualization / writing / translation，`/agent` 新增 Matplotlib、论文框架与学术翻译示例。
- 验证：D10 新增 21 项测试，合计 **187 项全绿**；`compileall`、`node --check writing.js` 通过；浏览器验证 `/writing` 三个页签、真实论文框架、真实云端学术翻译与 PNG 预览；矩阵工具数 **22 个**。D10 未改 chunk / 检索 / 判分 / 115 题链路。

**D12（公式 KaTeX / arXiv 关注列表 / 并发缓存 / 官方测试件）**：不改 chunk、检索、判分与 115 题数字。本轮新增：

- **公式候选 + 离线 KaTeX**：`app/rag/formulas.py` 从 chunk 文本确定性抽取公式候选（Attention 论文 15 条，主公式 `Attention(Q,K,V)=softmax(QK^T/√d_k)`），归一化为 LaTeX；`/paper` 的「公式」页签用 vendored KaTeX 0.16.47 排版并显示页码/S#/章节；`GET /api/paper/{name}/formulas` 与 `reading.formulas` 同源。
- **arXiv 关注列表 + 到期刷新**：`app/tracking/watchlist.py`、`/api/arxiv/watchlist*`、`/tracking` 顶部关注列表；支持添加/删除/到期判定/手动刷新/后台调度（`WATCHLIST_AUTO_REFRESH=1`）或 `scripts/refresh_watchlist.py --due-only` 定时运行。默认 2 个关注主题与 12 条缓存候选。
- **并发与内存**：`/api/paper/{name}/reading` 增加按文件签名失效的 32 项 LRU 缓存；预热后 20 并发 80/80（p95 359.72 ms）、32 并发 80/80（p95 697.51 ms）、全生命周期 Working Set 峰值 178.8 MiB，详见 [`docs/性能验证_D12.md`](docs/性能验证_D12.md)。
- **官方测试件**：取得 udlbook 官方 release v5.0.3 的 541 页 `UnderstandingDeepLearning_02_09_26_C.pdf`（2410 块/181 大纲项/22 s）与 arXiv v1/v7 原版；官方 `1706.03762v1_img.pdf` 原文件未公开，仍以 150dpi 无文本层替代件验证 OCR，详见 [`docs/官方测试件_D12.md`](docs/官方测试件_D12.md)。

**D13（同源版本去重 / 独立跨论文评测 / 三档自评）**：同样不改 chunk、检索、判分与既有 115 题结果。本轮新增：

- **上传入口版本去重**：在 `/paper` 上传 v1/v7 等同一工作的不同版本时，先弹出版本冲突对话框，展示已有版本、摘要相似度/句子增删/章节差异与保留建议；用户选「保留两版」「用新版替换」或「取消上传」，未选择前不写论文库。内置语料原件受保护、不静默覆盖，所有写入用唯一名称；API 与前端在 `app/upload_versions.py`、`app/web/main.py`、`app/web/static/paper.js`，见 [`docs/上传版本去重_D13.md`](docs/上传版本去重_D13.md)。
- **独立跨论文评测**：新增 `data/eval_cross.jsonl`（10 道跨论文对比 + 7 道单篇事实，覆盖 15 个论文条目），`app/eval/run_eval_cross.py` 跑 local/cloud/gated 三组，结果单列在 [`docs/跨论文对比评测_D13.md`](docs/跨论文对比评测_D13.md)。检索 gold 组覆盖 17/17；准确率 local 64.7%、cloud 94.1%、gated 64.7%；**现有门禁在跨论文任务上 6 个错误全部 false accept**，如实披露、不改变原 115 题 85.2% 口径。
- **考察点三档自评**：18 项均有入口或证据，自评为完整实现 7 / 部分实现 11 / 整项未实现 0；`scripts/check_delivery.py` 的报告新增实现完整度列与未实现子项说明，见 [`docs/考察点三档自评.md`](docs/考察点三档自评.md)。
- **答辩准备包（P2-2）**：`国赛/答辩/` 已生成 3/5 分钟架构讲解稿、现场演示路径与故障兜底、预问预答 30 题、Prompt 审计与 AI 协同四件文档。
- 本轮回测：新增 `tests/test_upload_versions.py`（12）与 `tests/test_cross_eval.py`（5），全量 **238 项通过**；`node --check paper.js`、`py_compile` 通过。

配套图：[`fig_paper_strategies.png`](docs/figures/fig_paper_strategies.png)、[`fig_paper_gate.png`](docs/figures/fig_paper_gate.png)、[`fig_paper_cost.png`](docs/figures/fig_paper_cost.png)。

### 一个重要否定结果

把上一版「预测本地会不会答错」的学习型路由原样搬到论文场景（BM25 检索特征下），5 折交叉验证 **AUC 只有 0.66**，阈值化后 89% 请求都要上云——路由等于失效。原因不是实现错误，而是错误形态变了：算术题里本地错在「多步推理保持不住」，与题目写法强相关；论文题里它错在「在上下文里挑错了那个数」，与题目写法无关。D5 改为混合检索后该消融未在新特征上重训，D11 技术文档将其列为已知局限。

因此本版把路由信号从**预测难度**换成**验证证据**：

```
本地先答 → 锚点对齐 → 一致性校验 → 站得住就保留，站不住才升级云端
```

门控的判别力（D5 本地模式、101 道可答题）：校验通过时本地答对率 **81.0%**，未通过时只有 **18.2%**（两组相差 62.8 个百分点）。

## 核心设计

```
PDF ──▶ ① 解析层  pymupdf 抽块，保留 页码 + 行级 bbox + 章节
          │
          ▼
      ② 检索层  BM25（英文词干 + 中文 bigram）+ 离线双语索引
                + Dense 英文语义（ONNX，384 维）→ RRF 融合 → top-5 + 4 维特征
          │
          ▼
      ③ 路由层  先本地作答 ──▶ 锚点校验 ──通过──▶ 返回（0 次云端调用）
          │                        │
          │                        └─不通过─▶ 云端重答 → 重新校验
          ▼
      ④ 锚点层  约束生成 + 确定性对齐（数字/术语/译文）→ 三条一致性校验
          │
          ▼
      ⑤ 界面    答案 + 可点击引用角标 + 页图高亮 + 路由决策与账本
```

三个刻意的设计选择：

1. **离线双语索引 + 混合检索**：中文问英文论文，BM25 词面重合度为 0。建库期一次性把每块译文写进 BM25 索引（省赛 3 篇 328 块约 ¥0.34；国赛 20 篇的 2670 块见 `docs/PlanR_进展.md`），运行期零额外调用；D5 再加入多语言 ONNX 句向量，直接匹配英文原文，两路用 RRF 融合。锚点仍回指英文原文。
2. **不靠模型守规矩**：实测本地 1.5B 经常不写 `[S编号]`。锚点层用数字、英文术语、译文重合度三类与语言无关的信号做兜底对齐，模型标不标出处都能产出可高亮的锚点。
3. **判分不请大模型当裁判**：数值题比数词、短答题比别名、拒答题看是否说「原文未提及」。换判分口径时用 `scripts/rescore_rag.py` 在已有结果上离线重判，不重跑模型。

## 快速开始

```bash
# 1. 依赖
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
ollama pull qwen2.5:1.5b

# 2. 云端（可选；不配则纯本地运行）
copy .env.example .env        # 填 CLOUD_API_KEY

# 3. 语料与索引（20 篇共 2670 块；从零全量重建约 ¥2.9，一次性）
python scripts/fetch_papers.py
python scripts/build_paper_index.py --workers 4
python scripts/build_paper_structure.py              # References 结构化进缓存（不改 chunk）
python scripts/audit_corpus.py --require-zh
python scripts/build_citation_graph.py              # 71 条引用边 + 被引上下文/含金量
python scripts/build_future_work.py                 # D6：Future Work 语义聚类与时间线缓存
python scripts/build_arxiv_tracking.py              # D7：arXiv 推荐与 Future Work 最新进展（需外网）
python scripts/build_embedding_cache.py             # 预建 Dense 向量缓存（首次需下载模型）
python scripts/fetch_official_fixtures.py            # 可选：OCR/541 页长书替代件

# 4. 启动
.venv\Scripts\python -m uvicorn app.web.main:app --port 8000
# 科研首页：http://127.0.0.1:8000/
# 论文精读：http://127.0.0.1:8000/paper
# Agent 工作台：http://127.0.0.1:8000/agent
# 引用图谱与 Future Work：http://127.0.0.1:8000/graph
# arXiv 检索/推荐/最新进展：http://127.0.0.1:8000/tracking
# 自动综述：http://127.0.0.1:8000/survey
# 写作与图表工作台：http://127.0.0.1:8000/writing
# 旧版算术路由实验（存档）：http://127.0.0.1:8000/legacy
# Agent API：GET /api/agent/health · POST /api/agent/ask · POST /api/agent/stream
# D6 API：GET /api/graph · GET /api/graph/rank · GET /api/citation/context · GET /api/future-work
# D7 API：GET /api/arxiv/search · GET /api/arxiv/recommend · GET /api/arxiv/future · GET /api/arxiv/status · POST /api/arxiv/download
# D8 API：GET /api/survey · POST /api/survey/ai
# D9 API：GET /api/paper/{name}/reading · POST /api/translate
# D10 API：POST /api/writing/outline · POST /api/writing/translate · POST /api/visualize/csv
```

没有独立显卡也能跑：本作品在 i5-13420H / 16 GB 单通道 / 无独显的笔记本上完成开发与全部评测，本地推理走 CPU（约 3–4 token/s）。

## 评测与复现

```bash
python -m app.eval.run_eval_rag --mode local --router rule    # 全本地
python -m app.eval.run_eval_rag --mode cloud --router rule    # 全云端
python -m app.eval.run_eval_rag --mode gated --router rule    # 证据门控（本作品）
# 对比旧 BM25 基线可加 --retrieval-mode bm25；默认 hybrid（BM25+双语索引+Dense+RRF）

python scripts/bench_retrieval.py    # BM25 / Dense / RRF 检索消融
python scripts/build_citation_graph.py   # 引用边 + 被引上下文/含金量
python scripts/build_future_work.py      # Future Work 语义聚类 + 时间线
python scripts/build_arxiv_tracking.py   # arXiv 推荐 + Future Work 最新进展（需外网）
python scripts/rescore_rag.py        # 换判分口径后离线重判
python scripts/make_figures_rag.py   # 三张图
python -m app.eval.run_eval_cross --eval-set cross --mode local   # 独立跨论文评测（另有 cloud / gated）
python -m unittest discover -s tests -t .   # 238 项测试
python scripts/check_delivery.py --final --run-tests --report   # 最终门禁；保留官方 img 的 1 条 WARN，勿加 --strict
```

旧的算术问答实验仍可复现：`python -m app.eval.run_eval --mode local|cloud|auto`，数据在 `data/eval_set.jsonl`。

## 目录结构

```
app/
  config.py              全部可调参数（阈值、价格表、后端选择）
  pipeline.py            编排：决策 → 推理 → 降级 → 记账
  corpus.py              20 篇语料清单的读取/校验/版本归并
  rag/
    parser.py            PDF → 片段（页码/行级 bbox/章节）+ OCR/标题树/表格
    references.py        References 结构化解析（编号/标签/悬挂缩进、arXiv id/URL）
    ocr.py               RapidOCR 扫描页识别（ONNX CPU）
    tables.py            pdfplumber 表格 → 结构化行 + Markdown
    retriever.py         BM25 + 中文 bigram + 离线双语索引 + Dense RRF 融合
    embedding.py         fastembed ONNX 多语言向量 + 按文本 SHA1 缓存
    prompt.py            受约束 prompt
    anchor.py            确定性对齐 + 三条一致性校验
    qa.py                端到端：检索 → 门控 → 生成 → 锚点（含流式版本）
    reading.py           D9：双语段落、标题树回退、正文引用↔References
    translate.py         D9 划词翻译 + D10 整段学术翻译（保留段落/公式/引用标记）
  agent/                 Function Calling、规则回退、Guardrails、证据合成、SSE 协议
  tools/                 注册表 + 语料/图谱/引用上下文/Future Work/版本/GitHub/CSV 图表/表格/arXiv/自动综述/写作工具
  graph/                 引用图、References 边抽取、被引上下文/含金量、PageRank/Centrality
  router/                特征、策略、学习型分类器（14/18 维）
  eval/                  判分口径、论文评测、证据指标
  web/                   FastAPI + 零依赖前端（home.html 科研首页 / paper.html / agent.html / graph.html / tracking.html / survey.html / writing.html 写作工作台 / index.html 存档）
scripts/
  fetch_papers.py        下载 20 份语料（PDF 不进 git，见 data/papers/README.md）
  build_paper_index.py   解析 + 并发逐块翻译，建离线双语索引
  audit_corpus.py        核对 20 篇的下载/解析/中文索引覆盖率
  build_citation_graph.py 从 References 抽边 + 被引上下文/含金量 + PageRank
  build_future_work.py  Future Work 语义聚类与时间线缓存
  build_arxiv_tracking.py arXiv 推荐 + Future Work 最新进展缓存（需外网）
  check_delivery.py      按比赛要求与 Plan R 做交付前检查（测试/数据/文档/合规）
  build_paper_structure.py 把结构化 References 补进已有解析缓存（不改 chunk）
  build_embedding_cache.py 预建 Dense 向量缓存（首次需下载模型）
  bench_retrieval.py     BM25 / Dense / RRF 检索消融
  fetch_official_fixtures.py 生成 OCR/541 页长书替代件（官方原件缺失时）
  gen_qa_draft.py        生成题目草案并逐字校验
  select_qa.py           筛选、去重、人工剔除
  rescore_rag.py         换判分口径后离线重判
  make_figures_rag.py    论文场景三张图
  record_demo_v2.py      CDP 录屏（演示视频的真实交互片段）
  make_voiceover.py      机器配音兜底（edge-tts）
  assemble_v2.py         按配音时长合成视频
tests/                   旧 22 项 + 论文 26 项 + D1 14 项 + D2 9 项 + D3 18 项 + D4 7 项 + D5 11 项 + D6 22 项 + D7 14 项 + D8 10 项 + D9 13 项 + D10 21 项
docs/                    技术文档、作品介绍、图、AI 协作记录、视频脚本、Plan R 进展
data/papers/             语料清单、PDF 与索引、citation_edges.json、future_work.json、arxiv_tracking.json（PDF/译文/缓存不进 git）
```

## 配置项

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LOCAL_MODEL` | `qwen2.5:1.5b` | 本地模型 |
| `CLOUD_MODEL` | `deepseek-chat` | 任何 OpenAI 兼容模型 |
| `ROUTER_MODE` | `rule` | `rule` / `learned`（论文场景用门控，不依赖它） |
| `AGENT_PLANNER` | `auto` | `auto`=云端可用时 Function Calling，否则规则回退；`function_calling` / `rule` 可强制 |
| `GITHUB_TOKEN` | 空 | 可选；`check_repo` 用 GitHub API，匿名限额 60 次/小时 |
| `THETA_LOCAL` | `0.45` | 规则路由阈值（论文场景另用模型内置阈值） |
| `ROUTER_MODEL_PATH_PAPER` | `data/router_model_paper.json` | 论文场景的 18 维模型 |
| `RETRIEVAL_MODE` | `hybrid` | `bm25` / `dense` / `hybrid`；Dense 不可用时自动回退 BM25 |
| `DENSE_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | fastembed 多语言 ONNX 模型（384 维，约 0.22 GB） |
| `RRF_K` / `RRF_BM25_WEIGHT` / `RRF_DENSE_WEIGHT` | `60` / `6.0` / `1.0` | RRF 融合参数；权重 6.0 来自 101 题检索消融 |
| `DENSE_VECTOR_CACHE` | `data/papers/.cache/embeddings` | 向量缓存目录（按文本 SHA1 去重） |
| `FUTURE_SIMILARITY_THRESHOLD` | `0.72` | Future Work 同方向合并阈值（距离 0.72 来自 38 条候选的成对相似度） |
| `FUTURE_RESOLVED_THRESHOLD` | `0.62` | 与更晚论文标题/摘要相似度超过该值时标记「疑似已解决」 |
| `ARXIV_YEAR_FROM` | `2024` | arXiv 推荐/追踪默认只取该年及以后，避免把早期同主题论文当「最新进展」 |

## 已知局限

- **考察点表述（2026-12-17 三档自评）**：官方 18 个考察点**均有可验证入口或证据**，但按实现完整度自评为 **完整实现 7 项 / 部分实现 11 项 / 整项未实现 0 项**；“已覆盖”不等于“全部完整实现”。逐项依据、边界和未实现子项见 [`docs/考察点三档自评.md`](docs/考察点三档自评.md) 与技术文档附录 A。
- 样本 115 题、3 篇论文，门控与全云端准确率差 4.3 个百分点（5 道题），可答题 95% CI [−11.9, +1.0] 仍覆盖 0；
- 表格跨行、跨页时分块会失效；混合检索下 101 道可答题的 page hit@5 为 98.0%（仍有 2 道未命中）；
- 数字可溯只能排除「凭空编造」，不能排除「抄错列」；表格结构仍需更强的结构化解析；
- 本地推理约 13.9 s/题（CPU），门控让最终上云的题也要先等这一次；通过率低于 30% 时应直接上云。
- 20 篇语料目前服务跨论文检索 / 图谱 / Future Work；省赛 115 题没有覆盖新增 17 份 PDF；D13 已补一个 **17 题小样本**的独立跨论文诊断集（10 对比 + 7 事实，覆盖 15 个论文条目），但题量很小、使用给定目标论文路由，不是完整评测集或通用准确率保证，详见 `docs/跨论文对比评测_D13.md`；
- Agent 已有 Function Calling 多轮工具循环、22 个工具、Guardrails、`/agent` 工作台、RapidOCR 扫描件、pdfplumber 表格、标题树与结构化 References；Dense+RRF 检索、引用含金量/被引上下文、Future Work 语义去重、arXiv 自动检索/推荐/下钻下载、引用图自动综述、双语阅读/引用双向跳转与 `/graph`、`/tracking`、`/survey` 已接入；D10 又接入 CSV→Matplotlib 图注、论文框架与整段学术翻译（`/writing`）；D12 已接入公式候选/离线 KaTeX、arXiv 关注列表/到期刷新与阅读缓存；
- D8 综述是基于本地引用图 + D6/D7 缓存的**结构化领域综述草稿**，不是系统综述：主题名称来自语料 group 标签启发式，引用边只覆盖语料内部；AI 综述稿还需要云端模型，且做了 [E#] 引用校验，但外部候选仍未做全文核验；
- D9 阅读数据为**块级**双语对齐，不是句级翻译对齐；引用标记是确定性匹配（数字/标签/作者-年份），跨 chunk、表格内和特殊排版可能漏检；无云端模型时划词翻译降级到本地 1.5B，质量与时延都不如云端；
- D10 论文框架是**确定性检索整理**而非 AI 写全文：章节归类依赖 PDF 章节名，跨论文主题可能只有部分章节有证据；框架会对 CSV/检索结果做保守二次过滤，不能替代系统综述或全文精读；来源摘录最长约 360 字符，图表/公式/表格结构可能被截断；
- D10 图表支持柱状/折线、单数值列，图注只陈述可复算统计（不含显著性或因果判断）；服务端用 Matplotlib Agg 渲染，缺中文字体时会显示方框；CSV 仅支持粘贴输入，不支持多系列/误差棒/上传文件；D12 已完成 `/reading` 的 20/32 并发与内存压测，向量/渲染/Agent 的并发不在本次范围；
- D10 学术翻译最多 6000 字符，保留段落/公式/引用标记但仍可能出现术语前后不一致，交付前需人工比对；没有云端模型时本地模型较慢；
- `/agent` 的 Markdown 渲染新增标题与列表，但仍不是完整 Markdown（表格、链接等有限）；
- arXiv 追踪保留 **2026-12-15 的缓存快照**（2024 年起、19 篇推荐 + 34 组 Future Work latest）；D12 的 2 个关注主题显示 12 条缓存候选，到期刷新/后台调度已接入，但本机首次实时刷新遇到 HTTP 429，外部结果仍需网络并如实记录错误；F1/F2/F28 三组没有通过「具体词命中 + 类别白名单」门槛，因此 latest 留空，这比硬凑弱相关论文更诚实；
- 引用含金量是确定性启发式：位置权重、正文提及次数、上下文长度与目标 PageRank 四项相加；「应付式引用」的判定规则写在 `app/graph/citation_context.py`，改阈值会影响标签分布，需同步重跑 `scripts/build_citation_graph.py`；
- 当前「自动排除已解决旧 idea」仍只依据 D6 的语料内 `resolved_by`；D7 的 arXiv 候选只作为 `external_latest` 展示（带相似度），不会仅凭标题/摘要相似度就判为已解决；`download_arxiv` 写入 `data/papers/uploads/`，不改 20 篇 manifest，默认 `with_ocr=False`，中文索引需在 `/paper` 再点「建中文索引」；
- Future Work 语义去重阈值 0.72、时间线「已解决」阈值 0.62 均在当前 20 篇语料上校准；当前 38 条候选里 0 组达到 0.62，最高相似度 0.549，因此时间线过滤目前更多是「防误判」而不是「大量剔除」。换语料或换 embedding 模型后需复核阈值；
- Dense 检索对 101 道可答题的 chunk 级 hit@5 为 0.762，低于双语 BM25 的 0.941；混合检索 RRF 把 chunk hit@5 提到 0.950、page hit@5 提到 98.0%，但 top-1 0.752 与 MRR 0.832 仍低于纯 BM25（0.782 / 0.852）。Dense 对语义/改述问题有帮助，但对本评测里大量数字定位题并非全能；
- References 解析与标题树都是确定性启发式：References 共 1403 条（编号/标签/悬挂缩进），个别 PDF 的断词、双栏或跨页排版仍需人工抽检；DPR/Longformer/Lost 等无书签论文的标题树仍较稀疏；
- RapidOCR 在无 GPU 的笔记本上很慢：15 页扫描件实测 1040 s（约 69 s/页），得到 74 个 chunk / 31,302 字符；表格抽取对跨页/合并单元格仍会丢失结构（D4 已如实记录，D10 未专门重做表格测试）；
- 官方 `1706.03762v1_img.pdf` 原文件仍未公开；D12 已取得 arXiv v1/v7 原版与 udlbook 官方 release v5.0.3 的 541 页 `UnderstandingDeepLearning_02_09_26_C.pdf`（2410 块），扫描件继续用同版 150dpi 无文本层替代件；官方测试件不混入 20 篇语料统计。
- D13 跨论文评测显示：local/gated 准确率 64.7%，cloud 94.1%；6 道 local 错题均通过现有证据门禁（false accept），说明该门禁是单篇锚点/数字一致性检查，不是跨论文语义正确性判定。门禁只升级了 2/17。

## 许可

仅用于本届传智杯参赛与评审。第三方组件（pymupdf、FastAPI、Qwen2.5、llama.cpp、NetworkX、fastembed、RapidOCR、pdfplumber、Matplotlib）遵循各自许可证；演示语料为 20 份 arXiv 论文（19 篇独立工作），版权归原作者，依据 arXiv non-exclusive license 获取，仅用于非商业演示。官方测试集文件不随仓库分发。
