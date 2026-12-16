# 官方测试集测试件与替代件（D12）

2026-12-14 在报名群/官网没有找到组委会 `pdf/` 原目录，先用可复现替代件；D12（2026-12-16）
补到 541 页长书的 udlbook 官方 release 原版（`UnderstandingDeepLearning_02_09_26_C.pdf`）。
所有 PDF 都不进 git，仅保存在本地供 D3/D4/D12 的 OCR、长文档与版本差异测试。

```bash
python scripts/fetch_official_fixtures.py
```

| 测试角色 | 本地文件 | 来源 | 说明 |
| --- | --- | --- | --- |
| 版本对 | `data/papers/attention_1706.03762v1.pdf`、`...v7.pdf` | arXiv | 由 `fetch_papers.py` 下载，20 篇语料的一部分 |
| 扫描件替代 | `1706.03762v1_img_surrogate.pdf` | 由 v1 逐页 150 dpi 栅格化生成 | **没有任何文本层**，15 页；OCR 验证：74 个 chunk / 31,302 字符（CPU 约 1040 s） |
| 541 页长书 **原版** | `UnderstandingDeepLearning_02_09_26_C.pdf` | udlbook 官方 release v5.0.3（2026-02-09 版） | 541 页、原生文本层；D12 解析 2410 块 / 181 大纲项，约 22 s |
| 541 页长书旧替代 | `UnderstandingDeepLearning_02_15_24_C.pdf` | 2024-02-15 旧版，留作对照 | 541 页；D4 旧记录 2406 块 / 20.3 s |

> 注意：v1/v7 来自 arXiv 原版，541 页长书已取得 udlbook 官方 release 的原版；`1706.03762v1_img.pdf` 的组织方原文件仍未公开，本目录的 `1706.03762v1_img_surrogate.pdf` 是由 v1 逐页栅格化的无文本层替代件（15 页）。“官方 img 原文件未取得”这个边界要如实记录。

版权归原作者；书籍仅用于本地评测，不随仓库分发。
