"""D12 测试：arXiv 关注列表持久化、到期判断、刷新、API、调度线程与 CLI。

全部使用临时 JSON 路径、假时钟与 fake fetcher，不访问真实 arXiv 网络。
"""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.tracking import (
    DEFAULT_WATCHLIST_PATH,
    DuplicateWatchlistError,
    WatchlistItemNotFoundError,
    WatchlistScheduler,
    WatchlistStorageError,
    WatchlistStore,
    WatchlistValidationError,
    add_watch,
    due_items,
    fetch_arxiv,
    get_watchlist_scheduler,
    get_watchlist_scheduler_status,
    is_due,
    load_watchlist,
    refresh_watchlist,
    remove_watch,
    stop_watchlist_scheduler,
    to_iso,
    topic_key,
)
from app.web.watchlist_routes import attach_watchlist_routes

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
ISO_NOW = "2026-12-16T12:00:00Z"


def _load_cli_module():
    script = ROOT / "scripts" / "refresh_watchlist.py"
    spec = importlib.util.spec_from_file_location("watchlist_cli_for_tests", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


CLI = _load_cli_module()


class MutableClock:
    def __init__(self, value: datetime = NOW):
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs) -> None:
        self.value = self.value + timedelta(**kwargs)


class FakeFetcher:
    """可编程 fetcher：不联网；记录调用参数并返回仿 search_arxiv 的字典。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.error: Exception | None = None
        self.rows = [
            {
                "arxiv_id": "2401.00001",
                "title": "Retrieval First",
                "year": 2024,
                "summary": "a" * 500,
                "abs_url": "https://arxiv.org/abs/2401.00001",
            },
            {
                "arxiv_id": "2401.00002",
                "title": "Retrieval Second",
                "year": 2023,
                "summary": "short summary",
                "abs_url": "",
            },
            {
                "arxiv_id": "2401.00001",
                "title": "Duplicate Entry",
                "year": 2024,
                "summary": "duplicate should be dropped",
                "abs_url": "https://arxiv.org/abs/2401.00001",
            },
            {
                "arxiv_id": "2401.00003",
                "title": "Retrieval Third",
                "year": 2025,
                "summary": "third",
                "abs_url": "https://arxiv.org/abs/2401.00003",
            },
        ]

    def __call__(self, topic: str, max_results: int):
        self.calls.append((topic, max_results))
        if self.error is not None:
            raise self.error
        return {"query": topic, "results": copy.deepcopy(self.rows)}


class WatchlistTestBase(unittest.TestCase):
    def setUp(self) -> None:
        # 清理可能遗留的进程级调度线程，保证测试互不影响。
        stop_watchlist_scheduler(timeout=3.0)
        self.addCleanup(stop_watchlist_scheduler, 3.0)
        self.tmp = TemporaryDirectory(prefix="hybridmind-watchlist-")
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.path = self.tmp_path / "watchlist.json"
        self.clock = MutableClock()
        self.fetcher = FakeFetcher()

    def make_store(self, path=None, fetcher=None, clock=None) -> WatchlistStore:
        return WatchlistStore(
            path or self.path,
            fetcher=fetcher or self.fetcher,
            clock=clock or self.clock,
        )

    @staticmethod
    def wait_until(predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())


class WatchlistStoreTest(WatchlistTestBase):
    def test_add_persists_schema_and_is_immediately_due(self):
        item = self.make_store().add(
            "  Retrieval \t Augmented  Generation ",
            label="  RAG   进展 ",
            interval_hours=12,
            max_results=2,
        )
        self.assertTrue(item["id"].startswith("wl_"))
        self.assertEqual(item["topic"], "Retrieval Augmented Generation")
        self.assertEqual(item["label"], "RAG 进展")
        self.assertEqual(item["interval_hours"], 12.0)
        self.assertEqual(item["max_results"], 2)
        self.assertEqual(item["created_at"], ISO_NOW)
        self.assertIsNone(item["last_refresh_at"])
        self.assertIsNone(item["last_attempt_at"])
        self.assertEqual(item["next_refresh_at"], ISO_NOW)
        self.assertEqual(item["latest"], [])
        self.assertIsNone(item["last_error"])
        self.assertNotIn("due", item)  # due 是读快照时计算的瞬时状态，不落盘

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(raw["updated_at"], ISO_NOW)
        self.assertEqual(len(raw["items"]), 1)
        self.assertEqual(raw["items"][0]["id"], item["id"])

        reloaded = self.make_store().get(item["id"])
        self.assertEqual(reloaded["topic"], item["topic"])
        snapshot = self.make_store().snapshot()
        self.assertEqual(snapshot["count"], 1)
        self.assertEqual(snapshot["due_count"], 1)
        self.assertEqual(snapshot["now"], ISO_NOW)
        self.assertTrue(snapshot["items"][0]["due"])

    def test_dedupe_topic_ignores_case_whitespace_and_fullwidth(self):
        store = self.make_store()
        first = store.add("RAG Survey")
        for duplicate in (
            "  rag   survey ",
            "RAG\nSurvey",
            "ＲＡＧ　Ｓｕｒｖｅｙ",
        ):
            with self.subTest(duplicate=duplicate):
                with self.assertRaises(DuplicateWatchlistError):
                    store.add(duplicate)
        self.assertEqual([item["id"] for item in store.list_items()], [first["id"]])
        self.assertEqual(store.snapshot()["count"], 1)

    def test_validation_errors(self):
        store = self.make_store()
        cases = [
            ("   ", {}),
            ("topic", {"interval_hours": 0}),
            ("topic", {"interval_hours": -1}),
            ("topic", {"interval_hours": float("nan")}),
            ("topic", {"max_results": 0}),
            ("topic", {"max_results": 21}),
            ("topic", {"label": "x" * 121}),
            ("x" * 201, {}),
        ]
        for topic, kwargs in cases:
            with self.subTest(topic=topic, kwargs=kwargs):
                with self.assertRaises(WatchlistValidationError):
                    store.add(topic, **kwargs)
        self.assertFalse(self.path.exists())
        with self.assertRaises(WatchlistValidationError):
            store.add(123)  # type: ignore[arg-type]

    def test_remove_persists_and_missing_id_raises(self):
        store = self.make_store()
        first = store.add("alpha")
        second = store.add("beta")
        removed = store.remove(first["id"])
        self.assertEqual(removed["id"], first["id"])
        self.assertEqual([item["id"] for item in store.list_items()], [second["id"]])
        self.assertEqual([item["id"] for item in self.make_store().load()["items"]], [second["id"]])
        with self.assertRaises(WatchlistItemNotFoundError):
            store.remove(first["id"])

    def test_is_due_boundaries_and_due_items(self):
        self.assertTrue(is_due({"next_refresh_at": to_iso(NOW)}, NOW))
        self.assertFalse(
            is_due({"next_refresh_at": to_iso(NOW + timedelta(seconds=1))}, NOW)
        )
        self.assertTrue(
            is_due({"next_refresh_at": to_iso(NOW - timedelta(seconds=1))}, NOW)
        )
        self.assertTrue(is_due({"next_refresh_at": None}, NOW))
        self.assertTrue(is_due({"next_refresh_at": "not-a-date"}, NOW))
        self.assertTrue(is_due({"next_refresh_at": to_iso(NOW)}, to_iso(NOW)))
        self.assertFalse(is_due({"next_refresh_at": to_iso(NOW + timedelta(hours=1))}, to_iso(NOW)))
        items = [
            {"id": "due", "next_refresh_at": to_iso(NOW)},
            {"id": "later", "next_refresh_at": to_iso(NOW + timedelta(minutes=1))},
            {"id": "missing", "next_refresh_at": None},
        ]
        self.assertEqual([row["id"] for row in due_items(items, NOW)], ["due", "missing"])
        store = self.make_store()
        store.add("alpha", interval_hours=1)
        self.assertEqual(len(store.list_due()), 1)
        self.assertTrue(store.is_due(store.list_items()[0]["id"]))

    def test_refresh_due_success_updates_latest_and_schedule(self):
        store = self.make_store()
        item = store.add("Retrieval Augmented Generation", interval_hours=6, max_results=2)
        summary = store.refresh()
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["attempted"], 1)
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["skipped"], 0)
        self.assertEqual(summary["outcomes"][0]["status"], "refreshed")
        self.assertEqual(self.fetcher.calls, [("Retrieval Augmented Generation", 2)])

        stored = store.get(item["id"])
        self.assertEqual(len(stored["latest"]), 2)
        self.assertEqual(
            [row["arxiv_id"] for row in stored["latest"]], ["2401.00001", "2401.00002"]
        )
        first, second = stored["latest"]
        self.assertEqual(set(first), {"title", "arxiv_id", "year", "summary", "url"})
        self.assertEqual(first["title"], "Retrieval First")
        self.assertEqual(first["year"], 2024)
        self.assertLessEqual(len(first["summary"]), 321)
        self.assertTrue(first["summary"].endswith("…"))
        self.assertEqual(first["url"], "https://arxiv.org/abs/2401.00001")
        self.assertEqual(second["url"], "https://arxiv.org/abs/2401.00002")
        self.assertEqual(stored["last_refresh_at"], ISO_NOW)
        self.assertEqual(stored["last_attempt_at"], ISO_NOW)
        self.assertEqual(stored["next_refresh_at"], "2026-12-16T18:00:00Z")
        self.assertIsNone(stored["last_error"])
        self.assertFalse(store.snapshot()["items"][0]["due"])
        self.assertEqual(store.snapshot()["due_count"], 0)

        self.clock.advance(hours=5, minutes=59)
        not_due = store.refresh()
        self.assertTrue(not_due["ok"])
        self.assertEqual(not_due["attempted"], 0)
        self.assertEqual(not_due["skipped"], 1)
        self.assertEqual(not_due["outcomes"][0]["status"], "skipped")
        self.assertEqual(len(self.fetcher.calls), 1)

        self.clock.advance(minutes=1)
        self.assertTrue(store.snapshot()["items"][0]["due"])
        again = store.refresh()
        self.assertEqual(again["succeeded"], 1)
        self.assertEqual(len(self.fetcher.calls), 2)

    def test_force_refresh_and_single_item_selection(self):
        store = self.make_store()
        first = store.add("alpha", interval_hours=24)
        second = store.add("beta", interval_hours=24)
        forced = store.refresh(force=True)
        self.assertEqual(forced["succeeded"], 2)
        self.assertEqual(len(self.fetcher.calls), 2)
        self.assertFalse(store.is_due(first["id"]))

        skipped = store.refresh(item_id=first["id"])
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["attempted"], 0)
        self.assertEqual(len(self.fetcher.calls), 2)

        single = store.refresh_item(second["id"])
        self.assertTrue(single["force"])
        self.assertEqual(single["succeeded"], 1)
        self.assertEqual(self.fetcher.calls[-1], ("beta", 8))
        with self.assertRaises(WatchlistItemNotFoundError):
            store.refresh(force=True, item_id="wl_missing")

    def test_refresh_failure_keeps_old_latest_and_recovers(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=6)
        self.assertTrue(store.refresh()["ok"])
        before = store.get(item["id"])
        old_latest = copy.deepcopy(before["latest"])
        self.clock.advance(hours=6)
        self.fetcher.error = RuntimeError("arXiv timeout")

        summary = store.refresh()
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["attempted"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["succeeded"], 0)
        outcome = summary["outcomes"][0]
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(outcome["error"], "RuntimeError: arXiv timeout")
        self.assertEqual(outcome["result_count"], len(old_latest))

        after = store.get(item["id"])
        self.assertEqual(after["latest"], old_latest)
        self.assertEqual(after["last_refresh_at"], before["last_refresh_at"])
        self.assertEqual(after["last_attempt_at"], "2026-12-16T18:00:00Z")
        self.assertIn("arXiv timeout", after["last_error"])
        self.assertEqual(after["next_refresh_at"], "2026-12-17T00:00:00Z")
        self.assertFalse(store.snapshot()["items"][0]["due"])

        self.clock.advance(hours=6)
        self.fetcher.error = None
        self.fetcher.rows = [
            {
                "arxiv_id": "2501.00001",
                "title": "Fresh After Recovery",
                "year": 2025,
                "summary": "recovered",
                "abs_url": "https://arxiv.org/abs/2501.00001",
            }
        ]
        recovered = store.refresh()
        self.assertTrue(recovered["ok"])
        final = store.get(item["id"])
        self.assertIsNone(final["last_error"])
        self.assertEqual(final["last_refresh_at"], "2026-12-17T00:00:00Z")
        self.assertEqual([row["title"] for row in final["latest"]], ["Fresh After Recovery"])

    def test_first_refresh_failure_keeps_empty_latest_and_records_error(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=24)
        self.fetcher.error = ConnectionError("offline")
        summary = store.refresh()
        self.assertFalse(summary["ok"])
        stored = store.get(item["id"])
        self.assertEqual(stored["latest"], [])
        self.assertIsNone(stored["last_refresh_at"])
        self.assertIsNotNone(stored["last_attempt_at"])
        self.assertIn("ConnectionError: offline", stored["last_error"])
        self.assertEqual(stored["next_refresh_at"], "2026-12-17T12:00:00Z")
        self.assertFalse(store.snapshot()["items"][0]["due"])

    def test_malformed_fetcher_payload_is_recorded_as_failure(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=1)
        store.fetcher = lambda topic, max_results: {"unexpected": []}
        summary = store.refresh()
        self.assertFalse(summary["ok"])
        self.assertIn("results", store.get(item["id"])["last_error"])
        self.clock.advance(hours=1)
        store.fetcher = lambda topic, max_results: {"results": "not-a-list"}
        self.assertFalse(store.refresh()["ok"])
        self.assertIn("列表", store.get(item["id"])["last_error"])

    def test_persistence_across_store_instances_and_no_temp_files(self):
        store1 = self.make_store()
        first = store1.add("alpha", interval_hours=1)
        store2 = self.make_store()
        second = store2.add("beta", interval_hours=2)
        self.assertEqual(
            {item["id"] for item in self.make_store().list_items()},
            {first["id"], second["id"]},
        )
        store2.refresh(force=True)
        reloaded = self.make_store().load()
        self.assertTrue(all(item["last_refresh_at"] == ISO_NOW for item in reloaded["items"]))
        self.assertTrue(all(len(item["latest"]) == 3 for item in reloaded["items"]))
        leftovers = [p.name for p in self.tmp_path.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertEqual([p.name for p in self.tmp_path.iterdir()], ["watchlist.json"])

    def test_missing_file_and_corrupt_file(self):
        nested = self.tmp_path / "nested" / "deeper" / "watchlist.json"
        store = WatchlistStore(nested, fetcher=self.fetcher, clock=self.clock)
        self.assertEqual(store.load()["items"], [])
        snapshot = store.snapshot()
        self.assertEqual(snapshot["count"], 0)
        self.assertEqual(snapshot["due_count"], 0)
        added = store.add("created under nested path")
        self.assertTrue(nested.exists())
        self.assertEqual(store.get(added["id"])["topic"], "created under nested path")

        self.path.write_text("{not valid json", encoding="utf-8")
        bad = self.make_store()
        with self.assertRaises(WatchlistStorageError):
            bad.load()
        with self.assertRaises(WatchlistStorageError):
            bad.snapshot()
        with self.assertRaises(WatchlistStorageError):
            bad.add("cannot read")

    def test_module_level_helpers(self):
        item = add_watch(
            "wrapper topic",
            label="Wrapper",
            interval_hours=3,
            max_results=1,
            path=self.path,
        )
        self.assertEqual(load_watchlist(self.path)["items"][0]["id"], item["id"])
        summary = refresh_watchlist(
            path=self.path, fetcher=self.fetcher, clock=self.clock, force=True
        )
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(self.fetcher.calls, [("wrapper topic", 1)])
        removed = remove_watch(item["id"], path=self.path)
        self.assertEqual(removed["id"], item["id"])
        self.assertEqual(load_watchlist(self.path)["items"], [])

    def test_default_watchlist_file_schema(self):
        state = load_watchlist(DEFAULT_WATCHLIST_PATH)
        self.assertEqual(state["version"], 1)
        self.assertGreaterEqual(len(state["items"]), 1)
        required = {
            "id",
            "topic",
            "label",
            "interval_hours",
            "created_at",
            "last_refresh_at",
            "next_refresh_at",
            "latest",
            "last_error",
        }
        for item in state["items"]:
            self.assertTrue(required.issubset(item), item)
            self.assertTrue(item["id"])
            self.assertTrue(item["topic"])
            self.assertIsInstance(item["latest"], list)
        topics = [topic_key(item["topic"]) for item in state["items"]]
        self.assertEqual(len(topics), len(set(topics)))

    def test_fetch_arxiv_reuses_existing_search_function(self):
        with patch("app.tools.arxiv.search_arxiv") as search:
            search.side_effect = [
                {"results": [], "count": 0},
                {"results": [{"arxiv_id": "2401.00001"}], "count": 1},
            ]
            payload = fetch_arxiv("Retrieval Augmented Generation", 3)
        self.assertEqual(search.call_count, 2)
        first_kwargs = search.call_args_list[0].kwargs
        second_kwargs = search.call_args_list[1].kwargs
        self.assertEqual(first_kwargs["mode"], "and")
        self.assertEqual(second_kwargs["mode"], "or")
        self.assertEqual(first_kwargs["sort_by"], "submittedDate")
        self.assertEqual(first_kwargs["max_results"], 3)
        self.assertEqual(payload["fallback"], "and_empty_to_or")
        self.assertEqual(payload["watchlist_topic"], "Retrieval Augmented Generation")
        self.assertTrue(search.call_args_list[0].args[0])


class WatchlistRoutesTest(WatchlistTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.store = self.make_store()
        self.app = FastAPI()
        attach_watchlist_routes(self.app, store=self.store, auto_start=False)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_api_add_dedupe_refresh_and_delete_flow(self):
        response = self.client.get("/api/arxiv/watchlist")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 0)
        self.assertEqual(body["due_count"], 0)
        self.assertEqual(body["items"], [])
        self.assertEqual(body["now"], ISO_NOW)
        self.assertEqual(body["source"], "watchlist.json")
        self.assertFalse(body["scheduler"]["running"])
        self.assertFalse(body["scheduler"]["enabled"])

        response = self.client.post(
            "/api/arxiv/watchlist",
            json={
                "topic": "RAG Survey",
                "label": "RAG 关注",
                "interval_hours": 12,
                "max_results": 2,
            },
        )
        self.assertEqual(response.status_code, 201)
        added = response.json()
        self.assertTrue(added["ok"])
        item_id = added["item"]["id"]
        self.assertEqual(added["count"], 1)
        self.assertEqual(added["due_count"], 1)
        self.assertTrue(added["item"]["due"])
        self.assertEqual(added["item"]["label"], "RAG 关注")

        duplicate = self.client.post(
            "/api/arxiv/watchlist", json={"query": "  rag   survey "}
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertIn("已在关注列表", duplicate.json()["detail"])
        blank = self.client.post("/api/arxiv/watchlist", json={"topic": "  "})
        self.assertEqual(blank.status_code, 400)
        missing = self.client.post("/api/arxiv/watchlist", json={})
        self.assertEqual(missing.status_code, 400)
        invalid = self.client.post(
            "/api/arxiv/watchlist", json={"topic": "x", "interval_hours": 0}
        )
        self.assertEqual(invalid.status_code, 422)

        listed = self.client.get("/api/arxiv/watchlist").json()
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["due_count"], 1)
        self.assertEqual(listed["items"][0]["latest"], [])

        # 无 body 的 POST 也能工作；只刷到期项。
        refreshed = self.client.post("/api/arxiv/watchlist/refresh")
        self.assertEqual(refreshed.status_code, 200)
        summary = refreshed.json()
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(len(self.fetcher.calls), 1)
        after = self.client.get("/api/arxiv/watchlist").json()
        self.assertEqual(len(after["items"][0]["latest"]), 2)
        self.assertFalse(after["items"][0]["due"])
        self.assertEqual(after["due_count"], 0)
        self.assertEqual(after["items"][0]["last_refresh_at"], ISO_NOW)

        skipped = self.client.post("/api/arxiv/watchlist/refresh").json()
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["attempted"], 0)
        self.assertEqual(len(self.fetcher.calls), 1)

        forced_body = self.client.post(
            "/api/arxiv/watchlist/refresh", json={"force": True}
        ).json()
        self.assertEqual(forced_body["succeeded"], 1)
        self.assertEqual(len(self.fetcher.calls), 2)
        forced_query = self.client.post("/api/arxiv/watchlist/refresh?force=true").json()
        self.assertEqual(forced_query["succeeded"], 1)
        self.assertEqual(len(self.fetcher.calls), 3)

        deleted = self.client.delete(f"/api/arxiv/watchlist/{item_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["ok"])
        self.assertEqual(deleted.json()["deleted"], item_id)
        self.assertEqual(deleted.json()["count"], 0)
        self.assertEqual(self.client.get("/api/arxiv/watchlist").json()["count"], 0)
        self.assertEqual(
            self.client.delete(f"/api/arxiv/watchlist/{item_id}").status_code, 404
        )

    def test_api_refresh_item_selection_and_not_found(self):
        first = self.store.add("alpha", interval_hours=24)
        second = self.store.add("beta", interval_hours=24)

        one = self.client.post(
            "/api/arxiv/watchlist/refresh", json={"item_id": first["id"]}
        ).json()
        self.assertEqual(one["succeeded"], 1)
        self.assertEqual(one["skipped"], 0)
        self.assertEqual(self.fetcher.calls, [("alpha", 8)])

        skipped = self.client.post(
            "/api/arxiv/watchlist/refresh", json={"item_id": first["id"]}
        ).json()
        self.assertEqual(skipped["skipped"], 1)
        self.assertEqual(skipped["attempted"], 0)
        self.assertEqual(len(self.fetcher.calls), 1)

        forced = self.client.post(
            "/api/arxiv/watchlist/refresh",
            json={"item_id": second["id"], "force": True},
        ).json()
        self.assertEqual(forced["succeeded"], 1)
        self.assertEqual(self.fetcher.calls[-1], ("beta", 8))
        self.assertFalse(self.store.is_due(second["id"]))

        missing = self.client.post(
            "/api/arxiv/watchlist/refresh",
            json={"item_id": "wl_missing", "force": True},
        )
        self.assertEqual(missing.status_code, 404)

    def test_api_failure_keeps_latest_and_reports_error(self):
        item = self.store.add("alpha", interval_hours=6)
        self.client.post("/api/arxiv/watchlist/refresh")
        before = self.store.get(item["id"])
        self.clock.advance(hours=6)
        self.fetcher.error = RuntimeError("network down")
        response = self.client.post("/api/arxiv/watchlist/refresh")
        self.assertEqual(response.status_code, 200)
        summary = response.json()
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["outcomes"][0]["error"], "RuntimeError: network down")
        listed = self.client.get("/api/arxiv/watchlist").json()
        current = listed["items"][0]
        self.assertEqual(current["latest"], before["latest"])
        self.assertEqual(current["last_refresh_at"], before["last_refresh_at"])
        self.assertIn("network down", current["last_error"])
        self.assertFalse(current["due"])

    def test_attach_without_auto_start_does_not_spawn_scheduler(self):
        self.assertIsNone(get_watchlist_scheduler())
        self.assertFalse(get_watchlist_scheduler_status()["running"])
        fresh = FastAPI()
        attach_watchlist_routes(fresh, store=self.make_store(), auto_start=False)
        self.assertIsNone(get_watchlist_scheduler())
        self.assertFalse(get_watchlist_scheduler_status()["running"])
        self.client.get("/api/arxiv/watchlist")
        self.assertIsNone(get_watchlist_scheduler())


class WatchlistSchedulerTest(WatchlistTestBase):
    def test_scheduler_thread_refreshes_due_items_and_stops(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=24)
        scheduler = WatchlistScheduler(store, interval_seconds=60)
        self.addCleanup(scheduler.stop, 3.0)

        self.assertTrue(scheduler.start())
        self.assertFalse(scheduler.start())  # 幂等
        self.assertTrue(
            self.wait_until(
                lambda: store.get(item["id"])["last_refresh_at"] is not None
                and scheduler.status()["cycles"] >= 1
            )
        )
        status = scheduler.status()
        self.assertTrue(status["running"])
        self.assertTrue(status["enabled"])
        self.assertEqual(status["interval_seconds"], 60.0)
        self.assertGreaterEqual(status["cycles"], 1)
        self.assertEqual(status["last_summary"]["succeeded"], 1)
        self.assertIsNone(status["last_error"])
        self.assertIsNotNone(status["last_run_at"])
        self.assertEqual(len(self.fetcher.calls), 1)
        self.assertFalse(store.snapshot()["items"][0]["due"])
        self.assertTrue(scheduler._thread is not None and scheduler._thread.daemon)

        self.assertTrue(scheduler.stop(5.0))
        self.assertFalse(scheduler.is_running())
        self.assertFalse(scheduler.status()["running"])

    def test_attach_auto_start_opt_in_reports_status_and_can_stop(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=24)
        app = FastAPI()
        attach_watchlist_routes(app, store=store, auto_start=True, poll_seconds=60)
        self.addCleanup(stop_watchlist_scheduler, 3.0)
        self.assertTrue(
            self.wait_until(
                lambda: store.get(item["id"])["last_refresh_at"] is not None
                and get_watchlist_scheduler_status().get("cycles", 0) >= 1
            )
        )
        self.assertIsNotNone(get_watchlist_scheduler())
        with TestClient(app) as client:
            body = client.get("/api/arxiv/watchlist").json()
            self.assertTrue(body["scheduler"]["running"])
            self.assertEqual(body["scheduler"]["interval_seconds"], 60.0)
            self.assertEqual(body["scheduler"]["cycles"], 1)
            self.assertEqual(body["scheduler"]["last_summary"]["succeeded"], 1)
        self.assertTrue(stop_watchlist_scheduler(5.0))
        with TestClient(app) as client:
            body = client.get("/api/arxiv/watchlist").json()
            self.assertFalse(body["scheduler"]["running"])


class WatchlistCliTest(WatchlistTestBase):
    def test_cli_dry_run_uses_path_without_network(self):
        early = MutableClock(datetime(2020, 1, 1, tzinfo=timezone.utc))
        store = self.make_store(clock=early)
        item = store.add("alpha", interval_hours=1)
        before = self.path.read_text(encoding="utf-8")
        out = io.StringIO()
        code = CLI.main(
            [
                "--due-only",
                "--dry-run",
                "--json",
                "--path",
                str(self.path),
            ],
            out=out,
            err=io.StringIO(),
        )
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["mode"], "due-only")
        self.assertEqual(payload["will_refresh"], 1)
        self.assertEqual(payload["items"][0]["id"], item["id"])
        self.assertTrue(payload["items"][0]["due"])
        self.assertEqual(self.fetcher.calls, [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_cli_due_only_force_failure_and_missing_item(self):
        store = self.make_store()
        item = store.add("alpha", interval_hours=24)

        out = io.StringIO()
        code = CLI.main(["--due-only"], store=store, out=out, err=io.StringIO())
        self.assertEqual(code, 0)
        self.assertEqual(len(self.fetcher.calls), 1)
        self.assertIn("[OK]", out.getvalue())
        self.assertIn("succeeded=1", out.getvalue())

        out2 = io.StringIO()
        code = CLI.main(["--due-only", "--json"], store=store, out=out2, err=io.StringIO())
        self.assertEqual(code, 0)
        payload2 = json.loads(out2.getvalue())
        self.assertEqual(payload2["skipped"], 1)
        self.assertEqual(payload2["attempted"], 0)
        self.assertEqual(len(self.fetcher.calls), 1)

        out3 = io.StringIO()
        code = CLI.main(["--force", "--json"], store=store, out=out3, err=io.StringIO())
        self.assertEqual(code, 0)
        payload3 = json.loads(out3.getvalue())
        self.assertTrue(payload3["force"])
        self.assertEqual(payload3["succeeded"], 1)
        self.assertEqual(len(self.fetcher.calls), 2)

        # 把时钟拨到下一个到期点，失败时退出码 1 且旧结果仍在。
        before = store.get(item["id"])
        self.clock.advance(hours=24)
        self.fetcher.error = RuntimeError("offline")
        out4 = io.StringIO()
        code = CLI.main(["--due-only"], store=store, out=out4, err=io.StringIO())
        self.assertEqual(code, 1)
        self.assertIn("[FAIL]", out4.getvalue())
        self.assertIn("offline", store.get(item["id"])["last_error"])
        self.assertEqual(store.get(item["id"])["latest"], before["latest"])

        err = io.StringIO()
        code = CLI.main(
            ["--force", "--item-id", "wl_missing"], store=store, out=io.StringIO(), err=err
        )
        self.assertEqual(code, 2)
        self.assertIn("不存在", err.getvalue())


if __name__ == "__main__":
    unittest.main()
