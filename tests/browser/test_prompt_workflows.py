import subprocess
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect
from skilldesk import prompts


def test_recent_additions_stay_in_order_after_edit_filter_and_reload(page, monkeypatch):
    tab, _ = page
    tab.set_viewport_size({"width": 320, "height": 740})
    ticks = iter([1704067200, 1704070800, 1800000000])
    monkeypatch.setattr(prompts, "time", SimpleNamespace(time=lambda: next(ticks)))
    tab.goto("/#/prompts")
    for title in ("先添加", "后添加"):
        tab.get_by_role("button", name="新建提示词").click()
        tab.get_by_label("提示词正文").fill("共同关键词 " + title)
        tab.get_by_label("标题", exact=True).fill(title)
        tab.get_by_label("分类", exact=True).fill("学习")
        tab.get_by_role("button", name="保存提示词").click()
        expect(tab.get_by_role("dialog")).to_have_count(0)
    recent = tab.get_by_role("list", name="最近添加")
    expect(recent.locator("strong")).to_have_text(["后添加", "先添加"])
    expect(recent.locator("time").first).to_have_attribute("datetime", "2024-01-01T01:00:00.000Z")
    recent.get_by_role("button", name="先添加", exact=True).click()
    recent.get_by_role("button", name="编辑", exact=True).click()
    tab.get_by_label("提示词正文").fill("共同关键词 修改旧条目")
    tab.get_by_role("button", name="保存提示词").click()
    expect(tab.get_by_role("dialog")).to_have_count(0)
    tab.reload()
    tab.get_by_role("button", name="学习 2").click()
    tab.get_by_role("searchbox").fill("共同关键词")
    expect(recent.locator("strong")).to_have_text(["后添加", "先添加"])
    expect(recent.locator("time").last).to_have_attribute("datetime", "2024-01-01T00:00:00.000Z")
    expect(recent.locator("time").last).to_contain_text("添加")
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_favorite_view_is_global_searchable_and_bookmarkable_on_mobile(page):
    tab, _ = page
    tab.set_viewport_size({"width": 320, "height": 740})
    headers = {"X-Skilldesk-Token": tab.request.get("/api/session").json()["token"], "If-Match": "0"}
    for title, category, body in [("周报", "写作", "归纳进展"), ("表单检查", "设计", "检查反馈"), ("旅行", "计划", "制作路书")]:
        assert tab.request.put("/api/prompts/" + uuid4().hex, headers=headers,
                               data={"title": title, "category": category, "body": body}).ok
    tab.goto("/#/prompts", wait_until="networkidle")
    views = tab.get_by_role("group", name="提示词范围")
    rows = tab.get_by_role("list", name="最近添加")
    views.get_by_role("button", name="已收藏 0").click()
    expect(tab.get_by_text("还没有收藏提示词", exact=True)).to_be_visible()
    tab.get_by_role("button", name="查看全部提示词").click()
    rows.get_by_role("button", name="收藏 周报", exact=True).press("Enter")
    expect(views.get_by_role("button", name="已收藏 1")).to_be_visible()
    expect(rows.get_by_role("button", name="周报", exact=True)).to_have_attribute("aria-expanded", "false")
    rows.get_by_role("button", name="收藏 表单检查", exact=True).click()
    expect(views.get_by_role("button", name="已收藏 2")).to_be_visible()
    tab.get_by_role("button", name="计划 1").click()
    expect(rows.locator("strong")).to_have_text(["旅行"])
    rail = tab.locator(".prompt-category-links")
    rail.evaluate("el => { el.scrollLeft = el.scrollWidth }")
    favorites = views.get_by_role("button", name="已收藏 2")
    expect(favorites).to_be_in_viewport(ratio=1)
    favorites.click()
    expect(rows.locator("strong")).to_have_text(["表单检查", "周报"])
    assert tab.url.endswith("#/prompts?view=favorites")
    tab.reload()
    expect(favorites).to_have_attribute("aria-pressed", "true")
    search = tab.get_by_role("searchbox")
    search.fill("归纳")
    expect(rows.locator("strong")).to_have_text(["周报"])
    rows.get_by_role("button", name="复制 周报").click()
    expect(rows.get_by_text("已复制", exact=True)).to_be_visible()
    search.fill("路书")
    expect(tab.get_by_text("收藏中没有匹配的提示词")).to_be_visible()
    tab.get_by_role("button", name="清除搜索").click()
    rows.get_by_role("button", name="取消收藏 周报", exact=True).click()
    expect(rows.locator("strong")).to_have_text(["表单检查"])
    rows.get_by_role("button", name="取消收藏 表单检查", exact=True).click()
    expect(tab.get_by_text("还没有收藏提示词", exact=True)).to_be_visible()
    tab.get_by_role("button", name="撤销", exact=True).click()
    expect(rows.locator("strong")).to_have_text(["表单检查"])
    expect(views.get_by_role("button", name="已收藏 1")).to_have_attribute("aria-pressed", "true")
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    tab.reload()
    expect(rows.locator("strong")).to_have_text(["表单检查"])


def test_failed_star_keeps_prompt_visible_and_can_be_retried(page):
    tab, _ = page
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    tab.get_by_label("提示词正文").fill("待收藏")
    tab.get_by_role("button", name="保存提示词").click()
    star = tab.get_by_role("button", name="收藏 待收藏", exact=True)
    tab.route("**/favorite", lambda route: route.fulfill(status=500, json={"detail": "收藏保存失败"}), times=1)
    star.click()
    expect(tab.get_by_role("alert")).to_have_text("收藏保存失败")
    expect(star).to_have_attribute("aria-pressed", "false")
    tab.get_by_role("button", name="重试", exact=True).click()
    expect(tab.get_by_role("button", name="已收藏 1")).to_be_visible()
    expect(tab.get_by_role("alert")).to_have_count(0)


def test_save_to_working_tree_without_publishing(page, prompt_checkout):
    tab, requests = page
    repo, origin = prompt_checkout
    tab.set_viewport_size({"width": 390, "height": 844})
    tab.goto("/#/prompts", wait_until="networkidle")
    tab.get_by_role("button", name="新建提示词").click()
    body = "请检查表单状态。\n  保留空白。"
    tab.get_by_label("提示词正文").fill(body)
    tab.get_by_label("标题", exact=True).fill("表单检查")
    tab.get_by_role("button", name="保存提示词").click()
    expect(tab.get_by_role("status").filter(has_text="保存到仓库")).to_be_visible()
    expect(tab.get_by_role("button", name="编辑", exact=True)).to_be_visible()
    expect(tab.get_by_role("button", name="发布到 GitHub")).to_have_count(0)
    assert (repo / "prompts/未分类/表单检查.txt").read_bytes() == body.encode()
    assert subprocess.check_output(["git", "-C", str(repo), "diff", "--cached", "--name-only"]).splitlines() == [b"unrelated.txt"]
    assert subprocess.check_output(["git", "-C", str(origin), "rev-list", "--count", "HEAD"]).strip() == b"1"
    assert not any("/publication" in url for url in requests)


def test_save_find_copy_reclassify_and_undo_on_mobile(page):
    tab, requests = page
    tab.set_viewport_size({"width": 390, "height": 844})
    tab.goto("/#/library", wait_until="networkidle")
    requests.clear()  # Measure network access during the prompt workflow.
    tab.get_by_role("link", name="提示词库").click()
    tab.get_by_role("button", name="新建提示词").click()
    body = "审查表单\n\n  保留缩进和列表。\n- 核对输入反馈\n"
    tab.get_by_label("提示词正文").fill(body)
    tab.get_by_label("分类", exact=True).fill("产品设计")
    tab.get_by_role("button", name="稍后继续").click()
    tab.reload()
    tab.get_by_role("button", name="继续草稿").click()
    expect(tab.get_by_label("提示词正文")).to_have_value(body)
    tab.get_by_role("button", name="保存提示词").click()
    row = tab.get_by_role("listitem").filter(has=tab.get_by_role("button", name="审查表单", exact=True))
    expect(row.get_by_role("button", name="复制 审查表单")).to_be_visible()
    tab.reload()
    tab.get_by_role("button", name="产品设计 1").click()
    tab.keyboard.press("/")
    search = tab.get_by_role("searchbox", name="搜索提示词")
    expect(search).to_be_focused()
    search.fill("输入反馈")
    expect(row).to_be_visible()
    search.fill("没有这一段")
    expect(tab.get_by_text("没有匹配的提示词")).to_be_visible()
    search.press("Escape")
    expect(search).to_be_empty()
    origin = tab.url.split("/#")[0]
    tab.context.grant_permissions(["clipboard-write", "clipboard-read"], origin=origin)
    row.get_by_role("button", name="复制 审查表单").click()
    expect(row.get_by_text("已复制", exact=True)).to_be_visible()
    assert tab.evaluate("expected => navigator.clipboard.readText().then(text => text === expected)", body)
    tab.evaluate("navigator.clipboard.writeText('')")
    # A plain HTTP LAN origin has no async clipboard. Exercise the real selection-based copy and paste.
    tab.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined})")
    row.get_by_role("button", name="复制 审查表单").click()
    expect(row.get_by_text("已复制", exact=True)).to_be_visible()
    tab.evaluate("() => { const t = document.createElement('textarea'); t.id='paste-check'; document.body.append(t); t.focus(); }")
    tab.keyboard.press("Control+v")
    expect(tab.locator("#paste-check")).to_have_value(body)
    tab.locator("#paste-check").evaluate("element => element.remove()")
    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row.get_by_role("button", name="编辑", exact=True).click()
    tab.get_by_label("分类", exact=True).fill("验收")
    tab.get_by_role("button", name="保存提示词").click()
    expect(tab.get_by_role("button", name="验收 1")).to_have_attribute("aria-pressed", "true")
    row.get_by_role("button", name="删除…").click()
    row.get_by_role("button", name="确认删除").click()
    expect(tab.get_by_text("还没有提示词", exact=True)).to_be_visible()
    tab.get_by_role("button", name="撤销").click()
    expect(row.locator("pre")).to_have_text(body)
    assert all(urlsplit(url).hostname == "127.0.0.1" for url in requests)


def test_concurrent_edit_keeps_draft_and_clipboard_failure_exposes_original(page):
    tab, _ = page
    tab.goto("/#/prompts")
    tab.get_by_role("button", name="新建提示词").click()
    tab.get_by_label("标题", exact=True).fill("发布检查")
    tab.get_by_label("提示词正文").fill("保留换行\n  校对标题")
    tab.get_by_role("button", name="保存提示词").click()
    tab.get_by_role("button", name="编辑", exact=True).click()
    tab.get_by_label("提示词正文").fill("我的草稿\n  第二行")
    other = tab.context.new_page()
    other.goto("/#/prompts")
    other.get_by_role("button", name="编辑", exact=True).click()
    other.get_by_label("提示词正文").fill("另一窗口的改动")
    with other.expect_response(
        lambda response: response.request.method == "PUT" and "/api/prompts/" in response.url
    ) as update:
        other.get_by_role("button", name="保存提示词").click()
    assert update.value.ok
    expect(other.get_by_role("listitem").get_by_text("另一窗口的改动", exact=True)).to_be_visible()
    tab.get_by_role("button", name="保存提示词").click()
    expect(tab.get_by_role("dialog").get_by_role("alert")).to_contain_text("其他窗口")
    tab.get_by_role("button", name="另存为副本").click()
    expect(tab.get_by_role("listitem")).to_have_count(2)
    row = tab.get_by_role("listitem").filter(has_text="我的草稿")
    tab.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: () => Promise.reject()}})")
    tab.evaluate("document.execCommand = () => false")
    row.get_by_role("button", name="复制 发布检查").click()
    field = row.get_by_role("textbox")
    expect(field).to_be_focused()
    expect(field).to_have_value("我的草稿\n  第二行")
    assert field.evaluate("f => f.selectionStart === 0 && f.selectionEnd === f.value.length")
    expect(row.get_by_text("已复制", exact=True)).to_have_count(0)


def test_find_across_categories_and_create_in_the_selected_category(page):
    tab, requests = page
    tab.goto("/#/prompts", wait_until="networkidle")
    assert not any("/api/health" in url or "/api/index" in url for url in requests)
    for body, category in [("界面审查\n核对反馈", "设计"), ("发布前整理\n核对交付", "")]:
        tab.get_by_role("button", name="新建提示词").click()
        tab.get_by_label("提示词正文").fill(body)
        tab.get_by_label("分类", exact=True).fill(category)
        tab.get_by_role("button", name="保存提示词").click()
        expect(tab.get_by_role("dialog")).to_have_count(0)
    expect(tab.get_by_role("listitem")).to_have_count(2)
    tab.get_by_role("button", name="未分类 1").click()
    expect(tab.get_by_role("listitem")).to_have_count(1)
    expect(tab.get_by_role("button", name="发布前整理", exact=True)).to_be_visible()
    tab.get_by_role("button", name="设计 1").click()
    expect(tab.get_by_role("button", name="发布前整理", exact=True)).to_have_count(0)
    tab.get_by_role("button", name="新建提示词").click()
    expect(tab.get_by_label("分类", exact=True)).to_have_value("设计")
    tab.get_by_role("button", name="取消", exact=True).click()
    tab.get_by_role("button", name="全部 2").click()
    tab.get_by_role("searchbox").fill("核对")
    expect(tab.get_by_role("listitem")).to_have_count(2)
    tab.get_by_role("searchbox").fill("交付")
    expect(tab.get_by_role("listitem")).to_have_count(1)
    expect(tab.get_by_role("button", name="复制 发布前整理")).to_be_visible()
