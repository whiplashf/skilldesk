"""Durable, server-owned AI classification tasks.

The HTTP layer starts a task and then only reads its snapshot. A daemon worker
advances one batch at a time, so closing a page or another tab does not stop the
work and every tab sees the same progress.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import httpx
from fastapi import HTTPException

from . import ai, categories, prompt_catalog, prompts
from .config import state_dir
from .library import write_json

LOGGER = logging.getLogger(__name__)
KINDS = ("skills", "prompts")
ACTIVE = {"running", "pausing"}
RESUMABLE = {"paused", "interrupted", "failed"}
STATUSES = ACTIVE | RESUMABLE | {"completed"}
INTERRUPTED = "服务已重启，分类已中断；点击继续分类可处理剩余项"
GENERIC_FAILURE = "本批分类失败，请检查 AI 服务后重试。之前完成的分类已保留。"


class TaskStoreError(RuntimeError):
    pass


class RepositoryMismatch(RuntimeError):
    pass


class TaskNotFound(RuntimeError):
    pass


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _non_negative(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _category(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    key, name = value.get("key"), value.get("name")
    if not isinstance(key, str) or not key or not isinstance(name, str) or not name:
        return None
    return {"key": key, "name": name}


def _valid_task(kind: str, value) -> dict | None:
    """Return a normalized snapshot, or ``None`` when the record is unusable."""
    if not isinstance(value, dict):
        return None
    if not isinstance(value.get("id"), str) or not value["id"]:
        return None
    status = value.get("status")
    if value.get("kind") != kind or not isinstance(status, str) or status not in STATUSES:
        return None
    classified = _non_negative(value.get("classified"))
    remaining = _non_negative(value.get("remaining"))
    skipped = _non_negative(value.get("skipped"))
    batches = _non_negative(value.get("batches"))
    if None in (classified, remaining, skipped, batches):
        return None
    if not _number(value.get("startedAt")) or not _number(value.get("updatedAt")):
        return None
    finished = value.get("finishedAt")
    if finished is not None and not _number(finished):
        return None
    assignments: list[dict] = []
    applied: list[dict] = []
    if kind == "skills":
        raw_assignments = value.get("assignments")
        if not isinstance(raw_assignments, list):
            return None
        for item in raw_assignments:
            if not isinstance(item, dict):
                return None
            identity_key, name, realpath = item.get("identity_key"), item.get("name"), item.get("realpath")
            category = _category(item.get("category"))
            if not all(isinstance(part, str) and part for part in (identity_key, name, realpath)) or category is None:
                return None
            assignments.append({"identity_key": identity_key, "name": name, "realpath": realpath,
                                "category": category})
    else:
        raw_applied = value.get("applied")
        if not isinstance(raw_applied, list):
            return None
        for item in raw_applied:
            if not isinstance(item, dict):
                return None
            prompt_id, revision, category = item.get("id"), item.get("revision"), item.get("category")
            if not isinstance(prompt_id, str) or not prompt_id:
                return None
            if type(revision) is not int or revision < 1 or not isinstance(category, str) or not category:
                return None
            receipt = {"id": prompt_id, "revision": revision, "category": category}
            if item.get("undoConsumed") is True:
                receipt["undoConsumed"] = True
            applied.append(receipt)
    recent = []
    raw_recent = value.get("recentCategories")
    if isinstance(raw_recent, list):
        for item in raw_recent:
            category = _category(item)
            if category is not None:
                recent.append(category)
    reason = value.get("reason") if status == "paused" else None
    if not isinstance(reason, str) or reason not in {"user", "concurrent_changes"}:
        reason = "user" if status == "paused" else None
    error = value.get("error")
    if error is not None and not isinstance(error, str):
        error = None
    repository = value.get("repository")
    if repository is not None and not isinstance(repository, str):
        repository = None
    return {
        "id": value["id"],
        "kind": kind,
        "status": status,
        "reason": reason,
        "startedAt": value["startedAt"],
        "updatedAt": value["updatedAt"],
        "finishedAt": finished,
        "classified": len(assignments) if kind == "skills" else len(applied),
        "remaining": remaining,
        "skipped": skipped,
        "batches": batches,
        "recentCategories": recent[:3],
        "assignments": assignments,
        "applied": applied,
        "error": error,
        "repository": repository,
    }


class TaskStore:
    """Atomic JSON persistence for the latest task of each kind."""

    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "classification-tasks.json"

    def _isolate(self, label: str) -> None:
        suffix = time.time_ns()
        target = self.path.with_name(f"{self.path.stem}.{label}-{suffix}{self.path.suffix}")
        try:
            os.replace(self.path, target)
            LOGGER.warning("分类任务文件无法识别，已隔离为 %s", target.name)
        except OSError:
            LOGGER.warning("分类任务文件无法识别，且无法隔离；继续以无任务状态启动")

    def load(self) -> dict[str, dict]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as error:
            LOGGER.warning("无法读取分类任务文件：%s", type(error).__name__)
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            self._isolate("corrupt")
            return {}
        if not isinstance(data, dict) or data.get("version") != 1:
            self._isolate("unknown")
            return {}
        tasks = data.get("tasks")
        if not isinstance(tasks, dict):
            self._isolate("unknown")
            return {}
        result: dict[str, dict] = {}
        for kind in KINDS:
            if kind not in tasks:
                continue
            task = _valid_task(kind, tasks[kind])
            if task is None:
                LOGGER.warning("忽略损坏的分类任务记录 kind=%s", kind)
                continue
            result[kind] = task
        return result

    def save(self, tasks: dict[str, dict]) -> None:
        try:
            write_json(self.path, {"version": 1, "tasks": tasks})
        except (OSError, TypeError, ValueError) as error:
            raise TaskStoreError("无法保存分类任务状态") from error


@dataclass
class BatchResult:
    assignments: list[dict] = field(default_factory=list)
    applied: list[dict] = field(default_factory=list)
    skipped: int = 0
    remaining: int = 0


class TaskBackend(Protocol):
    kind: str

    def repository(self) -> str | None: ...

    def pending(self) -> int: ...

    def run_batch(self, can_start, should_abort) -> BatchResult | None: ...


class SkillBackend:
    kind = "skills"

    def __init__(self, connect, annotations, refresh):
        self._connect = connect
        self._annotations = annotations
        self._refresh = refresh

    def repository(self) -> None:
        return None

    def pending(self) -> int:
        # An explicit start or resume must see changes even immediately after a scan.
        self._refresh(throttle=False)
        with closing(self._connect()) as conn:
            inventory = categories.inventory(conn, self._annotations(conn)["assets"], categories.stored())
            return sum(value == categories.PENDING for value in inventory.values())

    def run_batch(self, can_start, should_abort) -> BatchResult | None:
        self._refresh()
        with closing(self._connect()) as conn:
            rows = categories.select_batch(conn, self._annotations(conn)["assets"])
        if not rows:
            return BatchResult()
        added = categories.classify_batch(rows, can_start, should_abort)
        if added is None:
            return None
        with closing(self._connect()) as conn:
            report = categories.classification_report(conn, self._annotations(conn)["assets"], added)
        return BatchResult(assignments=report["assignments"], remaining=report["remaining"])


class PromptBackend:
    kind = "prompts"

    def repository(self) -> str | None:
        project = prompt_catalog.PROJECT
        return str(project.resolve()) if project is not None else None

    def pending(self) -> int:
        with prompts.repository() as repo:
            return prompts.pending_count(repo)

    def run_batch(self, can_start, should_abort) -> BatchResult | None:
        result = prompts.classify_batch(can_start, should_abort)
        if result is None:
            return None
        return BatchResult(applied=result["applied"], skipped=result["skipped"], remaining=result["remaining"])


@dataclass
class _Worker:
    thread: threading.Thread
    generation: int


class TaskManager:
    def __init__(self, store: TaskStore, backends: dict[str, TaskBackend]):
        self._store = store
        self._backends = backends
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        self._workers: dict[str, _Worker] = {}
        self._live: set[threading.Thread] = set()
        self._generation = {kind: 0 for kind in KINDS}
        self._execution = {kind: threading.Lock() for kind in KINDS}
        self._shutdown = threading.Event()

    def recover(self) -> None:
        tasks = self._store.load()
        changed = False
        now = time.time()
        for task in tasks.values():
            if task["status"] in ACTIVE:
                task.update(status="interrupted", reason=None, error=INTERRUPTED,
                            updatedAt=now, finishedAt=None)
                changed = True
        with self._lock:
            self._tasks = tasks
        if changed:
            try:
                self._store.save(tasks)
            except TaskStoreError:
                LOGGER.warning("无法保存恢复后的分类任务状态；内存中的中断状态仍可查询")

    def snapshot(self, kind: str) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._tasks.get(kind))

    def undo_prompts(self, receipts: list[prompts.ClassifiedPrompt], task_id: str | None) -> dict:
        keys = {(receipt.id.hex, receipt.revision) for receipt in receipts}
        with self._lock:
            task = self._tasks.get("prompts")
            if task and task["repository"] != self._backends["prompts"].repository():
                task = None
            if task_id is not None:
                if not task or task["id"] != task_id or task["status"] in ACTIVE:
                    raise HTTPException(409, "分类任务已变化，请刷新进度后再撤销。")
                if not keys.issubset((entry["id"], entry["revision"]) for entry in task["applied"]):
                    raise HTTPException(409, "分类结果已变化，请刷新进度后再撤销。")
            with prompts.repository() as repo:
                result = prompts.undo_classification(repo, receipts)
                remaining = prompts.pending_count(repo)
            if task:
                candidate = copy.deepcopy(task)
                for entry in candidate["applied"]:
                    if (entry["id"], entry["revision"]) in keys:
                        entry["undoConsumed"] = True
                if candidate["status"] in RESUMABLE:
                    candidate["remaining"] = remaining
                if candidate != task:
                    candidate["updatedAt"] = time.time()
                    self._commit_locked("prompts", candidate)
            if task_id is not None:
                return {**result, "task": self.snapshot("prompts")}
            return result

    def _require_ai_configured(self, kind: str) -> None:
        settings = ai.configuration()
        if not settings["baseUrl"] or not settings["model"]:
            message = ("请先配置用于提示词分类的 AI 服务" if kind == "prompts"
                       else "请先配置用于功能分类的 AI 服务")
            raise ai.NotConfigured(message)

    def _worker_alive(self, kind: str) -> bool:
        worker = self._workers.get(kind)
        return bool(worker and worker.thread.is_alive())

    def _new_task(self, kind: str, pending: int) -> dict:
        now = time.time()
        return {
            "id": uuid4().hex,
            "kind": kind,
            "status": "running",
            "reason": None,
            "startedAt": now,
            "updatedAt": now,
            "finishedAt": None,
            "classified": 0,
            "remaining": pending,
            "skipped": 0,
            "batches": 0,
            "recentCategories": [],
            "assignments": [],
            "applied": [],
            "error": None,
            "repository": self._backends[kind].repository() if kind == "prompts" else None,
        }

    @staticmethod
    def _complete(task: dict) -> dict:
        task.update(status="completed", reason=None, error=None, finishedAt=time.time(),
                    remaining=0, updatedAt=time.time())
        return task

    @staticmethod
    def _interrupt(task: dict) -> dict:
        task.update(status="interrupted", reason=None, error=INTERRUPTED,
                    updatedAt=time.time(), finishedAt=None)
        return task

    def _commit_locked(self, kind: str, candidate: dict) -> None:
        tasks = dict(self._tasks)
        tasks[kind] = candidate
        self._store.save(tasks)
        self._tasks = tasks

    def _save_best_effort_locked(self) -> None:
        try:
            self._store.save(self._tasks)
        except TaskStoreError:
            LOGGER.warning("无法持久化分类任务进度；内存快照继续更新")

    def start(self, kind: str) -> dict:
        backend = self._backends[kind]
        with self._lock:
            task = self._tasks.get(kind)
            active = bool(task and task["status"] in ACTIVE)
            if active and self._worker_alive(kind):
                return self.snapshot(kind)  # Another tab: same task, never a 409.
            if active:
                candidate = self._interrupt(copy.deepcopy(task))
                self._commit_locked(kind, candidate)
                return self.snapshot(kind)

            resumable = task is not None and task["status"] in RESUMABLE
            if resumable and kind == "prompts" and backend.repository() != task["repository"]:
                raise RepositoryMismatch("这个分类任务属于另一个提示词仓库；请切回原仓库后再继续。")
            pending = backend.pending()
            if task and task["status"] == "completed" and not pending and backend.repository() == task["repository"]:
                return self.snapshot(kind)
            candidate = copy.deepcopy(task) if resumable else self._new_task(kind, pending)
            if pending:
                self._require_ai_configured(kind)
                candidate.update(status="running", reason=None, error=None,
                                 finishedAt=None, remaining=pending, updatedAt=time.time())
            else:
                self._complete(candidate)

            self._commit_locked(kind, candidate)
            if candidate["status"] == "running":
                self._start_worker_locked(kind, candidate["id"])
            LOGGER.info("分类任务开始 kind=%s task=%s remaining=%s", kind, candidate["id"],
                        candidate["remaining"])
            return self.snapshot(kind)

    def _start_worker_locked(self, kind: str, task_id: str) -> None:
        self._generation[kind] += 1
        generation = self._generation[kind]
        thread = threading.Thread(target=self._run, args=(kind, task_id, generation),
                                  name=f"skilldesk-classify-{kind}", daemon=True)
        self._workers[kind] = _Worker(thread, generation)
        self._live.add(thread)
        thread.start()

    def pause(self, kind: str) -> dict:
        with self._lock:
            task = self._tasks.get(kind)
            if task is None:
                raise TaskNotFound("没有可暂停的分类任务")
            if task["status"] == "running":
                if self._workers.get(kind) is not None:
                    task["status"] = "pausing"
                else:
                    task.update(status="paused", reason="user")
                task["updatedAt"] = time.time()
                self._save_best_effort_locked()
                LOGGER.info("分类暂停请求 kind=%s task=%s", kind, task["id"])
            return self.snapshot(kind)

    def _can_start(self, kind: str, task_id: str, generation: int) -> bool:
        with self._lock:
            if self._shutdown.is_set() or generation != self._generation.get(kind):
                return False
            task = self._tasks.get(kind)
            return bool(task and task["id"] == task_id and task["status"] == "running")

    def _should_abort(self, kind: str, task_id: str, generation: int) -> bool:
        with self._lock:
            if self._shutdown.is_set() or generation != self._generation.get(kind):
                return True
            task = self._tasks.get(kind)
            return not (task and task["id"] == task_id and task["status"] in ACTIVE)

    def _finish_locked(self, kind: str, task_id: str, generation: int, status: str,
                       *, reason: str | None = None, error: str | None = None) -> None:
        if generation != self._generation.get(kind):
            return
        task = self._tasks.get(kind)
        if not task or task["id"] != task_id:
            return
        now = time.time()
        task.update(status=status, reason=reason if status == "paused" else None,
                    error=error, updatedAt=now,
                    finishedAt=now if status == "completed" else None)
        if status == "completed":
            task["remaining"] = 0
        worker = self._workers.get(kind)
        if worker and worker.generation == generation:
            self._workers.pop(kind, None)
        self._save_best_effort_locked()
        label = {"paused": "分类已暂停", "completed": "分类完成", "failed": "分类失败",
                 "interrupted": "分类已中断"}.get(status, "分类状态更新")
        LOGGER.info("%s kind=%s task=%s classified=%s remaining=%s", label, kind, task_id,
                    task["classified"], task["remaining"])

    @staticmethod
    def _recent(existing: list[dict], items: list[dict]) -> list[dict]:
        result = list(existing)
        for item in items:
            result = [old for old in result if old["key"].casefold() != item["key"].casefold()]
            result.insert(0, item)
        return result[:3]

    def _merge_batch_locked(self, kind: str, task: dict, result: BatchResult) -> None:
        recent: list[dict] = []
        if kind == "skills":
            by_key = {item["identity_key"]: item for item in task["assignments"]}
            for item in result.assignments:
                by_key[item["identity_key"]] = item
                recent.append(item["category"])
            task["assignments"] = list(by_key.values())
        else:
            by_id = {item["id"]: item for item in task["applied"]}
            for item in result.applied:
                by_id[item["id"]] = item
                recent.append({"key": item["category"], "name": item["category"]})
            task["applied"] = list(by_id.values())
        task["recentCategories"] = self._recent(task["recentCategories"], recent)

    def _run(self, kind: str, task_id: str, generation: int) -> None:
        backend = self._backends[kind]
        empty_batches = 0
        try:
            while True:
                with self._lock:
                    if generation != self._generation.get(kind):
                        return
                    task = self._tasks.get(kind)
                    if self._shutdown.is_set():
                        self._finish_locked(kind, task_id, generation, "interrupted", error=INTERRUPTED)
                        return
                    if not task or task["id"] != task_id or task["status"] not in ACTIVE:
                        return
                    if task["remaining"] == 0:
                        self._finish_locked(kind, task_id, generation, "completed")
                        return
                    if task["status"] == "pausing":
                        self._finish_locked(kind, task_id, generation, "paused", reason="user")
                        return
                    if kind == "prompts" and backend.repository() != task["repository"]:
                        self._finish_locked(kind, task_id, generation, "failed",
                                            error="提示词仓库已切换，无法继续这个分类任务。")
                        return
                    LOGGER.info("分类批次开始 kind=%s task=%s batch=%s remaining=%s", kind, task_id,
                                task["batches"] + 1, task["remaining"])
                with self._execution[kind]:
                    result = backend.run_batch(
                        lambda: self._can_start(kind, task_id, generation),
                        lambda: self._should_abort(kind, task_id, generation),
                    )
                if result is None:
                    with self._lock:
                        if generation != self._generation.get(kind):
                            return
                        task = self._tasks.get(kind)
                        if self._shutdown.is_set():
                            self._finish_locked(kind, task_id, generation, "interrupted", error=INTERRUPTED)
                            return
                        if not task or task["id"] != task_id:
                            return
                        if task["remaining"] == 0:
                            self._finish_locked(kind, task_id, generation, "completed")
                            return
                        if task["status"] == "pausing":
                            self._finish_locked(kind, task_id, generation, "paused", reason="user")
                            return
                    continue
                with self._lock:
                    if generation != self._generation.get(kind):
                        return
                    task = self._tasks.get(kind)
                    if not task or task["id"] != task_id or task["status"] not in ACTIVE:
                        return
                    self._merge_batch_locked(kind, task, result)
                    batch_done = len(result.assignments) + len(result.applied)
                    made_progress = batch_done > 0 or result.remaining < task["remaining"]
                    task["classified"] = len(task["assignments"]) if kind == "skills" else len(task["applied"])
                    task["skipped"] += result.skipped
                    task["batches"] += 1
                    task["remaining"] = result.remaining
                    task["updatedAt"] = time.time()
                    self._save_best_effort_locked()
                    LOGGER.info("分类批次完成 kind=%s task=%s batch=%s 本批=%s 累计=%s 剩余=%s 跳过=%s",
                                kind, task_id, task["batches"], batch_done, task["classified"],
                                task["remaining"], result.skipped)
                    if task["remaining"] == 0:
                        self._finish_locked(kind, task_id, generation, "completed")
                        return
                    if task["status"] == "pausing":
                        self._finish_locked(kind, task_id, generation, "paused", reason="user")
                        return
                    if result.skipped and task["remaining"] > 0:
                        self._finish_locked(kind, task_id, generation, "paused", reason="concurrent_changes")
                        return
                if not made_progress:
                    empty_batches += 1
                    if empty_batches >= 3:
                        with self._lock:
                            self._finish_locked(kind, task_id, generation, "failed",
                                                error="分类没有进展，请检查索引与 AI 返回后重试。")
                        return
                else:
                    empty_batches = 0
        except ai.NotConfigured as error:
            with self._lock:
                self._finish_locked(kind, task_id, generation, "failed", error=str(error))
        except HTTPException as error:
            with self._lock:
                self._finish_locked(kind, task_id, generation, "failed", error=str(error.detail))
        except (httpx.HTTPError, ValueError, TypeError, LookupError) as error:
            LOGGER.warning("分类批次失败 kind=%s task=%s type=%s", kind, task_id, type(error).__name__)
            with self._lock:
                self._finish_locked(kind, task_id, generation, "failed", error=GENERIC_FAILURE)
        except Exception:
            LOGGER.exception("分类任务异常 kind=%s task=%s", kind, task_id)
            with self._lock:
                self._finish_locked(kind, task_id, generation, "failed", error=GENERIC_FAILURE)
        finally:
            self._release_worker(kind, generation)

    def _release_worker(self, kind: str, generation: int) -> None:
        with self._lock:
            worker = self._workers.get(kind)
            if worker and worker.generation == generation:
                self._workers.pop(kind, None)
            self._live.discard(threading.current_thread())

    def shutdown(self) -> None:
        self._shutdown.set()
        with self._lock:
            changed = False
            for task in self._tasks.values():
                if task["status"] in ACTIVE:
                    self._interrupt(task)
                    changed = True
            if changed:
                self._save_best_effort_locked()
            threads = list(self._live)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=5)
