import threading
from uuid import uuid4

import pytest
from playwright.sync_api import expect
from skilldesk import prompt_categories, prompt_drafts


def test_prompt_classification_uses_full_library_and_can_undo(page, monkeypatch):
    tab, _ = page
    seen = []

    def classify(_client, _settings, _instruction, payload):
        seen.extend(item["title"] for item in payload["prompts"])
        assert payload["categories"] == ["交互设计"]
        return [{"id": 0, "category": "交互设计"}]

    monkeypatch.setattr(prompt_categories, "chat_json", classify)
    tab.goto("/#/prompts")
    for title, category in [("交互审查", "交互设计"), ("空状态检查", "")]:
        tab.get_by_role("button", name="新建提示词").click()
        tab.get_by_label("提示词正文").fill(title)
        tab.get_by_label("分类", exact=True).fill(category)
        tab.get_by_role("button", name="保存提示词").click()
        expect(tab.get_by_role("dialog")).to_have_count(0)
    assert not seen
    inbox = tab.get_by_role("complementary", name="提示词分类").get_by_role("group", name="整理未分类提示词")
    expect(tab.get_by_role("region", name="提示词列表").get_by_role("button", name="AI 分类")).to_have_count(0)
    tab.get_by_role("button", name="交互设计 1").click()
    search = tab.get_by_role("searchbox")
    search.fill("审查")
    start = inbox.get_by_role("button", name="AI 分类", exact=True)
    start.click()
    setup = tab.get_by_role("dialog", name="设置提示词 AI 分类")
    expect(setup).to_be_visible()
    tab.keyboard.press("Escape")
    expect(start).to_be_focused()
    start.press("Enter")
    setup.get_by_label("兼容 OpenAI 的服务地址").fill("http://local.invalid/v1")
    setup.get_by_label("模型", exact=True).fill("fixture")
    setup.get_by_role("button", name="保存并开始分类").click()
    expect(inbox.get_by_text("已完成 1 条分类，归入「交互设计」")).to_be_visible()
    expect(tab.get_by_role("button", name="交互设计 2")).to_have_attribute("aria-pressed", "true")
    expect(search).to_have_value("审查")
    expect(tab.get_by_role("listitem")).to_have_count(1)
    assert seen == ["空状态检查"]
    inbox.get_by_role("button", name="撤销分类").click()
    expect(inbox.get_by_text("已撤销 1 条分类")).to_be_visible()
    expect(inbox.get_by_role("button", name="未分类 1")).to_be_visible()
    tab.reload()
    expect(inbox.get_by_role("button", name="AI 分类", exact=True)).to_be_visible()
    assert seen == ["空状态检查"]


@pytest.mark.parametrize("undo_while_paused", [False, True])
def test_mobile_inbox_stays_visible_and_undo_covers_pause_and_resume(page, monkeypatch, undo_while_paused):
    tab, _ = page
    tab.set_viewport_size({"width": 320, "height": 720})
    headers = {"X-Skilldesk-Token": tab.request.get("/api/session").json()["token"], "If-Match": "0"}
    categories = ["交互设计", "学习", "决策", "需求评审", "数据分析", "写作", "提示词维护"]
    prompts = [("检查表单", ""), ("检查导航", "")] + [(name, name) for name in categories]
    for body, category in prompts:
        response = tab.request.put("/api/prompts/" + uuid4().hex, headers=headers, data={"body": body, "category": category})
        assert response.ok
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "http://local.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    monkeypatch.setattr(prompt_categories, "BATCH_SIZE", 1)
    release = threading.Event()
    started = threading.Event()
    calls = []

    def categorize(_client, _settings, _instruction, payload):
        calls.append(payload["prompts"][0]["title"])
        started.set()
        assert release.wait(10)
        return [{"id": 0, "category": "交互设计"}]

    monkeypatch.setattr(prompt_categories, "chat_json", categorize)
    tab.goto("/#/prompts", wait_until="networkidle")
    inbox = tab.get_by_role("group", name="整理未分类提示词")
    start = inbox.get_by_role("button", name="AI 分类", exact=True)
    before = start.bounding_box()
    scrolled = tab.locator(".prompt-category-links").evaluate("el => { el.scrollLeft = el.scrollWidth; return el.scrollLeft }")
    assert scrolled > 0 and start.bounding_box() == before
    expect(start).to_be_in_viewport(ratio=1)
    inbox.get_by_role("button", name="未分类 2").click()
    expect(tab.get_by_role("heading", name="未分类", exact=True)).to_be_visible()
    expect(tab.get_by_role("listitem")).to_have_count(2)
    assert not calls
    try:
        start.focus()
        with tab.expect_response("**/api/classification/prompts/start") as first:
            start.press("Enter")
        task_id = first.value.json()["task"]["id"]
        assert started.wait(10)
        inbox.get_by_role("button", name="暂停分类").click()
        expect(inbox.get_by_role("button", name="正在暂停…")).to_be_disabled()
    finally:
        release.set()
    expect(inbox.get_by_text("已暂停，已完成 1 条分类")).to_be_visible()
    undo = inbox.get_by_role("button", name="撤销分类")
    if undo_while_paused:
        undo.click()
        expect(inbox.get_by_text("已撤销 1 条分类")).to_be_visible()
        expect(inbox.get_by_role("button", name="未分类 2")).to_be_visible()
        expect(undo).to_have_count(0)
    with tab.expect_response("**/api/classification/prompts/start") as resumed:
        inbox.get_by_role("button", name="继续分类").click()
    assert resumed.value.json()["task"]["id"] == task_id
    expect(inbox.get_by_text("已完成 2 条分类，归入「交互设计」")).to_be_visible()
    expect(inbox.get_by_role("button", name="未分类 0")).to_have_attribute("aria-pressed", "true")
    expect(start).to_have_count(0)
    expect(tab.get_by_text("所有提示词都已分类", exact=True)).to_be_visible()
    tab.get_by_role("button", name="查看全部提示词").click()
    expect(inbox.get_by_role("button", name="未分类 0")).to_have_count(0)
    expect(tab.get_by_role("listitem")).to_have_count(len(prompts))
    undo.click()
    expect(inbox.get_by_text("已撤销 2 条分类")).to_be_visible()
    expect(inbox.get_by_role("button", name="未分类 2")).to_be_visible()
    assert calls == (["检查表单"] if undo_while_paused else []) + ["检查表单", "检查导航"]
    tab.reload()
    expect(start).to_be_visible()
    expect(undo).to_have_count(0)
    assert all(not item["category"] for item in tab.request.get("/api/prompts").json()["items"]
               if item["body"] in {"检查表单", "检查导航"})
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_draft_classification_reversible_and_manual_edit_wins_on_mobile(page, monkeypatch):
    tab, _ = page
    tab.set_viewport_size({"width": 390, "height": 844})
    release = threading.Event()
    calls = []

    def suggest(_client, _settings, _instruction, payload):
        calls.append(payload)
        if len(calls) == 2:
            assert release.wait(10)
        return {"title": f"草稿整理成报告（{len(calls)}）", "category": "文档写作"}

    monkeypatch.setattr(prompt_drafts, "chat_json", suggest)
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    editor = tab.get_by_role("dialog", name="新建提示词")
    organize = editor.get_by_role("button", name="AI 整理标题和分类")
    expect(organize).to_have_count(0)
    editor.get_by_label("提示词正文").fill("根据以下草稿写份报告")
    organize.click()
    setup = tab.get_by_role("dialog", name="设置提示词 AI 整理")
    expect(setup).to_be_visible()
    tab.keyboard.press("Escape")
    expect(editor.get_by_label("提示词正文")).to_have_value("根据以下草稿写份报告")
    organize.click()
    setup.get_by_label("兼容 OpenAI 的服务地址").fill("http://local.invalid/v1")
    setup.get_by_label("模型", exact=True).fill("fixture")
    setup.get_by_role("button", name="保存并整理").click()
    field = editor.get_by_label("分类", exact=True)
    expect(field).to_have_value("文档写作")
    expect(tab.get_by_role("listitem")).to_have_count(0)
    editor.get_by_role("button", name="撤销分类").click()
    expect(field).to_be_empty()
    try:
        with tab.expect_request("**/api/prompts/organize-draft"):
            organize.click()
        expect(editor.get_by_role("button", name="取消整理")).to_be_visible()
        field.fill("我选的分类")
    finally:
        release.set()
    expect(organize).to_be_visible()
    expect(field).to_have_value("我选的分类")
    expect(editor.get_by_text("建议标题「草稿整理成报告（2）」")).to_be_visible()
    editor.get_by_role("button", name="采用标题").click()
    expect(field).to_have_value("我选的分类")
    editor.get_by_role("button", name="保存提示词").click()
    expect(tab.get_by_role("button", name="我选的分类 1")).to_be_visible()
    assert tab.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
