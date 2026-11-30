import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import wait_task
from skilldesk import prompt_catalog as catalog
from skilldesk import prompt_categories
from skilldesk.server import create_app

BASE = "/api/prompts"
TASKS = "/api/classification/prompts"


@pytest.fixture
def client(fake_home):
    with TestClient(create_app()) as http:
        http.headers["X-Skilldesk-Token"] = http.get("/api/session").json()["token"]
        yield http


def save(client, title, body, category="", prior=None):
    prompt_id, revision = (prior["id"], prior["revision"]) if prior else (uuid4().hex, 0)
    response = client.put(f"{BASE}/{prompt_id}", headers={"If-Match": str(revision)},
                          json={"title": title, "body": body, "category": category})
    response.raise_for_status()
    return response.json()


def model(monkeypatch, choose):
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "example")
    monkeypatch.setattr(prompt_categories, "chat_json", lambda _http, _settings, _instruction, payload: choose(payload))


def test_batch_moves_and_undo_restore_original_files_and_credit(client, prompt_checkout, monkeypatch):
    folder = prompt_checkout[0] / "prompts"
    curated = save(client, "既有", "手动归类正文", "Design")
    body = "正文" * 300 + "\r\n  不发送的尾部\r\n"
    first = save(client, "起草", body)
    second = save(client, "分析", "比较备选方案")
    save(client, "留待下一批", "稍后处理")
    manifest = folder / "catalog.json"
    entries = catalog.read_catalog(manifest.read_bytes())
    original = entries[first["id"]]
    (folder / original["path"]).rename(folder / "未分类/原文件名.txt")
    original.update(path="未分类/原文件名.txt", source="作者署名", attribution="保留")
    manifest.write_bytes(catalog.catalog_bytes(entries))
    (folder / "README.md").write_bytes(catalog.index_bytes(entries))
    files = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    before = {p["id"]: p for p in client.get(BASE).json()["items"]}
    monkeypatch.setattr(prompt_categories, "BATCH_SIZE", 2)

    def choose(payload):
        if payload["prompts"][0]["title"] == "起草":
            assert payload == {"categories": ["Design"], "prompts": [
                {"id": 0, "title": "起草", "excerpt": body[:600]},
                {"id": 1, "title": "分析", "excerpt": "比较备选方案"}]}
            return [{"id": 1, "category": "决策"}, {"id": 0, "category": "design"}]
        assert payload == {"categories": ["Design", "决策"], "prompts": [
            {"id": 0, "title": "留待下一批", "excerpt": "稍后处理"}]}
        return [{"id": 0, "category": "学习"}]

    model(monkeypatch, choose)
    assert client.post(TASKS + "/start").json()["task"]["status"] == "running"
    result = wait_task(client, "prompts")
    assert result["status"] == "completed"
    assert (result["classified"], result["remaining"], result["skipped"]) == (3, 0, 0)
    after = {p["id"]: p for p in client.get(BASE).json()["items"]}
    assert after[curated["id"]] == curated
    assert after[first["id"]]["updatedAt"] == before[first["id"]]["updatedAt"]
    assert after[first["id"]]["createdAt"] == before[first["id"]]["createdAt"]
    assert after[second["id"]]["category"] == "决策"
    assert (folder / "Design/起草.txt").read_bytes() == body.encode()
    assert not (folder / original["path"]).exists()
    assert catalog.read_catalog(manifest.read_bytes())[first["id"]]["source"] == "作者署名"
    assert client.post(BASE + "/undo-classification", json=result["applied"]).json() == {"restored": 3, "skipped": 0}
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == files
    assert client.post(BASE + "/undo-classification", json=result["applied"]).json() == {"restored": 0, "skipped": 3}


def test_undo_survives_restart_and_stale_receipts_cannot_undo_a_later_classification(fake_home, monkeypatch):
    model(monkeypatch, lambda payload: [{"id": 0, "category": "学习"}])
    undo_url = BASE + "/undo-classification"
    with TestClient(create_app()) as client:
        client.headers["X-Skilldesk-Token"] = client.get("/api/session").json()["token"]
        prompt = save(client, "练习", "练习正文")
        client.post(TASKS + "/start").raise_for_status()
        first = wait_task(client, "prompts")
        receipt = first["applied"][0]
        undone = client.post(undo_url, params={"taskId": first["id"]}, json=[receipt]).json()
        assert (undone["restored"], undone["skipped"]) == (1, 0)

    with TestClient(create_app()) as client:
        client.headers["X-Skilldesk-Token"] = client.get("/api/session").json()["token"]
        persisted = client.get(TASKS).json()["task"]
        assert persisted["id"] == first["id"]
        assert persisted["classified"] == 1 and persisted["applied"] == [{**receipt, "undoConsumed": True}]
        client.post(TASKS + "/start").raise_for_status()
        second = wait_task(client, "prompts")
        fresh = second["applied"][0]
        assert second["id"] != first["id"] and fresh["id"] == prompt["id"]
        assert fresh["revision"] > receipt["revision"] and not fresh.get("undoConsumed")
        for task_id in [first["id"], second["id"]]:
            assert client.post(undo_url, params={"taskId": task_id}, json=[receipt]).status_code == 409
        assert client.get(BASE).json()["items"][0]["category"] == "学习"
        assert client.post(undo_url, params={"taskId": second["id"]}, json=[fresh]).json()["restored"] == 1


def test_explicit_draft_suggestion_only_reads_catalog(client, monkeypatch):
    existing = save(client, "已有提示词", "不发送这条正文", "学习")
    idle = client.post(TASKS + "/start").json()["task"]
    assert (idle["status"], idle["classified"], idle["remaining"]) == ("completed", 0, 0)
    draft = {"title": "问题", "body": "帮我写一个测试" + "字" * 850}
    url = BASE + "/suggest-category"
    assert client.post(url, json=draft, headers={"X-Skilldesk-Token": ""}).status_code == 403
    assert client.post(url, json=draft).status_code == 501
    assert client.post(url, json={"body": " \n"}).status_code == 400

    def suggest(payload):
        assert payload == {"categories": ["学习"], "prompts": [{"id": 0, "title": "问题", "excerpt": draft["body"][:600]}]}
        return [{"id": 0, "category": "测试"}]

    model(monkeypatch, suggest)
    assert client.post(url, json=draft).json() == {"category": "测试"}
    assert client.get(BASE).json()["items"] == [existing]


@pytest.mark.parametrize("bad", [
    [{"id": 0, "category": "学习"}, {"id": 0, "category": "写作"}],
    [{"id": 0, "category": "学习"}, {"id": True, "category": "写作"}],
    [{"id": 0, "category": "学习"}, {"id": 1, "category": "../无效路径"}],
    [{"id": 0, "category": "学习"}, {"id": 1, "category": "未分类"}],
])
def test_batch_validates_all_choices_before_saving(client, monkeypatch, bad):
    save(client, "一", "第一条")
    save(client, "二", "第二条")
    before = client.get(BASE).json()
    assert client.post(TASKS + "/start").status_code == 501
    assert client.get(TASKS).json() == {"task": None}
    model(monkeypatch, lambda _: bad)
    started = client.post(TASKS + "/start").json()["task"]
    failed = wait_task(client, "prompts")
    assert failed["id"] == started["id"] and failed["status"] == "failed"
    assert failed["classified"] == 0 and failed["remaining"] == 2
    assert client.get(BASE).json() == before


def test_classification_and_undo_respect_concurrent_edits(client, monkeypatch):
    edited, removed, next_edit, untouched = [save(client, name, "原文") for name in ("改写", "删除", "后续编辑", "保留")]
    started, resume = threading.Event(), threading.Event()

    def delayed(payload):
        started.set()
        assert resume.wait(10)
        return [{"id": p["id"], "category": "写作"} for p in payload["prompts"]]

    model(monkeypatch, delayed)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(client.post, TASKS + "/start")
        started_request = task.result().json()["task"]
        try:
            assert started.wait(10)
            again = client.post(TASKS + "/start").json()["task"]
            assert again["id"] == started_request["id"] and again["status"] == "running"
            save(client, "改写", "另一窗口的正文", "手工", edited)
            client.put(f"{BASE}/{untouched['id']}/favorite", json={"favorite": True}).raise_for_status()
            client.delete(f"{BASE}/{removed['id']}", headers={"If-Match": "1"}).raise_for_status()
        finally:
            resume.set()
    result = wait_task(client, "prompts")
    assert (result["classified"], result["skipped"], result["remaining"]) == (2, 2, 0)
    latest = {p["id"]: p for p in client.get(BASE).json()["items"]}
    assert latest[edited["id"]]["category"] == "手工" and removed["id"] not in latest
    assert latest[untouched["id"]]["favorite"]
    client.put(f"{BASE}/{untouched['id']}/favorite", json={"favorite": False}).raise_for_status()
    save(client, next_edit["title"], "后续编辑", "写作", latest[next_edit["id"]])
    assert client.post(BASE + "/undo-classification", json=result["applied"]).json() == {"restored": 1, "skipped": 1}
    latest = {p["id"]: p for p in client.get(BASE).json()["items"]}
    assert latest[next_edit["id"]]["body"] == "后续编辑" and latest[next_edit["id"]]["category"] == "写作"
    assert latest[untouched["id"]]["category"] == ""
    assert not latest[untouched["id"]]["favorite"]


def test_skipped_batch_with_remaining_pauses_then_resumes(client, prompt_checkout, monkeypatch):
    first, second, third = [save(client, name, "原文") for name in ("一", "二", "三")]
    started, release = threading.Event(), threading.Event()
    calls = []

    def delayed(payload):
        calls.append([item["title"] for item in payload["prompts"]])
        if len(calls) == 1:
            started.set()
            assert release.wait(10)
        return [{"id": index, "category": "写作"} for index in range(len(payload["prompts"]))]

    model(monkeypatch, delayed)
    monkeypatch.setattr(prompt_categories, "BATCH_SIZE", 2)
    with ThreadPoolExecutor(1) as pool:
        request = pool.submit(client.post, TASKS + "/start")
        assert request.result().json()["task"]["status"] == "running"
        assert started.wait(10)
        save(client, "一", "另一窗口的正文", "手工", first)
        client.delete(f"{BASE}/{second['id']}", headers={"If-Match": "1"}).raise_for_status()
        release.set()
    paused = wait_task(client, "prompts", predicate=lambda task: task["status"] == "paused")
    assert paused["reason"] == "concurrent_changes"
    assert (paused["classified"], paused["skipped"], paused["remaining"]) == (0, 2, 1)
    assert paused["applied"] == []
    resumed = client.post(TASKS + "/start").json()["task"]
    assert resumed["id"] == paused["id"] and resumed["status"] == "running"
    done = wait_task(client, "prompts")
    assert done["status"] == "completed"
    assert (done["classified"], done["skipped"], done["remaining"]) == (1, 2, 0)
    assert [item["id"] for item in done["applied"]] == [third["id"]]
    assert calls == [["一", "二"], ["三"]]
