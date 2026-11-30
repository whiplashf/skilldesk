import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import wait_task, write_skill
from skilldesk import categories, classification
from skilldesk.config import state_dir
from skilldesk.library import write_json
from skilldesk.server import create_app

SKILLS = "/api/classification/skills"


def headers(client):
    return {"X-Skilldesk-Token": client.get("/api/session").json()["token"]}


def provider(monkeypatch, respond):
    def handle(_transport, request):
        payload = json.loads(request.content)["messages"][1]["content"]
        result = respond(json.loads(payload))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "example")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)


def test_background_task_is_shared_and_keeps_running_without_polling(fake_home, monkeypatch):
    for name in ("alpha", "bravo", "charlie"):
        write_skill(fake_home / ".agents/skills", name)
    monkeypatch.setattr(categories, "BATCH_SIZE", 1)
    started, release = threading.Event(), threading.Event()
    calls = []

    def respond(items):
        calls.append(items[0]["name"])
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
        return [{"id": 0, "category": "testing"}]

    provider(monkeypatch, respond)
    with TestClient(create_app()) as client:
        token = headers(client)
        first = client.post(SKILLS + "/start", headers=token).json()["task"]
        assert first["status"] == "running" and first["remaining"] == 3
        assert started.wait(10)
        second = client.post(SKILLS + "/start", headers=token)
        assert second.status_code == 200
        assert second.json()["task"]["id"] == first["id"]
        assert calls == ["alpha"]
        # No page is polling here; releasing the fake AI lets the daemon worker finish.
        release.set()
        done = wait_task(client)
        assert done["status"] == "completed"
        assert calls == ["alpha", "bravo", "charlie"]
        assert [item["name"] for item in done["assignments"]] == calls
        assert (done["classified"], done["remaining"], done["batches"]) == (3, 0, 3)
        assert client.get(SKILLS).json()["task"]["id"] == first["id"]
        assert "另一窗口" not in json.dumps(done, ensure_ascii=False)


def test_pause_stops_new_batches_and_resume_finishes_remaining(fake_home, monkeypatch):
    for name in ("alpha", "bravo", "charlie"):
        write_skill(fake_home / ".agents/skills", name)
    monkeypatch.setattr(categories, "BATCH_SIZE", 1)
    started, release = threading.Event(), threading.Event()
    calls = []

    def respond(items):
        calls.append(items[0]["name"])
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
        return [{"id": 0, "category": "testing"}]

    provider(monkeypatch, respond)
    with TestClient(create_app()) as client:
        token = headers(client)
        task = client.post(SKILLS + "/start", headers=token).json()["task"]
        assert started.wait(10)
        pausing = client.post(SKILLS + "/pause", headers=token).json()["task"]
        assert pausing["status"] == "pausing" and pausing["id"] == task["id"]
        assert client.post(SKILLS + "/pause", headers=token).json()["task"]["status"] == "pausing"
        release.set()
        paused = wait_task(client, predicate=lambda value: value["status"] == "paused")
        assert paused["reason"] == "user"
        assert (paused["classified"], paused["remaining"], paused["batches"]) == (1, 2, 1)
        assert len(paused["assignments"]) == 1
        assert calls == ["alpha"]
        resumed = client.post(SKILLS + "/start", headers=token).json()["task"]
        assert resumed["id"] == task["id"] and resumed["status"] == "running"
        done = wait_task(client)
        assert done["status"] == "completed"
        assert calls == ["alpha", "bravo", "charlie"]
        assert [item["name"] for item in done["assignments"]] == calls
        assert done["classified"] == 3 and done["remaining"] == 0


@pytest.mark.parametrize("has_completed_task", [False, True])
def test_start_sees_new_skill_on_disk_without_an_index_request(fake_home, monkeypatch, has_completed_task):
    root = fake_home / ".agents/skills"
    provider(monkeypatch, lambda items: [{"id": 0, "category": "testing"}])
    if has_completed_task:
        write_skill(root, "first")
    with TestClient(create_app()) as client:
        token = headers(client)
        if has_completed_task:
            client.post(SKILLS + "/start", headers=token).raise_for_status()
            previous = wait_task(client)
            assert previous["status"] == "completed"
        write_skill(root, "new-skill")
        started = client.post(SKILLS + "/start", headers=token).json()["task"]
        assert started["status"] == "running" and started["remaining"] == 1
        if has_completed_task:
            assert started["id"] != previous["id"]
        done = wait_task(client)
        assert done["status"] == "completed"
        assert [item["name"] for item in done["assignments"]] == ["new-skill"]


def test_resume_reclassifies_changed_skills_without_reporting_a_stall(fake_home, monkeypatch):
    root = fake_home / ".agents/skills"
    names = list("abcdef")
    for name in names:
        write_skill(root, name)
    monkeypatch.setattr(categories, "BATCH_SIZE", 1)
    fourth, release = threading.Event(), threading.Event()
    calls = []

    def respond(items):
        calls.append(items[0]["name"])
        if len(calls) == 4:
            fourth.set()
            assert release.wait(10)
        return [{"id": 0, "category": "testing" if len(calls) <= 4 else "writing"}]

    provider(monkeypatch, respond)
    with TestClient(create_app()) as client:
        token = headers(client)
        task = client.post(SKILLS + "/start", headers=token).json()["task"]
        try:
            assert fourth.wait(10)
            client.post(SKILLS + "/pause", headers=token).raise_for_status()
        finally:
            release.set()
        assert wait_task(client)["status"] == "paused"
        for name in names[:4]:
            write_skill(root, name, body="Updated purpose")
        client.post("/api/scan", headers=token).raise_for_status()
        resumed = client.post(SKILLS + "/start", headers=token).json()["task"]
        assert resumed["id"] == task["id"] and resumed["remaining"] == len(names)
        done = wait_task(client)
        assert done["status"] == "completed", done
        assert calls == names[:4] + names
        assert (done["classified"], done["remaining"], done["batches"]) == (6, 0, 10)
        assert [(item["name"], item["category"]["key"]) for item in done["assignments"]] == [
            (name, "writing") for name in names
        ]


def test_start_reports_storage_failure_without_starting_a_worker(fake_home, monkeypatch):
    write_skill(fake_home / ".agents/skills", "alpha")
    provider(monkeypatch, lambda items: [{"id": 0, "category": "testing"}])
    calls = []
    original = classification.TaskManager._start_worker_locked

    def record(self, kind, task_id):
        calls.append((kind, task_id))
        return original(self, kind, task_id)

    def broken(self, tasks):
        raise classification.TaskStoreError("disk full")

    monkeypatch.setattr(classification.TaskManager, "_start_worker_locked", record)
    monkeypatch.setattr(classification.TaskStore, "save", broken)
    with TestClient(create_app()) as client:
        response = client.post(SKILLS + "/start", headers=headers(client))
        assert response.status_code == 500
        assert calls == []
        assert client.get(SKILLS).json() == {"task": None}


def test_recover_marks_running_task_interrupted_without_ai_then_resumes(fake_home, monkeypatch):
    write_skill(fake_home / ".agents/skills", "alpha")
    write_skill(fake_home / ".agents/skills", "bravo")
    now = time.time()
    task = {
        "id": "ab" * 16, "kind": "skills", "status": "running", "reason": None,
        "startedAt": now, "updatedAt": now, "finishedAt": None,
        "classified": 0, "remaining": 2, "skipped": 0, "batches": 0,
        "recentCategories": [], "assignments": [], "applied": [], "error": None, "repository": None,
    }
    write_json(state_dir() / "classification-tasks.json", {"version": 1, "tasks": {"skills": task}})
    calls = []

    with TestClient(create_app()) as client:
        recovered = client.get(SKILLS).json()["task"]
        assert recovered["id"] == task["id"] and recovered["status"] == "interrupted"
        assert recovered["remaining"] == 2 and recovered["classified"] == 0
        assert "服务已重启" in recovered["error"]
        assert calls == []

        def respond(items):
            calls.extend(item["name"] for item in items)
            return [{"id": index, "category": "testing"} for index in range(len(items))]

        provider(monkeypatch, respond)
        resumed = client.post(SKILLS + "/start", headers=headers(client)).json()["task"]
        assert resumed["id"] == task["id"] and resumed["status"] == "running"
        done = wait_task(client)
        assert done["status"] == "completed" and done["classified"] == 2
        assert calls == ["alpha", "bravo"]


def test_corrupt_task_file_is_isolated_and_does_not_block_startup(fake_home):
    path = state_dir() / "classification-tasks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    write_skill(fake_home / ".agents/skills", "alpha")
    with TestClient(create_app()) as client:
        assert client.get(SKILLS).json() == {"task": None}
        assert client.get("/api/health").status_code == 200
    assert not path.exists()
    assert list(path.parent.glob("classification-tasks.corrupt-*.json"))


def test_unknown_kind_pause_without_task_and_legacy_routes(fake_home):
    with TestClient(create_app()) as client:
        token = headers(client)
        assert client.get("/api/classification/other").status_code == 400
        assert client.post("/api/classification/other/start", headers=token).status_code == 400
        missing = client.post(SKILLS + "/pause", headers=token)
        assert missing.status_code == 404
        assert missing.json()["detail"] == "没有可暂停的分类任务"
        assert client.post("/api/ai/classify", headers=token).status_code in {404, 405}
        assert client.post("/api/prompts/classify", headers=token).status_code in {404, 405}
