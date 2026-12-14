"""语料清单：论文元数据只有一个来源，下载、检索、图谱与前端都读它。

清单放在 ``data/papers/corpus.json``，PDF 本身不入库。这样既避免把
arXiv non-exclusive license 的论文重新分发，也保证「下载脚本」与
「Agent 能看到的论文元数据」始终一致。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List

from .config import ROOT

DEFAULT_MANIFEST = ROOT / "data" / "papers" / "corpus.json"


def load_manifest(path: str | Path = DEFAULT_MANIFEST) -> List[dict]:
    """读取并校验语料清单；发现重复 name 或路径穿越直接报错。"""
    manifest_path = Path(path)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    papers = data.get("papers", []) if isinstance(data, dict) else data
    if not isinstance(papers, list):
        raise ValueError(f"{manifest_path} 的论文清单不是列表")
    seen = set()
    for meta in papers:
        for key in ("name", "arxiv", "title"):
            if not meta.get(key):
                raise ValueError(f"语料清单条目缺少 {key}: {meta}")
        name = str(meta["name"])
        if "/" in name or "\\" in name or ".." in name:
            raise ValueError(f"非法的论文 name: {name}")
        if name in seen:
            raise ValueError(f"语料清单 name 重复: {name}")
        seen.add(name)
    return papers


def manifest_by_name(path: str | Path = DEFAULT_MANIFEST) -> Dict[str, dict]:
    return {p["name"]: p for p in load_manifest(path)}


def base_arxiv(meta: dict) -> str:
    """同一论文的不同版本归并到同一个图节点。"""
    raw = str(meta.get("base_arxiv") or meta.get("arxiv") or meta["name"])
    return re.sub(r"v\d+$", "", raw, flags=re.IGNORECASE)


def titles_by_base(papers: Iterable[dict]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for meta in papers:
        out.setdefault(base_arxiv(meta), meta["title"])
    return out
