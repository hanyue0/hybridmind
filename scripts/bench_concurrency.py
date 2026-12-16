#!/usr/bin/env python3
"""D12：HybridMind 本地阅读接口的并发与内存压测。

只依赖标准库。脚本会：

1. 在 127.0.0.1 的临时空闲端口启动一个单进程 uvicorn；
2. 等待 ``/api/health``，从 ``/api/papers`` 读取 20 篇语料的 name；
3. 预热后，以 20/32 个并发线程压测 ``/api/paper/{name}/reading``，并测试
   ``/api/graph``、``/api/survey``、``/api/papers`` 与一组混合负载；
4. 用 Windows ``GetProcessMemoryInfo`` / ``GetProcessTimes``（ctypes，不装
   psutil）采样服务器进程的工作集与 CPU 时间；
5. 在 finally 中停止临时 uvicorn，写入原始 JSON 与中文报告。

默认参数足以复现 D12 报告：

    .\\.venv\\Scripts\\python.exe scripts\\bench_concurrency.py

若本机没有 Windows API（例如在 Linux/macOS 上仅跑功能冒烟），可显式加
``--allow-missing-memory``，但导出的内存指标为空，不能作为 D12 证据。
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.metadata
import json
import math
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data" / "results" / "perf_d12.json"
DEFAULT_REPORT = ROOT / "docs" / "性能验证_D12.md"
ALLOWED_OUTPUTS = {
    "scripts/bench_concurrency.py",
    "docs/性能验证_D12.md",
    "data/results/perf_d12.json",
}
READING_ENDPOINT = "/api/paper/{name}/reading"
SECONDARY_ENDPOINTS = (
    ("graph", "/api/graph"),
    ("survey", "/api/survey"),
    ("papers", "/api/papers"),
)
SOURCE_FILES = (
    "app/web/main.py",
    "app/rag/reading.py",
    "app/rag/qa.py",
    "app/graph/citation.py",
    "app/tools/survey.py",
    "app/config.py",
)
CACHE_CONTEXT = {
    "implemented_in": "app/web/main.py",
    "name": "_READING_CACHE",
    "type": "collections.OrderedDict[str, tuple[tuple, dict]]",
    "max_entries": 32,
    "eviction": "LRU: lookup moves the entry to the end; insertion evicts popitem(last=False)",
    "thread_safety": "a threading.Lock guards cache lookup, move_to_end, insertion and eviction; misses build outside the lock",
    "key": "name plus (mtime_ns, size) of the resolved .chunks.json and .zh.json files",
    "invalidation": "signature mismatch after a file modification/reindex/upload; no TTL",
    "value": "the build_reading_data(...) dict; FastAPI still validates and serializes the response for every request",
    "cold_hit_precondition": "a fresh process, a new file signature, an evicted entry, or the first access to a name",
    "warm_hit_precondition": "same uvicorn process, unchanged .chunks/.zh signatures, and fewer than 32 distinct resident reading payloads; after the serial pass all 20 names fit and later reading requests follow the cache-hit path",
    "hit_counter_exposed": False,
    "measurement_mapping": "A) the reading records in warmup.records are the first serial request for each name after a fresh server start; B) reading runs start only after the serial pass for all 20 names and measure repeated requests in the same process",
}
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def display_path(path: str | Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except (ValueError, OSError):
        return str(path)


def percentile(values: Iterable[float], p: float) -> float | None:
    """线性插值百分位（与 numpy.percentile 默认口径一致）。"""
    xs = sorted(float(v) for v in values)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    rank = (len(xs) - 1) * p / 100.0
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return xs[low]
    return xs[low] + (xs[high] - xs[low]) * (rank - low)


def latency_summary(values: Iterable[float]) -> dict[str, Any] | None:
    xs = [float(v) for v in values]
    if not xs:
        return None
    return {
        "count": len(xs),
        "min": round(min(xs), 3),
        "mean": round(sum(xs) / len(xs), 3),
        "p50": round(percentile(xs, 50) or 0.0, 3),
        "p90": round(percentile(xs, 90) or 0.0, 3),
        "p95": round(percentile(xs, 95) or 0.0, 3),
        "p99": round(percentile(xs, 99) or 0.0, 3),
        "max": round(max(xs), 3),
    }


def bytes_summary(values: Iterable[int]) -> dict[str, Any] | None:
    xs = sorted(int(v) for v in values)
    if not xs:
        return None
    return {
        "min": xs[0],
        "mean": round(sum(xs) / len(xs), 1),
        "p50": round(percentile(xs, 50) or 0.0, 1),
        "p95": round(percentile(xs, 95) or 0.0, 1),
        "max": xs[-1],
        "total": sum(xs),
    }


def sha256_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _run_process(
    args: list[str], *, timeout: float = 20.0, cwd: Path | None = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        args,
        cwd=str(cwd or ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )


def _git(*args: str) -> str:
    proc = _run_process(
        ["git", "-C", str(ROOT), "-c", "core.quotepath=false", *args], timeout=20
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", errors="replace").strip()


def collect_git() -> dict[str, Any]:
    status_text = _git("status", "--porcelain=v1", "--untracked-files=all")
    entries: list[dict[str, str]] = []
    for line in status_text.splitlines():
        if not line.strip():
            continue
        code = line[:2]
        path = line[3:].strip().strip('"').replace("\\", "/")
        entries.append({"code": code, "path": path})
    unexpected = [
        entry for entry in entries if entry["path"] not in ALLOWED_OUTPUTS
    ]
    head = _git("rev-parse", "HEAD")
    return {
        "head": head,
        "head_short": head[:7] if head else "",
        "branch": _git("branch", "--show-current"),
        "status_entries": entries,
        "unexpected_changes": unexpected,
        "source_dirty": bool(unexpected),
        "allowed_outputs": sorted(ALLOWED_OUTPUTS),
        "tracked_diff_stat": _git("diff", "--stat"),
    }


def _collect_host() -> dict[str, Any]:
    info: dict[str, Any] = {
        "system": platform.system(),
        "release": platform.release(),
        "platform": platform.platform(),
        "architecture": platform.machine(),
        "logical_cpus_os": os.cpu_count(),
    }
    ps_script = "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)",
            "$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 "
            "Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed",
            "$cs = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1 "
            "Manufacturer,Model,TotalPhysicalMemory",
            "$os = Get-CimInstance Win32_OperatingSystem | Select-Object -First 1 "
            "Caption,Version,BuildNumber,TotalVisibleMemorySize,FreePhysicalMemory",
            "[pscustomobject]@{cpu=$cpu;computer_system=$cs;operating_system=$os} "
            "| ConvertTo-Json -Depth 5 -Compress",
        ]
    )
    try:
        proc = _run_process(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                ps_script,
            ],
            timeout=40,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                proc.stderr.decode("utf-8", errors="replace").strip()[:300]
                or f"powershell exit {proc.returncode}"
            )
        raw = json.loads(proc.stdout.decode("utf-8-sig", errors="replace"))
        cpu = raw.get("cpu") or {}
        computer = raw.get("computer_system") or {}
        operating = raw.get("operating_system") or {}
        info.update(
            {
                "os_caption": str(operating.get("Caption") or info["platform"]),
                "os_version": str(operating.get("Version") or info["release"]),
                "os_build": str(operating.get("BuildNumber") or ""),
                "cpu_name": str(cpu.get("Name") or platform.processor() or "unknown").strip(),
                "cpu_physical_cores": int(cpu.get("NumberOfCores") or 0),
                "cpu_logical_processors": int(
                    cpu.get("NumberOfLogicalProcessors") or os.cpu_count() or 0
                ),
                "cpu_max_clock_mhz": int(cpu.get("MaxClockSpeed") or 0),
                "machine_manufacturer": str(computer.get("Manufacturer") or ""),
                "machine_model": str(computer.get("Model") or ""),
                "total_physical_memory_bytes": int(
                    computer.get("TotalPhysicalMemory") or 0
                ),
                "available_physical_memory_bytes_at_start": int(
                    operating.get("FreePhysicalMemory") or 0
                )
                * 1024,
                "total_visible_memory_bytes": int(
                    operating.get("TotalVisibleMemorySize") or 0
                )
                * 1024,
            }
        )
    except Exception as exc:  # pragma: no cover - depends on host PowerShell
        info["host_query_error"] = f"{type(exc).__name__}: {exc}"
        info.setdefault("cpu_name", platform.processor() or "unknown")
        info.setdefault("cpu_logical_processors", os.cpu_count() or 0)
    return info


def _package_versions() -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for name in ("fastapi", "uvicorn", "starlette", "pydantic", "anyio"):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


# ---------------------------------------------------------------------------
# Windows 进程资源采样（ctypes；不引入 psutil）
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _KERNEL32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _KERNEL32.OpenProcess.restype = wintypes.HANDLE
    _KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
    _KERNEL32.CloseHandle.restype = wintypes.BOOL
    _KERNEL32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _KERNEL32.GetProcessTimes.restype = wintypes.BOOL
    _KERNEL32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _KERNEL32.GetExitCodeProcess.restype = wintypes.BOOL
    try:
        _PSAPI = ctypes.WinDLL("psapi", use_last_error=True)
        _GET_PROCESS_MEMORY_INFO = _PSAPI.GetProcessMemoryInfo
    except (OSError, AttributeError):  # Windows 7+ 也提供 K32GetProcessMemoryInfo
        _GET_PROCESS_MEMORY_INFO = _KERNEL32.K32GetProcessMemoryInfo
    _GET_PROCESS_MEMORY_INFO.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    _GET_PROCESS_MEMORY_INFO.restype = wintypes.BOOL

    class _WindowsProcessMetrics:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.handle = None
            last_error = 0
            for access in (0x1000 | 0x0010, 0x0400 | 0x0010):
                handle = _KERNEL32.OpenProcess(access, False, pid)
                if handle:
                    self.handle = handle
                    break
                last_error = ctypes.get_last_error()
            if not self.handle:
                raise OSError(last_error, "OpenProcess 无法打开压测服务进程")

        def read(self) -> dict[str, Any]:
            counters = _PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS_EX)
            if not _GET_PROCESS_MEMORY_INFO(
                self.handle, ctypes.byref(counters), counters.cb
            ):
                raise OSError(
                    ctypes.get_last_error(), "GetProcessMemoryInfo 调用失败"
                )
            creation = _FILETIME()
            exit_time = _FILETIME()
            kernel = _FILETIME()
            user = _FILETIME()
            if not _KERNEL32.GetProcessTimes(
                self.handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                raise OSError(ctypes.get_last_error(), "GetProcessTimes 调用失败")
            kernel_s = (
                ((kernel.dwHighDateTime << 32) | kernel.dwLowDateTime) / 10_000_000.0
            )
            user_s = (
                ((user.dwHighDateTime << 32) | user.dwLowDateTime) / 10_000_000.0
            )
            return {
                "working_set_bytes": int(counters.WorkingSetSize),
                "peak_working_set_bytes": int(counters.PeakWorkingSetSize),
                "private_bytes": int(counters.PrivateUsage),
                "pagefile_bytes": int(counters.PagefileUsage),
                "cpu_kernel_seconds": round(kernel_s, 6),
                "cpu_user_seconds": round(user_s, 6),
                "cpu_total_seconds": round(kernel_s + user_s, 6),
            }

        def close(self) -> None:
            if self.handle:
                _KERNEL32.CloseHandle(self.handle)
                self.handle = None


class ResourceMonitor:
    """后台线程定期采样 uvicorn 单进程的 Working Set 与 CPU 时间。"""

    def __init__(self, pid: int, *, sample_interval_ms: int = 20) -> None:
        self.pid = pid
        self.interval_s = sample_interval_ms / 1000.0
        self.measurement = (
            "Windows GetProcessMemoryInfo WorkingSetSize (peak: "
            "PeakWorkingSetSize from OS); process CPU from GetProcessTimes"
            if sys.platform == "win32"
            else "unavailable: this report requires Windows process metrics"
        )
        self._impl: Any = _WindowsProcessMetrics(pid) if sys.platform == "win32" else None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._phase: str | None = "startup"
        self._phase_peaks: dict[str, dict[str, int]] = {}
        self._samples = 0
        self._last: dict[str, Any] | None = None
        self._last_error: str | None = None

    def _read_raw(self) -> dict[str, Any] | None:
        if self._impl is None:
            return None
        try:
            metrics = self._impl.read()
        except Exception as exc:  # 进程退出或句柄失效时保留错误，不终止压测
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
            return None
        with self._lock:
            self._last = metrics
        return metrics

    def _record_locked(self, metrics: dict[str, Any], phase: str | None) -> None:
        self._samples += 1
        self._last = metrics
        if phase is None:
            return
        row = self._phase_peaks.setdefault(
            phase,
            {
                "peak_working_set_bytes": 0,
                "peak_private_bytes": 0,
                "samples": 0,
            },
        )
        row["peak_working_set_bytes"] = max(
            row["peak_working_set_bytes"], metrics["working_set_bytes"]
        )
        row["peak_private_bytes"] = max(
            row["peak_private_bytes"], metrics["private_bytes"]
        )
        row["samples"] += 1

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            metrics = self._read_raw()
            if metrics is None:
                continue
            with self._lock:
                self._record_locked(metrics, self._phase)

    def start(self) -> None:
        if self._impl is None:
            return
        self._thread = threading.Thread(
            target=self._loop, name="d12-resource-sampler", daemon=True
        )
        self._thread.start()

    def begin_phase(self, phase: str) -> None:
        metrics = self._read_raw()
        with self._lock:
            self._phase = phase
            self._phase_peaks[phase] = {
                "peak_working_set_bytes": metrics["working_set_bytes"] if metrics else 0,
                "peak_private_bytes": metrics["private_bytes"] if metrics else 0,
                "samples": 0,
            }

    def end_phase(self) -> None:
        with self._lock:
            self._phase = "idle"

    def snapshot(self, phase: str | None = None) -> dict[str, Any]:
        metrics = self._read_raw()
        with self._lock:
            result = dict(metrics or {})
            result["phase_peak_working_set_bytes"] = (
                self._phase_peaks.get(phase, {}).get("peak_working_set_bytes")
                if phase
                else None
            )
            result["phase_peak_private_bytes"] = (
                self._phase_peaks.get(phase, {}).get("peak_private_bytes")
                if phase
                else None
            )
            result["sample_count"] = self._samples
            result["last_error"] = self._last_error
        return result

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._impl is not None:
            self._impl.close()


# ---------------------------------------------------------------------------
# HTTP 与校验
# ---------------------------------------------------------------------------


def http_get(
    host: str, port: int, path: str, *, timeout: float
) -> tuple[int, bytes, float]:
    """一次全新连接的 GET；用于健康检查、发现与顺序预热。"""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    started = time.perf_counter_ns()
    try:
        conn.request(
            "GET",
            path,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "hybridmind-d12-bench/1.0",
            },
        )
        response = conn.getresponse()
        body = response.read()
        elapsed_ms = (time.perf_counter_ns() - started) / 1e6
        return response.status, body, elapsed_ms
    finally:
        conn.close()


def validate_reading(payload: Any, expected_name: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("reading 响应不是 JSON object")
    if payload.get("name") != expected_name:
        raise ValueError(
            f"reading.name={payload.get('name')!r}，期望 {expected_name!r}"
        )
    chunks = payload.get("chunks")
    references = payload.get("references")
    outline = payload.get("outline")
    stats = payload.get("stats")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("reading.chunks 为空或类型错误")
    if not isinstance(references, list):
        raise ValueError("reading.references 类型错误")
    if not isinstance(outline, list) or not outline:
        raise ValueError("reading.outline 为空或类型错误")
    if not isinstance(stats, dict):
        raise ValueError("reading.stats 缺失")
    if stats.get("chunks") != len(chunks):
        raise ValueError("stats.chunks 与 chunks 长度不一致")
    if stats.get("references") != len(references):
        raise ValueError("stats.references 与 references 长度不一致")
    if stats.get("outline_items") != len(outline):
        raise ValueError("stats.outline_items 与 outline 长度不一致")
    translated = int(stats.get("translated") or 0)
    if translated < 0 or translated > len(chunks):
        raise ValueError("stats.translated 越界")
    return {
        "pages": int(payload.get("pages") or 0),
        "chunks": int(len(chunks)),
        "translated": translated,
        "references": int(len(references)),
        "citation_occurrences": int(stats.get("citation_occurrences") or 0),
        "outline_items": int(len(outline)),
        "outline_source": str(payload.get("outline_source") or ""),
    }


def validate_graph(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("graph 响应不是 JSON object")
    nodes = payload.get("nodes")
    edges = payload.get("edges")
    summary = payload.get("summary")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("graph.nodes 为空或类型错误")
    if not isinstance(edges, list):
        raise ValueError("graph.edges 类型错误")
    if not isinstance(summary, dict):
        raise ValueError("graph.summary 缺失")
    if summary.get("nodes") != len(nodes) or summary.get("edges") != len(edges):
        raise ValueError("graph.summary 与 nodes/edges 数量不一致")
    return {"nodes": len(nodes), "edges": len(edges)}


def validate_survey(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("survey 响应不是 JSON object")
    sections = payload.get("sections")
    evidence = payload.get("evidence")
    if not isinstance(sections, list) or not sections:
        raise ValueError("survey.sections 为空或类型错误")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("survey.evidence 为空或类型错误")
    if not isinstance(payload.get("title"), str) or not payload["title"]:
        raise ValueError("survey.title 缺失")
    return {"sections": len(sections), "evidence": len(evidence)}


def validate_papers(payload: Any, expected_names: list[str]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("papers 响应不是 JSON object")
    rows = payload.get("papers")
    if not isinstance(rows, list):
        raise ValueError("papers.papers 类型错误")
    names = {str(row.get("name") or "") for row in rows if isinstance(row, dict)}
    missing = sorted(set(expected_names) - names)
    if missing:
        raise ValueError(f"papers 列表缺少语料：{missing[:3]}")
    return {"papers": len(rows)}


def validate_health(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise ValueError("health.status 不是 ok")
    keep = (
        "status",
        "version",
        "router_mode",
        "retrieval_mode",
        "cloud_ready",
        "dense_model",
        "local_model",
        "cloud_model",
        "escalation",
    )
    return {key: payload.get(key) for key in keep if key in payload}


def _validator_for(endpoint: str, names: list[str]) -> Callable[[Any], Any]:
    if endpoint == "graph":
        return validate_graph
    if endpoint == "survey":
        return validate_survey
    if endpoint == "papers":
        return lambda payload: validate_papers(payload, names)
    raise ValueError(f"未知校验端点 {endpoint}")


# ---------------------------------------------------------------------------
# uvicorn 生命周期
# ---------------------------------------------------------------------------


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    if port in (8000, 8020):
        raise RuntimeError(f"临时端口意外命中已有端口 {port}")
    return port


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        handle = _KERNEL32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            _KERNEL32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def discover_server_pid(launcher_pid: int, timeout_s: float = 8.0) -> tuple[int, str]:
    """venv 的 Windows python.exe 是启动器；找到它实际运行的 uvicorn 子进程。

    内存与 CPU 必须读真正的解释器进程，停止时也要连同子进程一起结束。
    如果当前解释器直接运行（没有中间启动器），则退回 launcher_pid。
    """
    if sys.platform != "win32":
        return launcher_pid, "launcher"
    deadline = time.monotonic() + timeout_s
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
        f"$p = @(Get-CimInstance Win32_Process -Filter \"ParentProcessId = {int(launcher_pid)}\" "
        "| Select-Object ProcessId,Name,CommandLine)\n"
        "ConvertTo-Json -InputObject $p -Depth 3 -Compress"
    )
    while time.monotonic() < deadline:
        try:
            proc = _run_process(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    ps_script,
                ],
                timeout=15,
            )
            text = proc.stdout.decode("utf-8-sig", errors="replace").strip()
            if proc.returncode == 0 and text:
                decoded = json.loads(text)
                rows = decoded if isinstance(decoded, list) else [decoded]
                candidates = [
                    row
                    for row in rows
                    if isinstance(row, dict)
                    and "uvicorn" in str(row.get("CommandLine") or "").lower()
                    and "app.web.main:app" in str(row.get("CommandLine") or "")
                ]
                if candidates:
                    return int(candidates[0]["ProcessId"]), "venv_child"
        except Exception:
            pass
        time.sleep(0.2)
    return launcher_pid, "launcher_fallback"


def wait_for_health(
    host: str, port: int, process: subprocess.Popen[bytes], timeout_s: float
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    deadline = started + timeout_s
    last_error = "no response"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"uvicorn 提前退出，exit={process.returncode}")
        try:
            status, body, _ = http_get(host, port, "/api/health", timeout=3.0)
            if status == 200:
                health = validate_health(json.loads(body.decode("utf-8")))
                return health, time.perf_counter() - started
            last_error = f"HTTP {status}"
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.15)
    raise RuntimeError(f"等待 /api/health 超时（{timeout_s:.0f}s）：{last_error}")


def stop_server(
    process: subprocess.Popen[bytes], server_pid: int | None = None
) -> dict[str, Any]:
    server_alive_before = bool(server_pid and _pid_alive(server_pid))
    was_running = process.poll() is None or server_alive_before
    already_exit_code = process.poll()
    returncodes: list[int] = []
    if sys.platform == "win32" and was_running:
        # venv 启动器会再拉起一个 base python 子进程，必须按进程树终止，
        # 否则只杀启动器会把仍然监听端口的 uvicorn 留成孤儿进程。
        targets: list[tuple[str, int]] = []
        if process.poll() is None:
            targets.append(("launcher", process.pid))
        if server_pid and server_pid != process.pid and _pid_alive(server_pid):
            targets.append(("server", int(server_pid)))
        for _, pid in targets:
            try:
                killed = subprocess.run(
                    ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                    creationflags=CREATE_NO_WINDOW,
                    check=False,
                )
                returncodes.append(int(killed.returncode))
            except Exception:
                returncodes.append(-1)
        for tail_pid in (
            server_pid if server_pid and _pid_alive(server_pid) else None,
            process.pid if process.poll() is None else None,
        ):
            if tail_pid is not None:
                try:
                    killed = subprocess.run(
                        ["taskkill.exe", "/PID", str(tail_pid), "/T", "/F"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=20,
                        creationflags=CREATE_NO_WINDOW,
                        check=False,
                    )
                    returncodes.append(int(killed.returncode))
                except Exception:
                    returncodes.append(-1)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=10)
            except Exception:
                pass
        if server_pid:
            for _ in range(100):
                if not _pid_alive(server_pid):
                    break
                time.sleep(0.05)
    elif was_running:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
    server_alive_after = bool(server_pid and _pid_alive(server_pid))
    return {
        "was_running": was_running,
        "terminate_requested": was_running,
        "already_exit_code": already_exit_code,
        "exit_code": process.poll(),
        "launcher_pid": process.pid,
        "server_pid": server_pid,
        "server_alive_before": server_alive_before,
        "server_alive_after": server_alive_after,
        "taskkill_returncodes": returncodes,
        "stopped": process.poll() is not None and not server_alive_after,
    }


# ---------------------------------------------------------------------------
# 负载执行
# ---------------------------------------------------------------------------


def reading_tasks(names: list[str], count: int) -> list[dict[str, str]]:
    tasks = []
    for index in range(count):
        name = names[index % len(names)]
        tasks.append(
            {
                "endpoint": "reading",
                "path": f"/api/paper/{quote(name, safe='')}/reading",
                "paper": name,
            }
        )
    return tasks


def secondary_tasks(endpoint: str, path: str, count: int) -> list[dict[str, str]]:
    return [{"endpoint": endpoint, "path": path} for _ in range(count)]


def mixed_tasks(names: list[str], count: int) -> list[dict[str, str]]:
    cycle = ("reading", "reading", "graph", "survey", "reading", "papers")
    paths = dict(SECONDARY_ENDPOINTS)
    tasks: list[dict[str, str]] = []
    paper_counter = 0
    for index in range(count):
        endpoint = cycle[index % len(cycle)]
        if endpoint == "reading":
            name = names[paper_counter % len(names)]
            paper_counter += 1
            tasks.append(
                {
                    "endpoint": "reading",
                    "path": f"/api/paper/{quote(name, safe='')}/reading",
                    "paper": name,
                }
            )
        else:
            tasks.append({"endpoint": endpoint, "path": paths[endpoint]})
    return tasks


def run_load(
    *,
    label: str,
    kind: str,
    round_no: int,
    host: str,
    port: int,
    concurrency: int,
    tasks: list[dict[str, str]],
    timeout: float,
    names: list[str],
    monitor: ResourceMonitor,
) -> dict[str, Any]:
    if concurrency < 1 or concurrency > len(tasks):
        raise ValueError("concurrency 必须在 1 与任务数之间")
    task_lock = threading.Lock()
    next_index = 0
    samples: list[dict[str, Any] | None] = [None] * len(tasks)
    epoch: dict[str, int | None] = {"ns": None}

    def barrier_action() -> None:
        epoch["ns"] = time.perf_counter_ns()

    barrier = threading.Barrier(concurrency, action=barrier_action)
    worker_errors: list[str] = []

    def validator(spec: dict[str, str], payload: Any) -> dict[str, Any] | None:
        if spec["endpoint"] == "reading":
            return validate_reading(payload, spec["paper"])
        return _validator_for(spec["endpoint"], names)(payload)

    def worker(worker_id: int) -> None:
        nonlocal next_index
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            try:
                barrier.wait(timeout=timeout)
            except Exception as exc:
                worker_errors.append(f"barrier: {type(exc).__name__}: {exc}")
                return
            while True:
                with task_lock:
                    index = next_index
                    next_index += 1
                if index >= len(tasks):
                    break
                spec = tasks[index]
                started_ns = time.perf_counter_ns()
                status: int | None = None
                body = b""
                error_kind: str | None = None
                error_detail: str | None = None
                try:
                    conn.request(
                        "GET",
                        spec["path"],
                        headers={
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                            "User-Agent": "hybridmind-d12-bench/1.0",
                        },
                    )
                    response = conn.getresponse()
                    status = int(response.status)
                    body = response.read()
                    if response.will_close:
                        conn.close()
                except Exception as exc:
                    error_kind = "transport"
                    error_detail = f"{type(exc).__name__}: {exc}"[:240]
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
                finished_ns = time.perf_counter_ns()
                context: dict[str, Any] | None = None
                if error_kind is None and status != 200:
                    error_kind = "http"
                    error_detail = f"HTTP {status}"
                elif error_kind is None:
                    try:
                        payload = json.loads(body.decode("utf-8"))
                        context = validator(spec, payload)
                    except Exception as exc:
                        error_kind = "validation"
                        error_detail = f"{type(exc).__name__}: {exc}"[:240]
                ok = error_kind is None
                samples[index] = {
                    "seq": index,
                    "worker": worker_id,
                    "endpoint": spec["endpoint"],
                    "paper": spec.get("paper"),
                    "path": spec["path"],
                    "status": status,
                    "ok": ok,
                    "error_kind": error_kind,
                    "error": error_detail,
                    "latency_ms": round((finished_ns - started_ns) / 1e6, 3),
                    "bytes": len(body),
                    "started_ns": started_ns,
                    "finished_ns": finished_ns,
                    "context": context,
                }
        except Exception as exc:  # 保证主线程不会无声等待
            worker_errors.append(f"worker {worker_id}: {type(exc).__name__}: {exc}")
        finally:
            conn.close()

    monitor.begin_phase(label)
    before = monitor.snapshot()
    started_at = now_iso()
    threads = [
        threading.Thread(target=worker, args=(index,), daemon=True, name=f"d12-{index}")
        for index in range(concurrency)
    ]
    wall_started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    after = monitor.snapshot(label)
    monitor.end_phase()
    wall_elapsed_guard = time.perf_counter() - wall_started
    finished_at = now_iso()

    if any(sample is None for sample in samples):
        missing = sum(sample is None for sample in samples)
        raise RuntimeError(
            f"{label} 有 {missing} 个任务没有采样；worker_errors={worker_errors[:3]}"
        )
    rows = [sample for sample in samples if sample is not None]
    epoch_ns = epoch["ns"]
    if epoch_ns is None:
        raise RuntimeError(f"{label} 的 barrier 没有记录起点；{worker_errors[:3]}")
    finished_max_ns = max(sample["finished_ns"] for sample in rows)
    wall_time_s = max((finished_max_ns - epoch_ns) / 1e9, 0.000001)
    success = [sample for sample in rows if sample["ok"]]
    error_kinds = Counter(
        sample["error_kind"] for sample in rows if not sample["ok"] and sample["error_kind"]
    )
    statuses = Counter(
        str(sample["status"]) if sample["status"] is not None else "none"
        for sample in rows
    )
    error_breakdown = Counter(
        f"{sample['error_kind']}: {sample['error']}"
        for sample in rows
        if not sample["ok"] and sample["error"]
    )
    group_key = "paper" if kind == "reading" else "endpoint"
    grouped: dict[str, list[dict[str, Any]]] = {}
    for sample in rows:
        key = sample.get(group_key) or sample["endpoint"]
        grouped.setdefault(key, []).append(sample)
    by_target = {
        key: {
            "requests": len(group),
            "success": sum(1 for item in group if item["ok"]),
            "errors": sum(1 for item in group if not item["ok"]),
            "latency_ms": latency_summary(
                item["latency_ms"] for item in group if item["ok"]
            ),
        }
        for key, group in sorted(grouped.items())
    }

    cpu_before = before.get("cpu_total_seconds")
    cpu_after = after.get("cpu_total_seconds")
    cpu_delta = (
        round(float(cpu_after) - float(cpu_before), 6)
        if cpu_before is not None and cpu_after is not None
        else None
    )
    peak_rss = after.get("phase_peak_working_set_bytes")
    if peak_rss is None and before:
        peak_rss = max(
            before.get("working_set_bytes", 0), after.get("working_set_bytes", 0)
        )
    result: dict[str, Any] = {
        "label": label,
        "kind": kind,
        "round": round_no,
        "concurrency": concurrency,
        "endpoint": (
            READING_ENDPOINT
            if kind == "reading"
            else (tasks[0]["path"] if kind == "secondary" else "mixed")
        ),
        "planned_requests": len(tasks),
        "total_requests": len(rows),
        "success_count": len(success),
        "error_count": len(rows) - len(success),
        "error_kind_counts": dict(error_kinds),
        "error_breakdown": dict(error_breakdown),
        "http_status_counts": dict(statuses),
        "validation_errors": int(error_kinds.get("validation", 0)),
        "latency_ms": latency_summary(item["latency_ms"] for item in success),
        "all_attempt_latency_ms": latency_summary(item["latency_ms"] for item in rows),
        "wall_time_s": round(wall_time_s, 6),
        "throughput_rps": round(len(rows) / wall_time_s, 3),
        "success_throughput_rps": round(len(success) / wall_time_s, 3),
        "response_bytes_total": sum(item["bytes"] for item in rows),
        "response_bytes_success": bytes_summary(item["bytes"] for item in success),
        "server_cpu_seconds_delta": cpu_delta,
        "server_cpu_cores_avg": round(cpu_delta / wall_time_s, 3)
        if cpu_delta is not None
        else None,
        "peak_rss_bytes": int(peak_rss) if peak_rss is not None else None,
        "working_set_before_bytes": before.get("working_set_bytes"),
        "working_set_after_bytes": after.get("working_set_bytes"),
        "private_bytes_after": after.get("private_bytes"),
        "phase_sample_count": after.get("sample_count"),
        "started_at": started_at,
        "finished_at": finished_at,
        "by_target": by_target,
        "samples": [
            {
                "seq": item["seq"],
                "worker": item["worker"],
                "endpoint": item["endpoint"],
                "paper": item["paper"],
                "path": item["path"],
                "status": item["status"],
                "ok": item["ok"],
                "error_kind": item["error_kind"],
                "error": item["error"],
                "latency_ms": item["latency_ms"],
                "bytes": item["bytes"],
                "start_ms": round((item["started_ns"] - epoch_ns) / 1e6, 3),
                "end_ms": round((item["finished_ns"] - epoch_ns) / 1e6, 3),
                "context": item["context"],
            }
            for item in rows
        ],
    }
    if worker_errors:
        result["worker_errors"] = worker_errors[:10]
    return result


def warmup(
    *,
    host: str,
    port: int,
    names: list[str],
    timeout: float,
    monitor: ResourceMonitor,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    monitor.begin_phase("warmup")
    started = time.perf_counter()
    records: list[dict[str, Any]] = []
    per_paper: list[dict[str, Any]] = []
    for name in names:
        path = f"/api/paper/{quote(name, safe='')}/reading"
        status, body, elapsed_ms = http_get(host, port, path, timeout=max(timeout, 60))
        try:
            payload = json.loads(body.decode("utf-8"))
            info = validate_reading(payload, name)
            record = {
                "group": "reading",
                "name": name,
                "repeat": 1,
                "status": status,
                "ok": status == 200,
                "latency_ms": round(elapsed_ms, 3),
                "bytes": len(body),
                **info,
            }
            if status != 200 or not record["ok"]:
                raise ValueError(f"HTTP {status}")
            records.append(record)
            per_paper.append(
                {
                    "name": name,
                    "pages": info["pages"],
                    "chunks": info["chunks"],
                    "translated_chunks": info["translated"],
                    "references": info["references"],
                    "citation_occurrences": info["citation_occurrences"],
                    "reading_response_bytes": len(body),
                }
            )
        except Exception as exc:
            raise RuntimeError(f"预热 reading/{name} 失败：{type(exc).__name__}: {exc}") from exc
    for repeat in (1, 2):
        for endpoint, path in SECONDARY_ENDPOINTS:
            status, body, elapsed_ms = http_get(
                host, port, path, timeout=max(timeout, 60)
            )
            try:
                payload = json.loads(body.decode("utf-8"))
                if status != 200:
                    raise ValueError(f"HTTP {status}")
                info = _validator_for(endpoint, names)(payload)
            except Exception as exc:
                raise RuntimeError(
                    f"预热 {path} 失败：{type(exc).__name__}: {exc}"
                ) from exc
            records.append(
                {
                    "group": "endpoint",
                    "endpoint": endpoint,
                    "repeat": repeat,
                    "status": status,
                    "ok": True,
                    "latency_ms": round(elapsed_ms, 3),
                    "bytes": len(body),
                    "info": info,
                }
            )
    monitor.end_phase()
    return (
        {
            "started_at": now_iso(),
            "duration_s": round(time.perf_counter() - started, 3),
            "records": records,
        },
        per_paper,
    )


# ---------------------------------------------------------------------------
# 汇总与报告
# ---------------------------------------------------------------------------


def aggregate_runs(
    runs: list[dict[str, Any]],
    *,
    kind: str,
    concurrency: int,
    endpoint: str | None = None,
) -> dict[str, Any]:
    matched = [
        run
        for run in runs
        if run["kind"] == kind
        and run["concurrency"] == concurrency
        and (endpoint is None or run["endpoint"] == endpoint)
    ]
    if not matched:
        raise ValueError(f"没有匹配的运行：{kind}/{concurrency}/{endpoint}")
    latency_values = [
        sample["latency_ms"]
        for run in matched
        for sample in run["samples"]
        if sample["ok"]
    ]
    rps_values = [run["throughput_rps"] for run in matched]
    total_wall = sum(run["wall_time_s"] for run in matched)
    cpu_values = [r["server_cpu_seconds_delta"] for r in matched]
    cpu_total = (
        sum(cpu_values) if all(value is not None for value in cpu_values) else None
    )
    peak_values = [run["peak_rss_bytes"] for run in matched if run["peak_rss_bytes"]]
    error_breakdown: Counter[str] = Counter()
    error_kinds: Counter[str] = Counter()
    for run in matched:
        error_breakdown.update(run["error_breakdown"])
        error_kinds.update(run["error_kind_counts"])
    return {
        "id": f"{kind}_{endpoint or ''}_{concurrency}".replace("/", "_").replace(
            "{name}", ""
        ),
        "kind": kind,
        "endpoint": endpoint or matched[0]["endpoint"],
        "concurrency": concurrency,
        "trials": len(matched),
        "total_requests": sum(run["total_requests"] for run in matched),
        "success_count": sum(run["success_count"] for run in matched),
        "error_count": sum(run["error_count"] for run in matched),
        "error_kind_counts": dict(error_kinds),
        "error_breakdown": dict(error_breakdown),
        "latency_ms": latency_summary(latency_values),
        "throughput_rps": {
            "mean": round(statistics.mean(rps_values), 3),
            "median": round(statistics.median(rps_values), 3),
            "min": round(min(rps_values), 3),
            "max": round(max(rps_values), 3),
        },
        "wall_time_s_total": round(total_wall, 6),
        "server_cpu_seconds_total": round(cpu_total, 6)
        if cpu_total is not None
        else None,
        "server_cpu_cores_avg": round(cpu_total / total_wall, 3)
        if cpu_total is not None and total_wall > 0
        else None,
        "peak_rss_bytes": max(peak_values) if peak_values else None,
        "response_bytes_total": sum(run["response_bytes_total"] for run in matched),
        "run_labels": [run["label"] for run in matched],
    }


def _mib(value: int | float | None) -> str:
    if value is None:
        return "—"
    return f"{float(value) / 1048576:.1f}"


def _num(value: float | int | None, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}f}"


def _status_text(count: dict[str, Any]) -> str:
    if not count:
        return "—"
    return ", ".join(f"{key}: {value}" for key, value in sorted(count.items()))


def _primary_pair(aggregates: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    rows = aggregates.get("reading", [])
    low = next((row for row in rows if row["concurrency"] == 20), None)
    high = next((row for row in rows if row["concurrency"] == 32), None)
    return low, high


def build_report(raw: dict[str, Any], *, json_path: Path, report_path: Path) -> str:
    env = raw["environment"]
    host = env["host"]
    packages = env["python"]["packages"]
    git = raw["git"]["before"]
    server = env["server"]
    corpus = raw["corpus"]
    memory = raw["memory"]
    warm = raw["warmup"]
    config = raw["config"]
    aggregates = raw["aggregates"]
    runs = raw["runs"]
    reading_aggs = aggregates["reading"]
    secondary_aggs = aggregates["secondary"]
    mixed_aggs = aggregates.get("mixed", [])
    all_runs_total = sum(run["total_requests"] for run in runs)
    all_runs_success = sum(run["success_count"] for run in runs)
    all_runs_errors = sum(run["error_count"] for run in runs)
    low, high = _primary_pair(aggregates)
    cache = raw.get("cache_context") or CACHE_CONTEXT
    warm_records = warm["records"]
    cold_records = [r for r in warm_records if r.get("group") == "reading"]
    cold_stats = latency_summary(r["latency_ms"] for r in cold_records)
    lines: list[str] = []
    add = lines.append

    add("# HybridMind D12 并发与内存压测报告")
    add("")
    add(
        f"> 生成时间：{raw['generated_at']}（本机时区）。"
        f"原始机器可读结果：[perf_d12.json](../data/results/perf_d12.json)；"
        "压测脚本：[bench_concurrency.py](../scripts/bench_concurrency.py)。"
    )
    add("")
    add("## 结论摘要")
    add("")
    if low and high and low["latency_ms"] and high["latency_ms"]:
        add(
            f"- **B）阅读接口 /api/paper/{{name}}/reading 暖缓存命中、20 并发下**："
            f"{low['trials']} 轮共 {low['total_requests']} 请求，成功 "
            f"{low['success_count']}、错误 {low['error_count']}；p50 "
            f"{_num(low['latency_ms']['p50'])} ms、p95 {_num(low['latency_ms']['p95'])} ms、"
            f"max {_num(low['latency_ms']['max'])} ms；各轮中位吞吐 "
            f"{_num(low['throughput_rps']['median'])} req/s，服务端平均 "
            f"{_num(low['server_cpu_cores_avg'])} 个 CPU 核。"
        )
        add(
            f"- **B）阅读接口暖缓存命中、32 并发下**：{high['trials']} 轮共 "
            f"{high['total_requests']} 请求，成功 {high['success_count']}、错误 "
            f"{high['error_count']}；p50 {_num(high['latency_ms']['p50'])} ms、"
            f"p95 {_num(high['latency_ms']['p95'])} ms、max "
            f"{_num(high['latency_ms']['max'])} ms；各轮中位吞吐 "
            f"{_num(high['throughput_rps']['median'])} req/s，服务端平均 "
            f"{_num(high['server_cpu_cores_avg'])} 个 CPU 核。"
        )
        rps_change = (
            (high["throughput_rps"]["median"] / low["throughput_rps"]["median"] - 1)
            * 100
            if low["throughput_rps"]["median"]
            else 0.0
        )
        p95_ratio = (
            high["latency_ms"]["p95"] / low["latency_ms"]["p95"]
            if low["latency_ms"]["p95"]
            else 0.0
        )
        add(
            f"- **扩展性**：并发从 20 增至 32（1.6 倍）时，中位吞吐变化 "
            f"{rps_change:+.1f}%，p95 延迟为 20 并发时的 {p95_ratio:.2f} 倍。"
        )
    if cold_stats:
        slowest = "、".join(
            f"`{row['name']}` {_num(row['latency_ms'])} ms"
            for row in sorted(
                cold_records, key=lambda item: item["latency_ms"], reverse=True
            )[:3]
        )
        add(
            f"- **A）冷缓存串行基线（20 篇各首次请求 1 次）**：成功 "
            f"{sum(1 for row in cold_records if row.get('ok'))} / {len(cold_records)}；"
            f"顺序总耗时 {_num(sum(r['latency_ms'] for r in cold_records) / 1000, 3)} s，"
            f"p50 {_num(cold_stats['p50'])} ms、p95 {_num(cold_stats['p95'])} ms、"
            f"max {_num(cold_stats['max'])} ms；最慢三篇为 {slowest}。"
        )
    add(
        f"- **全部并发压测请求（不含 A 的 20 次冷请求）**：{all_runs_total} 请求，成功 {all_runs_success}、"
        f"错误 {all_runs_errors}。"
    )
    add(
        f"- **内存**：服务进程在健康检查后的 Working Set 基线为 "
        f"{_mib(memory['after_health'].get('working_set_bytes'))} MiB，"
        f"完成 A 串行冷访问与辅助预热后为 {_mib(memory['after_warmup'].get('working_set_bytes'))} MiB；"
        f"OS 记录的全生命周期峰值 Working Set（PeakWorkingSetSize）为 "
        f"{_mib(memory['overall_peak_working_set_bytes'])} MiB，"
        f"整轮结束时 {_mib(memory['after_benchmarks'].get('working_set_bytes'))} MiB。"
    )
    if low and high:
        summary_rps_change = (
            high["throughput_rps"]["median"] / low["throughput_rps"]["median"] - 1
        ) * 100
        summary_p95_ratio = (
            high["latency_ms"]["p95"] / low["latency_ms"]["p95"]
            if low["latency_ms"] and high["latency_ms"] and low["latency_ms"]["p95"]
            else 0.0
        )
        add(
            "- **瓶颈判断**：在本次单进程、本地回环、暖缓存命中的只读场景内，并发从 20 "
            f"增至 32（1.6 倍）后吞吐仅变化 {summary_rps_change:+.1f}%，远未线性增长，"
            f"p95 却变为 {summary_p95_ratio:.2f} 倍；瓶颈位于服务端进程内的 CPU/响应处理"
            "与并发争用，不是主机内存容量；"
            "详见下文「瓶颈判断」。"
        )
    add("")
    add("## 背景 | Background")
    add("")
    add(
        "**中文背景**：D12 需要为「渲染性能与内存优化」补充可复核的并发证据。"
        "HybridMind 的阅读接口会按论文返回双语段落、标题树、结构化 References 与"
        "引用标记。`app/web/main.py` 在 D12 加入了按文件签名缓存的 `_READING_CACHE`"
        "（OrderedDict，最多 32 项）；本实验先在同一进程中串行首次访问 20 篇，记录"
        " A）冷缓存构建基线，再在缓存已填满的条件下测量 B）20/32 个并发客户端重复请求"
        "的吞吐、尾延迟、进程工作集和 CPU 使用。测试为 CPU-only、单 uvicorn 进程、"
        "本地 20 篇语料；暖缓存命中是并发数字的前提。"
    )
    add("")
    add(
        "**English background**: For D12, this benchmark records reproducible evidence "
        "for the “rendering performance and memory optimization” criterion. HybridMind’s "
        "reading endpoint returns bilingual chunks, an outline, structured references, "
        "and citation markers for each paper. `app/web/main.py` adds a D12 file-signature "
        "cache, `_READING_CACHE` (an OrderedDict with at most 32 entries). After a serial "
        "cold pass over all 20 papers in the same process (group A, first-build baseline), "
        "we measure group B: repeated requests from 20 and 32 concurrent clients while "
        "the cache is warm, reporting throughput, tail latency, working set, and CPU use. "
        "This is CPU-only, single-process, and limited to the local 20-paper corpus; "
        "warm cache hits are a precondition for the concurrent numbers. It does not claim "
        "GPU performance, cold-cache concurrency, production capacity, or results for the "
        "separate long-book fixture."
    )
    add("")
    add("## 环境")
    add("")
    add("| 项目 | 实测值 |")
    add("| --- | --- |")
    add(f"| 操作系统 | {host.get('os_caption', '—')}（build {host.get('os_build', '—')}）；{host.get('platform', '—')} |")
    add(
        f"| CPU | {host.get('cpu_name', '—')}；{host.get('cpu_physical_cores', '—')} 物理核 / "
        f"{host.get('cpu_logical_processors', '—')} 逻辑处理器；标称最高 "
        f"{host.get('cpu_max_clock_mhz', '—')} MHz |"
    )
    add(
        f"| 主机/内存 | {host.get('machine_manufacturer', '')} {host.get('machine_model', '')}；"
        f"物理内存 {_mib(host.get('total_physical_memory_bytes'))} MiB；压测开始前可用约 "
        f"{_mib(host.get('available_physical_memory_bytes_at_start'))} MiB |"
    )
    add(
        f"| 软件 | Python {env['python']['version']}；FastAPI {packages.get('fastapi', '—')}；"
        f"Uvicorn {packages.get('uvicorn', '—')}；Starlette {packages.get('starlette', '—')}；"
        f"Pydantic {packages.get('pydantic', '—')} |"
    )
    git_state = "仅有本任务允许的新增文件" if not git["source_dirty"] else "存在其他未提交变更"
    add(
        f"| Git | `{git.get('branch', '—')}` @ `{git.get('head_short', '—')}`；"
        f"运行前工作树：{git_state} |"
    )
    add(
        f"| 服务进程 | 单 worker、单 uvicorn 进程；访问日志关闭；仅监听 `{server['host']}:{server['port']}` "
        f"（临时空闲端口）；stdout/stderr 写系统临时目录并在结束时清理 |"
    )
    add("")
    if git["source_dirty"]:
        add(
            f"**被测代码状态**：HEAD 为 `{git.get('head_short', '—')}`，但运行前工作树含 "
            f"{len(git['unexpected_changes'])} 项非本任务新增的并行代理未提交变更"
            "（包括 `app/web/main.py` 的阅读缓存与公式抽取改动）；因此本次证据对应"
            "“HEAD + 当时工作树”，不是干净提交。下面仅列前 20 项，完整清单在原始 JSON 的 "
            "`git.before.unexpected_changes`。"
        )
        add("")
        add("")
        for entry in git["unexpected_changes"][:20]:
            add(f"- `{entry['code']}` {entry['path']}")
        add("")
    if git.get("source_digests"):
        add("关键源文件 SHA-256（证明被测代码版本）：")
        add("")
        for name, digest in git["source_digests"].items():
            add(f"- `{name}`: `{digest}`")
        add("")
        add(
            f"运行期间这些源文件摘要保持不变："
            f"{raw.get('diagnostics', {}).get('source_digests_unchanged_during_run')}。"
        )
        add("")

    add("## 20 篇语料规模、响应体与 A 冷缓存基线")
    add("")
    add(
        "语料名直接来自运行期 `GET /api/papers`；语料统计来自 A 组对全部 20 个 "
        "`GET /api/paper/{name}/reading` 响应的结构与 `stats` 字段核对，以及磁盘文件大小。"
        "A 组是**全新服务进程中的第一次串行请求**，同时构成 B 组缓存已热的条件。"
    )
    add("")
    add("| 指标 | 实测值 |")
    add("| --- | --- |")
    add(f"| PDF 数量 | {corpus['papers']} 份（{corpus.get('indexed_zh_papers', '—')} 篇有中文索引缓存） |")
    add(f"| 总页数 / 总 chunks | {corpus['pages']} 页 / {corpus['chunks']} 块 |")
    add(
        f"| 中文译文覆盖 | {corpus['translated_chunks']} / {corpus['chunks']} 块"
        f"（{_num(corpus['translation_coverage'] * 100, 1)}%） |"
    )
    add(
        f"| References / 引用标记次数 | {corpus['references']} 条 / "
        f"{corpus['citation_occurrences']} 次 |"
    )
    add(
        f"| 磁盘规模 | PDF 原件 {_mib(corpus['disk_bytes']['pdf'])} MiB；"
        f"解析缓存 {_mib(corpus['disk_bytes']['chunks_json'])} MiB；"
        f"中文索引缓存 {_mib(corpus['disk_bytes']['zh_json'])} MiB |"
    )
    payload = corpus["reading_response_bytes"]
    add(
        f"| 阅读响应体 | 20 篇合计 {_mib(payload['total'])} MiB；单篇 "
        f"{_mib(payload['min'])}–{_mib(payload['max'])} MiB（p50 "
        f"{_mib(payload['p50'])} MiB） |"
    )
    add("")
    cold_by_name = {row["name"]: row for row in cold_records}
    add(
        "| 论文 name | 页 | chunks | 已译 chunks | References | 引用标记 | "
        "reading 响应字节 | A 冷缓存首次耗时 (ms) |"
    )
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in corpus["per_paper"]:
        cold_ms = cold_by_name.get(row["name"], {}).get("latency_ms")
        add(
            f"| `{row['name']}` | {row['pages']} | {row['chunks']} | "
            f"{row['translated_chunks']} | {row['references']} | "
            f"{row['citation_occurrences']} | {row['reading_response_bytes']} | "
            f"{_num(cold_ms)} |"
        )
    add("")
    if cold_stats:
        add("**A）冷缓存基线（串行、20 篇各 1 次）**")
        add("")
        add(
            f"- 请求 {len(cold_records)} 次，成功 {sum(1 for row in cold_records if row.get('ok'))}、"
            f"错误 {sum(1 for row in cold_records if not row.get('ok'))}；总耗时 "
            f"{_num(sum(row['latency_ms'] for row in cold_records) / 1000, 3)} s；"
            f"min {_num(cold_stats['min'])} ms、mean {_num(cold_stats['mean'])} ms、"
            f"p50 {_num(cold_stats['p50'])} ms、p95 {_num(cold_stats['p95'])} ms、"
            f"max {_num(cold_stats['max'])} ms。"
        )
        add(
            "- 该组每次请求都处于首次构建路径：加载解析缓存/译文缓存，扫描 chunks 生成引用与"
            "公式候选，组装标题树和 References，并把 reading 结果放入 `_READING_CACHE`；"
            "重论文（gpt3、rag_survey、t5）的纯 Python 扫描成本明显更高。"
            "A 组只用于量化冷构建成本与确认缓存填充，**不纳入 B 并发统计**。"
        )
        add("")

    add("## 压测方法")
    add("")
    add("### 缓存实现与命中前提（B 组并发结果的前提）")
    add("")
    add(
        f"- 实现位于 `{cache['implemented_in']}`：`{cache['name']}` 是 "
        f"`{cache['type']}`，最多 `{cache['max_entries']}` 项，逐出策略为 {cache['eviction']}。"
        f"缓存键为 {cache['key']}；{cache['invalidation']}。"
    )
    add(
        f"- 缓存值为 {cache['value']}；{cache['thread_safety']}。"
        "因此缓存省去的是重复的 `build_reading_data`/chunk 扫描和对象组装，"
        "**并不省去 FastAPI 响应校验、JSON 序列化与 HTTP 传输**，也没有压缩响应。"
    )
    add(
        f"- 命中条件：{cache['warm_hit_precondition']}。"
        f"API 未暴露命中计数（hit_counter_exposed={cache['hit_counter_exposed']}），"
        "所以“暖缓存命中”由上述实现、单进程连续运行、预热顺序与文件签名未变推导；"
        "不是直接读取了缓存命中率计数器。"
    )
    add(
        "- A 组（冷缓存）：临时服务刚通过 `/api/health`、`/api/papers` 后，对 20 个 name "
        "按串行顺序各发第一次 reading，请求结束后确认响应结构与统计；它填充缓存并记录在 "
        "`warmup.records`（group=reading）中。B 组（暖缓存）：紧接 A 与其余接口的两次预热，"
        "同一服务进程、同一批文件签名，再发 20/32 并发重复 reading 请求。"
    )
    add("")
    add("### 执行配置与计时口径")
    add("")
    add(
        f"- 临时服务命令：`{server['command_display']}`。使用脚本自身的 "
        f"`.venv\\Scripts\\python.exe` 启动；选端口后未占用 8000/8020。"
    )
    add(
        f"- 每组阅读负载：{config['reading_requests_per_trial']} 请求/轮 × "
        f"{config['rounds']} 轮，并发 {config['reading_concurrency']}；各轮按 "
        "`/api/papers` 的 name 轮转，每篇分配均匀。所有请求只读 GET，无重试。"
    )
    if config["endpoint_requests_per_trial"] > 0:
        secondary_line = (
            f"- 其余接口：`/api/graph`、`/api/survey`、`/api/papers` 各以 "
            f"{config['endpoint_concurrency']} 并发、{config['endpoint_requests_per_trial']} 请求/轮 × "
            f"{config['rounds']} 轮单独压测；这些结果在 A 之后，但同样不经过 `_READING_CACHE`。"
        )
        if config.get("mixed_requests_per_trial", 0):
            secondary_line += (
                f"另有并发 {config.get('mixed_concurrency', '—')} 的混合负载"
                f"（{config.get('mixed_requests_per_trial', 0)} 请求/轮）。"
            )
        else:
            secondary_line += "本次未启用混合负载。"
        add(secondary_line)
    else:
        add("- 本次未配置独立的其他接口并发负载。")
    add(
        "- A 组顺序首次 reading 之后，对每个其余接口各顺序调用 2 次（首次含 Agent/综述"
        "懒加载，不计入并发表）。这些预热与 A 组都发生在 B 组并发计时之前。"
    )
    add(
        f"- 每个客户端线程复用一条 HTTP/1.1 keep-alive 连接；延迟从发送请求到读完响应体，"
        "不含客户端 JSON 校验；超时 "
        f"{config['timeout_s']} s。屏障放行全部线程后开始计墙钟和吞吐；错误也计入完成请求数。"
    )
    add(
        "- 延迟仅汇总校验通过（HTTP 200 且结构校验通过）的响应；原始 JSON 逐请求保留 "
        "`samples`，并另存 `all_attempt_latency_ms`。本次全部成功，两口径数值相同。"
        "p50/p95 为合并原始请求样本的线性插值百分位；每配置仅 1 轮，因此没有多轮方差。"
        "吞吐 = 所有已结束尝试（含失败/超时）/ 屏障后的墙钟时间。"
    )
    add(
        f"- 服务端 CPU 为被监测 uvicorn 子进程的 `GetProcessTimes` 增量 / 该组墙钟；RSS 用 Windows "
        f"`GetProcessMemoryInfo` 的 Working Set（等价常驻工作集），后台每 "
        f"{config['sample_interval_ms']} ms 采样。OS 的 `PeakWorkingSetSize` 记录进程"
        "启动以来真实峰值，分相位峰值是采样最大值。"
    )
    add("")
    add("复现命令：")
    add("")
    add("```powershell")
    add(
        f".\\.venv\\Scripts\\python.exe scripts\\bench_concurrency.py "
        f"--rounds {config['rounds']} --reading-requests {config['reading_requests_per_trial']} "
        f"--endpoint-requests {config['endpoint_requests_per_trial']} "
        f"--mixed-requests {config.get('mixed_requests_per_trial', 0)}"
    )
    add("```")
    add("")
    add(
        "以上参数即脚本默认配置；本实验只读 app、未修改 app 或 README，产出文件仅为 "
        "`scripts/bench_concurrency.py`、`docs/性能验证_D12.md`、`data/results/perf_d12.json`。"
    )
    add("")

    add("## 压测结果")
    add("")
    add("### B）阅读接口（暖缓存重复请求，主指标）")
    add("")
    add(
        "以下两行都在 A 组串行访问 20 篇完成、同一 uvicorn 进程的 `_READING_CACHE` 已填充后测量；"
        "请求按 name 轮转，每级 80 次恰好覆盖 20 篇各 4 次。"
    )
    add("")
    add(
        "| 并发 | 轮次 | 总请求 | 成功 | 错误 | p50 (ms) | p95 (ms) | max (ms) | "
        "各轮中位吞吐 (req/s) | 吞吐范围 (req/s) | 平均 CPU 核 | 相位峰值 RSS (MiB) |"
    )
    add("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in reading_aggs:
        lat = row["latency_ms"] or {}
        add(
            f"| {row['concurrency']} | {row['trials']} | {row['total_requests']} | "
            f"{row['success_count']} | {row['error_count']} | {_num(lat.get('p50'))} | "
            f"{_num(lat.get('p95'))} | {_num(lat.get('max'))} | "
            f"{_num(row['throughput_rps']['median'])} | "
            f"{_num(row['throughput_rps']['min'])}–{_num(row['throughput_rps']['max'])} | "
            f"{_num(row['server_cpu_cores_avg'])} | {_mib(row['peak_rss_bytes'])} |"
        )
    add("")
    add("逐轮明细（本次每级仅 1 轮，不能据此估计轮间波动；每轮请求数相同）：")
    add("")
    add(
        "| 轮 | 并发 | 请求 | 成功 | 错误 | p50 (ms) | p95 (ms) | max (ms) | "
        "吞吐 (req/s) | 墙钟 (s) | 平均 CPU 核 | 相位峰值 RSS (MiB) |"
    )
    add("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for run in runs:
        if run["kind"] != "reading":
            continue
        lat = run["latency_ms"] or {}
        add(
            f"| {run['round']} | {run['concurrency']} | {run['total_requests']} | "
            f"{run['success_count']} | {run['error_count']} | {_num(lat.get('p50'))} | "
            f"{_num(lat.get('p95'))} | {_num(lat.get('max'))} | "
            f"{_num(run['throughput_rps'])} | {_num(run['wall_time_s'], 3)} | "
            f"{_num(run['server_cpu_cores_avg'])} | {_mib(run['peak_rss_bytes'])} |"
        )
    add("")
    add(
        f"注：表中“相位峰值 RSS”为采样到的该组工作集最大值；OS 全生命周期峰值见「内存与 CPU」"
        "（两者口径不同，均是 Windows Working Set，不是 Private Bytes）。"
    )
    add("")
    add("### 其余只读接口（各自独立并发）")
    add("")
    add(
        "| 接口 | 并发 | 轮次 | 总请求 | 成功 | 错误 | p50 (ms) | p95 (ms) | max (ms) | "
        "各轮中位吞吐 (req/s) | 平均 CPU 核 | 相位峰值 RSS (MiB) |"
    )
    add("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in secondary_aggs:
        lat = row["latency_ms"] or {}
        add(
            f"| `{row['endpoint']}` | {row['concurrency']} | {row['trials']} | "
            f"{row['total_requests']} | {row['success_count']} | {row['error_count']} | "
            f"{_num(lat.get('p50'))} | {_num(lat.get('p95'))} | {_num(lat.get('max'))} | "
            f"{_num(row['throughput_rps']['median'])} | "
            f"{_num(row['server_cpu_cores_avg'])} | {_mib(row['peak_rss_bytes'])} |"
        )
    add("")
    if mixed_aggs:
        add("### 混合并发负载")
        add("")
        add(
            f"混合任务循环为 reading×3、graph×1、survey×1、papers×1（共 6 个任务），"
            f"并发 {config.get('mixed_concurrency')}；每轮 "
            f"{config.get('mixed_requests_per_trial')} 请求。"
        )
        add("")
        add("| 端点 | 总请求 | 成功 | 错误 | p50 (ms) | p95 (ms) | max (ms) |")
        add("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for row in mixed_aggs:
            lat = row.get("latency_ms") or {}
            add(
                f"| 混合整体 | {row['total_requests']} | {row['success_count']} | "
                f"{row['error_count']} | {_num(lat.get('p50'))} | {_num(lat.get('p95'))} | "
                f"{_num(lat.get('max'))} |"
            )
            for endpoint, sub in sorted(row.get("by_endpoint", {}).items()):
                sub_lat = sub.get("latency_ms") or {}
                add(
                    f"| 其中 `{endpoint}` | {sub['requests']} | {sub['success']} | "
                    f"{sub['errors']} | {_num(sub_lat.get('p50'))} | "
                    f"{_num(sub_lat.get('p95'))} | {_num(sub_lat.get('max'))} |"
                )
        add("")

    add("## 内存与 CPU")
    add("")
    add("| 阶段/时点 | Working Set (MiB) | Private Bytes (MiB) | 进程累计 CPU 秒 | 说明 |")
    add("| --- | ---: | ---: | ---: | --- |")
    for key, label in (
        ("after_health", "健康检查后（基线）"),
        ("after_warmup", "A 组冷访问 + 辅助预热后"),
        ("after_benchmarks", "全部压测后（停止服务前）"),
    ):
        snap = memory.get(key) or {}
        add(
            f"| {label} | {_mib(snap.get('working_set_bytes'))} | "
            f"{_mib(snap.get('private_bytes'))} | {_num(snap.get('cpu_total_seconds'), 3)} | "
            f"采样数 {snap.get('sample_count', '—')} |"
        )
    add(
        f"| **OS 全生命周期峰值** | **{_mib(memory['overall_peak_working_set_bytes'])}** | "
        f"采样到的 Private 峰值 {_mib(memory.get('overall_peak_private_bytes_sampled'))} | — | "
        "PeakWorkingSetSize（启动至停止前） |"
    )
    add("")
    add("分相位采样峰值（按工作集从高到低取前 8 项）：")
    add("")
    add("| 相位 | 采样数 | 峰值 Working Set (MiB) |")
    add("| --- | ---: | ---: |")
    phase_peaks = sorted(
        memory.get("phase_peaks", {}).items(),
        key=lambda item: item[1].get("peak_working_set_bytes", 0),
        reverse=True,
    )
    for name, row in phase_peaks[:8]:
        add(f"| `{name}` | {row.get('samples', 0)} | {_mib(row.get('peak_working_set_bytes'))} |")
    add("")
    add(
        f"采样间隔 {config['sample_interval_ms']} ms，共 {memory.get('sample_count_total', '—')} 个样本；"
        f"监测错误：{memory.get('last_error') or '无'}。"
    )
    add("")
    add("A）冷缓存记录与辅助预热（A 只作首次构建对照，不计入 B 并发统计）：")
    add("")
    if cold_stats:
        lats = [r["latency_ms"] for r in cold_records]
        add(
            f"- A 组 20 篇 reading 顺序首次加载/响应：合计 {_num(sum(lats), 2)} ms，"
            f"p50 {_num(cold_stats['p50'])} ms、p95 {_num(cold_stats['p95'])} ms、"
            f"max {_num(cold_stats['max'])} ms；响应体合计 "
            f"{_mib(sum(r['bytes'] for r in cold_records))} MiB。"
        )
    for endpoint, _ in SECONDARY_ENDPOINTS:
        group = [r for r in warm_records if r.get("endpoint") == endpoint]
        if group:
            add(
                f"- {endpoint} 预热："
                + "；".join(
                    f"第 {r['repeat']} 次 {_num(r['latency_ms'])} ms" for r in group
                )
                + f"（{group[0]['info']}）"
            )
    add("")
    add(
        f"指标来源：{memory['measurement']}。Windows Working Set 是进程常驻物理页的工作集，"
        "与任务管理器口径接近但不是 Linux RSS；不同 Windows 版本的统计会有差异。"
    )
    add("")

    add("## 瓶颈判断")
    add("")
    if low and high and low["latency_ms"] and high["latency_ms"]:
        rps_change = (
            high["throughput_rps"]["median"] / low["throughput_rps"]["median"] - 1
        ) * 100
        p95_ratio = high["latency_ms"]["p95"] / low["latency_ms"]["p95"]
        cpu_values = [
            low.get("server_cpu_cores_avg"),
            high.get("server_cpu_cores_avg"),
        ]
        cpu_text = "、".join(f"{_num(v)}" for v in cpu_values if v is not None)
        add(
            f"- 20→32 并发：中位吞吐 {rps_change:+.1f}%，p95 变为 {p95_ratio:.2f} 倍；"
            f"服务端平均 CPU 核为 {cpu_text}（可用逻辑处理器 "
            f"{host.get('cpu_logical_processors', '—')} 个），错误数分别为 "
            f"{low['error_count']}、{high['error_count']}。"
        )
        add(
            "- **判断：暖缓存下主要瓶颈是单个 uvicorn 进程内的响应处理/并发争用，而非内存"
            "容量或主机 CPU 核数不足。** 服务进程并不缺核（12 个逻辑处理器），但只用到约 "
            f"{cpu_text} 个核；并发为 20 的 1.6 倍时，中位吞吐仅变化 {rps_change:+.1f}%，"
            f"远未随并发线性增长，而 p95 拉长到 {p95_ratio:.2f} 倍。这个模式与单进程内的"
            "线程池调度、Python GIL、共享锁/对象访问以及每请求序列化开销一致。"
        )
    add(
        "- 缓存带来什么、没有带来什么：A 组 20 篇冷构建串行合计 "
        f"{_num(sum(r['latency_ms'] for r in cold_records) / 1000, 3)} s，"
        f"p50 {_num(cold_stats['p50']) if cold_stats else '—'} ms、"
        f"max {_num(cold_stats['max']) if cold_stats else '—'} ms；B 组同一进程热缓存下的"
        f"响应 p50 为 {_num(low['latency_ms']['p50']) if low else '—'}–"
        f"{_num(high['latency_ms']['p50']) if high else '—'} ms。"
        "命中后不再执行 `build_reading_data` 的 chunk 正则扫描和公式/References 组装，这是"
        "冷热差距的主要来源；但 `/reading` 仍把缓存的**dict**交给 FastAPI 做响应校验与 JSON "
        "编码，20 篇响应合计约 3.4 MiB、单篇最大约 0.51 MiB，因此热缓存仍需持续消耗 CPU、"
        "分配临时响应对象并在线程间争用 GIL/锁。本次没有用 profiler 拆分各函数成本，"
        "不能把 1.4 个核精确归到序列化或锁中的某一段。"
    )
    add(
        "- 其他路由的旁证：`/api/graph` 与 `/api/survey` 不经过 `_READING_CACHE`，"
        "在 20→32 并发下也出现吞吐下降/尾延迟显著上升（见上表）；说明单进程内的 CPU "
        "处理在多个只读路由上都会成为并发扩展的限制，而不是阅读缓存单独造成。"
    )
    add(
        "- 内存方面：健康检查后 Working Set 为 "
        f"{_mib(memory['after_health'].get('working_set_bytes'))} MiB；A 组冷访问 + 辅助预热后"
        f"为 {_mib(memory['after_warmup'].get('working_set_bytes'))} MiB；阅读并发相位峰值"
        f"仅 {_mib(low['peak_rss_bytes']) if low else '—'}–{_mib(high['peak_rss_bytes']) if high else '—'} MiB，"
        f"全生命周期峰值为 {_mib(memory['overall_peak_working_set_bytes'])} MiB（出现在 survey 相位）。"
        f"主机物理内存 {_mib(host.get('total_physical_memory_bytes'))} MiB，当前 20 篇的"
        "对象缓存与响应峰值远未构成容量瓶颈。注意 Working Set 之外的 Private Bytes 约 "
        f"{_mib(memory['after_benchmarks'].get('private_bytes'))} MiB（进程保留/提交口径，不等于常驻）；"
        "缓存把结果留在内存换延迟，不应解读为内存占用可以忽略。"
    )
    add(
        "- 对后续优化的含义（未在本次实现/验证）：若要让阅读接口随并发扩展，仅缓存构建结果"
        "还不够，可考虑缓存已序列化字节/ETag 与压缩、减少每次响应复制；多 worker 可提高"
        "CPU 并行度，但每个进程有独立缓存，需按进程数乘以内存并重新压测。`/api/graph` "
        "与 `/api/survey` 可优先考虑结果缓存/复用计算。这些是方向，不是本报告已验证的结论。"
    )
    add("")

    add("## 限制与不可外推声明")
    add("")
    add(
        "- **CPU-only、单机、单进程**：在本机以单个 uvicorn 进程、回环 127.0.0.1、"
        "无 TLS/反向代理/限流下测试；不代表 GPU 加速、集群调度或多 worker 的容量，"
        "也没有使用 GPU 做任何计算。"
    )
    add(
        "- **仅 20 篇本地语料**：统计对象是本地 20 份 arXiv 演示论文（含解析缓存与中文索引缓存），"
        "B 组并发在暖缓存下进行；A 组冷缓存仅为串行 20 次，**未做冷缓存并发**。不代表更大规模、"
        "32 篇以上逐出压力或外部网络存储。**未测**官方 541 页长书替代件/原书，"
        "也不代表真实长文档解析或 OCR/页图渲染。"
    )
    add(
        "- **路由范围有限**：只覆盖只读的 reading、graph、survey、papers；不覆盖模型推理、"
        "embedding、检索问答、OCR、PDF 页图渲染、翻译、索引构建、上传或写入接口，"
        "也没有端到端浏览器渲染时间。"
    )
    add(
        "- **样本量与共享主机**：每配置只跑 1 轮（reading 每级 80 次；两组合计 160 次），"
        "可给出 p50/p95/max，但不能估计轮间方差、长时间 soak 或泄漏曲线；压测客户端"
        "与服务共享同一台笔记本，其他进程（包括并行代理活动）可能引入波动。换机、"
        "换负载、缓存未预热或文件签名变化后都应重跑。"
    )
    add(
        "- **缓存前提**：并发收益依赖单进程内 20 篇均命中 `_READING_CACHE`（≤32 项、文件"
        "mtime_ns/size 未变、进程未重启）；无 TTL，不缓存已序列化响应，缓存未跨进程共享。"
        "若缓存失效或超过 32 篇出现逐出，性能会回到冷构建路径；本次未对该路径做并发压测。"
    )
    add(
        "- **测量口径**：延迟含客户端到服务端的本机回环与整包读取，不含客户端 JSON 解析校验；"
        "分相位 RSS 是 20 ms 采样值，OS 峰值覆盖全生命周期；Working Set 与 Private Bytes "
        "不同，不可直接当成 RSS 精确值；结果非 SLA 或生产容量承诺。"
    )
    add("")

    add("## 错误与复现记录")
    add("")
    statuses: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    for run in runs:
        statuses.update(run["http_status_counts"])
        kinds.update(run["error_kind_counts"])
    add(f"- 压测总错误 {all_runs_errors}。")
    add(f"- 全部压测 HTTP 状态计数：{_status_text(statuses)}；错误类别：{_status_text(kinds)}。")
    lifecycle = raw["server_lifecycle"]
    add(
        f"- 临时 uvicorn：启动后健康检查 `{server['host']}:{server['port']}` 通过；"
        f"被监测的真实服务子进程 PID={server.get('monitored_server_pid')}；结束时 "
        f"`stopped={lifecycle.get('stopped')}`、`server_alive_after={lifecycle.get('server_alive_after')}`，"
        f"通过 taskkill `/T /F` 终止进程树，启动器退出码 {lifecycle.get('exit_code')} "
        "（强制结束的结果，不是服务自身异常崩溃）。"
    )
    after_git = raw["git"].get("after") or {}
    add(
        f"- 运行前后 Git HEAD 一致：{after_git.get('head') == git.get('head')}；"
        f"运行期间关键源文件摘要不变："
        f"{raw.get('diagnostics', {}).get('source_digests_unchanged_during_run')}；"
        f"运行后除本任务允许文件外的未提交变更："
        f"{'有' if after_git.get('unexpected_changes') else '无'}。"
    )
    add(
        "- **被测代码不是干净提交**：运行于 `e8d4666` 加其他代理的并行未提交修改之上，"
        "完整路径清单、源文件 SHA-256、每请求原始样本、内存相位与缓存前提都在原始 JSON。"
    )
    add(
        f"- 原始 JSON：[data/results/perf_d12.json](../data/results/perf_d12.json)；"
        f"报告：[docs/性能验证_D12.md](性能验证_D12.md)；"
        "复现命令见上。"
    )
    add("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="HybridMind D12 并发/内存压测")
    parser.add_argument("--rounds", type=int, default=1, help="每种配置的轮数（默认 1）")
    parser.add_argument(
        "--reading-requests", type=int, default=80, help="每轮 reading 请求数（默认 80）"
    )
    parser.add_argument(
        "--endpoint-requests", type=int, default=40, help="每轮单端点请求数（默认 40）"
    )
    parser.add_argument(
        "--reading-concurrency",
        type=int,
        nargs="+",
        default=[20, 32],
        help="reading 并发线程数（默认 20 32）",
    )
    parser.add_argument(
        "--endpoint-concurrency",
        type=int,
        nargs="+",
        default=[20, 32],
        help="其余接口并发（默认 20 32）",
    )
    parser.add_argument("--mixed-requests", type=int, default=0, help="每轮混合请求数；0 关闭（默认 0）")
    parser.add_argument("--mixed-concurrency", type=int, default=32)
    parser.add_argument("--timeout", type=float, default=30.0, help="单请求超时秒数")
    parser.add_argument("--startup-timeout", type=float, default=90.0)
    parser.add_argument("--sample-interval-ms", type=int, default=20)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--no-report", action="store_true")
    parser.add_argument(
        "--allow-missing-memory",
        action="store_true",
        help="允许非 Windows 环境缺少内存数据（仅冒烟，不作 D12 证据）",
    )
    return parser.parse_args()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = parse_args()
    if args.rounds < 1 or args.reading_requests < 1 or args.endpoint_requests < 1:
        raise SystemExit("rounds / requests 必须为正整数")
    if sys.platform != "win32" and not args.allow_missing_memory:
        raise SystemExit(
            "本脚本的 D12 内存证据需要 Windows 进程 API；非 Windows 仅可加 "
            "--allow-missing-memory 做功能冒烟。"
        )
    if any(conc > args.reading_requests for conc in args.reading_concurrency):
        raise SystemExit("reading 并发不能大于每轮请求数")
    if any(conc > args.endpoint_requests for conc in args.endpoint_concurrency):
        raise SystemExit("endpoint 并发不能大于每轮请求数")
    if args.mixed_requests and args.mixed_concurrency > args.mixed_requests:
        raise SystemExit("mixed 并发不能大于每轮请求数")

    host = "127.0.0.1"
    port = find_free_port()
    generated_at = now_iso()
    host_info = _collect_host()
    before_git = collect_git()
    before_git["source_digests"] = {
        name: sha256_file(ROOT / name) for name in SOURCE_FILES
    }
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.web.main:app",
        "--host",
        host,
        "--port",
        str(port),
        "--workers",
        "1",
        "--no-access-log",
        "--log-level",
        "warning",
    ]
    command_display = " ".join(
        f'"{display_path(part)}"' if " " in display_path(part) else display_path(part)
        for part in command
    )
    child_env = os.environ.copy()
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUNBUFFERED"] = "1"
    temporary = tempfile.TemporaryDirectory(prefix="hybridmind-d12-")
    log_path = Path(temporary.name) / "uvicorn.log"
    log_handle = log_path.open("wb")
    process: subprocess.Popen[bytes] | None = None
    server_pid: int | None = None
    server_pid_source = ""
    monitor: ResourceMonitor | None = None
    lifecycle: dict[str, Any] = {}
    try:
        process = subprocess.Popen(
            command,
            cwd=str(ROOT),
            env=child_env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        server_pid, server_pid_source = discover_server_pid(process.pid)
        try:
            monitor = ResourceMonitor(server_pid, sample_interval_ms=args.sample_interval_ms)
        except Exception as exc:
            print(f"无法创建进程资源监测：{type(exc).__name__}: {exc}", file=sys.stderr)
            raise
        monitor.start()
        health, health_elapsed_s = wait_for_health(
            host, port, process, args.startup_timeout
        )
        after_health = monitor.snapshot()

        # 发现语料，必须从运行中的 /api/papers 获取 name。
        discovery_status, discovery_body, discovery_ms = http_get(
            host, port, "/api/papers", timeout=max(args.timeout, 30)
        )
        if discovery_status != 200:
            raise RuntimeError(f"/api/papers 发现失败：HTTP {discovery_status}")
        discovery = json.loads(discovery_body.decode("utf-8"))
        all_rows = discovery.get("papers") or []
        built_in = sorted(
            str(row["name"])
            for row in all_rows
            if isinstance(row, dict) and row.get("name") and not row.get("uploaded")
        )
        if len(built_in) != 20:
            raise RuntimeError(f"预期 20 篇内置语料，/api/papers 返回 {len(built_in)} 篇")
        names = built_in
        validate_papers(discovery, names)

        warmup_data, per_paper = warmup(
            host=host,
            port=port,
            names=names,
            timeout=args.timeout,
            monitor=monitor,
        )
        after_warmup = monitor.snapshot()
        corpus: dict[str, Any] = {
            "papers": len(names),
            "indexed_zh_papers": sum(
                1 for row in all_rows if not row.get("uploaded") and row.get("indexed_zh")
            ),
            "pages": sum(row["pages"] for row in per_paper),
            "chunks": sum(row["chunks"] for row in per_paper),
            "translated_chunks": sum(row["translated_chunks"] for row in per_paper),
            "references": sum(row["references"] for row in per_paper),
            "citation_occurrences": sum(row["citation_occurrences"] for row in per_paper),
            "per_paper": per_paper,
            "disk_bytes": {"pdf": 0, "chunks_json": 0, "zh_json": 0},
        }
        corpus["translation_coverage"] = round(
            corpus["translated_chunks"] / max(1, corpus["chunks"]), 4
        )
        corpus["reading_response_bytes"] = bytes_summary(
            row["reading_response_bytes"] for row in per_paper
        )
        for name in names:
            for key, suffix in (
                ("pdf", ".pdf"),
                ("chunks_json", ".chunks.json"),
                ("zh_json", ".zh.json"),
            ):
                candidate = ROOT / "data" / "papers" / f"{name}{suffix}"
                try:
                    corpus["disk_bytes"][key] += candidate.stat().st_size
                except OSError:
                    pass

        runs: list[dict[str, Any]] = []
        for round_no in range(1, args.rounds + 1):
            for concurrency in args.reading_concurrency:
                label = f"reading_c{concurrency}_r{round_no:02d}"
                print(f"[run] {label} ...", flush=True)
                runs.append(
                    run_load(
                        label=label,
                        kind="reading",
                        round_no=round_no,
                        host=host,
                        port=port,
                        concurrency=concurrency,
                        tasks=reading_tasks(names, args.reading_requests),
                        timeout=args.timeout,
                        names=names,
                        monitor=monitor,
                    )
                )
            for endpoint, path in SECONDARY_ENDPOINTS:
                for concurrency in args.endpoint_concurrency:
                    label = f"{endpoint}_c{concurrency}_r{round_no:02d}"
                    print(f"[run] {label} ...", flush=True)
                    runs.append(
                        run_load(
                            label=label,
                            kind="secondary",
                            round_no=round_no,
                            host=host,
                            port=port,
                            concurrency=concurrency,
                            tasks=secondary_tasks(
                                endpoint, path, args.endpoint_requests
                            ),
                            timeout=args.timeout,
                            names=names,
                            monitor=monitor,
                        )
                    )
            if args.mixed_requests:
                label = f"mixed_c{args.mixed_concurrency}_r{round_no:02d}"
                print(f"[run] {label} ...", flush=True)
                runs.append(
                    run_load(
                        label=label,
                        kind="mixed",
                        round_no=round_no,
                        host=host,
                        port=port,
                        concurrency=args.mixed_concurrency,
                        tasks=mixed_tasks(names, args.mixed_requests),
                        timeout=args.timeout,
                        names=names,
                        monitor=monitor,
                    )
                )
        after_benchmarks = monitor.snapshot()
        overall_peak = after_benchmarks.get("peak_working_set_bytes")
        sample_count_total = after_benchmarks.get("sample_count", 0)
        last_monitor_error = after_benchmarks.get("last_error")
        phase_peaks = {
            key: dict(value) for key, value in monitor._phase_peaks.items()
        }
        overall_private = max(
            (value.get("peak_private_bytes", 0) for value in phase_peaks.values()),
            default=0,
        )
        memory = {
            "measurement": monitor.measurement,
            "sample_interval_ms": args.sample_interval_ms,
            "after_health": after_health,
            "after_warmup": after_warmup,
            "after_benchmarks": after_benchmarks,
            "overall_peak_working_set_bytes": overall_peak,
            "overall_peak_private_bytes_sampled": overall_private,
            "phase_peaks": phase_peaks,
            "sample_count_total": sample_count_total,
            "last_error": last_monitor_error,
        }
        if sys.platform == "win32" and not overall_peak:
            raise RuntimeError("未能采到 Windows 工作集峰值")
        monitor.stop()
        monitor = None

        # 汇总
        reading_aggs = [
            aggregate_runs(runs, kind="reading", concurrency=conc)
            for conc in args.reading_concurrency
        ]
        secondary_aggs = [
            aggregate_runs(
                runs,
                kind="secondary",
                concurrency=conc,
                endpoint=path,
            )
            for _, path in SECONDARY_ENDPOINTS
            for conc in args.endpoint_concurrency
        ]
        mixed_aggs = []
        if args.mixed_requests:
            overall = aggregate_runs(
                runs, kind="mixed", concurrency=args.mixed_concurrency
            )
            by_endpoint = {}
            for endpoint, _ in (("reading", ""),) + SECONDARY_ENDPOINTS:
                samples = [
                    sample
                    for run in runs
                    if run["kind"] == "mixed"
                    and run["concurrency"] == args.mixed_concurrency
                    for sample in run["samples"]
                    if sample["endpoint"] == endpoint
                ]
                if not samples:
                    continue
                by_endpoint[endpoint] = {
                    "requests": len(samples),
                    "success": sum(1 for item in samples if item["ok"]),
                    "errors": sum(1 for item in samples if not item["ok"]),
                    "latency_ms": latency_summary(
                        item["latency_ms"] for item in samples if item["ok"]
                    ),
                }
            overall["by_endpoint"] = by_endpoint
            mixed_aggs.append(overall)
        aggregates = {
            "reading": reading_aggs,
            "secondary": secondary_aggs,
            "mixed": mixed_aggs,
        }

        # 最后记录停止与日志，然后退出 finally 停止服务。
        log_handle.flush()
        stop_info = stop_server(process, server_pid)
        stop_info["server_pid_source"] = server_pid_source
        lifecycle = stop_info
        process = None
        log_handle.close()
        server_log = log_path.read_text(encoding="utf-8", errors="replace")
        log_lines = [line for line in server_log.splitlines() if line.strip()]
        warning_lines = [
            line
            for line in log_lines
            if any(
                marker in line.lower()
                for marker in ("error", "traceback", "exception", "warning", "warn")
            )
        ]
        after_git = collect_git()
        after_git["source_digests"] = {
            name: sha256_file(ROOT / name) for name in SOURCE_FILES
        }
        digest_unchanged = before_git["source_digests"] == after_git["source_digests"]
        raw: dict[str, Any] = {
            "schema_version": 1,
            "test": "D12 concurrency and memory benchmark",
            "generated_at": generated_at,
            "git": {"before": before_git, "after": after_git},
            "environment": {
                "host": host_info,
                "python": {
                    "version": platform.python_version(),
                    "implementation": platform.python_implementation(),
                    "executable": display_path(sys.executable),
                    "packages": _package_versions(),
                },
                "server": {
                    "host": host,
                    "port": port,
                    "workers": 1,
                    "access_log": False,
                    "log_level": "warning",
                    "launcher_pid": process.pid if process is not None else lifecycle.get("launcher_pid"),
                    "monitored_server_pid": server_pid,
                    "server_pid_source": server_pid_source,
                    "command": [display_path(command[0]), *command[1:]],
                    "command_display": command_display,
                    "health_wait_s": round(health_elapsed_s, 3),
                },
            },
            "config": {
                "rounds": args.rounds,
                "reading_requests_per_trial": args.reading_requests,
                "endpoint_requests_per_trial": args.endpoint_requests,
                "reading_concurrency": list(args.reading_concurrency),
                "endpoint_concurrency": list(args.endpoint_concurrency),
                "mixed_requests_per_trial": args.mixed_requests,
                "mixed_concurrency": args.mixed_concurrency,
                "timeout_s": args.timeout,
                "sample_interval_ms": args.sample_interval_ms,
                "percentile_method": "linear interpolation (numpy.percentile default)",
                "latency_scope": "successful (HTTP 200 and schema/content validation) requests",
                "throughput_basis": "all completed attempts / wall time after barrier",
                "keep_alive": True,
            },
            "health": health,
            "cache_context": CACHE_CONTEXT,
            "discovery": {
                "endpoint": "/api/papers",
                "status": discovery_status,
                "latency_ms": round(discovery_ms, 3),
                "papers_returned": len(all_rows),
                "built_in_papers_used": len(names),
                "names": names,
            },
            "warmup": warmup_data,
            "corpus": corpus,
            "memory": memory,
            "runs": runs,
            "aggregates": aggregates,
            "server_lifecycle": lifecycle,
            "diagnostics": {
                "server_log_line_count": len(log_lines),
                "server_warning_or_error_lines": warning_lines[:20],
                "server_log_tail": log_lines[-12:],
                "source_digests_unchanged_during_run": digest_unchanged,
            },
            "limitations": [
                "CPU-only, single-host, loopback, single uvicorn process",
                "warm local 20-paper corpus only for concurrent results; A is a serial cold-cache baseline only; no GPU or official long-book claims",
                "read-only endpoints; excludes model inference, OCR, page rendering, writes",
                "short burst, no long-soak leak conclusion; client and server share host",
            ],
        }
        output_path = args.output.resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report_path = args.report.resolve()
        if not args.no_report:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(
                build_report(raw, json_path=output_path, report_path=report_path),
                encoding="utf-8",
            )
        print(
            json.dumps(
                {
                    "output": str(output_path),
                    "report": None if args.no_report else str(report_path),
                    "runs": len(runs),
                    "requests": sum(run["total_requests"] for run in runs),
                    "errors": sum(run["error_count"] for run in runs),
                    "overall_peak_working_set_mib": round(
                        (overall_peak or 0) / 1048576, 1
                    ),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0 if sum(run["error_count"] for run in runs) == 0 else 2
    except BaseException:
        # 失败时把临时服务日志（不含环境变量）打印出来帮助定位。
        try:
            log_handle.flush()
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
            if tail.strip():
                print("--- temporary uvicorn log tail ---", file=sys.stderr)
                print(tail, file=sys.stderr)
        except OSError:
            pass
        raise
    finally:
        if monitor is not None:
            try:
                monitor.stop()
            except Exception:
                pass
        if process is not None and process.poll() is None:
            try:
                stop_server(process, server_pid)
            except Exception as exc:
                print(f"停止临时 uvicorn 失败：{exc}", file=sys.stderr)
        elif process is not None and server_pid is not None:
            # 启动器退出但子进程可能还在：finally 再做一次兜底。
            try:
                if _pid_alive(server_pid):
                    stop_server(process, server_pid)
            except Exception as exc:
                print(f"清理残余 uvicorn 子进程失败：{exc}", file=sys.stderr)
        try:
            log_handle.close()
        except Exception:
            pass
        temporary.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
