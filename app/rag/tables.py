"""表格抽取：pdfplumber 找线框表格，输出结构化行 + Markdown。

只在需要时调用（上传、解析缓存重建、表格工具），不影响普通问答的
chunk 切分，避免为省赛 115 题基线引入额外变动。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Sequence


def _cell(value: object) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return " ".join(text.split())


def table_to_markdown(rows: Sequence[Sequence[object]]) -> str:
    clean = [[_cell(cell) for cell in row] for row in rows]
    clean = [row for row in clean if any(row)]
    if not clean:
        return ""
    width = max(len(row) for row in clean)
    normalized = [row + [""] * (width - len(row)) for row in clean]
    header, *body = normalized
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(lines)


def extract_tables(path: str | Path, pages: Optional[Sequence[int]] = None, max_tables: int = 80) -> List[dict]:
    """返回 [{"page","bbox","rows","markdown"}]；无 pdfplumber 时返回空。"""
    try:
        import pdfplumber
    except Exception:
        return []
    wanted = set(int(p) for p in pages) if pages else None
    tables: List[dict] = []
    try:
        with pdfplumber.open(str(path)) as pdf:
            for index, page in enumerate(pdf.pages, start=1):
                if wanted and index not in wanted:
                    continue
                for found in page.find_tables():
                    rows = found.extract()
                    markdown = table_to_markdown(rows)
                    if not markdown:
                        continue
                    tables.append(
                        {
                            "page": index,
                            "bbox": [round(float(v), 2) for v in found.bbox],
                            "rows": [[_cell(cell) for cell in row] for row in rows],
                            "markdown": markdown,
                        }
                    )
                    if len(tables) >= max_tables:
                        return tables
    except Exception:
        return tables
    return tables
