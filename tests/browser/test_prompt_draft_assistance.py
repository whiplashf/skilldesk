import threading
from uuid import uuid4

import pytest
from playwright.sync_api import expect
from skilldesk import prompt_drafts


def test_duplicate_notice_compares_full_bodies_across_categories_and_allows_saving(page):
    tab, requests = page
    tab.set_viewport_size({"width": 390, "height": 844})
    body = "逐项检查页面的键盘导航、焦点顺序和错误反馈，最后按影响程度给出三条可以立即执行的改进建议。"
    headers = {"X-Skilldesk-Token": tab.request.get("/api/session").json()["token"], "If-Match": "0"}
    for title, category, text in [("交互清单", "设计", body), ("五条建议", "验收", body.replace("三条", "五条")),
                                  ("旅行笔记", "写作", "记录沿途看见的植物"), ("短指令", "摘要", "请总结这段文字")]:
        assert tab.request.put("/api/prompts/" + uuid4().hex, headers=headers,
                               data={"title": title, "category": category, "body": text}).ok
    tab.goto("/#/prompts", wait_until="networkidle")
    tab.get_by_role("button", name="写作 1").click()
    tab.get_by_role("searchbox").fill("旅行")
    tab.get_by_role("button", name="新建提示词").click()
    editor = tab.get_by_role("dialog", name="新建提示词")
    notice = editor.get_by_role("complementary", name="正文查重")
    field = editor.get_by_label("提示词正文")
    editor.get_by_label("标题", exact=True).fill("交互清单")
    field.fill("整理考试词汇并提出复习计划")
    expect(notice).to_have_count(0)
    field.fill("请总结这篇文字")
    expect(notice.locator("summary")).to_have_text("短指令高度相似 · 摘要")
    field.fill(body.replace("，", "，\n").replace("。", "！"))
    expect(notice.locator("summary").first).to_have_text("交互清单高度相似 · 设计")
    field.fill(body)
    expect(notice.locator("summary")).to_have_text(["交互清单正文相同 · 设计", "五条建议高度相似 · 验收"])
    notice.locator("summary").first.click()
    expect(notice.locator("pre").first).to_be_visible()
    expect(notice.locator("pre").first).to_have_text(body)
    expect(field).to_have_value(body)
    assert not any("/suggest-" in url or "/organize-draft" in url for url in requests)
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    editor.get_by_label("标题", exact=True).fill("我保留的版本")
    editor.get_by_role("button", name="保存提示词").click()
    expect(editor).to_have_count(0)
    saved = tab.request.get("/api/prompts").json()["items"]
    assert sorted(p["title"] for p in saved if p["body"] == body) == ["交互清单", "我保留的版本"]
    tab.get_by_role("button", name="编辑", exact=True).click()
    editor = tab.get_by_role("dialog", name="编辑提示词")
    expect(editor.get_by_label("正文查重")).to_have_count(0)
    editor.get_by_label("提示词正文").fill(body.replace("三条", "四条"))
    expect(editor.get_by_label("正文查重").locator("summary")).to_have_count(2)
    expect(editor.get_by_label("正文查重").get_by_text("我保留的版本")).to_have_count(0)


def test_one_action_recommends_a_title_and_fills_the_category_on_create_and_edit(page, monkeypatch):
    tab, requests = page
    calls = []

    def generate(_client, _settings, _instruction, payload):
        calls.append(payload)
        title = "团队周报摘要" if payload["title"] == "周报要点提炼" else "周报要点提炼"
        return {"title": title, "category": "周报"}

    monkeypatch.setattr(prompt_drafts, "chat_json", generate)
    tab.set_viewport_size({"width": 320, "height": 740})
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    editor = tab.get_by_role("dialog", name="新建提示词")
    suggest = editor.get_by_role("button", name="AI 整理标题和分类")
    expect(suggest).to_have_count(0)
    text = "提炼本周进展、阻碍和下周工作计划。"
    editor.get_by_label("提示词正文").fill(text)
    title = editor.get_by_label("标题", exact=True)
    title.fill("我的周报草稿")
    category = editor.get_by_label("分类", exact=True)
    category.fill("工作")
    expect(editor.get_by_role("button", name="AI", exact=False)).to_have_count(1)
    suggest.click()
    setup = tab.get_by_role("dialog", name="设置提示词 AI 整理")
    setup.get_by_label("兼容 OpenAI 的服务地址").fill("http://local.invalid/v1")
    setup.get_by_label("模型", exact=True).fill("fixture")
    setup.get_by_role("button", name="保存并整理").click()
    use = editor.get_by_role("button", name="采用标题")
    expect(use).to_be_visible()
    expect(title).to_have_value("我的周报草稿")
    expect(category).to_have_value("周报")
    assert calls == [{"title": "我的周报草稿", "excerpt": text, "categories": []}]
    assert tab.request.get("/api/prompts").json()["items"] == []
    use.click()
    expect(title).to_have_value("周报要点提炼")
    editor.get_by_role("button", name="撤销标题").click()
    expect(title).to_have_value("我的周报草稿")
    expect(category).to_have_value("周报")
    editor.get_by_role("button", name="撤销分类").click()
    expect(category).to_have_value("工作")
    expect(use).to_be_visible()
    title.fill("")
    suggest.click()
    use.click()
    expect(title).to_have_value("周报要点提炼")
    assert len(calls) == 2 and calls[1] == {"title": "", "excerpt": text, "categories": []}
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    editor.get_by_role("button", name="保存提示词").click()
    expect(editor).to_have_count(0)
    saved, = tab.request.get("/api/prompts").json()["items"]
    assert (saved["title"], saved["body"], saved["category"]) == ("周报要点提炼", text, "周报")
    tab.get_by_role("button", name="编辑", exact=True).click()
    editor = tab.get_by_role("dialog", name="编辑提示词")
    editor.get_by_role("button", name="AI 整理标题和分类").click()
    expect(editor.get_by_text("AI 建议保留当前分类")).to_be_visible()
    editor.get_by_role("button", name="采用标题").click()
    editor.get_by_role("button", name="保存提示词").click()
    expect(editor).to_have_count(0)
    updated, = tab.request.get("/api/prompts").json()["items"]
    assert (updated["id"], updated["title"], updated["body"]) == (saved["id"], "团队周报摘要", text)
    assert calls[2:] == [{"title": "周报要点提炼", "excerpt": text, "categories": ["周报"]}]
    assert not any("/suggest-" in url for url in requests)


@pytest.mark.parametrize("action", ["edit", "cancel"])
def test_outdated_organization_never_changes_the_draft(page, monkeypatch, action):
    tab, _ = page
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "http://local.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def generate(*_args):
        started.set()
        assert release.wait(10)
        finished.set()
        return {"title": "基于旧正文的标题", "category": "旧分类"}

    monkeypatch.setattr(prompt_drafts, "chat_json", generate)
    tab.expose_function("requestStarted", started.is_set)
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    editor = tab.get_by_role("dialog", name="新建提示词")
    body = editor.get_by_label("提示词正文")
    body.fill("旧正文")
    editor.get_by_label("标题", exact=True).fill("手动标题")
    organize = editor.get_by_role("button", name="AI 整理标题和分类")
    organize.click()
    try:
        cancel = editor.get_by_role("button", name="取消整理")
        expect(cancel).to_be_visible()
        tab.wait_for_function("() => window.requestStarted()")
        if action == "cancel":
            cancel.click()
        else:
            body.fill("全新的任务描述")
    finally:
        release.set()
    assert finished.wait(5)
    expect(organize).to_be_visible()
    expect(editor.get_by_role("button", name="采用标题")).to_have_count(0)
    expect(editor.get_by_label("标题", exact=True)).to_have_value("手动标题")
    expect(editor.get_by_label("分类", exact=True)).to_be_empty()


def test_incomplete_ai_reply_leaves_both_fields_intact_and_can_be_retried(page, monkeypatch):
    tab, _ = page
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "http://local.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    replies = iter([{"title": "不完整的建议"}, {"title": "生成验收清单", "category": "测试"}])
    monkeypatch.setattr(prompt_drafts, "chat_json", lambda *_: next(replies))
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    editor = tab.get_by_role("dialog", name="新建提示词")
    editor.get_by_label("提示词正文").fill("根据需求整理验收清单")
    title = editor.get_by_label("标题", exact=True)
    category = editor.get_by_label("分类", exact=True)
    title.fill("我的清单")
    category.fill("工作")
    organize = editor.get_by_role("button", name="AI 整理标题和分类")
    organize.click()
    expect(editor.get_by_role("alert")).to_contain_text("重试")
    expect(editor.get_by_role("button", name="采用标题")).to_have_count(0)
    expect(title).to_have_value("我的清单")
    expect(category).to_have_value("工作")
    organize.click()
    expect(editor.get_by_role("button", name="采用标题")).to_be_visible()
    expect(category).to_have_value("测试")
    expect(title).to_have_value("我的清单")
