import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from skilldesk import prompt_drafts
from skilldesk.server import create_app


@pytest.fixture
def client(fake_home):
    with TestClient(create_app()) as http:
        http.headers["X-Skilldesk-Token"] = http.get("/api/session").json()["token"]
        yield http


def test_suggest_title_uses_only_the_current_draft_and_does_not_save(client, monkeypatch):
    path = "/api/prompts/suggest-title"
    draft = {"title": " 原标题 ", "body": "开头" * 1000 + "中间不发送" * 800 + "结尾" * 600}
    assert client.post(path, json=draft, headers={"X-Skilldesk-Token": ""}).status_code == 403
    assert client.post(path, json={"body": " \n "}).status_code == 400
    assert client.post(path, json=draft).status_code == 501
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    payloads = []

    def model(_transport, request):
        assert str(request.url) == "https://ai.example.invalid/v1/chat/completions"
        messages = json.loads(request.content)["messages"]
        assert messages[0]["role"] == "system"
        payloads.append(json.loads(messages[1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"title":"  归纳文章的主要结论  "}'}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", model)
    assert client.post(path, json=draft).json() == {"title": "归纳文章的主要结论"}
    excerpt = payloads[0]["excerpt"]
    assert len(excerpt) == prompt_drafts.EXCERPT_LENGTH
    assert draft["body"].startswith(excerpt.split("\n…\n")[0]) and draft["body"].endswith(excerpt.split("\n…\n")[1])
    assert "中间不发送" not in excerpt and payloads[0] == {"title": "原标题", "excerpt": excerpt}
    assert client.post(path, json={"body": "提炼要点"}).status_code == 200
    assert payloads[1] == {"title": "", "excerpt": "提炼要点"}
    assert client.get("/api/prompts").json()["items"] == []


@pytest.mark.parametrize("reply", [[], {}, {"title": 123}, {"title": "  "}, {"title": "多行\n标题"}, {"title": "字" * 121}])
def test_invalid_title_suggestion_is_recoverable(client, monkeypatch, reply):
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    monkeypatch.setattr(prompt_drafts, "chat_json", lambda *_: reply)
    assert client.post("/api/prompts/suggest-title", json={"body": "提炼要点"}).status_code == 502
    assert client.get("/api/prompts").json()["items"] == []


def test_organize_draft_uses_one_model_request_and_the_repository_vocabulary(client, monkeypatch):
    path = "/api/prompts/organize-draft"
    draft = {"title": " 设计检查 ", "body": "开头" * 1000 + "中间不发送" * 800 + "结尾" * 600}
    assert client.post(path, json=draft, headers={"X-Skilldesk-Token": ""}).status_code == 403
    assert client.post(path, json={"body": " \n "}).status_code == 400
    assert client.post(path, json=draft).status_code == 501
    stored = client.put("/api/prompts/" + uuid4().hex, headers={"If-Match": "0"},
                        json={"category": "Design", "body": "库中另一条正文"}).json()
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    calls = []

    def model(_transport, request):
        assert request.url.path == "/v1/chat/completions"
        system, user = json.loads(request.content)["messages"]
        assert system["role"] == "system" and all(key in system["content"] for key in ('"title"', '"category"'))
        calls.append(json.loads(user["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"title":" 检查设计稿 ","category":"design"}'}}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", model)
    assert client.post(path, json=draft).json() == {"title": "检查设计稿", "category": "Design"}
    sent, = calls
    assert sent == {"title": "设计检查", "categories": ["Design"],
                    "excerpt": "开头" * 1000 + "\n…\n" + draft["body"][-997:]}
    assert client.get("/api/prompts").json()["items"] == [stored]


@pytest.mark.parametrize("reply", [{"title": "标题"}, {"category": "新分类"}, {"title": "", "category": "新分类"},
                                   {"title": "标题", "category": 3}, {"title": "标题", "category": "目录/文件"},
                                   {"title": "标题", "category": "未分类"}])
def test_organize_draft_rejects_partial_or_invalid_results(client, monkeypatch, reply):
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "https://ai.example.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    monkeypatch.setattr(prompt_drafts, "chat_json", lambda *_: reply)
    assert client.post("/api/prompts/organize-draft", json={"body": "提炼要点"}).status_code == 502
    assert client.get("/api/prompts").json()["items"] == []


def test_prompt_text_and_categories_survive_reindex_and_restart(client):
    url = "/api/prompts/" + uuid4().hex
    assert client.get("/api/prompts").json() == {"items": []}
    body = "\n  分步说明\n\n    keep indentation\n"
    draft = {"body": body, "category": "  Design  "}
    created = client.put(url, headers={"If-Match": "0"}, json=draft).json()
    assert (created["title"], created["category"], created["body"]) == ("分步说明", "Design", body)
    assert client.put(url, headers={"If-Match": "0"}, json=draft).json() == created
    second = client.put("/api/prompts/" + uuid4().hex, headers={"If-Match": "0"},
                        json={"body": "Another", "category": "design"}).json()
    assert second["category"] == "Design"
    client.post("/api/scan").raise_for_status()
    with TestClient(create_app()) as reopened:
        assert reopened.get("/api/prompts").json()["items"] == [second, created]


def test_prompt_writes_validation_and_unreadable_storage(client, fake_home):
    url = "/api/prompts/" + uuid4().hex
    assert client.put(url, json={"body": "Text"}, headers={"If-Match": "0", "X-Skilldesk-Token": ""}).status_code == 403
    assert client.put(url, json={"body": "  \n "}, headers={"If-Match": "0"}).status_code == 400
    assert client.put(url, json={"body": "x" * 200_001}, headers={"If-Match": "0"}).status_code == 422
    storage = fake_home / ".config/skilldesk/prompts.json"
    storage.parent.mkdir(parents=True, exist_ok=True)
    storage.write_text("{damaged")
    assert client.get("/api/prompts").status_code == 500
    assert client.put(url, json={"body": "Text"}, headers={"If-Match": "0"}).status_code == 500
    assert storage.read_text() == "{damaged"


def test_conflicts_delete_retry_and_undo_keep_later_edits(client):
    url = "/api/prompts/" + uuid4().hex
    client.put(url, headers={"If-Match": "0"}, json={"body": "Original"}).raise_for_status()
    with ThreadPoolExecutor(2) as pool:
        edits = list(pool.map(lambda text: client.put(url, headers={"If-Match": "1"}, json={"body": text}), ["A", "B"]))
    assert sorted(response.status_code for response in edits) == [200, 409]
    latest = next(response.json() for response in edits if response.status_code == 200)
    assert client.delete(url, headers={"If-Match": "1"}).status_code == 409
    deleted = client.delete(url, headers={"If-Match": "2"}).json()
    assert client.delete(url, headers={"If-Match": "2"}).json() == deleted
    assert not client.get("/api/prompts").json()["items"]
    assert client.put(url, headers={"If-Match": "0"}, json={"body": "Original"}).status_code == 409
    restored = client.put(url, headers={"If-Match": str(deleted["revision"])}, json={"body": latest["body"]}).json()
    assert (restored["id"], restored["body"], restored["revision"]) == (latest["id"], latest["body"], 4)
    assert client.delete(url, headers={"If-Match": "2"}).status_code == 409
