import json

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import lock_entry, wait_task, write_lockfile, write_skill
from skilldesk import categories
from skilldesk.server import create_app

SKILLS = "/api/classification/skills"


def write_headers(client):
    return {"X-Skilldesk-Token": client.get("/api/session").json()["token"]}


def assignment(item, category):
    return {
        "identity_key": item["identity_key"], "name": item["name"], "realpath": item["realpath"],
        "category": {"key": category, "name": categories.label(category)},
    }


def provider(monkeypatch, respond):
    def handle(_transport, request):
        assert str(request.url) == "https://ai.example.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer example-key"
        data = json.loads(request.content)
        assert data["model"] == "example-model" and data["messages"][0]["role"] == "system"
        payload = json.loads(data["messages"][1]["content"])
        result = respond(payload)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "example-model")
    monkeypatch.setenv("SKILLDESK_AI_API_KEY", "example-key")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)


def test_classify_validates_description_and_resumes_after_failed_batch(fake_home, monkeypatch):
    store = fake_home / ".agents/skills"
    write_skill(store, "alpha", description="Review existing code", body="Omit this body entirely.")
    fallback = write_skill(store, "bravo")
    (fallback / "SKILL.md").write_text("---\nname: bravo\n---\n" + "界" * 700)
    write_skill(store, "charlie")
    monkeypatch.setattr(categories, "BATCH_SIZE", 2)
    calls = []

    def respond(items):
        calls.append(items)
        assert all(set(item) == {"id", "name", "description"} for item in items)
        if len(calls) == 1:
            assert [i["description"] for i in items] == ["Review existing code", "界" * 600]
            return [{"id": 1, "category": "web-design"}, {"id": 0, "category": "code-review"}]
        assert [item["name"] for item in items] == ["charlie"]
        return [] if len(calls) == 2 else [{"id": 0, "category": "development"}]

    with TestClient(create_app()) as client:
        headers = write_headers(client)
        index = client.get("/api/index").json()
        alpha, bravo, charlie = index["items"]
        assert index["pendingCategories"] == 3 and index["classifiedSkills"] == 0
        assert client.post(SKILLS + "/start").status_code == 403
        assert client.post(SKILLS + "/start", headers=headers).status_code == 501
        assert client.get(SKILLS).json() == {"task": None}
        provider(monkeypatch, respond)
        first = [assignment(alpha, "code-review"), assignment(bravo, "web-design")]
        started = client.post(SKILLS + "/start", headers=headers).json()["task"]
        assert started["status"] == "running" and started["remaining"] == 3
        failed = wait_task(client)
        assert failed["status"] == "failed" and failed["id"] == started["id"]
        assert (failed["classified"], failed["remaining"], failed["batches"]) == (2, 1, 1)
        assert failed["assignments"] == first and "本批分类失败" in failed["error"]
        pending = client.get("/api/index", params={"category": "pending"}).json()
        assert pending["total"] == 1 and pending["classifiedSkills"] == 2
        assert client.get("/api/skill-classifications").json() == {"remaining": 1, "assignments": first}
        resumed = client.post(SKILLS + "/start", headers=headers).json()["task"]
        assert resumed["id"] == started["id"] and resumed["status"] == "running"
        done = wait_task(client)
        last = assignment(charlie, "development")
        assert done["status"] == "completed"
        assert (done["classified"], done["remaining"], done["batches"]) == (3, 0, 2)
        assert done["assignments"] == [*first, last]
        again = client.post(SKILLS + "/start", headers=headers).json()["task"]
        assert again["id"] == done["id"] and again["assignments"] == done["assignments"]
    with TestClient(create_app()) as reopened:
        headers = write_headers(reopened)
        assert reopened.get("/api/index").json()["pendingCategories"] == 0
        assert reopened.get("/api/skill-classifications").json()["assignments"] == [*first, last]
        alpha = reopened.get("/api/index", params={"q": "alpha"}).json()["items"][0]
        assert alpha["category"] == {"key": "code-review", "name": "代码评审", "manual": False}
        file = store / "alpha/SKILL.md"
        file.write_text(file.read_text() + "\nChanged purpose.")
        reopened.post("/api/scan", headers=headers).raise_for_status()
        assert reopened.get("/api/index", params={"category": "pending"}).json()["items"][0]["name"] == "alpha"
    assert len(calls) == 3


def test_report_includes_each_installed_copy_and_respects_changes_during_classification(fake_home, monkeypatch):
    shared = fake_home / ".agents/skills"
    write_skill(shared, "both")
    write_skill(fake_home / ".claude/skills", "both")
    changed = write_skill(shared, "changed")
    write_skill(shared, "manual")
    with TestClient(create_app()) as client:
        headers = write_headers(client)
        first, second, _, manual = client.get("/api/index").json()["items"]
        calls = []

        def respond(items):
            calls.append(items)
            if len(calls) > 1:
                raise ValueError("stop after the manual classification window")
            assert [item["name"] for item in items] == ["both", "changed", "manual"]
            client.patch("/api/assets/" + manual["identity_key"], json={"category": "writing"},
                         headers={**headers, "If-Match": "0"}).raise_for_status()
            (changed / "SKILL.md").write_text("# Updated purpose")
            client.post("/api/scan", headers=headers).raise_for_status()
            return [{"id": item["id"], "category": "testing"} for item in items]

        provider(monkeypatch, respond)
        copies = [assignment(first, "testing"), assignment(second, "testing")]
        assert first["name"] == second["name"] == "both" and first["realpath"] != second["realpath"]
        assert client.post(SKILLS + "/start", headers=headers).json()["task"]["status"] == "running"
        task = wait_task(client)
        assert task["status"] == "failed" and task["id"]
        assert (task["classified"], task["remaining"]) == (2, 1)
        assert task["assignments"] == copies
        assert client.get("/api/skill-classifications").json() == {
            "remaining": 1, "assignments": [*copies, assignment(manual, "writing")],
        }


@pytest.mark.parametrize("reply", [
    [{"id": 0, "category": "other"}, {"id": 0, "category": "visual"}],
    [{"id": True, "category": "other"}, {"id": 0, "category": "visual"}],
    [{"id": 2, "category": "other"}, {"id": 0, "category": "visual"}],
    [{"id": 0, "category": "pending"}, {"id": 1, "category": "visual"}],
])
def test_invalid_response_leaves_whole_batch_pending(fake_home, monkeypatch, reply):
    for name in ("one", "two"):
        write_skill(fake_home / ".agents/skills", name)
    with TestClient(create_app()) as client:
        headers = write_headers(client)
        assert client.post(SKILLS + "/start", headers=headers).status_code == 501
        provider(monkeypatch, lambda _items: reply)
        started = client.post(SKILLS + "/start", headers=headers).json()["task"]
        failed = wait_task(client)
        assert failed["status"] == "failed" and failed["id"] == started["id"]
        assert failed["classified"] == 0 and failed["remaining"] == 2
        assert client.get("/api/index").json()["pendingCategories"] == 2
        assert not categories.stored()
        retried = client.post(SKILLS + "/start", headers=headers).json()["task"]
        assert retried["id"] == started["id"] and retried["status"] == "running"
        assert wait_task(client)["status"] == "failed"
        assert not categories.stored()


def test_category_counts_compose_with_repositories_agents_and_paging(fake_home):
    store = fake_home / ".agents/skills"
    records = {}
    for i in range(55):
        name = f"sample-{i:02d}"
        write_skill(store, name)
        records[name] = lock_entry("example/design" if i < 53 else "example/review", name + "/SKILL.md")
    write_lockfile(fake_home, records)
    write_skill(fake_home / ".claude/skills", "separate")
    with TestClient(create_app()) as client:
        def index(**params):
            return client.get("/api/index", params=params).json()

        groups = {"web-design": 52, "code-review": 3}
        items = index(limit=100)["items"]
        categories.save_results({
            categories.fingerprint(i): "web-design" if i["name"] < "sample-52" else "code-review"
            for i in items if i["name"].startswith("sample")
        }, "fixture")
        result = index(category="web-design", view="github", agent="codex", by_repository=True, offset=50)
        assert {g["key"]: g["count"] for g in result["categories"]} == groups
        assert result["total"] == result["matchedTotal"] == result["repositories"][0]["count"] == 52
        assert result["pendingCategories"] == 1 and len(result["items"]) == 2
        assert index(category="code-review", q="sample-5", by_repository=True)["matchedTotal"] == 3
        empty = index(category="web-design", agent="claude")
        assert empty["total"] == 0
        assert {g["key"]: g["count"] for g in empty["categories"]} == {"web-design": 0, "pending": 1}


def test_manual_choice_survives_rescan_and_can_revert_to_ai(fake_home):
    folder = write_skill(fake_home / ".agents/skills", "sample")
    with TestClient(create_app()) as client:
        headers = write_headers(client)
        item = client.get("/api/index").json()["items"][0]
        path = "/api/assets/" + item["identity_key"]
        detail = "/api/skill/" + item["identity_key"]

        def patch(revision, **changes):
            return client.patch(path, json=changes, headers={**headers, "If-Match": str(revision)})

        assert patch(0, category="invalid").status_code == 400
        categories.save_results({categories.fingerprint(item): "development"}, "fixture")
        assert patch(0, category="testing", favorite=True).json()["category"]["manual"]
        assert patch(0, category=None).status_code == 409
        assert client.get("/api/index?category=testing&view=favorites").json()["total"] == 1
        assert patch(1, category=None).json()["category"]["key"] == "development"
        patch(2, category="testing").raise_for_status()
        (folder / "SKILL.md").write_text("# New purpose")
        client.post("/api/scan", headers=headers).raise_for_status()
        rescanned = client.get(detail).json()
        assert rescanned["category"] == {"key": "testing", "name": "测试调试", "manual": True}
        assert client.post(SKILLS + "/start", headers=headers).json()["task"]["remaining"] == 0
        updated = patch(rescanned["libraryRevision"], category=None).json()
        assert updated["category"]["key"] == "pending" and updated["favorite"]
