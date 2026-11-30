import re
import threading
import time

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
    started = threading.Event()
    calls = []

    def classify(_client, _settings, _instruction, items):
        calls.append(items[0]["name"])
        started.set()
        assert release.wait(timeout=15)
        if len(calls) == 2:
            raise ValueError("invalid response")
        return [{"id": 0, "category": "testing" if items[0]["name"] == "sample" else "writing"}]

    monkeypatch.setattr(categories, "chat_json", classify)
    tab.goto("/#/library?category=tooling", wait_until="networkidle")
    tab.get_by_role("button", name="重新扫描本机").click()
    with tab.expect_response("**/api/classification/skills/start"):
        tab.get_by_role("button", name=re.compile("全库 2 项待处理")).click()
    try:
        assert started.wait(10)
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

    tab.get_by_role("button", name="收起分类提示").click()
    expect(report).to_have_count(0)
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
    expect(tab.get_by_text("已归类 1 个 skill", exact=True)).to_be_visible()
    expect(tab.get_by_role("list", name="本次分类变更").get_by_role("listitem")).to_have_text(["third文档写作"])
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


def test_classification_runs_while_leaving_the_page_and_is_shared(page, fake_home, monkeypatch):
    tab, _ = page
    second = fake_home / ".agents/skills/second"
    second.mkdir()
    (second / "SKILL.md").write_text("# Second skill")
    monkeypatch.setenv("SKILLDESK_AI_BASE_URL", "http://local.invalid/v1")
    monkeypatch.setenv("SKILLDESK_AI_MODEL", "fixture")
    monkeypatch.setattr(categories, "BATCH_SIZE", 1)
    release, started = threading.Event(), threading.Event()
    calls = []

    def classify(_client, _settings, _instruction, items):
        name = items[0]["name"]
        calls.append(name)
        started.set()
        assert release.wait(15)
        return [{"id": 0, "category": "testing" if name == "sample" else "writing"}]

    monkeypatch.setattr(categories, "chat_json", classify)
    tab.goto("/#/library", wait_until="networkidle")
    tab.get_by_role("button", name="重新扫描本机").click()
    with tab.expect_response("**/api/classification/skills/start"):
        tab.get_by_role("button", name=re.compile("全库 2 项待处理")).click()
    assert started.wait(10)
    task_id = tab.request.get("/api/classification/skills").json()["task"]["id"]
    context = tab.context
    other = context.new_page()
    try:
        other.goto("/#/library")
        expect(other.get_by_text("AI 正在按用途分类…", exact=False)).to_be_visible()
        token = other.request.get("/api/session").json()["token"]
        shared = other.request.post("/api/classification/skills/start",
                                    headers={"X-Skilldesk-Token": token})
        assert shared.ok and shared.json()["task"]["id"] == task_id
        tab.goto("/#/prompts")
        tab.close()
        other.reload()
        expect(other.get_by_text("AI 正在按用途分类…", exact=False)).to_be_visible()
        other.close()
        release.set()
        deadline = time.time() + 15
        state = None
        while time.time() < deadline:
            state = context.request.get("/api/classification/skills").json()["task"]
            if state["status"] == "completed":
                break
            time.sleep(0.1)
        assert state is not None
        assert state["status"] == "completed" and state["id"] == task_id
        assert calls == ["sample", "second"]
        reopened = context.new_page()
        reopened.goto("/#/library")
        expect(reopened.get_by_text("已归类 2 个 skill", exact=True)).to_be_visible()
        expect(reopened.get_by_role("list", name="本次分类变更").get_by_role("listitem")).to_have_count(2)
    finally:
        release.set()
        if not other.is_closed():
            other.close()
