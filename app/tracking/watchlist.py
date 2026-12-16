"""arXiv 关注列表：JSON 持久化、到期判断、刷新与可选后台调度。

约定：

- JSON 文件是唯一事实来源；每次写操作都会重新读盘，因此 API 进程与
  定时 CLI 不会因为各持有一份内存列表而互相覆盖。
- 写盘使用「同目录临时文件 + ``os.replace``」原子替换；同一路径的线程
  通过进程内锁串行，另外用系统临时目录里的锁文件做跨进程互斥。
- 网络请求不持有数据锁；失败只更新 ``last_error`` / ``last_attempt_at`` /
  ``next_refresh_at``，不会清空之前的 ``latest`` 与 ``last_refresh_at``。
- 导入本模块不会联网或启动线程。默认 fetcher 延迟导入
  :func:`app.tools.arxiv.search_arxiv`；测试可注入自己的 fetcher。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from ..config import ROOT

DEFAULT_WATCHLIST_PATH = ROOT / "data" / "papers" / "arxiv_watchlist.json"
DEFAULT_INTERVAL_HOURS = 24.0
DEFAULT_MAX_RESULTS = 8
DEFAULT_POLL_SECONDS = 300.0
MAX_INTERVAL_HOURS = 24.0 * 365.0
MAX_TOPIC_LENGTH = 200
MAX_LABEL_LENGTH = 120
MAX_RESULTS_LIMIT = 20
SUMMARY_MAX_CHARS = 320
MAX_ERROR_CHARS = 500


class WatchlistError(Exception):
    """关注列表基础异常。"""


class WatchlistValidationError(WatchlistError):
    """输入不合法（API 映射为 400）。"""


class DuplicateWatchlistError(WatchlistError):
    """同一个 topic 已存在（API 映射为 409）。"""


class WatchlistItemNotFoundError(WatchlistError):
    """关注项 id 不存在（API 映射为 404）。"""


class WatchlistStorageError(WatchlistError):
    """关注列表文件无法读取或写入。"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def to_iso(value: datetime | None) -> str | None:
    """把时间格式化为带 UTC 标记的 ISO 8601 字符串。"""
    if value is None:
        return None
    return _ensure_utc(value).isoformat().replace("+00:00", "Z")


def parse_iso(value: Any) -> datetime | None:
    """解析 ISO 8601 时间；空值返回 None，格式错误抛 ValueError。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return _ensure_utc(parsed)


def _coerce_now(now: datetime | str | None) -> datetime:
    if now is None:
        return _utcnow()
    if isinstance(now, datetime):
        return _ensure_utc(now)
    try:
        parsed = parse_iso(now)
    except (TypeError, ValueError):
        parsed = None
    return parsed or _utcnow()


def normalize_topic(topic: Any) -> str:
    """规范化 topic 用于保存；空白折叠、NFKC、去除首尾空白。"""
    if not isinstance(topic, str):
        raise WatchlistValidationError("topic 必须是字符串")
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", topic)).strip()
    if not value:
        raise WatchlistValidationError("topic 不能为空")
    if len(value) > MAX_TOPIC_LENGTH:
        raise WatchlistValidationError(f"topic 不能超过 {MAX_TOPIC_LENGTH} 个字符")
    return value


def topic_key(topic: Any) -> str:
    """去重键：忽略大小写、全半角与多余空白。"""
    try:
        value = normalize_topic(topic)
    except WatchlistValidationError:
        value = str(topic or "")
    return value.casefold()


def _validate_interval(value: Any) -> float:
    if value is None:
        return float(DEFAULT_INTERVAL_HOURS)
    if isinstance(value, bool):
        raise WatchlistValidationError("interval_hours 必须是正数")
    try:
        hours = float(value)
    except (TypeError, ValueError) as exc:
        raise WatchlistValidationError("interval_hours 必须是正数") from exc
    if not math.isfinite(hours) or hours <= 0 or hours > MAX_INTERVAL_HOURS:
        raise WatchlistValidationError(
            f"interval_hours 必须在 0 到 {int(MAX_INTERVAL_HOURS)} 之间"
        )
    return hours


def _validate_max_results(value: Any, default: int = DEFAULT_MAX_RESULTS) -> int:
    if value is None:
        return int(default)
    if isinstance(value, bool):
        raise WatchlistValidationError("max_results 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise WatchlistValidationError("max_results 必须是整数") from exc
    if isinstance(value, float) and not value.is_integer():
        raise WatchlistValidationError("max_results 必须是整数")
    if number < 1 or number > MAX_RESULTS_LIMIT:
        raise WatchlistValidationError(f"max_results 必须在 1 到 {MAX_RESULTS_LIMIT} 之间")
    return number


def _clean_label(label: Any, fallback: str) -> str:
    if label is None:
        return fallback
    if not isinstance(label, str):
        raise WatchlistValidationError("label 必须是字符串")
    value = re.sub(r"\s+", " ", label).strip()
    if not value:
        return fallback
    if len(value) > MAX_LABEL_LENGTH:
        raise WatchlistValidationError(f"label 不能超过 {MAX_LABEL_LENGTH} 个字符")
    return value


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalise_results(rows: Iterable[Any], max_results: int) -> list[dict]:
    """裁剪成前端需要的最小结果：标题/arxiv_id/年份/摘要片段/链接。"""
    latest: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        arxiv_id = str(row.get("arxiv_id") or "").strip()
        title = _clean_text(row.get("title"))
        if not arxiv_id and not title:
            continue
        key = arxiv_id.casefold() if arxiv_id else f"title:{title.casefold()}"
        if key in seen:
            continue
        seen.add(key)
        year_raw = row.get("year")
        try:
            year = int(year_raw or 0)
        except (TypeError, ValueError):
            year = 0
        if year <= 0:
            published = str(row.get("published") or "")
            if published[:4].isdigit():
                year = int(published[:4])
        url = str(row.get("abs_url") or row.get("url") or "").strip()
        if not url and arxiv_id:
            url = f"https://arxiv.org/abs/{arxiv_id}"
        summary = _clean_text(row.get("summary") or row.get("abstract") or "")
        if len(summary) > SUMMARY_MAX_CHARS:
            summary = summary[:SUMMARY_MAX_CHARS].rstrip() + "…"
        latest.append(
            {
                "title": title or arxiv_id,
                "arxiv_id": arxiv_id,
                "year": year,
                "summary": summary,
                "url": url,
            }
        )
        if len(latest) >= max_results:
            break
    return latest


def fetch_arxiv(
    topic: str,
    max_results: int = DEFAULT_MAX_RESULTS,
    *,
    year_from: int | None = None,
    timeout: float = 30.0,
) -> dict:
    """默认 fetcher：复用 :func:`app.tools.arxiv.search_arxiv`。

    先用 AND 检索（与现有 ``/api/arxiv/search`` 的行为一致），完全为空时
    放宽为 OR；按 ``submittedDate`` 倒序，优先返回最新提交的论文。
    """
    from ..tools.arxiv import search_arxiv, select_query_terms

    value = normalize_topic(topic)
    terms = select_query_terms(value, max_terms=6) or [value]
    common = {
        "max_results": int(max_results),
        "year_from": year_from,
        "sort_by": "submittedDate",
        "timeout": timeout,
    }
    payload = search_arxiv(terms, mode="and", **common)
    if not payload.get("results"):
        payload = search_arxiv(terms, mode="or", **common)
        payload["fallback"] = "and_empty_to_or"
    payload["watchlist_topic"] = value
    return payload


def _results_from_payload(payload: Any) -> list[Any]:
    if isinstance(payload, Mapping):
        if "results" not in payload:
            raise WatchlistError("fetcher 返回值缺少 results 列表")
        rows = payload.get("results")
    else:
        rows = payload
    if not isinstance(rows, (list, tuple)):
        raise WatchlistError("fetcher 的 results 必须是列表")
    return list(rows)


def _error_text(exc: BaseException) -> str:
    message = str(exc).strip()
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return text[:MAX_ERROR_CHARS]


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


_REGISTRY_GUARD = threading.Lock()
_STATE_LOCKS: dict[str, threading.RLock] = {}
_REFRESH_LOCKS: dict[str, threading.RLock] = {}


def _registered_lock(table: dict[str, threading.RLock], key: str) -> threading.RLock:
    with _REGISTRY_GUARD:
        lock = table.get(key)
        if lock is None:
            lock = threading.RLock()
            table[key] = lock
        return lock


@contextmanager
def _cross_process_lock(path: Path, timeout: float = 15.0) -> Iterator[None]:
    """用系统临时目录里的锁文件串行多个进程的「读-改-写」。

    进程崩溃时操作系统会自动释放文件锁，不会留下需要手工清理的陈旧锁。
    """
    digest = hashlib.sha256(_path_key(path).encode("utf-8")).hexdigest()[:24]
    lock_path = Path(tempfile.gettempdir()) / f"hybridmind-watchlist-{digest}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    locked = False
    deadline = time.monotonic() + timeout
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise WatchlistStorageError("等待关注列表文件锁超时") from exc
                    time.sleep(0.05)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise WatchlistStorageError("等待关注列表文件锁超时") from exc
                    time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _empty_state() -> dict:
    return {"version": 1, "updated_at": None, "items": []}


def _find_item(items: Sequence[dict], item_id: str) -> dict | None:
    for item in items:
        if item.get("id") == item_id:
            return item
    return None


def is_due(item: Mapping[str, Any], now: datetime | str | None = None) -> bool:
    """判断一个关注项是否到期；没有/无法解析的 next_refresh_at 视为到期。"""
    if not isinstance(item, Mapping):
        return False
    raw = item.get("next_refresh_at")
    if not raw:
        return True
    try:
        target = parse_iso(raw)
    except (TypeError, ValueError):
        return True
    if target is None:
        return True
    return target <= _coerce_now(now)


def due_items(
    items: Iterable[Mapping[str, Any]], now: datetime | str | None = None
) -> list[Mapping[str, Any]]:
    """返回给定列表中所有到期的关注项（同一个 now 快照）。"""
    current = _coerce_now(now)
    return [item for item in items if is_due(item, current)]


class WatchlistStore:
    """JSON 关注列表仓库。

    ``fetcher(topic, max_results)`` 可返回 ``search_arxiv`` 的字典（含
    ``results``）或直接返回结果列表；抛出异常即视为本次网络刷新失败。
    ``clock`` 是无参函数，返回当前时间（测试可注入假时钟）。
    """

    def __init__(
        self,
        path: str | Path = DEFAULT_WATCHLIST_PATH,
        *,
        fetcher: Callable[[str, int], Any] | None = None,
        clock: Callable[[], datetime] | None = None,
        default_max_results: int = DEFAULT_MAX_RESULTS,
    ) -> None:
        self.path = Path(path)
        self.fetcher = fetcher or fetch_arxiv
        self._clock = clock or _utcnow
        self.default_max_results = _validate_max_results(default_max_results)
        self._key = _path_key(self.path)
        self._lock = _registered_lock(_STATE_LOCKS, self._key)
        self._refresh_lock = _registered_lock(_REFRESH_LOCKS, self._key)

    # ---- 时间与路径 -------------------------------------------------
    def now(self) -> datetime:
        return _ensure_utc(self._clock())

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with self._lock:
            with _cross_process_lock(self.path):
                yield

    # ---- 读写 JSON --------------------------------------------------
    def _state_from_raw(self, raw: Any) -> dict:
        if not isinstance(raw, dict):
            raise WatchlistStorageError("关注列表 JSON 顶层必须是对象")
        raw_items = raw.get("items", [])
        if not isinstance(raw_items, list):
            raise WatchlistStorageError("关注列表 JSON 的 items 必须是数组")
        items: list[dict] = []
        for position, entry in enumerate(raw_items):
            if not isinstance(entry, dict):
                raise WatchlistStorageError(f"items[{position}] 不是对象")
            item = dict(entry)
            if not isinstance(item.get("id"), str) or not item["id"]:
                raise WatchlistStorageError(f"items[{position}] 缺少 id")
            if not isinstance(item.get("topic"), str) or not item["topic"].strip():
                raise WatchlistStorageError(f"items[{position}] 缺少 topic")
            item.setdefault("label", item["topic"])
            item.setdefault("interval_hours", float(DEFAULT_INTERVAL_HOURS))
            item.setdefault("max_results", DEFAULT_MAX_RESULTS)
            item.setdefault("created_at", None)
            item.setdefault("last_refresh_at", None)
            item.setdefault("last_attempt_at", None)
            item.setdefault("next_refresh_at", item.get("created_at"))
            item.setdefault("latest", [])
            item.setdefault("last_error", None)
            if not isinstance(item.get("latest"), list):
                raise WatchlistStorageError(f"items[{position}].latest 必须是数组")
            items.append(item)
        return {
            "version": int(raw.get("version", 1) or 1),
            "updated_at": raw.get("updated_at"),
            "items": items,
        }

    def _read_unlocked(self) -> dict:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _empty_state()
        except (OSError, UnicodeDecodeError) as exc:
            raise WatchlistStorageError(f"无法读取关注列表：{exc}") from exc
        try:
            raw = json.loads(text) if text.strip() else _empty_state()
        except json.JSONDecodeError as exc:
            raise WatchlistStorageError(f"关注列表 JSON 解析失败：{exc}") from exc
        return self._state_from_raw(raw)

    def _write_unlocked(self, state: dict) -> None:
        payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                deadline = time.monotonic() + 5.0
                while True:
                    try:
                        os.replace(temporary, self.path)
                        break
                    except PermissionError as exc:
                        if time.monotonic() >= deadline:
                            raise WatchlistStorageError(
                                f"无法写入关注列表（文件被占用）：{exc}"
                            ) from exc
                        time.sleep(0.05)
            finally:
                if os.path.exists(temporary):
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
        except WatchlistStorageError:
            raise
        except OSError as exc:
            raise WatchlistStorageError(f"无法写入关注列表：{exc}") from exc

    # ---- 读取接口 ---------------------------------------------------
    def load(self) -> dict:
        """读取完整 JSON 状态（含内部字段，不附加 due）。"""
        with self._lock:
            return self._read_unlocked()

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            state = self._read_unlocked()
        item = _find_item(state["items"], str(item_id))
        return copy.deepcopy(item) if item is not None else None

    def list_items(self) -> list[dict]:
        with self._lock:
            state = self._read_unlocked()
        return copy.deepcopy(state["items"])

    def snapshot(self, now: datetime | str | None = None) -> dict:
        """给 API 的列表 + 状态：附带每项 due、count、due_count、now。"""
        current = _coerce_now(now) if now is not None else self.now()
        with self._lock:
            state = self._read_unlocked()
        items: list[dict] = []
        for raw in state["items"]:
            item = copy.deepcopy(raw)
            item["due"] = is_due(raw, current)
            items.append(item)
        return {
            "version": state.get("version", 1),
            "updated_at": state.get("updated_at"),
            "items": items,
            "count": len(items),
            "due_count": sum(1 for item in items if item["due"]),
            "now": to_iso(current),
        }

    def is_due(self, item_id: str, now: datetime | str | None = None) -> bool:
        item = self.get(item_id)
        if item is None:
            raise WatchlistItemNotFoundError(f"关注项不存在：{item_id}")
        return is_due(item, now if now is not None else self.now())

    def list_due(self, now: datetime | str | None = None) -> list[dict]:
        current = _coerce_now(now) if now is not None else self.now()
        with self._lock:
            state = self._read_unlocked()
        return [copy.deepcopy(item) for item in state["items"] if is_due(item, current)]

    # ---- 增删 -------------------------------------------------------
    def _new_id(self, existing: set[str]) -> str:
        while True:
            candidate = "wl_" + uuid.uuid4().hex[:12]
            if candidate not in existing:
                return candidate

    def add(
        self,
        topic: str,
        *,
        label: str | None = None,
        interval_hours: float | None = DEFAULT_INTERVAL_HOURS,
        max_results: int | None = None,
    ) -> dict:
        clean_topic = normalize_topic(topic)
        key = topic_key(clean_topic)
        clean_label = _clean_label(label, clean_topic)
        hours = _validate_interval(interval_hours)
        limit = _validate_max_results(max_results, self.default_max_results)
        with self._exclusive():
            state = self._read_unlocked()
            for existing in state["items"]:
                if topic_key(existing.get("topic")) == key:
                    raise DuplicateWatchlistError(
                        f"该 topic 已在关注列表中：{existing.get('topic')}"
                    )
            now = self.now()
            stamp = to_iso(now)
            item = {
                "id": self._new_id({str(row.get("id")) for row in state["items"]}),
                "topic": clean_topic,
                "label": clean_label,
                "interval_hours": hours,
                "max_results": limit,
                "created_at": stamp,
                "last_refresh_at": None,
                "last_attempt_at": None,
                # 新关注项立即到期：下一次 due-only / 强制刷新就会抓取首批结果。
                "next_refresh_at": stamp,
                "latest": [],
                "last_error": None,
            }
            state["items"].append(item)
            state["version"] = 1
            state["updated_at"] = stamp
            self._write_unlocked(state)
            return copy.deepcopy(item)

    def remove(self, item_id: str) -> dict:
        with self._exclusive():
            state = self._read_unlocked()
            existing = _find_item(state["items"], str(item_id))
            if existing is None:
                raise WatchlistItemNotFoundError(f"关注项不存在：{item_id}")
            removed = copy.deepcopy(existing)
            state["items"] = [
                item for item in state["items"] if item.get("id") != existing.get("id")
            ]
            state["updated_at"] = to_iso(self.now())
            self._write_unlocked(state)
            return removed

    # ---- 刷新 -------------------------------------------------------
    def _record_success(self, item_id: str, latest: list[dict]) -> dict | None:
        with self._exclusive():
            state = self._read_unlocked()
            item = _find_item(state["items"], item_id)
            if item is None:
                return None
            now = self.now()
            stamp = to_iso(now)
            hours = _validate_interval(item.get("interval_hours"))
            item["latest"] = copy.deepcopy(latest)
            item["last_error"] = None
            item["last_refresh_at"] = stamp
            item["last_attempt_at"] = stamp
            item["next_refresh_at"] = to_iso(now + timedelta(hours=hours))
            state["updated_at"] = stamp
            self._write_unlocked(state)
            return copy.deepcopy(item)

    def _record_failure(self, item_id: str, error: str) -> dict | None:
        with self._exclusive():
            state = self._read_unlocked()
            item = _find_item(state["items"], item_id)
            if item is None:
                return None
            now = self.now()
            stamp = to_iso(now)
            hours = _validate_interval(item.get("interval_hours"))
            # 保留旧 latest 与 last_refresh_at，仅记录失败并顺延下一次尝试。
            item["last_error"] = error[:MAX_ERROR_CHARS]
            item["last_attempt_at"] = stamp
            item["next_refresh_at"] = to_iso(now + timedelta(hours=hours))
            state["updated_at"] = stamp
            self._write_unlocked(state)
            return copy.deepcopy(item)

    def _outcome(self, item: Mapping[str, Any], status: str, **extra: Any) -> dict:
        outcome = {
            "id": item.get("id"),
            "topic": item.get("topic"),
            "label": item.get("label"),
            "status": status,
            "due": bool(extra.pop("due", False)),
            "error": None,
            "result_count": len(item.get("latest") or []),
            "next_refresh_at": item.get("next_refresh_at"),
        }
        outcome.update(extra)
        return outcome

    def refresh(self, *, force: bool = False, item_id: str | None = None) -> dict:
        """刷新到期项；``force=True`` 时忽略到期时间。``item_id`` 可只刷单项。

        网络异常不会向外抛出，而是进入返回值的 ``outcomes`` 并返回
        ``ok=False``；只有参数/存储错误或指定 id 不存在才抛异常。
        同一路径的刷新调用会串行执行，避免对 arXiv 并发轰炸。
        """
        with self._refresh_lock:
            state = self.load()
            now = self.now()
            all_items = state["items"]
            if item_id is not None:
                wanted = str(item_id)
                single = _find_item(all_items, wanted)
                if single is None:
                    raise WatchlistItemNotFoundError(f"关注项不存在：{item_id}")
                candidates = [single]
            else:
                candidates = all_items
            targets: list[dict] = []
            outcomes_by_id: dict[str, dict] = {}
            for raw in candidates:
                due_now = is_due(raw, now)
                if force or due_now:
                    targets.append(raw)
                else:
                    outcomes_by_id[str(raw.get("id"))] = self._outcome(
                        raw, "skipped", due=due_now, error=None
                    )

            for raw in targets:
                item_id_value = str(raw.get("id"))
                due_now = is_due(raw, now)
                max_results = _validate_max_results(
                    raw.get("max_results"), self.default_max_results
                )
                try:
                    payload = self.fetcher(str(raw.get("topic") or ""), max_results)
                    rows = _results_from_payload(payload)
                    latest = _normalise_results(rows, max_results)
                except Exception as exc:  # 网络/解析错误都只影响这一项
                    error = _error_text(exc)
                    updated = self._record_failure(item_id_value, error)
                    if updated is None:
                        outcomes_by_id[item_id_value] = self._outcome(
                            raw, "removed", due=due_now
                        )
                    else:
                        outcomes_by_id[item_id_value] = self._outcome(
                            updated,
                            "failed",
                            due=due_now,
                            error=error,
                            result_count=len(updated.get("latest") or []),
                        )
                else:
                    updated = self._record_success(item_id_value, latest)
                    if updated is None:
                        outcomes_by_id[item_id_value] = self._outcome(
                            raw, "removed", due=due_now
                        )
                    else:
                        outcomes_by_id[item_id_value] = self._outcome(
                            updated, "refreshed", due=due_now
                        )

            outcomes = [
                outcomes_by_id[str(raw.get("id"))]
                for raw in candidates
                if str(raw.get("id")) in outcomes_by_id
            ]
            succeeded = sum(1 for row in outcomes if row["status"] == "refreshed")
            failed = sum(1 for row in outcomes if row["status"] == "failed")
            skipped = sum(1 for row in outcomes if row["status"] in ("skipped", "removed"))
            return {
                "ok": failed == 0,
                "force": bool(force),
                "item_id": item_id,
                "checked_at": to_iso(now),
                "attempted": succeeded + failed,
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "outcomes": outcomes,
            }

    def refresh_item(self, item_id: str, *, force: bool = True) -> dict:
        """刷新单个关注项；默认强制（不因未到期而跳过）。"""
        return self.refresh(force=force, item_id=item_id)

    def refresh_due(self, *, force: bool = False) -> dict:
        """刷新全部到期项；``force=True`` 等价于刷新全部。"""
        return self.refresh(force=force)


# ---- 模块级便捷函数（每次按路径创建/复用同一把锁） -------------------


def load_watchlist(path: str | Path = DEFAULT_WATCHLIST_PATH) -> dict:
    return WatchlistStore(path).load()


def add_watch(
    topic: str,
    *,
    label: str | None = None,
    interval_hours: float = DEFAULT_INTERVAL_HOURS,
    max_results: int | None = None,
    path: str | Path = DEFAULT_WATCHLIST_PATH,
) -> dict:
    return WatchlistStore(path).add(
        topic, label=label, interval_hours=interval_hours, max_results=max_results
    )


def remove_watch(item_id: str, *, path: str | Path = DEFAULT_WATCHLIST_PATH) -> dict:
    return WatchlistStore(path).remove(item_id)


def refresh_watchlist(
    *,
    force: bool = False,
    item_id: str | None = None,
    path: str | Path = DEFAULT_WATCHLIST_PATH,
    fetcher: Callable[[str, int], Any] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict:
    return WatchlistStore(path, fetcher=fetcher, clock=clock).refresh(
        force=force, item_id=item_id
    )


def default_watchlist_path() -> Path:
    """默认数据路径；可用环境变量 ``WATCHLIST_PATH`` 覆盖（便于部署）。"""
    override = os.getenv("WATCHLIST_PATH", "").strip()
    return Path(override) if override else DEFAULT_WATCHLIST_PATH


_DEFAULT_STORE_GUARD = threading.Lock()
_DEFAULT_STORE: WatchlistStore | None = None


def default_watchlist_store() -> WatchlistStore:
    """进程级默认仓库（路径由 :func:`default_watchlist_path` 决定）。"""
    global _DEFAULT_STORE
    path = default_watchlist_path()
    with _DEFAULT_STORE_GUARD:
        if _DEFAULT_STORE is None or _DEFAULT_STORE.path != path:
            _DEFAULT_STORE = WatchlistStore(path)
        return _DEFAULT_STORE


# ---- 可选后台守护线程 ------------------------------------------------


class WatchlistScheduler:
    """按固定轮询间隔调用 ``store.refresh(force=...)`` 的守护线程。

    每轮都会重新做 time-based due 判断（``refresh(force=False)`` 只抓到期项），
    所以轮询间隔只决定检查频率，不决定每个关注项的 ``interval_hours``。
    启动后立即检查一次，之后每隔 ``interval_seconds`` 再检查。
    """

    def __init__(
        self,
        store: WatchlistStore,
        *,
        interval_seconds: float = DEFAULT_POLL_SECONDS,
        force: bool = False,
    ) -> None:
        interval = float(interval_seconds)
        if not math.isfinite(interval) or interval <= 0:
            raise WatchlistValidationError("interval_seconds 必须是正数")
        self.store = store
        self.interval_seconds = interval
        self.force = bool(force)
        self._state_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_run_at: str | None = None
        self._last_error: str | None = None
        self._last_summary: dict | None = None
        self._cycles = 0

    def start(self) -> bool:
        """启动线程；已在运行时返回 False（幂等）。"""
        with self._state_lock:
            if (
                self._thread is not None
                and self._thread.is_alive()
                and not self._stop_event.is_set()
            ):
                return False
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._run,
                name="hybridmind-watchlist-refresher",
                daemon=True,
            )
            self._thread.start()
            return True

    def _run(self) -> None:
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                summary = self.store.refresh(force=self.force)
                with self._state_lock:
                    self._last_summary = summary
                    self._last_error = (
                        None
                        if summary.get("ok")
                        else f"{summary.get('failed', 0)} 个关注项刷新失败"
                    )
            except Exception as exc:  # 存储损坏等：记录后下一轮继续尝试
                with self._state_lock:
                    self._last_error = _error_text(exc)
            finally:
                with self._state_lock:
                    self._last_run_at = to_iso(_utcnow())
                    self._cycles += 1
            stop_event.wait(self.interval_seconds)

    def stop(self, timeout: float | None = 5.0) -> bool:
        """请求停止并等待线程退出；返回线程是否已停止。"""
        self._stop_event.set()
        thread = self._thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout)
        return not (thread is not None and thread.is_alive())

    def is_running(self) -> bool:
        thread = self._thread
        return bool(
            thread is not None and thread.is_alive() and not self._stop_event.is_set()
        )

    def status(self) -> dict:
        with self._state_lock:
            return {
                "running": self.is_running(),
                "enabled": True,
                "interval_seconds": self.interval_seconds,
                "force": self.force,
                "last_run_at": self._last_run_at,
                "last_error": self._last_error,
                "cycles": self._cycles,
                "last_summary": copy.deepcopy(self._last_summary),
            }


_SCHEDULER_GUARD = threading.Lock()
_SCHEDULER: WatchlistScheduler | None = None


def start_watchlist_scheduler(
    store: WatchlistStore | None = None,
    *,
    interval_seconds: float = DEFAULT_POLL_SECONDS,
    force: bool = False,
) -> WatchlistScheduler:
    """启动进程内单例后台刷新线程（仅显式调用时启动）。"""
    global _SCHEDULER
    with _SCHEDULER_GUARD:
        if _SCHEDULER is not None and _SCHEDULER.is_running():
            return _SCHEDULER
        scheduler = WatchlistScheduler(
            store or default_watchlist_store(),
            interval_seconds=interval_seconds,
            force=force,
        )
        scheduler.start()
        _SCHEDULER = scheduler
        return scheduler


def stop_watchlist_scheduler(timeout: float | None = 5.0) -> bool:
    """停止进程内后台刷新线程（未启动时返回 True）。"""
    global _SCHEDULER
    with _SCHEDULER_GUARD:
        scheduler = _SCHEDULER
        _SCHEDULER = None
    if scheduler is None:
        return True
    return scheduler.stop(timeout)


def get_watchlist_scheduler() -> WatchlistScheduler | None:
    return _SCHEDULER


def get_watchlist_scheduler_status() -> dict:
    scheduler = _SCHEDULER
    if scheduler is None:
        return {"running": False, "enabled": False}
    return scheduler.status()


__all__ = [
    "DEFAULT_INTERVAL_HOURS",
    "DEFAULT_MAX_RESULTS",
    "DEFAULT_POLL_SECONDS",
    "DEFAULT_WATCHLIST_PATH",
    "DuplicateWatchlistError",
    "WatchlistError",
    "WatchlistItemNotFoundError",
    "WatchlistScheduler",
    "WatchlistStorageError",
    "WatchlistStore",
    "WatchlistValidationError",
    "add_watch",
    "default_watchlist_path",
    "default_watchlist_store",
    "due_items",
    "fetch_arxiv",
    "get_watchlist_scheduler",
    "get_watchlist_scheduler_status",
    "is_due",
    "load_watchlist",
    "normalize_topic",
    "parse_iso",
    "refresh_watchlist",
    "remove_watch",
    "start_watchlist_scheduler",
    "stop_watchlist_scheduler",
    "to_iso",
    "topic_key",
]
