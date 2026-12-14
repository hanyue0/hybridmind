"""CSV → TikZ / Mermaid：学术图表的确定性脚本生成器。

不调用模型绘图，避免「模型临时编一个柱状图」导致数据不可复算：
- CSV 解析只接受真实数字，缺值/非数字直接报错；
- TikZ 使用 pgfplots 的 symbolic x 坐标，标签安全转义；
- Mermaid 使用 xychart-beta，支持 bar/line；
- 输出里同时带上 label/value 列名和图表类型，便于后续 Matplotlib/Caption（D10）。

原始 CSV 由 Agent 作为工具参数传入；D10 再补上传文件与图片渲染。
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Dict, List, Optional, Tuple

from .base import ToolError, ToolRegistry, ToolSpec, object_schema

_DATE = re.compile(r"^(?:19|20)\d{2}(?:[-/]\d{1,2}){0,2}$")


def _to_number(value: object) -> Optional[float]:
    text = str(value or "").strip().replace(",", "").replace("，", "")
    if not text:
        return None
    if text.endswith("%"):
        text = text[:-1]
    try:
        return float(text)
    except ValueError:
        return None


def parse_csv(
    csv_text: str,
    value_column: Optional[str] = None,
    label_column: Optional[str] = None,
    max_rows: int = 40,
) -> dict:
    if not (csv_text or "").strip():
        raise ToolError("CSV 为空")
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    fields = [str(name).strip() for name in (reader.fieldnames or []) if name]
    if len(fields) < 2:
        raise ToolError("CSV 至少需要两列（标签列 + 数值列），且第一行是表头")
    rows = []
    for raw in reader:
        normalized = {str(k).strip(): v for k, v in raw.items() if k}
        if any(str(value or "").strip() for value in normalized.values()):
            rows.append(normalized)
    if not rows:
        raise ToolError("CSV 没有数据行")
    if max_rows and len(rows) > max_rows:
        rows = rows[:max_rows]

    numeric_fields: List[str] = []
    for candidate in fields:
        values = [_to_number(row.get(candidate)) for row in rows]
        if any(v is not None for v in values) and all(v is not None for v in values):
            numeric_fields.append(candidate)

    if not label_column:
        non_numeric = [name for name in fields if name not in numeric_fields]
        label_column = non_numeric[0] if non_numeric else fields[0]
    if not value_column:
        candidates = [name for name in numeric_fields if name != label_column]
        if not candidates:
            raise ToolError("找不到数值列；请显式指定 value_column")
        preferred = [
            name for name in candidates
            if re.search(r"(score|acc|bleu|f1|em|loss|value|metric|rate|count)", name, re.I)
        ]
        value_column = preferred[0] if preferred else candidates[-1]
    if not value_column or value_column not in fields:
        raise ToolError("找不到数值列；请显式指定 value_column")
    if label_column not in fields or label_column == value_column:
        raise ToolError("label_column 必须存在且不能与 value_column 相同")

    labels: List[str] = []
    values: List[float] = []
    for index, row in enumerate(rows, start=2):
        value = _to_number(row.get(value_column))
        if value is None:
            raise ToolError(f"第 {index} 行 {value_column} 不是数字")
        labels.append(str(row.get(label_column) or "").strip() or f"R{index - 1}")
        values.append(value)
    return {
        "columns": fields,
        "label_column": label_column,
        "value_column": value_column,
        "labels": labels,
        "values": values,
        "rows": len(rows),
    }


def infer_chart_type(labels: List[str], requested: str = "auto") -> str:
    if requested in ("bar", "line"):
        return requested
    numeric = []
    for label in labels:
        try:
            float(label.replace(",", ""))
            numeric.append(True)
        except ValueError:
            numeric.append(bool(_DATE.match(label)))
    return "line" if numeric and all(numeric) else "bar"


def _escape_latex(text: object) -> str:
    value = str(text or "")
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(ch, ch) for ch in value)


def make_tikz(
    parsed: dict,
    chart_type: str = "auto",
    title: str = "",
    x_label: str = "",
    y_label: str = "",
) -> dict:
    labels, values = parsed["labels"], parsed["values"]
    chart = infer_chart_type(labels, chart_type)
    coords = " ".join(
        f"(C{i},{value:g})" for i, value in enumerate(values, start=1)
    )
    xticklabels = ",".join(_escape_latex(label) for label in labels)
    title_tex = _escape_latex(title or parsed["value_column"])
    x_label_tex = _escape_latex(x_label or parsed["label_column"])
    y_label_tex = _escape_latex(y_label or parsed["value_column"])
    plot = (
        "ybar, bar width=10pt, fill=blue!25, draw=blue!70!black, nodes near coords"
        if chart == "bar"
        else "mark=*, thick, color=blue!70!black"
    )
    lines = [
        "% Requires \\usepackage{pgfplots} and a pdfLaTeX/XeLaTeX engine.",
        "\\begin{tikzpicture}",
        "\\begin{axis}[",
        f"  title={{{title_tex}}},",
        f"  ylabel={{{y_label_tex}}},",
        f"  xlabel={{{x_label_tex}}},",
        "  width=12cm, height=7cm,",
        "  symbolic x coords={" + ",".join(f"C{i}" for i in range(1, len(labels) + 1)) + "},",
        "  xtick=data,",
        "  xticklabels={" + xticklabels + "},",
        "  x tick label style={rotate=35, anchor=east, font=\\small},",
        "  ymajorgrids=true,",
        "  grid style=dashed,",
        "]",
        f"\\addplot[{plot}] coordinates {{{coords}}};",
        "\\end{axis}",
        "\\end{tikzpicture}",
    ]
    return {
        "format": "tikz",
        "chart_type": chart,
        "label_column": parsed["label_column"],
        "value_column": parsed["value_column"],
        "rows": parsed["rows"],
        "code": "\n".join(lines),
    }


def make_mermaid(
    parsed: dict,
    chart_type: str = "auto",
    title: str = "",
    x_label: str = "",
    y_label: str = "",
) -> dict:
    labels, values = parsed["labels"], parsed["values"]
    chart = infer_chart_type(labels, chart_type)
    lo = min(0.0, min(values))
    hi = max(values) if values else 1.0
    if hi == lo:
        hi = lo + 1.0
    kind = "bar" if chart == "bar" else "line"
    title_text = title or parsed["value_column"]
    lines = [
        "xychart-beta",
        f"    title {json.dumps(title_text, ensure_ascii=False)}",
        f"    x-axis {json.dumps(labels, ensure_ascii=False)}",
        f"    y-axis {json.dumps(y_label or parsed['value_column'], ensure_ascii=False)} {lo:g} --> {hi * 1.08:g}",
        f"    {kind} [{', '.join(f'{v:g}' for v in values)}]",
    ]
    return {
        "format": "mermaid",
        "chart_type": chart,
        "label_column": parsed["label_column"],
        "value_column": parsed["value_column"],
        "rows": parsed["rows"],
        "code": "\n".join(lines),
    }


def _spec(name: str, kind: str) -> ToolSpec:
    def handler(args: dict) -> dict:
        parsed = parse_csv(
            str(args["csv_text"]),
            value_column=str(args.get("value_column") or "") or None,
            label_column=str(args.get("label_column") or "") or None,
            max_rows=int(args.get("max_rows") or 40),
        )
        maker = make_tikz if kind == "tikz" else make_mermaid
        return maker(
            parsed,
            chart_type=str(args.get("chart_type") or "auto"),
            title=str(args.get("title") or ""),
            x_label=str(args.get("x_label") or ""),
            y_label=str(args.get("y_label") or ""),
        )

    return ToolSpec(
        name=name,
        description=(
            f"把 CSV 数据转换成 {'TikZ/pgfplots' if kind == 'tikz' else 'Mermaid xychart-beta'} "
            "代码；自动识别标签列与数值列，支持 bar/line。"
        ),
        parameters=object_schema(
            {
                "csv_text": {"type": "string", "description": "CSV 原文，第一行是表头"},
                "value_column": {"type": "string", "description": "可选：数值列名"},
                "label_column": {"type": "string", "description": "可选：标签列名"},
                "chart_type": {
                    "type": "string",
                    "enum": ["auto", "bar", "line"],
                    "description": "auto 时：年份/数值标签用 line，其余用 bar",
                },
                "title": {"type": "string"},
                "x_label": {"type": "string"},
                "y_label": {"type": "string"},
                "max_rows": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            required=["csv_text"],
        ),
        handler=handler,
        read_only=True,
    )


def register_data_viz_tools(registry: ToolRegistry) -> None:
    registry.register(_spec("csv_to_tikz", "tikz"))
    registry.register(_spec("csv_to_mermaid", "mermaid"))
