"""Manage prompts in the current checkout's prompts/ directory."""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import prompt_catalog as catalog
from . import prompt_categories, prompt_dates, prompt_drafts
from .config import config_dir
from .library import read_json, write_json, writing
from .prompt_files import PromptFiles, working_files

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


class PromptText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=200_000)
    title: str = Field(default="", max_length=120)
    category: str = Field(default="", max_length=80)


class Prompt(PromptText):
    id: str
    revision: int = Field(ge=1)
    updatedAt: float
    createdAt: float | None = None
    favorite: bool = False


class PromptFavorite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    favorite: bool


class ClassifiedPrompt(BaseModel):
    id: UUID
    revision: int = Field(ge=1)


class LegacyBook(BaseModel):
    version: Literal[1]
    items: dict[str, Prompt]
    deleted: dict[str, int] = Field(default_factory=dict)


def fingerprint(info: dict, body: str) -> str:
    # A star can change while another window is editing the text or undoing a classification.
    info = {key: value for key, value in info.items() if key != "favorite"}
    return hashlib.sha256(json.dumps([info, body], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class PromptRepository:
    def __init__(self, files: PromptFiles):
        self.files = files
        manifest = files.get("catalog.json")
        self.entries = catalog.read_catalog(manifest.encode()) if manifest is not None else {}
        self.history = read_json(files.history, {})
        self.items: dict[str, Prompt] = {}
        self.index_changed = False
        dates = prompt_dates.addition_dates(files.project, self.entries, self.history)
        dates_changed = False
        for key, info in self.entries.items():
            body = files.get(info["path"])
            if body is None:
                raise ValueError("索引中的正文文件缺失")
            record = self.history.get(key, {})
            digest = fingerprint(info, body)
            created = dates[key]
            if record.get("digest") != digest:
                record = {"revision": record.get("revision", 0) + 1, "digest": digest,
                          "updatedAt": files.path(info["path"]).stat().st_mtime}
            if created is not None and prompt_dates.timestamp(info.get("createdAt")) is None:
                info["createdAt"] = created
                record["digest"] = fingerprint(info, body)
                dates_changed = True
            record["createdAt"] = created
            self.history[key] = record
            self.items[key] = Prompt(id=key, title=info["title"], category=info["category"], body=body,
                                     favorite=info.get("favorite", False),
                                     revision=record["revision"], updatedAt=record["updatedAt"], createdAt=created)
        if dates_changed:
            self.files.put("catalog.json", catalog.catalog_bytes(self.entries).decode())
        for key, record in self.history.items():
            if key not in self.items and record.get("digest") is not None:
                self.history[key] = {"revision": record["revision"] + 1, "digest": None, "createdAt": record.get("createdAt")}

    def revision(self, key: str) -> int:
        return self.history.get(key, {}).get("revision", 0)

    def destination(self, item: Prompt, prior: dict | None) -> str:
        path = catalog.entry_path(item.category, item.title)
        if prior and (prior["title"], prior["category"]) == (item.title, item.category):
            path = prior["path"]
        folder, filename = path.split("/")
        occupied = {entry["path"].casefold() for key, entry in self.entries.items() if key != item.id}
        for candidate in (path, f"{folder}/{filename[:-4][:42].rstrip()}-{item.id[:8]}.txt",
                          f"{folder}/{item.id}.txt"):
            if candidate.casefold() in occupied:
                continue
            if candidate == self.entries.get(item.id, {}).get("path") or not self.files.path(candidate).exists():
                return candidate
        raise ValueError("提示词文件名已被占用")

    def save(self, item: Prompt, *, source: dict | None = None) -> Prompt:
        key = item.id
        old = self.entries.get(key)
        record = self.history.get(key, {})
        prior = old or record.get("removed")
        path = self.destination(item, source or prior)
        info = {**(prior or source or {}), "title": item.title, "category": item.category, "path": path}
        if prior is None:
            info.pop("favorite", None)  # A new ID starts with its own star, even when copying attribution.
        item = item.model_copy(update={"favorite": info.get("favorite", False)})
        if item.createdAt is not None and info.get("createdAt") != item.createdAt:
            info["createdAt"] = item.createdAt
        self.files.put(path, item.body)
        if old and old["path"] != path:
            self.files.put(old["path"], None)
        if old != info:
            if old is None and "position" in record:
                entries = list(self.entries.items())
                entries.insert(record["position"], (key, info))
                self.entries = dict(entries)
            else:
                self.entries[key] = info
            self.index_changed = True
        self.history[key] = {"revision": item.revision, "updatedAt": item.updatedAt, "createdAt": item.createdAt,
                             "digest": fingerprint(info, item.body)}
        self.items[key] = item
        return item

    def set_favorite(self, key: str, favorite: bool) -> None:
        item = self.items.get(key)
        if item is None:
            raise HTTPException(404, "这条提示词已不存在")
        if item.favorite == favorite:
            return
        if favorite:
            self.entries[key]["favorite"] = True
        else:
            self.entries[key].pop("favorite", None)
        self.items[key] = item.model_copy(update={"favorite": favorite})
        self.index_changed = True

    def delete(self, key: str) -> int:
        position = list(self.entries).index(key)
        info = self.entries.pop(key)
        removed = self.items.pop(key)
        revision = removed.revision + 1
        self.files.put(info["path"], None)
        self.history[key] = {"revision": revision, "digest": None, "removed": info, "position": position,
                             "createdAt": removed.createdAt}
        self.index_changed = True
        return revision

    def finish(self) -> None:
        if self.index_changed:
            previous = self.files.get("README.md")
            readme = catalog.index_bytes(self.entries, previous.encode() if previous is not None else None)
            self.files.put("README.md", readme.decode())
            self.files.put("catalog.json", catalog.catalog_bytes(self.entries).decode())
        self.files.finish(self.history)
        self.files.original.update(self.files.edits)
        self.files.edits.clear()
        self.index_changed = False


def import_legacy(repo: PromptRepository) -> None:
    legacy = config_dir() / "prompts.json"
    marker = legacy.with_name("prompts.migrated.json")
    if marker.exists() or not legacy.is_file():
        return
    # A user can open several checkouts with a single old config. Import that file once.
    with writing():
        if marker.exists():
            return
        try:
            book = LegacyBook.model_validate_json(legacy.read_bytes())
            for key, item in book.items.items():
                if UUID(key).hex != key or item.id != key:
                    raise ValueError("提示词 ID 不匹配")
                item = item.model_copy(update={"createdAt": prompt_dates.timestamp(item.createdAt)
                                               or prompt_dates.timestamp(item.updatedAt)})
                existing = repo.items.get(key)
                if existing and (item.title, item.category, item.body) == (existing.title, existing.category, existing.body):
                    repo.save(existing.model_copy(update={"revision": max(item.revision, existing.revision),
                                                          "updatedAt": item.updatedAt,
                                                          "createdAt": existing.createdAt or item.createdAt}))
                    continue
                if existing:
                    # Keep both versions if the checkout has been edited since the private library was last used.
                    copy_title = item.title[:116] + "（旧库）"
                    seed = fingerprint({"title": item.title, "category": item.category}, item.body)
                    copy_id = uuid5(UUID(key), seed).hex
                    while copy_id in repo.items:
                        copy = repo.items[copy_id]
                        if (copy.title, copy.category, copy.body) == (copy_title, item.category, item.body):
                            break
                        copy_id = uuid5(UUID(copy_id), seed).hex
                    else:
                        copy = item.model_copy(update={"id": copy_id, "title": copy_title})
                        repo.save(copy, source=repo.entries[key])
                else:
                    repo.save(item)
            for key, revision in book.deleted.items():
                if key not in repo.history:
                    repo.history[key] = {"revision": revision, "digest": None}
        except (ValueError, TypeError) as exc:
            raise HTTPException(500, "旧提示词库无法导入，请检查配置目录里的 prompts.json。") from exc
        repo.finish()
        write_json(marker, {"repository": str(repo.files.project)})


@contextmanager
def repository():
    with working_files() as files:
        repo = PromptRepository(files)
        import_legacy(repo)
        yield repo
        repo.finish()


def conflict() -> HTTPException:
    return HTTPException(409, "这条提示词已在其他窗口或仓库中更改或删除")


@router.get("")
def list_prompts():
    with repository() as repo:
        response = {"items": sorted(repo.items.values(), key=lambda p: p.createdAt or 0, reverse=True)}
    if url := catalog.github_catalog_url():
        response["catalogUrl"] = url
    return response


@router.post("/organize-draft")
def organize_prompt_draft(draft: PromptText) -> dict[str, str]:
    with repository() as repo:
        names = prompt_categories.vocabulary(repo.items.values())
    return prompt_drafts.suggest(draft.title, draft.body, names)


@router.post("/suggest-title")
def suggest_prompt_title(draft: PromptText) -> dict[str, str]:
    return prompt_drafts.suggest(draft.title, draft.body)


@router.post("/suggest-category")
def suggest_prompt_category(draft: PromptText) -> dict[str, str]:
    if not draft.body.strip():
        raise HTTPException(400, "请先填写提示词正文")
    with repository() as repo:
        names = prompt_categories.vocabulary(repo.items.values())
    return {"category": prompt_categories.suggest([draft], names)[0]}


def pending_count(repo: PromptRepository) -> int:
    return sum(prompt_categories.uncategorized(p.category) for p in repo.items.values())


def select_batch(repo: PromptRepository) -> tuple[list[Prompt], list[str]]:
    candidates = [p for p in repo.items.values() if prompt_categories.uncategorized(p.category)]
    return candidates[:prompt_categories.BATCH_SIZE], prompt_categories.vocabulary(repo.items.values())


def apply_batch(batch: list[Prompt], choices: list[str]) -> dict:
    applied = []
    skipped = 0
    with repository() as repo:
        names_by_key = {name.casefold(): name for name in prompt_categories.vocabulary(repo.items.values())}
        for before, choice in zip(batch, choices):
            current = repo.items.get(before.id)
            if current is None or current.revision != before.revision:
                skipped += 1
                continue
            original = repo.entries[current.id]
            item = current.model_copy(update={"category": names_by_key.setdefault(choice.casefold(), choice),
                                              "revision": current.revision + 1})
            repo.save(item)
            repo.history[item.id]["beforeAiCategory"] = original
            applied.append({"id": item.id, "revision": item.revision, "category": item.category})
        remaining = pending_count(repo)
    return {"applied": applied, "skipped": skipped, "remaining": remaining}


def classify_batch(can_start, should_abort) -> dict | None:
    """Run one classification batch without holding the checkout lock during the AI call."""
    with repository() as repo:
        batch, names = select_batch(repo)
    if not batch:
        return {"applied": [], "skipped": 0, "remaining": 0}
    if not can_start():
        return None
    # Release the checkout lock while waiting for the model. Edits in other tabs take precedence.
    choices = prompt_categories.suggest(batch, names)
    if should_abort():
        return None
    return apply_batch(batch, choices)


def undo_classification(repo: PromptRepository, applied: list[ClassifiedPrompt]) -> dict[str, int]:
    restored = 0
    for receipt in applied:
        key = receipt.id.hex
        original = repo.history.get(key, {}).get("beforeAiCategory")
        item = repo.items.get(key)
        if not original or item is None or item.revision != receipt.revision:
            continue
        repo.save(item.model_copy(update={"category": original["category"], "revision": item.revision + 1}),
                  source=original)
        restored += 1
    return {"restored": restored, "skipped": len(applied) - restored}


@router.put("/{prompt_id}/favorite")
def set_prompt_favorite(prompt_id: UUID, change: PromptFavorite) -> PromptFavorite:
    with repository() as repo:
        repo.set_favorite(prompt_id.hex, change.favorite)
    return change


@router.put("/{prompt_id}")
def save_prompt(prompt_id: UUID, draft: PromptText, if_match: int = Header(ge=0)) -> Prompt:
    key = prompt_id.hex
    if not draft.body.strip():
        raise HTTPException(400, "请先填写提示词正文")
    first_line = draft.body.strip().splitlines()[0]
    title = draft.title.strip() or (first_line if len(first_line) <= 36 else first_line[:35] + "…")
    category = draft.category.strip()
    with repository() as repo:
        category = next((p.category for p in repo.items.values() if p.category.casefold() == category.casefold()), category)
        if category == "未分类":
            category = ""
        current = repo.items.get(key)
        revision = repo.revision(key)
        if (current and if_match in (revision, revision - 1)
                and (current.title, current.category, current.body) == (title, category, draft.body)):
            return current
        if if_match != revision:
            raise conflict()
        now = time.time()
        created = current.createdAt if current else now
        if current is None and revision:
            record = repo.history[key]
            removed = record.get("removed", {})
            created = prompt_dates.timestamp(record.get("createdAt")) or prompt_dates.timestamp(removed.get("createdAt"))
            if created is None:
                created = prompt_dates.timestamp(prompt_dates.first_additions(repo.files.project, {key}).get(key))
        item = Prompt(id=key, revision=revision + 1, updatedAt=now, createdAt=created,
                      title=title, category=category, body=draft.body)
        return repo.save(item)


@router.delete("/{prompt_id}")
def delete_prompt(prompt_id: UUID, if_match: int = Header(ge=1)) -> dict[str, int]:
    key = prompt_id.hex
    with repository() as repo:
        revision = repo.revision(key)
        if key not in repo.items and revision == if_match + 1:
            return {"revision": revision}
        if key not in repo.items or revision != if_match:
            raise conflict()
        return {"revision": repo.delete(key)}
