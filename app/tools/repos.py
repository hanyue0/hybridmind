"""GitHub 复现性检查：从论文里找仓库，或直接查一个仓库。

D3 的外部 API 工具示例：只读 GitHub REST API，返回 stars / license /
最近更新 / 是否有 README / 是否有 tests 目录 / 是否有 CI 信号。
没有 token 时受匿名 60 次/小时限制；结果在进程内缓存，避免演示时重复消耗。
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

import httpx

from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex, resolve_paper_name

_GITHUB_URL = re.compile(r"https?://github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)", re.IGNORECASE)
_SLUG = re.compile(r"^([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)$")
_CACHE: Dict[str, dict] = {}


def extract_github_repos(text: str) -> List[str]:
    repos: List[str] = []
    for owner, repo in _GITHUB_URL.findall(text or ""):
        repo = repo.rstrip(".,;:)]}").removesuffix(".git")
        if not owner or not repo:
            continue
        slug = f"{owner}/{repo}"
        if slug not in repos:
            repos.append(slug)
    return repos


def parse_repo_slug(text: str) -> str:
    value = (text or "").strip().rstrip("/")
    match = _GITHUB_URL.search(value)
    if match:
        owner, repo = match.group(1), match.group(2)
    else:
        slug = _SLUG.match(value)
        if not slug:
            raise ToolError("请提供 GitHub 仓库链接或 owner/repo，例如 microsoft/LoRA")
        owner, repo = slug.group(1), slug.group(2)
    repo = repo.removesuffix(".git").rstrip(".,;:)]}")
    return f"{owner}/{repo}"


def _headers() -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "HybridMind/0.2",
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _json_or_raise(response, what: str) -> dict:
    if response.status_code == 404:
        raise ToolError(f"GitHub {what}不存在或不可访问")
    if response.status_code == 403:
        raise ToolError("GitHub API 限流或拒绝访问（可配置 GITHUB_TOKEN 提高额度）")
    if response.status_code >= 300:
        raise ToolError(f"GitHub {what}请求失败：HTTP {response.status_code}")
    return response.json()


def check_repo(slug: str, client=None, use_cache: bool = True) -> dict:
    normalized = parse_repo_slug(slug)
    cache_key = normalized.lower()
    if use_cache and cache_key in _CACHE:
        return dict(_CACHE[cache_key], cached=True)

    owned = client is None
    http = client or httpx.Client(timeout=30, headers=_headers())
    try:
        profile = _json_or_raise(
            http.get(f"https://api.github.com/repos/{normalized}"), "仓库"
        )
        root_resp = http.get(f"https://api.github.com/repos/{normalized}/contents/")
        root_names: List[str] = []
        if root_resp.status_code == 200:
            root = root_resp.json()
            if isinstance(root, list):
                root_names = [str(item.get("name") or "").lower() for item in root]
    finally:
        if owned:
            http.close()

    root_set = set(root_names)
    test_signals = sorted(
        name for name in ("tests", "test", "testing", "spec", "pytest.ini", "tox.ini")
        if name in root_set
    )
    ci_signals = sorted(
        name for name in (".github", ".gitlab-ci.yml", ".travis.yml", "tox.ini", "noxfile.py")
        if name in root_set
    )
    has_readme = any(name.startswith("readme") for name in root_names)
    license_obj = profile.get("license") or {}
    result = {
        "repo": profile.get("full_name") or normalized,
        "url": profile.get("html_url") or f"https://github.com/{normalized}",
        "description": profile.get("description") or "",
        "stars": int(profile.get("stargazers_count") or 0),
        "forks": int(profile.get("forks_count") or 0),
        "language": profile.get("language") or "",
        "license": license_obj.get("spdx_id") or license_obj.get("name") or "NOASSERTION",
        "default_branch": profile.get("default_branch") or "",
        "pushed_at": profile.get("pushed_at") or "",
        "updated_at": profile.get("updated_at") or "",
        "archived": bool(profile.get("archived")),
        "fork": bool(profile.get("fork")),
        "open_issues": int(profile.get("open_issues_count") or 0),
        "has_readme": has_readme,
        "has_tests": bool(test_signals),
        "test_signals": test_signals,
        "has_ci": bool(ci_signals),
        "ci_signals": ci_signals,
        "cached": False,
    }
    if use_cache:
        _CACHE[cache_key] = dict(result)
    return result


def repo_for_paper(index: CorpusIndex, paper: str, limit: int = 2) -> dict:
    name = resolve_paper_name(index, paper)
    loaded = index.store.load(name)
    text = "\n".join(chunk.text for chunk in loaded.chunks)
    repos = extract_github_repos(text)[: max(1, min(limit, 3))]
    if not repos:
        return {
            "paper": name,
            "found": False,
            "repos": [],
            "message": "这篇论文的正文/脚注中没有找到 GitHub 仓库链接。",
        }
    checked = []
    for slug in repos:
        try:
            checked.append(check_repo(slug))
        except ToolError as exc:
            checked.append({"repo": slug, "error": str(exc)})
    return {"paper": name, "found": True, "repos": checked}


def register_repo_tools(registry: ToolRegistry, index: CorpusIndex) -> None:
    def check_repo_tool(args: dict) -> dict:
        repo = str(args.get("repo") or "").strip()
        paper = str(args.get("paper") or "").strip()
        if repo:
            return {"found": True, "repos": [check_repo(repo)]}
        if paper:
            return repo_for_paper(index, paper, limit=int(args.get("limit") or 2))
        raise ToolError("repo 和 paper 至少提供一个")

    registry.register(
        ToolSpec(
            name="check_repo",
            description=(
                "检查论文中提到的 GitHub 仓库（或给定仓库）的可复现性：stars、license、"
                "最近更新、README、tests 目录与 CI 信号。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name / arXiv id；自动从论文中找 GitHub 链接"},
                    "repo": {"type": "string", "description": "GitHub URL 或 owner/repo；优先于 paper"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 3},
                },
                required=[],
            ),
            handler=check_repo_tool,
            read_only=True,
        )
    )
