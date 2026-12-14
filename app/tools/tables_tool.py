"""表格读取工具：把 pdfplumber 抽出的表格以 Markdown 返回给 Agent。"""

from __future__ import annotations

from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex, resolve_paper_name


def register_table_tools(registry: ToolRegistry, index: CorpusIndex) -> None:
    def read_tables(args: dict) -> dict:
        name = resolve_paper_name(index, str(args["paper"]))
        loaded = index.store.load(name)
        tables = list(loaded.tables or [])
        if not tables:
            try:
                path = index.store.resolve(name, ".pdf")
            except FileNotFoundError as exc:
                raise ToolError(f"找不到 PDF：{name}") from exc
            from ..rag.tables import extract_tables

            tables = extract_tables(path)
            loaded.tables = tables
        page = int(args.get("page") or 0)
        if page:
            tables = [table for table in tables if int(table.get("page") or 0) == page]
        limit = max(1, min(int(args.get("limit") or 5), 20))
        tables = tables[:limit]
        return {
            "paper": name,
            "count": len(tables),
            "tables": [
                {
                    "page": table.get("page"),
                    "bbox": table.get("bbox"),
                    "markdown": table.get("markdown", ""),
                }
                for table in tables
            ],
        }

    registry.register(
        ToolSpec(
            name="read_tables",
            description=(
                "读取论文中用 pdfplumber 抽取的表格（Markdown 形式）；"
                "可按页码过滤。公式/图表图片不在本工具范围内。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "page": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                required=["paper"],
            ),
            handler=read_tables,
            read_only=True,
        )
    )
