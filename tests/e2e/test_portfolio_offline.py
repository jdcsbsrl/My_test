"""在独立 Chromium 会话中验证本地工作台，不连接 ERP。"""

from playwright.sync_api import sync_playwright
from tools import test_portfolio


def test_offline_older_scope(tmp_path):
    root = tmp_path / "workspace"
    folder = root / "20200101"
    folder.mkdir(parents=True)
    (folder / "需求12_TAPD任务.md").write_text("模拟历史计划", encoding="utf8")
    test_portfolio.publish_portfolio(root)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        tab = browser.new_page(offline=True)
        tab.set_default_timeout(3000)
        tab.goto((root / "个人测试工作台.html").as_uri())
        tab.wait_for_selector("#older")
        assert tab.locator("#older").is_visible() and "1 个" in tab.locator("#olderCount").inner_text()
        assert tab.locator("[data-row]").count() == 0
        tab.locator("#olderShow").click()
        assert tab.locator("[data-row]").count() == 1
        tab.locator("#scope").select_option("当前与结转")
        tab.locator("#allShow").click()
        assert tab.locator("#scope").input_value() == "全部" and tab.locator("[data-row]").count() == 1
        browser.close()
