"""CSV → TikZ / Mermaid / Matplotlib + Figure Caption。

不调用生成模型绘图，避免「模型临时编一个柱状图」导致数据不可复算：
- CSV 解析只接受真实数字，缺值/非数字直接报错；
- TikZ 使用 pgfplots 的 symbolic x 坐标，标签安全转义；
- Mermaid 使用 xychart-beta，支持 bar/line；
- Matplotlib 生成可运行脚本，同时返回由数据统计确定性生成的图注；
- 服务端渲染 PNG 时也直接读取解析后的数字，不执行模型/用户提供的代码。
"""

from __future__ import annotations

import csv
import io
import json
import re
import threading
from typing import List, Optional

from .base import ToolError, ToolRegistry, ToolSpec, object_schema

_DATE = re.compile(r"^(?:19|20)\d{2}(?:[-/]\d{1,2}){0,2}$")
_MPL_LOCK = threading.Lock()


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


def _caption_topic(
    parsed: dict,
    chart: str,
    caption_hint: str,
    language: str,
) -> str:
    hint = " ".join(str(caption_hint or "").split()).strip()
    if hint:
        return hint[:180]
    value = parsed["value_column"]
    label = parsed["label_column"]
    if language == "en":
        if chart == "line":
            return f"Change in {value} across {label}"
        return f"Comparison of {value} across {label}"
    if chart == "line":
        return f"{value} 随 {label} 的变化"
    return f"不同 {label} 对应的 {value} 对比"


def make_caption(
    parsed: dict,
    chart_type: str = "auto",
    title: str = "",
    x_label: str = "",
    y_label: str = "",
    caption_hint: str = "",
    figure_number: int = 1,
    language: str = "zh",
) -> str:
    """根据数据确定性生成图注，不调用生成模型。

    只陈述能由 CSV 复算的事实（行数、最高/最低、首尾变化）。没有证据的
    「显著提升」「优于 SOTA」之类判断不会出现在图注里。
    """
    language = "en" if str(language or "").lower().startswith("en") else "zh"
    chart = infer_chart_type(parsed["labels"], chart_type)
    labels = parsed["labels"]
    values = parsed["values"]
    topic = _caption_topic(parsed, chart, caption_hint, language)
    x_name = str(x_label or parsed["label_column"]).strip()
    y_name = str(y_label or parsed["value_column"]).strip()
    number = max(1, min(int(figure_number), 999))
    count = len(values)

    max_index = max(range(count), key=lambda i: values[i])
    min_index = min(range(count), key=lambda i: values[i])
    if language == "en":
        parts = [
            f"Figure {number}. {topic}.",
            f"The x-axis shows {x_name} and the y-axis shows {y_name}; n={count} data points.",
        ]
        if chart == "line" and count >= 2:
            delta = values[-1] - values[0]
            trend = "increase" if delta > 0 else "decrease" if delta < 0 else "remain unchanged"
            parts.append(
                f"The series changes from {values[0]:g} to {values[-1]:g} "
                f"(first-to-last {trend}); the maximum is {values[max_index]:g} "
                f"({labels[max_index]}) and the minimum is {values[min_index]:g} "
                f"({labels[min_index]})."
            )
        else:
            parts.append(
                f"The maximum is {values[max_index]:g} ({labels[max_index]}) and "
                f"the minimum is {values[min_index]:g} ({labels[min_index]})."
            )
        parts.append("Data source: user-provided CSV, parsed without model-generated values.")
        return " ".join(parts)

    parts = [
        f"图 {number}：{topic}。",
        f"横轴为 {x_name}，纵轴为 {y_name}，共 {count} 组数据。",
    ]
    if chart == "line" and count >= 2:
        delta = values[-1] - values[0]
        trend = "整体上升" if delta > 0 else "整体下降" if delta < 0 else "首尾持平"
        parts.append(
            f"首值为 {values[0]:g}，末值为 {values[-1]:g}，{trend}；"
            f"最高为 {values[max_index]:g}（{labels[max_index]}），"
            f"最低为 {values[min_index]:g}（{labels[min_index]}）。"
        )
    else:
        parts.append(
            f"最高为 {values[max_index]:g}（{labels[max_index]}），"
            f"最低为 {values[min_index]:g}（{labels[min_index]}）。"
        )
    parts.append("数据来源：用户提供的 CSV；数值由原始数据解析，未由生成模型改写。")
    return "".join(parts)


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


def make_matplotlib(
    parsed: dict,
    chart_type: str = "auto",
    title: str = "",
    x_label: str = "",
    y_label: str = "",
    caption_hint: str = "",
    figure_number: int = 1,
    caption_language: str = "zh",
) -> dict:
    """生成可运行、可复算的 Matplotlib 脚本与图注。

    脚本里的 labels/values 直接序列化已解析的数据，不把原始 CSV 当代码插入；
    图注只包含由数据复算的统计事实。
    """
    labels, values = parsed["labels"], parsed["values"]
    chart = infer_chart_type(labels, chart_type)
    caption = make_caption(
        parsed,
        chart_type=chart,
        title=title,
        x_label=x_label,
        y_label=y_label,
        caption_hint=caption_hint,
        figure_number=figure_number,
        language=caption_language,
    )
    title_text = str(title or parsed["value_column"]).strip()
    x_name = str(x_label or parsed["label_column"]).strip()
    y_name = str(y_label or parsed["value_column"]).strip()
    labels_literal = json.dumps(labels, ensure_ascii=False)
    values_literal = json.dumps(values, ensure_ascii=False)
    lines = [
        '"""Re-runnable Matplotlib figure generated from CSV (data is not invented)."""',
        "import matplotlib.pyplot as plt",
        "",
        f"# Figure caption: {caption}",
        'plt.rcParams["font.sans-serif"] = [',
        '    "Noto Sans CJK SC", "SimHei", "Microsoft YaHei", "WenQuanYi Zen Hei", "DejaVu Sans",',
        "]",
        'plt.rcParams["axes.unicode_minus"] = False',
        "",
        f"labels = {labels_literal}",
        f"values = {values_literal}",
        "x = list(range(len(values)))",
        "",
        "fig, ax = plt.subplots(figsize=(7.2, 4.2), dpi=200)",
    ]
    if chart == "line":
        lines += [
            'ax.plot(x, values, marker="o", markersize=5, linewidth=2, color="#5b8def")',
            "if len(values) <= 20:",
            "    for i, value in enumerate(values):",
            "        ax.annotate(",
            '            f"{value:g}", (i, value), textcoords="offset points",',
            "            xytext=(0, 7), ha=\"center\", fontsize=8, color=\"#243b5a\",",
            "        )",
        ]
    else:
        lines += [
            f'ax.bar(x, values, width={0.72 if len(values) > 1 else 0.4:g}, '
            'color="#5b8def", edgecolor="#2f4b7c", linewidth=0.8)',
            "if len(values) <= 20:",
            "    for i, value in enumerate(values):",
            "        ax.text(i, value, f\"{value:g}\", ha=\"center\", va=\"bottom\",",
            "                fontsize=8, color=\"#243b5a\")",
        ]
    lines += [
        "ax.set_xticks(x)",
        "ax.set_xticklabels(labels, rotation=30, ha=\"right\")",
        f"ax.set_xlabel({json.dumps(x_name, ensure_ascii=False)})",
        f"ax.set_ylabel({json.dumps(y_name, ensure_ascii=False)})",
        f"ax.set_title({json.dumps(title_text, ensure_ascii=False)})",
        'ax.grid(axis="y", linestyle="--", linewidth=0.6, alpha=0.45)',
        'ax.set_axisbelow(True)',
        "for spine in (\"top\", \"right\"):",
        "    ax.spines[spine].set_visible(False)",
        "fig.tight_layout()",
        'fig.savefig("figure.png", dpi=300, bbox_inches="tight")',
        "plt.close(fig)",
    ]
    return {
        "format": "matplotlib",
        "chart_type": chart,
        "label_column": parsed["label_column"],
        "value_column": parsed["value_column"],
        "rows": parsed["rows"],
        "labels": labels,
        "values": values,
        "caption": caption,
        "caption_language": "en" if str(caption_language or "").lower().startswith("en") else "zh",
        "figure_number": max(1, min(int(figure_number), 999)),
        "code": "\n".join(lines),
    }


def render_chart_png(
    parsed: dict,
    chart_type: str = "auto",
    title: str = "",
    x_label: str = "",
    y_label: str = "",
) -> bytes:
    """把已解析的 CSV 在服务端渲染为 PNG。

    只用 ``Figure`` + Agg 画布，不执行任何用户提供的 Python 代码。Matplotlib
    不是线程安全的，因此进程内用锁串行化渲染；这里不改变数据或图注。
    """
    labels, values = parsed["labels"], parsed["values"]
    chart = infer_chart_type(labels, chart_type)
    title_text = str(title or parsed["value_column"]).strip()
    x_name = str(x_label or parsed["label_column"]).strip()
    y_name = str(y_label or parsed["value_column"]).strip()
    height = 4.2 + (0.55 if len(labels) > 8 else 0.0)
    with _MPL_LOCK:
        import matplotlib

        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        with matplotlib.rc_context(
            {
                "font.sans-serif": [
                    "Noto Sans CJK SC",
                    "SimHei",
                    "Microsoft YaHei",
                    "WenQuanYi Zen Hei",
                    "DejaVu Sans",
                ],
                "axes.unicode_minus": False,
            }
        ):
            fig = Figure(figsize=(8.0, height), dpi=180, facecolor="white")
            FigureCanvasAgg(fig)
            ax = fig.add_subplot(111)
            x = list(range(len(values)))
            if chart == "line":
                ax.plot(
                    x,
                    values,
                    marker="o",
                    markersize=5,
                    linewidth=2,
                    color="#5b8def",
                )
                if len(values) <= 20:
                    for i, value in enumerate(values):
                        ax.annotate(
                            f"{value:g}",
                            (i, value),
                            textcoords="offset points",
                            xytext=(0, 7),
                            ha="center",
                            fontsize=8,
                            color="#243b5a",
                        )
            else:
                ax.bar(
                    x,
                    values,
                    width=0.72 if len(values) > 1 else 0.4,
                    color="#5b8def",
                    edgecolor="#2f4b7c",
                    linewidth=0.8,
                )
                if len(values) <= 20:
                    for i, value in enumerate(values):
                        ax.text(
                            i,
                            value,
                            f"{value:g}",
                            ha="center",
                            va="bottom",
                            fontsize=8,
                            color="#243b5a",
                        )
            ax.set_xticks(x)
            ax.set_xticklabels(labels, rotation=30, ha="right")
            ax.set_xlabel(x_name)
            ax.set_ylabel(y_name)
            ax.set_title(title_text)
            ax.grid(axis="y", linestyle="--", linewidth=0.6, alpha=0.45)
            ax.set_axisbelow(True)
            for spine in ("top", "right"):
                ax.spines[spine].set_visible(False)
            fig.tight_layout()
            buffer = io.BytesIO()
            fig.savefig(buffer, format="png", dpi=180, bbox_inches="tight")
            return buffer.getvalue()


def _spec(name: str, kind: str) -> ToolSpec:
    def handler(args: dict) -> dict:
        parsed = parse_csv(
            str(args["csv_text"]),
            value_column=str(args.get("value_column") or "") or None,
            label_column=str(args.get("label_column") or "") or None,
            max_rows=int(args.get("max_rows") or 40),
        )
        maker = {
            "tikz": make_tikz,
            "mermaid": make_mermaid,
            "matplotlib": make_matplotlib,
        }[kind]
        kwargs = {
            "chart_type": str(args.get("chart_type") or "auto"),
            "title": str(args.get("title") or ""),
            "x_label": str(args.get("x_label") or ""),
            "y_label": str(args.get("y_label") or ""),
        }
        if kind == "matplotlib":
            kwargs.update(
                {
                    "caption_hint": str(args.get("caption_hint") or ""),
                    "figure_number": int(args.get("figure_number") or 1),
                    "caption_language": str(args.get("caption_language") or "zh"),
                }
            )
        return maker(parsed, **kwargs)

    if kind == "tikz":
        label = "TikZ/pgfplots"
        purpose = "代码"
    elif kind == "mermaid":
        label = "Mermaid xychart-beta"
        purpose = "代码"
    else:
        label = "Matplotlib"
        purpose = "可运行脚本 + 确定性图注"
    parameters = {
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
    }
    if kind == "matplotlib":
        parameters.update(
            {
                "caption_hint": {
                    "type": "string",
                    "description": "可选：图注主题短语；省略时由列名和图形类型生成",
                },
                "figure_number": {"type": "integer", "minimum": 1, "maximum": 999},
                "caption_language": {"type": "string", "enum": ["zh", "en"]},
            }
        )
    return ToolSpec(
        name=name,
        description=(
            f"把 CSV 数据转换成 {label} {purpose}；自动识别标签列与数值列，"
            "支持 bar/line。"
            + ("图注只陈述可从 CSV 复算的事实，不调用生成模型。" if kind == "matplotlib" else "")
        ),
        parameters=object_schema(parameters, required=["csv_text"]),
        handler=handler,
        read_only=True,
    )


def register_data_viz_tools(registry: ToolRegistry) -> None:
    registry.register(_spec("csv_to_tikz", "tikz"))
    registry.register(_spec("csv_to_mermaid", "mermaid"))
    registry.register(_spec("csv_to_matplotlib", "matplotlib"))
