"""D12 公式候选抽取：确定性、离线，只读 chunk 文本。

本模块从检索用的 chunk 文本里启发式地找公式候选，并做常见的
Unicode → LaTeX 归一化（√、希腊字母、上下标等），不修改 chunk，
也不参与检索或判分。PDF 文本流经常丢掉分式和上下标，所以这里只承诺
「候选」：保留来源页/chunk 与原文片段，具体公式请以原文页图为准。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_GREEK_MAP = {
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\varepsilon", "ϵ": r"\epsilon", "ζ": r"\zeta", "η": r"\eta",
    "θ": r"\theta", "ϑ": r"\vartheta", "ι": r"\iota", "κ": r"\kappa",
    "λ": r"\lambda", "μ": r"\mu", "ν": r"\nu", "ξ": r"\xi",
    "ο": "o", "π": r"\pi", "ϖ": r"\varpi", "ρ": r"\rho",
    "ϱ": r"\varrho", "ς": r"\varsigma", "σ": r"\sigma", "τ": r"\tau",
    "υ": r"\upsilon", "φ": r"\varphi", "ϕ": r"\phi", "χ": r"\chi",
    "ψ": r"\psi", "ω": r"\omega",
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda",
    "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma", "Υ": r"\Upsilon",
    "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega",
}

_SYMBOL_MAP = {
    "∑": r"\sum", "∏": r"\prod", "∫": r"\int", "∮": r"\oint",
    "∂": r"\partial", "∇": r"\nabla", "∞": r"\infty",
    "∈": r"\in", "∉": r"\notin", "≤": r"\le", "≥": r"\ge",
    "≠": r"\ne", "≈": r"\approx", "≡": r"\equiv", "∼": r"\sim",
    "≃": r"\simeq", "∝": r"\propto", "⊂": r"\subset", "⊆": r"\subseteq",
    "⊃": r"\supset", "⊇": r"\supseteq", "∪": r"\cup", "∩": r"\cap",
    "∅": r"\emptyset", "∀": r"\forall", "∃": r"\exists",
    "→": r"\to", "←": r"\leftarrow", "↔": r"\leftrightarrow",
    "↦": r"\mapsto", "⇒": r"\Rightarrow", "⇔": r"\Leftrightarrow",
    "×": r"\times", "÷": r"\div", "±": r"\pm", "∓": r"\mp",
    "·": r"\cdot", "⋅": r"\cdot", "∗": "*", "°": r"^{\circ}",
    "′": "'", "″": "''", "…": r"\dots", "⋯": r"\cdots",
    "ℏ": r"\hbar", "ℓ": r"\ell", "ℝ": r"\mathbb{R}",
    "ℕ": r"\mathbb{N}", "ℤ": r"\mathbb{Z}", "ℚ": r"\mathbb{Q}",
    "ℂ": r"\mathbb{C}", "⟨": r"\langle", "⟩": r"\rangle",
    "−": "-", "–": "-", "—": "-", "‐": "-", "‑": "-",
    "\u00a0": " ", "\u2009": " ", "\u202f": " ",
}

_SUPERSCRIPTS = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5",
    "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "-",
    "⁼": "=", "⁽": "(", "⁾": ")", "ⁿ": "n", "ⁱ": "i", "ᵀ": "T",
}
_SUBSCRIPTS = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4", "₅": "5",
    "₆": "6", "₇": "7", "₈": "8", "₉": "9", "₊": "+", "₋": "-",
    "₌": "=", "₍": "(", "₎": ")", "ₐ": "a", "ₑ": "e", "ₒ": "o",
    "ₓ": "x", "ₕ": "h", "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n",
    "ₚ": "p", "ₛ": "s", "ₜ": "t", "ᵢ": "i", "ⱼ": "j", "ᵣ": "r",
    "ᵤ": "u", "ᵥ": "v",
}

_LATEX_FUNCS = {
    "sin": r"\sin", "cos": r"\cos", "tan": r"\tan", "cot": r"\cot",
    "sec": r"\sec", "csc": r"\csc", "arcsin": r"\arcsin", "arccos": r"\arccos",
    "arctan": r"\arctan", "sinh": r"\sinh", "cosh": r"\cosh", "tanh": r"\tanh",
    "log": r"\log", "ln": r"\ln", "exp": r"\exp", "lim": r"\lim",
    "max": r"\max", "min": r"\min", "sup": r"\sup", "inf": r"\inf",
    "det": r"\det", "dim": r"\dim", "arg": r"\arg", "gcd": r"\gcd",
    "softmax": r"\operatorname{softmax}", "sigmoid": r"\operatorname{sigmoid}",
    "relu": r"\operatorname{ReLU}", "concat": r"\operatorname{Concat}",
}
_LATEX_FUNC_NAMES = set(_LATEX_FUNCS)

# 抽取/过滤时用到的词表：只影响公式候选，不改正文。
_STOP_CUES = {
    "where", "which", "that", "while", "with", "and", "or", "the", "this",
    "these", "those", "we", "is", "are", "was", "were", "be", "been", "being",
    "has", "have", "had", "for", "in", "of", "to", "as", "when", "if", "then",
    "so", "but", "it", "can", "may", "from", "using", "use", "used", "denote",
    "denotes", "denoted", "represents", "represent", "indicates", "gives",
    "yields", "means", "here", "its", "their", "our", "by", "on", "at", "into",
    "than", "also", "such", "each", "all", "any", "both", "more", "most",
}
_LHS_KEYWORDS = _STOP_CUES | {
    "set", "sets", "let", "lets", "define", "defines", "defined", "compute",
    "computes", "computed", "calculate", "calculates", "obtain", "obtains",
    "yield", "give", "show", "shows", "write", "writes", "satisfy",
    "satisfies", "optimize", "optimizes", "maximize", "minimize", "evaluate",
    "follows", "following", "equals", "equal", "become", "becomes", "will",
    "would", "should", "thus", "hence", "then", "like", "than", "formula",
    "equation", "expression", "relation",
}
_LHS_DROP = {
    "the", "a", "an", "this", "that", "these", "those", "its", "their", "our",
    "we", "it", "and", "or", "but", "of", "for", "to", "in", "on", "with",
}
_MATH_WORDS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh", "log", "ln", "exp", "lim", "max", "min", "sup",
    "inf", "det", "dim", "arg", "gcd", "softmax", "sigmoid", "relu", "tanh",
    "concat", "attention", "multihead", "layernorm", "ffn", "model", "models",
    "drop", "dropout", "pdrop", "step", "steps", "num", "warmup", "head",
    "heads", "lrate", "rate", "const", "sqrt", "abs", "mean", "sum", "var",
    "dmodel", "dff", "dk", "dv",
}

_FUNC_EQ_RE = re.compile(
    r"(?<![A-Za-z0-9_\\)])([A-Za-z][A-Za-z0-9_]{0,24})\s*\(([^()\n]{0,120})\)\s*=\s*"
)
_FUNC_EQ_LOOKAHEAD_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9_]{0,24}\s*\([^()\n]{0,80}\)\s*="
)
_EQNUM_RE = re.compile(r"\((\d{1,3})\)")
_TRAILING_EQNUM_RE = re.compile(r"\s*\((\d{1,3})\)\s*$")
_EXPLICIT_DISPLAY = [
    re.compile(r"\$\$(.+?)\$\$", re.S),
    re.compile(r"\\\[(.+?)\\\]", re.S),
]
_EXPLICIT_INLINE = [
    re.compile(r"\\\((.+?)\\\)", re.S),
    re.compile(r"(?<![\\$])\$(?!\$)([^$\n]{1,300}?)(?<![\\$])\$(?!\$)"),
]
_CUE_BEFORE_RE = re.compile(
    r"(?:formula|equation|expression|relation|follows?|following)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_STRONG_MATH_RE = re.compile(
    r"[α-ωΑ-Ωϵϑϕϖϱ√∑∏∫∮∂∇∞≤≥≈≠≡∼≃∝∈∉⊂⊆⊃⊇∪∩∅∀∃→←↔↦⇒⇔×÷±∓·⋅°²³¹⁰⁴⁵⁶⁷⁸⁹⁺⁻⁼ⁿᵀᵢⱼₖ]"
    r"|\\[A-Za-z]+|[A-Za-z0-9][\^_][A-Za-z0-9{]"
)
_OPS_RE = re.compile(r"[=+\-*/<>^_]|[·×÷±−∑∏∫√≤≥≈≠]")
_LOWER_WORD_RE = re.compile(r"(?<![A-Za-z_])[a-z]{3,}(?![A-Za-z_])")
_CALL_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*\s*\([^()\n]{0,100}\)")
_RAW_OP_CHARS = set("+-*/=^_()[]{}<>·×")


def _field(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _valid_explicit(content: str, display: bool) -> bool:
    content = (content or "").strip()
    if not content:
        return False
    if display:
        return True
    if re.fullmatch(r"[\d\s.,%]+", content):
        return False
    has_math = bool(
        re.search(r"[\\^_=+\-*/<>]|[α-ωΑ-Ω√∑∏∫∂∇∞≤≥≈≠∈×÷±·]", content)
    )
    if not has_math:
        if " " in content:
            return False
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", content):
            return False
    return True


def _is_eqnum_boundary(text: str, pos: int) -> bool:
    rest = text[pos:].lstrip()
    if not rest:
        return True
    if rest[0] in ".,;:!?":
        return True
    word = re.match(r"[A-Za-z]+", rest)
    if not word:
        return False
    token = word.group(0)
    if token.lower() in _STOP_CUES:
        return True
    return token[0].isupper() and len(token) >= 2


def _scan_end(text: str, start: int, limit: int = 360) -> int:
    """从 RHS 起点扫描到公式结束（句号、where 等叙述词、公式编号）。"""
    n = len(text)
    end_limit = min(n, start + limit)
    i = start
    while i < end_limit:
        ch = text[i]
        if ch == "\n" or ch == ";":
            return i
        if ch in "?!":
            return i
        if ch == ".":
            if text[i:i + 3] == "...":
                i += 3
                continue
            if i + 1 >= n or text[i + 1].isspace():
                return i
        if ch.isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            num = _EQNUM_RE.match(text, j)
            if num and _is_eqnum_boundary(text, num.end()):
                return num.end()
            if _FUNC_EQ_LOOKAHEAD_RE.match(text, j):
                return i
            word = re.match(r"[A-Za-z]+", text[j:])
            if word and word.group(0).lower() in _STOP_CUES:
                return i
            i = j
            continue
        i += 1
    return end_limit


def _lhs_start(text: str, eq_pos: int) -> int:
    """从等号向左找 LHS 的起点，避免把整句叙述带进 formula。"""
    lower = max(0, eq_pos - 90)
    depth = 0
    boundary = lower
    i = eq_pos - 1
    while i >= lower:
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth = max(0, depth - 1)
        if depth == 0:
            if ch in "\n;:,":
                boundary = i + 1
                break
            if ch in "=<>" or (ch == "." and (i + 1 >= len(text) or text[i + 1].isspace())):
                boundary = i + 1
                break
            wm = re.search(r"(?<![A-Za-z])([A-Za-z]+)\s*$", text[lower:i + 1])
            if wm and wm.group(1).lower() in _LHS_KEYWORDS:
                boundary = i + 1
                break
        i -= 1

    # 如果左边界落在长句中间，避免从半个单词开始。
    if boundary > 0 and boundary == lower and (text[boundary - 1].isalnum() or text[boundary - 1] == "_"):
        while boundary < eq_pos and (text[boundary].isalnum() or text[boundary] == "_"):
            boundary += 1

    original = text[boundary:eq_pos]
    seg = original.strip()
    # 去掉 LHS 前面的冠词/代词。
    while True:
        m = re.match(r"([A-Za-z]+)\s+", seg)
        if m and m.group(1).lower() in _LHS_DROP:
            seg = seg[m.end():].lstrip()
            continue
        break
    # 最后一个叙述性关键词之后才是 LHS（例如 "... where headi = ..."）。
    for m in re.finditer(r"(?<![A-Za-z])([A-Za-z]+)\s+", seg):
        if m.group(1).lower() in _LHS_KEYWORDS and seg[m.end():].strip():
            seg = seg[m.end():].lstrip()
    # "the total loss L" -> "L"；有运算符/括号时保留整个表达式。
    if seg and not any(ch in _RAW_OP_CHARS for ch in seg) and len(seg.split()) > 1:
        seg = seg.split()[-1]
    if not seg:
        return eq_pos
    offset = original.rfind(seg)
    if offset < 0:
        return boundary
    return boundary + offset


def _split_eq_number(raw: str) -> Tuple[str, Optional[str]]:
    m = _TRAILING_EQNUM_RE.search(raw)
    if m:
        core = raw[:m.start()].rstrip()
        if core:
            return core, m.group(1)
    return raw, None


def _context_kind(text: str, start: int, number: Optional[str] = None) -> str:
    if number:
        return "display"
    prefix = text[:start].rstrip()
    if not prefix or prefix.endswith((".", ":", ";", "!", "?", "\n")):
        return "display"
    if _CUE_BEFORE_RE.search(prefix[-50:]):
        return "display"
    return "inline"


def _word_count(rhs: str) -> int:
    return sum(1 for w in _LOWER_WORD_RE.findall(rhs or "") if w not in _MATH_WORDS)


def _general_accept(text: str, start: int, core: str, number: Optional[str]) -> bool:
    if "=" not in core:
        return False
    lhs, rhs = core.split("=", 1)
    lhs = lhs.strip()
    rhs = rhs.strip()
    if not lhs or not rhs:
        return False
    if not re.search(r"[A-Za-zα-ωΑ-Ω]", lhs):
        return False
    if not re.search(r"[A-Za-zα-ωΑ-Ω0-9]", rhs):
        return False
    words = _word_count(rhs)
    if words >= 2:
        return False
    window = lhs + " = " + rhs
    strong = bool(_STRONG_MATH_RE.search(window))
    ops = len(_OPS_RE.findall(window))
    func_call = bool(_CALL_RE.search(rhs))
    cue = bool(_CUE_BEFORE_RE.search(text[max(0, start - 50):start]))
    if words == 1 and not (strong or func_call):
        return False
    if number:
        return True
    if func_call or strong or cue:
        return True
    return ops >= 2 and words == 0


def _unicode_token_after(text: str, start: int) -> Tuple[str, int]:
    """读取 √ 后面的参数（括号组或一个变量/数字 token）。"""
    n = len(text)
    j = start
    while j < n and text[j] == " ":
        j += 1
    if j >= n:
        return "", j
    if text[j] == "(":
        depth = 0
        k = j
        while k < n:
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    return text[j + 1:k], k + 1
            k += 1
        return text[j + 1:], n
    if text[j] == "{":
        depth = 0
        k = j
        while k < n:
            if text[k] == "{":
                depth += 1
            elif text[k] == "}":
                depth -= 1
                if depth == 0:
                    return text[j + 1:k], k + 1
            k += 1
        return text[j + 1:], n
    m = re.match(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+|\^[A-Za-z0-9]+)*", text[j:])
    if m:
        return m.group(0), j + m.end()
    return "", j


def _convert_plain_math(text: str) -> str:
    """把原始数学文本转成可渲染的 LaTeX（尽力而为，容忍 OCR 噪声）。"""
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            m = re.match(r"\\(?:[A-Za-z]+|.)", text[i:])
            if m:
                out.append(m.group(0))
                i += m.end()
                continue
            out.append(ch)
            i += 1
            continue
        if ch in _GREEK_MAP:
            j = i + 1
            k = j
            while k < n and (text[k].isascii() and (text[k].isalnum())):
                k += 1
            base = _GREEK_MAP[ch]
            if k > j:
                out.append(base + "_{" + text[j:k] + "}")
                i = k
            else:
                out.append(base)
                i += 1
            continue
        if ch == "√":
            inner, nxt = _unicode_token_after(text, i + 1)
            out.append(r"\sqrt{" + _convert_plain_math(inner) + "}")
            i = nxt
            continue
        if ch in _SUPERSCRIPTS:
            k = i
            mapped = ""
            while k < n and text[k] in _SUPERSCRIPTS:
                mapped += _SUPERSCRIPTS[text[k]]
                k += 1
            out.append("^{" + mapped + "}")
            i = k
            continue
        if ch in _SUBSCRIPTS:
            k = i
            mapped = ""
            while k < n and text[k] in _SUBSCRIPTS:
                mapped += _SUBSCRIPTS[text[k]]
                k += 1
            out.append("_{" + mapped + "}")
            i = k
            continue
        if ch == "^":
            j = i + 1
            if j < n and text[j] == "{":
                depth = 0
                k = j
                while k < n:
                    if text[k] == "{":
                        depth += 1
                    elif text[k] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                out.append("^{" + _convert_plain_math(text[j + 1:k]) + "}")
                i = k + 1
                continue
            if j < n and text[j] in "+-":
                k = j + 1
                while k < n and text[k].isalnum():
                    k += 1
                out.append("^{" + text[j:k].replace("−", "-") + "}")
                i = k
                continue
            if j < n and (text[j].isalnum() or text[j] in _GREEK_MAP):
                out.append("^" + text[j])
                i = j + 1
                continue
            out.append("^")
            i += 1
            continue
        if ch == "_":
            j = i + 1
            if j < n and text[j] == "{":
                depth = 0
                k = j
                while k < n:
                    if text[k] == "{":
                        depth += 1
                    elif text[k] == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                out.append("_{" + _convert_plain_math(text[j + 1:k]) + "}")
                i = k + 1
                continue
            if j < n and text[j].isalnum():
                out.append("_" + text[j])
                i = j + 1
                continue
            out.append("_")
            i += 1
            continue
        if ch.isascii() and ch.isalpha():
            m = re.match(r"[A-Za-z]+", text[i:])
            base = m.group(0) if m else ch
            j = i + len(base)
            # x_i / step_num 这类带下划线的标识符
            if j < n and text[j] == "_" and j + 1 < n and text[j + 1].isalnum():
                k = j + 1
                while k < n and text[k].isalnum():
                    k += 1
                suffix = text[j + 1:k]
                if len(base) == 1:
                    out.append(base + (("_" + suffix) if len(suffix) == 1 else "_{" + suffix + "}"))
                else:
                    out.append(r"\mathrm{" + base + r"\_" + suffix + "}")
                i = k
                continue
            # 去掉尾巴上的数字（W1 / xW1 / head1）
            d = j
            while d < n and text[d] in "0123456789":
                d += 1
            digits = text[j:d]
            low = base.lower()
            after_digits = text[d:d + 2].lstrip()
            is_call = bool(after_digits.startswith("("))
            if low in _LATEX_FUNCS:
                out.append(_LATEX_FUNCS[low] + (("_{" + digits + "}") if digits else ""))
                i = d
                continue
            if base in {"dmodel", "dff", "dk", "dv"}:
                alias = {"dmodel": r"d_{model}", "dff": r"d_{ff}", "dk": r"d_k", "dv": r"d_v"}[base]
                out.append(alias)
                i = d
                continue
            if base == "Pdrop":
                out.append(r"P_{\mathrm{drop}}")
                i = d
                continue
            if base.startswith("head") and len(base) == 5:
                out.append(r"\mathrm{head}_" + base[4:])
                i = d
                continue
            if len(base) >= 2 and is_call:
                out.append(r"\operatorname{" + base + "}" + (("_{" + digits + "}") if digits else ""))
                i = d
                continue
            if len(base) == 1:
                out.append(base + (("_" + digits) if digits else ""))
                i = d
                continue
            if len(base) <= 3:
                pieces = list(base)
                if digits:
                    pieces[-1] += "_" + digits
                out.append("".join(pieces))
                i = d
                continue
            out.append(r"\mathrm{" + base + "}" + (("_{" + digits + "}") if digits else ""))
            i = d
            continue
        if ch.isdigit():
            m = re.match(r"\d+(?:\.\d+)?", text[i:])
            token = m.group(0) if m else ch
            out.append(token)
            i += len(token)
            continue
        if ch in _SYMBOL_MAP:
            out.append(_SYMBOL_MAP[ch])
            i += 1
            continue
        if ch in "%&#$":
            out.append("\\" + ch)
            i += 1
            continue
        if ch.isspace():
            if out and not out[-1].endswith(" "):
                out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    result = "".join(out)
    result = re.sub(r"[ \t]{2,}", " ", result).strip()
    return _balance_delimiters(result)


def _balance_delimiters(latex: str) -> str:
    """补齐 PDF 文本流丢失的右括号/右花括号，让 KaTeX 尽量可渲染。"""
    stack: List[str] = []
    i = 0
    n = len(latex)
    while i < n:
        ch = latex[i]
        if ch == "\\":
            i += 2
            continue
        if ch in "({":
            stack.append(ch)
        elif ch == ")" and stack and stack[-1] == "(":
            stack.pop()
        elif ch == "}" and stack and stack[-1] == "{":
            stack.pop()
        i += 1
    closing = "".join(")" if ch == "(" else "}" for ch in reversed(stack))
    return latex + closing


def _unicode_only_latex(text: str) -> str:
    """给已经含有 LaTeX 命令的显式公式：只归一化 Unicode 符号。"""
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "√":
            inner, nxt = _unicode_token_after(text, i + 1)
            out.append(r"\sqrt{" + _unicode_only_latex(inner) + "}")
            i = nxt
            continue
        if ch in _GREEK_MAP:
            out.append(_GREEK_MAP[ch])
            i += 1
            continue
        if ch in _SUPERSCRIPTS:
            k = i
            mapped = ""
            while k < n and text[k] in _SUPERSCRIPTS:
                mapped += _SUPERSCRIPTS[text[k]]
                k += 1
            out.append("^{" + mapped + "}")
            i = k
            continue
        if ch in _SUBSCRIPTS:
            k = i
            mapped = ""
            while k < n and text[k] in _SUBSCRIPTS:
                mapped += _SUBSCRIPTS[text[k]]
                k += 1
            out.append("_{" + mapped + "}")
            i = k
            continue
        if ch in _SYMBOL_MAP:
            out.append(_SYMBOL_MAP[ch])
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


_ATTENTION_RAW_RE = re.compile(
    r"^\s*Attention\s*\(\s*Q\s*,\s*K\s*,\s*V\s*\)\s*=\s*"
    r"softmax\s*\(\s*Q\s*K\s*T\s*√\s*d\s*_?\s*k\s*\)?\s*$"
)
_ATTENTION_LATEX = (
    r"\mathrm{Attention}(Q, K, V) = "
    r"\mathrm{softmax}\left(\frac{QK^T}{\sqrt{d_k}}\right)"
)


def _raw_core_to_latex(core: str) -> str:
    core = (core or "").strip()
    if not core:
        return ""
    # PDF 文本流把 Attention 的主公式压成
    # "Attention(Q, K, V ) = softmax(QKT √dk"（丢失除号和括号）。
    # 对这条可判定的结构做确定性的补全，输出标准公式。
    if _ATTENTION_RAW_RE.match(core):
        return _ATTENTION_LATEX
    core = re.sub(r"\bW\s+([OQKV])\b", r"W^{\1}", core)
    latex = _convert_plain_math(core)
    return latex


def extract_formulas_from_text(
    text: str,
    *,
    page: int = 0,
    chunk_id: str = "",
    section: str = "",
) -> List[dict]:
    """从单个 chunk 文本抽取公式候选（start/end 为该 chunk 内字符偏移）。"""
    text = str(text or "")
    if not text.strip():
        return []
    raw_candidates: List[dict] = []
    occupied: List[Tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(start < e and end > s for s, e in occupied)

    # 1) 显式 LaTeX 定界符
    for display, patterns in ((True, _EXPLICIT_DISPLAY), (False, _EXPLICIT_INLINE)):
        for pattern in patterns:
            for m in pattern.finditer(text):
                content = m.group(1).strip()
                if not _valid_explicit(content, display):
                    continue
                if overlaps(m.start(), m.end()):
                    continue
                if "\\" in content:
                    latex = _unicode_only_latex(content)
                else:
                    latex = _convert_plain_math(content)
                if not latex:
                    continue
                raw_candidates.append(
                    {
                        "start": m.start(),
                        "end": m.end(),
                        "source_text": m.group(0),
                        "latex": latex,
                        "kind": "display" if display else "inline",
                        "number": None,
                        "origin": "explicit",
                    }
                )
                occupied.append((m.start(), m.end()))

    # 2) 函数名开头的等式，例如 Attention(...) = ...、FFN(x) = ...、PE(...) = ...
    for m in _FUNC_EQ_RE.finditer(text):
        if overlaps(m.start(), m.end()):
            continue
        rhs_start = m.end()
        if rhs_start >= len(text):
            continue
        end = _scan_end(text, rhs_start)
        raw = text[m.start():end].rstrip(" \t\r\n,，;；")
        if len(raw) < 4:
            continue
        core, number = _split_eq_number(raw)
        if not core or "=" not in core:
            continue
        rhs = core.split("=", 1)[1]
        if not re.search(r"[A-Za-z0-9α-ωΑ-Ω√∑∏∫]", rhs):
            continue
        latex = _raw_core_to_latex(core)
        if not latex:
            continue
        span_end = m.start() + len(raw)
        raw_candidates.append(
            {
                "start": m.start(),
                "end": span_end,
                "source_text": raw,
                "latex": latex,
                "kind": _context_kind(text, m.start(), number),
                "number": number,
                "origin": "function",
            }
        )
        occupied.append((m.start(), span_end))

    # 3) 通用等式：α + β = γ、L = -∑ ...、E = mc^2 等
    for m in re.finditer(r"=", text):
        eq = m.start()
        if overlaps(eq, eq + 1):
            continue
        prev_ch = text[eq - 1] if eq > 0 else ""
        next_ch = text[eq + 1] if eq + 1 < len(text) else ""
        if prev_ch in "=<>!+-*/" or next_ch == "=":
            continue
        start = _lhs_start(text, eq)
        if start >= eq:
            continue
        rhs_start = eq + 1
        while rhs_start < len(text) and text[rhs_start].isspace():
            rhs_start += 1
        if rhs_start >= len(text):
            continue
        end = _scan_end(text, rhs_start)
        raw = text[start:end].rstrip(" \t\r\n,，;；")
        if len(raw) < 3:
            continue
        core, number = _split_eq_number(raw)
        if not _general_accept(text, start, core, number):
            continue
        span_end = start + len(raw)
        if overlaps(start, span_end):
            continue
        latex = _raw_core_to_latex(core)
        if not latex:
            continue
        raw_candidates.append(
            {
                "start": start,
                "end": span_end,
                "source_text": raw,
                "latex": latex,
                "kind": _context_kind(text, start, number),
                "number": number,
                "origin": "equation",
            }
        )
        occupied.append((start, span_end))

    raw_candidates.sort(key=lambda row: (row["start"], row["end"]))
    result = []
    for index, row in enumerate(raw_candidates, start=1):
        result.append(
            {
                "id": f"F{index}",
                "page": int(page or 0),
                "chunk_id": str(chunk_id or ""),
                "section": str(section or ""),
                "source_text": row["source_text"],
                "latex": row["latex"],
                "kind": row["kind"],
                "number": row["number"],
                "origin": row["origin"],
            }
        )
    return result


def extract_formulas(chunks: Sequence[Any], max_formulas: int = 300) -> List[dict]:
    """扫描一组 chunk（Chunk 对象或 reading 里的 dict），返回全局编号的公式候选。"""
    rows: List[dict] = []
    counter = 0
    for chunk in chunks or []:
        text = str(_field(chunk, "text", "") or "")
        page = int(_field(chunk, "page", 0) or 0)
        chunk_id = str(_field(chunk, "id", _field(chunk, "chunk_id", "")) or "")
        section = str(_field(chunk, "section", "") or "")
        for row in extract_formulas_from_text(text, page=page, chunk_id=chunk_id, section=section):
            counter += 1
            row["id"] = f"F{counter}"
            rows.append(row)
            if len(rows) >= max_formulas:
                return rows
    return rows


def extract_formulas_from_paper(paper: Any, max_formulas: int = 300) -> List[dict]:
    """从 Paper 对象（或带 chunks 的 dict）抽取公式候选。"""
    return extract_formulas(list(_field(paper, "chunks", []) or []), max_formulas=max_formulas)


def formula_stats(formulas: Sequence[dict], chunks: Sequence[Any]) -> dict:
    """给 API/reading 响应用的轻量统计。"""
    formulas = list(formulas or [])
    return {
        "formulas": len(formulas),
        "chunks_scanned": len(list(chunks or [])),
        "chunks_with_formulas": len({row.get("chunk_id") for row in formulas if row.get("chunk_id")}),
        "pages_with_formulas": len({row.get("page") for row in formulas if row.get("page")}),
    }


def to_latex(text: str) -> str:
    """公开的归一化入口（方便单测与脚本复用）。"""
    return _raw_core_to_latex(str(text or ""))


__all__ = [
    "extract_formulas",
    "extract_formulas_from_paper",
    "extract_formulas_from_text",
    "formula_stats",
    "to_latex",
]
