# 演示语料说明

本目录存放论文精读/跨论文检索/引用图谱的国赛演示语料。**PDF、解析缓存与中文译文都不进 git**：
论文按 arXiv non-exclusive license 获取，作者只授权 arXiv 分发，未授权第三方再分发。
仓库只提交清单与下载脚本，任何人一条命令即可还原 20 份 PDF。

```bash
python scripts/fetch_papers.py              # 下载 20 份 PDF
python scripts/build_paper_index.py --workers 4  # 解析 + 并发生成中文译文索引
python scripts/build_paper_structure.py     # D5：把 References 结构化进解析缓存（不改 chunk）
python scripts/audit_corpus.py --require-zh # 核对 20 篇 + 中文索引覆盖率
python scripts/build_citation_graph.py      # D5：按结构化 References 抽 71 条语料内引用边
python scripts/build_embedding_cache.py     # D5：预建 Dense embedding 缓存（首次需模型）
```

## 语料清单

完整元数据（标题、作者、年份、分组、选择理由）见 [`corpus.json`](corpus.json)；共 **20 份 PDF / 19 篇独立工作 / 518 页 / 2670 块**。

| 分组 | 文件 | arXiv | 选择理由 |
| --- | --- | --- | --- |
| 检索 | `rag_2005.11401.pdf` | [2005.11401](https://arxiv.org/abs/2005.11401) | 本系统技术路线来源；21M 文档索引等可核对数字 |
| 检索 | `dpr_2004.04906.pdf` | [2004.04906](https://arxiv.org/abs/2004.04906) | Dense/Sparse 混合检索的对照基线 |
| 检索 | `realm_2002.08909.pdf` | [2002.08909](https://arxiv.org/abs/2002.08909) | 检索器与预训练联合建模 |
| 检索 | `fid_2007.01282.pdf` | [2007.01282](https://arxiv.org/abs/2007.01282) | 多段落融合，对应多文关联推理 |
| 检索 | `selfrag_2310.11511.pdf` | [2310.11511](https://arxiv.org/abs/2310.11511) | 自反思检索，为证据门控提供参照 |
| 检索 | `rag_survey_2312.10997.pdf` | [2312.10997](https://arxiv.org/abs/2312.10997) | RAG 综述，用于术语统一与 Future Work 去重 |
| 基础模型 | `attention_1706.03762v1.pdf` | [1706.03762v1](https://arxiv.org/abs/1706.03762v1) | 官方版本对旧版，用于语义去重/版本差异 |
| 基础模型 | `attention_1706.03762v7.pdf` | [1706.03762v7](https://arxiv.org/abs/1706.03762v7) | 官方版本对最新版 |
| 基础模型 | `bert_1810.04805.pdf` | [1810.04805](https://arxiv.org/abs/1810.04805) | 与 Transformer Encoder 的承袭/抛弃关系 |
| 基础模型 | `gpt3_2005.14165.pdf` | [2005.14165](https://arxiv.org/abs/2005.14165) | 参数量/Context Window/few-shot 基准 |
| 基础模型 | `t5_1910.10683.pdf` | [1910.10683](https://arxiv.org/abs/1910.10683) | 统一 text-to-text 框架 |
| 基础模型 | `roberta_1907.11692.pdf` | [1907.11692](https://arxiv.org/abs/1907.11692) | BERT 优化与消融，训练细节密集 |
| 基础模型 | `electra_2003.10555.pdf` | [2003.10555](https://arxiv.org/abs/2003.10555) | 预训练目标创新 |
| 基础模型 | `llama_2302.13971.pdf` | [2302.13971](https://arxiv.org/abs/2302.13971) | 开放模型路线，与 GPT-3 对照 |
| 基础模型 | `flashattention_2205.14135.pdf` | [2205.14135](https://arxiv.org/abs/2205.14135) | IO 感知注意力，关联长上下文/内存优化 |
| 长上下文 | `longformer_2004.05150.pdf` | [2004.05150](https://arxiv.org/abs/2004.05150) | 长文档注意力机制 |
| 长上下文 | `lost_in_middle_2307.03172.pdf` | [2307.03172](https://arxiv.org/abs/2307.03172) | 长上下文 ≠ 读得准，检索+锚点的动机 |
| 参数高效 | `lora_2106.09685.pdf` | [2106.09685](https://arxiv.org/abs/2106.09685) | 表格密集，适合数字定位类问题 |
| 推理/Agent | `react_2210.03629.pdf` | [2210.03629](https://arxiv.org/abs/2210.03629) | Planner→工具调用→观察的经典范式 |
| 推理/Agent | `cot_2201.11903.pdf` | [2201.11903](https://arxiv.org/abs/2201.11903) | 思维链，用于 Prompt 设计对照 |

`1706.03762v1` 与 `v7` 在检索时按两个文件保留，在引用图谱中按 `base_arxiv=1706.03762` 合并成一个工作节点；两者的语义去重与版本差异对比在 M1/M5 继续完善。

## 生成物（均可重建）

| 文件 | 内容 |
| --- | --- |
| `*.chunks.json` | 解析缓存：chunk 页码/bbox/行级坐标，以及 D5 的 `references` 结构化参考文献（20 篇共 1403 条） |
| `*.zh.json` | 逐块中文译文（建库期一次性生成，运行期零调用） |
| `citation_edges.json` | 20 篇语料内的引用边（D5 按结构化 References 抽取 71 条；体积小，可随仓库提交） |
| `.cache/embeddings/*.npz` | Dense 检索的 chunk 向量缓存（按文本 SHA1 去重；不进 git，可重建） |

## 版权

20 份论文版权归原作者所有，依据 arXiv non-exclusive license 从 arXiv 获取，仅用于本作品的非商业演示与评测。若权利人要求，删除对应文件即可，系统会自动在论文列表里隐藏该篇。官方测试集文件（`1706.03762v1_img.pdf`、`UnderstandingDeepLearning_02_09_26_C.pdf` 等）不随仓库分发。
