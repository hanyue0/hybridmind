"""arXiv 关注列表 API 路由（D12）。

主程序只需：

    from app.web.watchlist_routes import attach_watchlist_routes
    attach_watchlist_routes(app)

路由（统一前缀 ``/api/arxiv``）：

- ``GET    /api/arxiv/watchlist``            列表 + 到期状态 + 调度器状态
- ``POST   /api/arxiv/watchlist``            添加关注（重复 topic 返回 409）
- ``DELETE /api/arxiv/watchlist/{id}``       删除关注
- ``POST   /api/arxiv/watchlist/refresh``    刷新到期项 / ``force`` 强制刷新

刷新接口是同步 ``def``，FastAPI 会把它放进线程池执行，不阻塞事件循环。
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field

from ..tracking.watchlist import (
    DEFAULT_POLL_SECONDS,
    MAX_INTERVAL_HOURS,
    MAX_LABEL_LENGTH,
    MAX_RESULTS_LIMIT,
    MAX_TOPIC_LENGTH,
    DuplicateWatchlistError,
    WatchlistError,
    WatchlistItemNotFoundError,
    WatchlistStore,
    WatchlistValidationError,
    default_watchlist_store,
    get_watchlist_scheduler,
    is_due,
    start_watchlist_scheduler,
)

router = APIRouter(prefix="/api/arxiv", tags=["arxiv-watchlist"])


class WatchlistAddRequest(BaseModel):
    topic: str | None = Field(default=None, max_length=MAX_TOPIC_LENGTH)
    # 兼容前端使用 query 作为字段名；与 topic 同时给时以 topic 为准。
    query: str | None = Field(default=None, max_length=MAX_TOPIC_LENGTH)
    label: str | None = Field(default=None, max_length=MAX_LABEL_LENGTH)
    interval_hours: float | None = Field(default=None, gt=0, le=MAX_INTERVAL_HOURS)
    max_results: int | None = Field(default=None, ge=1, le=MAX_RESULTS_LIMIT)


class WatchlistRefreshRequest(BaseModel):
    force: bool = False
    item_id: str | None = Field(default=None, max_length=80)


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _poll_seconds_from_env() -> float:
    raw = os.getenv("WATCHLIST_POLL_SECONDS", "").strip()
    if not raw:
        return DEFAULT_POLL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_POLL_SECONDS
    return value if value > 0 else DEFAULT_POLL_SECONDS


def _store_for(request: Request) -> WatchlistStore:
    store = getattr(request.app.state, "watchlist_store", None)
    return store if store is not None else default_watchlist_store()


def _scheduler_payload(request: Request) -> dict:
    scheduler = getattr(request.app.state, "watchlist_scheduler", None)
    if scheduler is None:
        candidate = get_watchlist_scheduler()
        store = getattr(request.app.state, "watchlist_store", None)
        if candidate is not None and (
            store is None
            or Path(candidate.store.path).resolve() == Path(store.path).resolve()
        ):
            scheduler = candidate
    if scheduler is None:
        return {"running": False, "enabled": False}
    return scheduler.status()


def _http_error(exc: WatchlistError) -> HTTPException:
    if isinstance(exc, DuplicateWatchlistError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, WatchlistItemNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, WatchlistValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


@router.get("/watchlist")
def get_watchlist(request: Request) -> dict:
    store = _store_for(request)
    try:
        payload = store.snapshot()
    except WatchlistError as exc:
        raise _http_error(exc) from exc
    payload["source"] = store.path.name
    payload["scheduler"] = _scheduler_payload(request)
    return payload


@router.post("/watchlist", status_code=201)
def add_watchlist_item(payload: WatchlistAddRequest, request: Request) -> dict:
    store = _store_for(request)
    topic = (
        payload.topic
        if payload.topic is not None and payload.topic.strip()
        else payload.query
    )
    try:
        item = store.add(
            topic,
            label=payload.label,
            interval_hours=payload.interval_hours,
            max_results=payload.max_results,
        )
        snapshot = store.snapshot()
    except WatchlistError as exc:
        raise _http_error(exc) from exc
    item["due"] = is_due(item, snapshot["now"])
    return {
        "ok": True,
        "item": item,
        "count": snapshot["count"],
        "due_count": snapshot["due_count"],
        "server_time": snapshot["now"],
    }


@router.post("/watchlist/refresh")
def refresh_watchlist_endpoint(
    request: Request,
    payload: WatchlistRefreshRequest | None = Body(default=None),
    force: bool = False,
    item_id: str | None = None,
) -> dict:
    """刷新到期项；``force=true``（query 或 JSON body）时忽略到期时间。"""
    force_flag = bool(force or (payload is not None and payload.force))
    target_id = item_id or (payload.item_id if payload is not None else None)
    store = _store_for(request)
    try:
        return store.refresh(force=force_flag, item_id=target_id)
    except WatchlistError as exc:
        raise _http_error(exc) from exc


@router.delete("/watchlist/{item_id}")
def delete_watchlist_item(item_id: str, request: Request) -> dict:
    store = _store_for(request)
    try:
        removed = store.remove(item_id)
        snapshot = store.snapshot()
    except WatchlistError as exc:
        raise _http_error(exc) from exc
    return {
        "ok": True,
        "deleted": removed.get("id"),
        "item": removed,
        "count": snapshot["count"],
    }


def attach_watchlist_routes(
    app,
    store: WatchlistStore | None = None,
    *,
    auto_start: bool | None = None,
    poll_seconds: float | None = None,
):
    """把关注列表路由挂到 FastAPI 应用，返回 ``app`` 便于链式调用。

    - ``store`` 省略时使用 :func:`default_watchlist_store`（路径可用环境变量
      ``WATCHLIST_PATH`` 覆盖）。
    - 后台线程**默认不启动**、导入时也不会启动。传 ``auto_start=True`` 或设置
      环境变量 ``WATCHLIST_AUTO_REFRESH=1`` 才会启动；轮询间隔默认 300 秒，
      可用 ``poll_seconds`` 或 ``WATCHLIST_POLL_SECONDS`` 调整。
    - 多 worker 部署时每个 worker 都会有一个调度线程；此时建议保持本开关关闭，
      改用单实例运行 ``scripts/refresh_watchlist.py --due-only``。
    """
    if store is not None:
        app.state.watchlist_store = store
    elif getattr(app.state, "watchlist_store", None) is None:
        app.state.watchlist_store = default_watchlist_store()

    if not getattr(app.state, "watchlist_routes_attached", False):
        app.include_router(router)
        app.state.watchlist_routes_attached = True

    if auto_start is None:
        auto_start = _env_flag("WATCHLIST_AUTO_REFRESH")
    if auto_start:
        seconds = poll_seconds if poll_seconds is not None else _poll_seconds_from_env()
        app.state.watchlist_scheduler = start_watchlist_scheduler(
            app.state.watchlist_store, interval_seconds=seconds
        )
    elif getattr(app.state, "watchlist_scheduler", None) is None:
        app.state.watchlist_scheduler = None
    return app


__all__ = ["attach_watchlist_routes", "router"]
