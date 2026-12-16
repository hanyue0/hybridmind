"""按到期时间刷新 arXiv 关注列表（可交给 Task Scheduler / cron 周期运行）。

用法（在仓库根目录）::

    .\\.venv\\Scripts\\python.exe scripts\\refresh_watchlist.py --due-only
    .\\.venv\\Scripts\\python.exe scripts\\refresh_watchlist.py --force
    .\\.venv\\Scripts\\python.exe scripts\\refresh_watchlist.py --item-id wl_xxx
    .\\.venv\\Scripts\\python.exe scripts\\refresh_watchlist.py --due-only --dry-run
    .\\.venv\\Scripts\\python.exe scripts\\refresh_watchlist.py --due-only --json

默认（不传 ``--force``）就是只刷到期项；``--due-only`` 可显式写出，适合调度器。
退出码：0 成功或没有到期项，1 有单项刷新失败（错误已写入 last_error），
2 参数/文件/存储错误。脚本只使用关注列表实际需要的网络请求，``--dry-run``
完全不访问网络。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tracking.watchlist import (  # noqa: E402
    DEFAULT_WATCHLIST_PATH,
    WatchlistError,
    WatchlistStore,
    is_due,
    to_iso,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="刷新 HybridMind arXiv 关注列表：默认只刷新到期的关注项。"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--due-only",
        action="store_true",
        help="只刷新 next_refresh_at 已到期的关注项（不传 --force 时的默认行为）",
    )
    mode.add_argument(
        "--force",
        action="store_true",
        help="忽略到期时间，强制刷新全部（或 --item-id 指定的单项）",
    )
    parser.add_argument("--item-id", default=None, help="只处理指定关注项 id")
    parser.add_argument(
        "--path", default=str(DEFAULT_WATCHLIST_PATH), help="关注列表 JSON 文件路径"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只打印到期/将刷新的项目，不联网、不写盘"
    )
    parser.add_argument(
        "--json", action="store_true", help="把结果作为 JSON 输出到 stdout（便于日志采集）"
    )
    return parser


def _dry_run(
    store: WatchlistStore,
    args: argparse.Namespace,
    out: TextIO,
) -> int:
    state = store.load()
    now = store.now()
    items = list(state.get("items") or [])
    if args.item_id:
        selected = [item for item in items if item.get("id") == args.item_id]
        if not selected:
            print(f"[watchlist] 关注项不存在：{args.item_id}", file=sys.stderr)
            return 2
    else:
        selected = items
    rows = []
    for item in selected:
        due_now = is_due(item, now)
        rows.append(
            {
                "id": item.get("id"),
                "topic": item.get("topic"),
                "label": item.get("label"),
                "due": due_now,
                "will_refresh": bool(args.force or due_now),
                "next_refresh_at": item.get("next_refresh_at"),
            }
        )
    payload = {
        "dry_run": True,
        "mode": "force" if args.force else "due-only",
        "checked_at": to_iso(now),
        "items": rows,
        "will_refresh": sum(1 for row in rows if row["will_refresh"]),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
    else:
        print(
            f"[watchlist] dry-run（{'force' if args.force else 'due-only'}）"
            f" checked_at={payload['checked_at']} will_refresh={payload['will_refresh']}",
            file=out,
        )
        for row in rows:
            mark = "REFRESH" if row["will_refresh"] else "SKIP"
            print(
                f"  [{mark}] {row['id']} | {row['topic']} | due={row['due']}"
                f" | next={row['next_refresh_at']}",
                file=out,
            )
    return 0


def main(
    argv: list[str] | None = None,
    *,
    store: WatchlistStore | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """CLI 入口；``store`` 可注入临时仓库（测试用 fake fetcher，不联网）。"""
    args = build_parser().parse_args(argv)
    stdout = out or sys.stdout
    stderr = err or sys.stderr
    repository = store if store is not None else WatchlistStore(args.path)

    if args.dry_run:
        return _dry_run(repository, args, stdout)

    try:
        summary = repository.refresh(force=args.force, item_id=args.item_id)
    except WatchlistError as exc:
        print(f"[watchlist] 错误：{exc}", file=stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2), file=stdout)
    else:
        mode_label = "force（全部/指定项）" if args.force else "due-only（仅到期）"
        print(
            f"[watchlist] mode={mode_label} checked_at={summary['checked_at']}"
            f" attempted={summary['attempted']} succeeded={summary['succeeded']}"
            f" failed={summary['failed']} skipped={summary['skipped']}",
            file=stdout,
        )
        for outcome in summary.get("outcomes") or []:
            status = outcome.get("status")
            if status == "refreshed":
                print(
                    f"  [OK] {outcome.get('id')} | {outcome.get('topic')} ->"
                    f" {outcome.get('result_count')} 条 | next={outcome.get('next_refresh_at')}",
                    file=stdout,
                )
            elif status == "failed":
                print(
                    f"  [FAIL] {outcome.get('id')} | {outcome.get('topic')} |"
                    f" {outcome.get('error')}（已保留旧结果）",
                    file=stdout,
                )
            elif status == "skipped":
                print(
                    f"  [SKIP] {outcome.get('id')} | {outcome.get('topic')} | 未到期"
                    f" | next={outcome.get('next_refresh_at')}",
                    file=stdout,
                )
            else:
                print(
                    f"  [{str(status).upper()}] {outcome.get('id')} | {outcome.get('topic')}",
                    file=stdout,
                )
        print(
            f"[watchlist] done ok={summary['ok']}（失败 {summary['failed']} 项）",
            file=stdout,
        )
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
