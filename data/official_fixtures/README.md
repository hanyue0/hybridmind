# 官方测试集替代件

2026-12-14 在报名群/官网没有找到组委会 `pdf/` 原目录，改用可复现的替代件。
所有 PDF 都不进 git，仅保存在本地供 D3/D4 的 OCR、长文档与版本差异测试。

```bash
python scripts/fetch_official_fixtures.py
```

| 测试角色 | 本地文件 | 来源 | 说明 |
| --- | --- | --- | --- |
| 版本对 | `data/papers/attention_1706.03762v1.pdf`、`...v7.pdf` | arXiv | 由 `fetch_papers.py` 下载，20 篇语料的一部分 |
| 扫描件替代 | `1706.03762v1_img_surrogate.pdf` | 由 v1 逐页 150 dpi 栅格化生成 | **没有任何文本层**，15 页；OCR 验证：74 个 chunk / 31,302 字符（CPU 约 1040 s） |
| 541 页长书替代 | `UnderstandingDeepLearning_02_15_24_C.pdf` | 公开镜像 `Thanmay47/Deep-Learning-textbook`（原书 `udlbook/udlbook`）的 2024-02-15 版 | 541 页、原生文本层；解析 2406 块、约 20.3 s；官方 `_02_09_26_C.pdf` 原文件未找到 |

> 注意：这两个是「替代件」，不是组委会原文件。官方文件到手后直接放入本目录并使用官方文件名即可；本系统不依赖文件名匹配。

版权归原作者；书籍仅用于本地评测，不随仓库分发。
