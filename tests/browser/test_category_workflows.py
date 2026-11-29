import re
import threading

from playwright.sync_api import expect
from skilldesk import categories


def test_setup_filter_correct_and_return_on_mobile(page, monkeypatch):
    tab, _ = page
    monkeypatch.setattr(categories, "chat_json", lambda *_: [{"id": 0, "category": "web-design"}])
    tab.goto("/#/library?agent=codex", wait_until="networkidle")
    start = tab.get_by_role("button", name=re.compile("AI 分类 · 全库 1 项待处理"))
    start.click()
    dialog = tab.get_by_role("dialog", name="设置 AI 功能分类")
    expect(dialog).to_be_visible()
    tab.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    start.click()
    dialog.get_by_label("兼容 OpenAI 的服务地址").fill("http://local.invalid/v1")
    dialog.get_by_label("模型", exact=True).fill("fixture")
    dialog.get_by_role("button", name="保存并开始分类").click()
    expect(dialog).to_have_count(0)
    expect(tab.get_by_text("已归类 1 个 skill")).to_be_visible()
    report = tab.get_by_role("list", name="本次分类变更")
    expect(report.get_by_role("listitem")).to_contain_text("sample")
    expect(report.get_by_role("listitem")).to_contain_text("页面设计")
    expect(start).to_have_count(0)
    design = tab.get_by_role("button", name=re.compile("^页面设计"))
    design.click()
    expect(design).to_have_attribute("aria-pressed", "true")
    expect(tab.locator(".row-name")).to_have_text("sample")
    tab.get_by_text("功能分类 页面设计", exact=True).click()
    tab.get_by_label("调整分类").select_option("code-review")
    expect(tab.locator(".row-name")).to_have_count(0)
    expect(design).to_have_text("页面设计0")
    tab.get_by_role("button", name="撤销", exact=True).click()
    expect(tab.locator(".row-name")).to_have_text("sample")
    expect(design).to_have_text("页面设计1")
    tab.set_viewport_size({"width": 390, "height": 844})
    select = tab.get_by_role("combobox", name="按功能筛选", exact=True)
    expect(select).to_have_value("web-design")
    select.select_option("")
    select.select_option("web-design")
    tab.locator("button.row").click()
    tab.get_by_role("link", name="← 返回列表").click()
    expect(select).to_have_value("web-design")
    assert "agent=codex" in tab.url and "category=web-design" in tab.url
    tab.reload()
    expect(select).to_have_value("web-design")
    assert tab.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_review_assignments_across_pause_retry_and_filters(page, fake_home, monkeypatch):
    tab, requests = page
    extra = fake_home / ".agents/skills/second"
    extra.mkdir()
    (extra / "SKILL.md").write_text("# Second skill")
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "http://local.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    monkeypatch.setattr(categories, "BATCH_SIZE", 1)
    release = threading.Event()
    calls = []

    def classify(_client, _settings, _instruction, items):
        calls.append(items[0]["name"])
        assert release.wait(timeout=15)
        if len(calls) == 2:
            raise ValueError("invalid response")
        return [{"id": 0, "category": "testing" if items[0]["name"] == "sample" else "writing"}]

    monkeypatch.setattr(categories, "chat_json", classify)
    tab.goto("/#/library?category=tooling", wait_until="networkidle")
    tab.get_by_role("button", name="重新扫描本机").click()
    tab.get_by_role("button", name=re.compile("全库 2 项待处理")).click()
    try:
        tab.get_by_role("button", name="暂停分类").click()
        expect(tab.get_by_role("button", name="将在本批完成后暂停")).to_be_disabled()
    finally:
        release.set()
    expect(tab.get_by_text("已暂停，已归类 1 个 skill")).to_be_visible()
    report = tab.get_by_role("list", name="本次分类变更")
    expect(report.get_by_role("listitem")).to_have_text("sample测试调试")
    assert calls == ["sample"]
    tab.get_by_role("button", name="收起分类提示").click()
    expect(report).to_have_count(0)
    resume = tab.get_by_role("button", name=re.compile("继续分类 · 全库 1 项待处理"))
    resume.click()
    expect(tab.get_by_role("alert")).to_contain_text("本批分类失败")
    expect(report.get_by_role("listitem")).to_have_text("sample测试调试")
    resume.click()
    expect(tab.get_by_text("已归类 2 个 skill", exact=True)).to_be_visible()
    expect(report.get_by_role("listitem")).to_have_text(["sample测试调试", "second文档写作"])
    expect(tab.get_by_text("没有匹配的 skill")).to_be_visible()
    assert calls == ["sample", "second", "second"]

    tab.set_viewport_size({"width": 390, "height": 844})
    report.get_by_role("link", name="second").click()
    expect(tab.get_by_role("heading", level=1, name="second", exact=True)).to_be_visible()
    tab.get_by_role("link", name="← 返回列表").click()
    expect(tab.get_by_role("combobox", name="按功能筛选")).to_have_value("tooling")
    expect(report.get_by_role("listitem")).to_have_count(2)

    third = fake_home / ".agents/skills/third"
    third.mkdir()
    (third / "SKILL.md").write_text("# Third skill")
    tab.get_by_role("button", name="重新扫描本机").click()
    tab.get_by_role("button", name="AI 分类 · 全库 1 项待处理").click()
    expect(report.get_by_role("listitem")).to_have_text(["third文档写作"])
    expect(tab.get_by_text("已归类 1 个 skill", exact=True)).to_be_visible()
    tab.get_by_role("button", name="收起分类提示").click()
    expect(report).to_have_count(0)
    tab.reload()
    expect(tab.get_by_role("combobox", name="按功能筛选")).to_have_value("tooling")
    expect(tab.get_by_role("button", name=re.compile("全库分类明细"))).to_have_count(0)
    expect(report).to_have_count(0)
    assert tab.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert calls == ["sample", "second", "second", "third"]
    assert not any("/api/skill-classifications" in url for url in requests)


def test_no_change_when_another_session_already_classified_the_skill(page):
    tab, _ = page
    tab.goto("/#/library", wait_until="networkidle")
    start = tab.get_by_role("button", name="AI 分类 · 全库 1 项待处理")
    expect(start).to_be_visible()
    item = tab.request.get("/api/index").json()["items"][0]
    categories.save_results({categories.fingerprint(item): "testing"}, "fixture")
    start.click()
    expect(tab.get_by_text("本次没有分类变更", exact=True)).to_be_visible()
    expect(tab.get_by_role("list", name="本次分类变更")).to_have_count(0)
