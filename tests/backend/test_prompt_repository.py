import json
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from skilldesk import prompt_catalog as catalog
from skilldesk import prompt_files, prompts
from skilldesk.config import config_dir
from skilldesk.library import write_json
from skilldesk.server import create_app


@pytest.fixture
def http(fake_home):
    with TestClient(create_app()) as client:
        client.headers["X-Skilldesk-Token"] = client.get("/api/session").json()["token"]
        yield client


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def seed(items):
    root = catalog.PROJECT / "prompts"
    entries = {}
    for key, title, body in items:
        path = catalog.entry_path("学习", title)
        entries[key] = {"title": title, "category": "学习", "path": path, "author": "原作者", "source": catalog.ARTICLE}
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(body.encode())
    (root / "catalog.json").write_bytes(catalog.catalog_bytes(entries))
    (root / "README.md").write_bytes(catalog.index_bytes(entries) + b"\nEditorial note.\n")
    return root


def test_working_tree_only_and_same_titles(http, prompt_checkout):
    repo, origin = prompt_checkout
    initial, staged = git(repo, "rev-parse", "HEAD"), git(repo, "diff", "--cached")
    for title, body in [("A/B", "\r\n 首条  \n"), ("A B", "第二条")]:
        url = "/api/prompts/" + uuid4().hex
        http.put(url, headers={"If-Match": "0"}, json={"title": title, "category": "cache", "body": body}).raise_for_status()
    root = repo / "prompts"
    items = catalog.read_catalog((root / "catalog.json").read_bytes())
    assert {v["title"]: (root / v["path"]).read_bytes() for v in items.values()} == {
        "A/B": "\r\n 首条  \n".encode(), "A B": "第二条".encode(),
    }
    paths = set(git(repo, "ls-files", "-z", "--others", "--exclude-standard").decode().strip("\0").split("\0"))
    assert paths == {"prompts/catalog.json", "prompts/README.md", *("prompts/" + v["path"] for v in items.values())}
    assert git(repo, "diff", "--cached") == staged
    assert git(repo, "rev-parse", "HEAD") == git(origin, "rev-parse", "HEAD") == initial
    assert not (config_dir() / "prompts.json").exists()
    assert http.post(url + "/publication", json={}).status_code in (404, 405)


def test_favorite_travels_with_catalog_and_survives_edits_and_restore(http, monkeypatch, tmp_path):
    key, other = uuid4().hex, uuid4().hex
    root = seed([(key, "阅读", "原文\r\n"), (other, "笔记", "另一条")])
    url = "/api/prompts/" + key
    items = http.get("/api/prompts").json()["items"]
    before = next(item for item in items if item["id"] == key)
    assert not any(item["favorite"] for item in items)
    body_file = root / "学习/阅读.txt"
    modified = body_file.stat().st_mtime_ns
    for _ in range(2):
        assert http.put(url + "/favorite", json={"favorite": True}).json() == {"favorite": True}
    starred = next(item for item in http.get("/api/prompts").json()["items"] if item["id"] == key)
    assert starred == {**before, "favorite": True}
    assert body_file.stat().st_mtime_ns == modified and body_file.read_bytes() == "原文\r\n".encode()
    manifest = catalog.read_catalog((root / "catalog.json").read_bytes())
    assert manifest[key]["favorite"] is True and "favorite" not in manifest[other]
    assert "★ [阅读]" in (root / "README.md").read_text()

    # A draft opened before the star can still save text and move the prompt.
    draft = {"title": "做读书卡", "category": "阅读笔记", "body": "摘录关键原文"}
    edited = http.put(url, headers={"If-Match": str(before["revision"])}, json=draft).json()
    assert edited["favorite"] and edited["createdAt"] == before["createdAt"]
    assert catalog.read_catalog((root / "catalog.json").read_bytes())[key]["author"] == "原作者"
    clone = tmp_path / "cloned-checkout"
    shutil.copytree(root, clone / "prompts")
    with monkeypatch.context() as patch:
        patch.setattr(catalog, "PROJECT", clone)
        assert [item["id"] for item in http.get("/api/prompts").json()["items"] if item["favorite"]] == [key]
    deleted = http.delete(url, headers={"If-Match": str(edited["revision"])}).json()
    assert http.put(url + "/favorite", json={"favorite": True}).status_code == 404
    restored = http.put(url, headers={"If-Match": str(deleted["revision"])}, json=draft).json()
    assert restored["favorite"] and restored["body"] == draft["body"]
    for _ in range(2):
        assert http.put(url + "/favorite", json={"favorite": False}).json() == {"favorite": False}
    assert "favorite" not in catalog.read_catalog((root / "catalog.json").read_bytes())[key]
    assert "★" not in (root / "README.md").read_text()


def test_favorite_accepts_only_an_explicit_boolean_on_an_existing_prompt(http):
    key = uuid4().hex
    seed([(key, "原提示词", "正文")])
    url = f"/api/prompts/{key}/favorite"
    assert http.put(url, json={"favorite": True}, headers={"X-Skilldesk-Token": ""}).status_code == 403
    for data in ({}, {"favorite": "false"}, {"favorite": True, "body": "替换"}):
        assert http.put(url, json=data).status_code == 422
    item, = http.get("/api/prompts").json()["items"]
    assert not item["favorite"] and item["body"] == "正文"


def test_creation_order_survives_edits_delete_restore_and_a_fresh_checkout(http, monkeypatch, tmp_path):
    first, second, copy = (uuid4().hex for _ in range(3))
    ticks = iter([1000.1, 1000.2, 2000, 3000, 4000])
    monkeypatch.setattr(prompts, "time", SimpleNamespace(time=lambda: next(ticks)))

    def save(key, revision, body):
        result = http.put("/api/prompts/" + key, headers={"If-Match": str(revision)}, json={"body": body})
        result.raise_for_status()
        return result.json()

    assert save(first, 0, "早一些")["createdAt"] == 1000.1
    assert save(second, 0, "晚一些")["createdAt"] == 1000.2
    edited = save(first, 1, "改了标题和内容")
    assert (edited["updatedAt"], edited["createdAt"]) == (2000, 1000.1)
    assert [p["id"] for p in http.get("/api/prompts").json()["items"]] == [second, first]
    deleted = http.delete("/api/prompts/" + first, headers={"If-Match": "2"}).json()
    assert save(first, deleted["revision"], edited["body"])["createdAt"] == 1000.1
    assert save(copy, 0, edited["body"])["createdAt"] == 4000
    assert save(copy, 0, edited["body"])["createdAt"] == 4000  # an idempotent retry

    clone = tmp_path / "other-checkout"
    shutil.copytree(catalog.PROJECT / "prompts", clone / "prompts")
    monkeypatch.setattr(catalog, "PROJECT", clone)
    items = http.get("/api/prompts").json()["items"]
    assert [(p["id"], p["createdAt"]) for p in items] == [(copy, 4000), (second, 1000.2), (first, 1000.1)]


def test_old_dates_use_stable_ids_and_known_local_saves(http, monkeypatch):
    repo = catalog.PROJECT
    git(repo, "init", "-q", "-b", "main")
    old, newer, local, unknown = (uuid4().hex for _ in range(4))

    def commit_catalog(when):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{when} +0000")
        git(repo, "add", "--", "prompts")
        git(repo, "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "Catalog update", "--", "prompts")

    root = seed([(old, "原名", "最早的条目")])
    commit_catalog(1700000000)
    git(repo, "switch", "-qc", "collection")
    root = seed([(old, "后来改名", "编辑后的正文"), (newer, "第二条", "又一次提交")])
    commit_catalog(1710000000)
    git(repo, "switch", "-q", "main")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@1715000000 +0000")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
        "merge", "--no-ff", "-qm", "Merge collection", "collection")
    root = seed([(old, "后来改名", "编辑后的正文"), (newer, "第二条", "又一次提交"),
                 (local, "旧版本地保存", "尚未提交"), (unknown, "外部导入", "无历史记录")])
    manifest = root / "catalog.json"
    entries = catalog.read_catalog(manifest.read_bytes())
    original_files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file() and p != manifest}
    with prompt_files.working_files() as files:
        write_json(files.history, {local: {"revision": 3, "updatedAt": 1720000000,
                                           "digest": prompts.fingerprint(entries[local], "尚未提交")}})
    response = http.get("/api/prompts").json()
    assert [(p["id"], p["createdAt"]) for p in response["items"]] == [
        (local, 1720000000), (newer, 1710000000), (old, 1700000000), (unknown, None)]
    assert response["items"][0]["revision"] == 3
    recovered = catalog.read_catalog(manifest.read_bytes())
    for key, when in [(old, 1700000000), (newer, 1710000000), (local, 1720000000)]:
        assert recovered[key].pop("createdAt") == when
    assert recovered == entries
    assert {p: p.read_bytes() for p in original_files} == original_files
    assert http.get("/api/prompts").json() == response


def test_direct_edit_move_delete_and_undo_preserve_file_and_credits(http):
    key = uuid4().hex
    root = seed([(key, "阅读", "原正文"), (uuid4().hex, "另一条", "另一条正文")])
    url = "/api/prompts/" + key
    original_index = (root / "catalog.json").read_bytes()
    original_readme = (root / "README.md").read_bytes()
    current = next(item for item in http.get("/api/prompts").json()["items"] if item["id"] == key)
    file = root / "学习/阅读.txt"
    file.write_bytes(b"Edit from Git\r\n")
    assert http.put(url, headers={"If-Match": str(current["revision"])}, json={"body": "stale"}).status_code == 409
    updated = next(item for item in http.get("/api/prompts").json()["items"] if item["id"] == key)
    assert updated["body"] == "Edit from Git\r\n"
    draft = {"title": "阅读", "category": "学习", "body": "保留\n  精确换行\n"}
    changed = http.put(url, headers={"If-Match": str(updated["revision"])}, json=draft).json()
    assert file.read_bytes() == draft["body"].encode()
    assert (root / "catalog.json").read_bytes() == original_index
    assert (root / "README.md").read_bytes() == original_readme
    deleted = http.delete(url, headers={"If-Match": str(changed["revision"])}).json()
    assert not file.exists()
    restored = http.put(url, headers={"If-Match": str(deleted["revision"])}, json=draft).json()
    assert (root / "catalog.json").read_bytes() == original_index
    assert (root / "README.md").read_bytes() == original_readme
    assert file.read_bytes() == draft["body"].encode()
    http.put(url, headers={"If-Match": str(restored["revision"])}, json={**draft, "category": "验收", "title": "复核"}).raise_for_status()
    moved = catalog.read_catalog((root / "catalog.json").read_bytes())[key]
    assert not file.exists() and moved["path"] == "验收/复核.txt" and moved["source"] == catalog.ARTICLE
    assert (root / moved["path"]).read_bytes() == draft["body"].encode()
    assert (root / "README.md").read_bytes().endswith(b"Editorial note.\n")


def test_one_time_upgrade_preserves_existing_files_and_local_edits(http):
    same, different, extra = (uuid4().hex for _ in range(3))
    root = seed([(same, "相同", "正文"), (different, "有改动", "仓库版本")])
    def legacy(key, title, body):
        return {"id": key, "title": title, "category": "学习", "body": body, "revision": 7, "updatedAt": 123.0}
    rows = [legacy(same, "相同", "正文"), legacy(different, "有改动", "本机版本"), legacy(extra, "旧库新增", "添加")]
    archive = config_dir() / "prompts.json"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_text(json.dumps({"version": 1, "items": {row["id"]: row for row in rows}}))
    before = archive.read_bytes()
    migrated = http.get("/api/prompts").json()["items"]
    assert {item["body"] for item in migrated} == {"正文", "仓库版本", "本机版本", "添加"}
    assert next(item for item in migrated if item["id"] == same)["revision"] == 7
    assert next(item for item in migrated if item["id"] == extra)["createdAt"] == 123
    assert (root / "学习/有改动.txt").read_text() == "仓库版本"
    assert any(item["title"].endswith("（旧库）") for item in migrated)
    http.delete("/api/prompts/" + extra, headers={"If-Match": "7"}).raise_for_status()
    assert len(http.get("/api/prompts").json()["items"]) == 3
    assert not (root / "学习/旧库新增.txt").exists()
    copy = next(item for item in migrated if item["body"] == "本机版本")
    assert catalog.read_catalog((root / "catalog.json").read_bytes())[copy["id"]]["author"] == "原作者"
    assert archive.read_bytes() == before


def test_failed_write_rolls_back_and_retries_without_duplicate(http, monkeypatch):
    replace = prompt_files.replace_text
    failed = False
    def interrupt(path, text):
        nonlocal failed
        if path.name == "catalog.json" and not failed:
            failed = True
            raise OSError("interrupted")
        replace(path, text)
    monkeypatch.setattr(prompt_files, "replace_text", interrupt)
    url = "/api/prompts/" + uuid4().hex
    draft = {"body": "一次保存"}
    assert http.put(url, json=draft, headers={"If-Match": "0"}).status_code == 500
    assert http.get("/api/prompts").json()["items"] == []
    assert not (catalog.PROJECT / "prompts/未分类/一次保存.txt").exists()
    saved = http.put(url, json=draft, headers={"If-Match": "0"}).json()
    assert saved["body"] == "一次保存"
    assert http.put(url, json=draft, headers={"If-Match": "0"}).json() == saved


def test_reopen_finishes_interrupted_working_tree_write(http, monkeypatch):
    original = prompt_files.replace_text
    def stop(path, text):
        if path.name == "catalog.json":
            raise SystemExit()
        original(path, text)
    key = uuid4()
    with monkeypatch.context() as patch:
        patch.setattr(prompt_files, "replace_text", stop)
        with pytest.raises(SystemExit):
            prompts.save_prompt(key, prompts.PromptText(body="重启后恢复"), 0)
    [saved] = http.get("/api/prompts").json()["items"]
    assert (saved["id"], saved["revision"], saved["body"]) == (key.hex, 1, "重启后恢复")
    assert (catalog.PROJECT / "prompts/未分类/重启后恢复.txt").read_text() == saved["body"]


@pytest.mark.parametrize("path", ["../drafts.txt", "/root/file.txt", "设计/a/b.txt", ".git/config"])
def test_catalog_rejects_paths_outside_prompt_folders(path):
    info = {"title": "示例", "category": "测试", "path": path}
    with pytest.raises(ValueError):
        catalog.read_catalog(catalog.catalog_bytes({uuid4().hex: info}))
