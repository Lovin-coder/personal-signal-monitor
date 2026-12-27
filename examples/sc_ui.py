"""Optional real DOM checks. Isolated Chromium contexts, local files only, no sync service."""
from contextlib import contextmanager
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright

from sc_notices import ROUNDS


def executable(p):
    options = [Path(p.chromium.executable_path)]
    if os.name == "nt":
        options.extend([Path(os.environ["PROGRAMFILES(X86)"])/"Microsoft/Edge/Application/msedge.exe",
                        Path(os.environ["LOCALAPPDATA"])/"Google/Chrome/Application/chrome.exe"])
    return next((str(x) for x in options if x.is_file()), None)


@contextmanager
def browser_test():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=executable(p), headless=True, args=[
            "--disable-background-networking", "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND"])
        try:
            yield lambda folder: isolated_page(browser, folder)
        finally:
            browser.close()


@contextmanager
def isolated_page(browser, folder):
    # No import of any existing sync script, browser profile, mail connector or receipt history.
    for name in ("review-sync-jobs.js", "job-mail-receipts.js"):
        (folder/name).write_text("// offline", "utf8")
    context = browser.new_context(offline=True, service_workers="block", viewport={"width":1440,"height":960})
    try:
        page = context.new_page()
        page.clock.set_fixed_time("2030-01-15T08:00:00+08:00")
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda request: None if request.url.startswith("file:") else errors.append("network"))
        url = (folder/"岗位投递审核.html").as_uri()

        def choose(idx):
            page.locator("#list > button").filter(has_text=re.compile("^"+idx+" ·")).click()

        def inspect(case, result):
            page.goto(url)
            assert not errors, errors
            assert page.locator("#list > button").count() == len(result["jobs"])
            if case == ROUNDS[0]:
                page.locator('#states [data-state="拟投"]').click()
                page.locator("#memo").fill("合成备注，复核专业")
                page.locator("#materialControls button").first.click()
                page.reload()
            choose("JOB1")
            assert page.locator("#memo").input_value() == "合成备注，复核专业", (
                case.name, page.locator("#number").inner_text(), page.locator("#list").inner_text(),
                page.evaluate("localStorage.getItem('psm-jobs-v1-JOB1')"))
            assert page.locator('#states [aria-pressed="true"]').inner_text() == "拟投"
            assert page.locator('#materialControls [aria-pressed="true"]').inner_text() == "准备投递材料"
            assert page.locator('#list [aria-current="true"] .job-code').count() == 0
            if case.name == "学历收紧":
                assert "请复核" in page.locator("#facts").inner_text()
            for row in result["jobs"]:
                choose(row["idx"])
                assert page.locator("#number").inner_text().startswith(row["idx"]+" ·")
                assert page.locator("#title").inner_text() == "系统开发岗"
                assert row["title"] in page.locator("#sourceFacts").text_content()
                facts = page.locator("#facts").inner_text()
                for k in ("degree","major","graduation","headcount","job_code"):
                    if k in row["details"]:
                        assert row["details"][k] in facts, (case.name, k, facts)
                period = row["details"].get("application_period")
                if period and period != "待核":
                    assert period in page.locator("#tags").inner_text(), (case.name, page.locator("#tags").inner_text())
                action = page.locator("#links a.primary")
                if "entry" in row["extra"]:
                    label = {"direct":"打开投递入口","instructions":"查看投递方式"}[row["extra"]["entry_kind"]]
                    assert action.get_attribute("href") == row["extra"]["entry"] and label in action.inner_text()
                else:
                    assert action.count() == 0 and "入口待核" in page.locator("#hint").inner_text()
                    assert "入口待核" in facts
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors

        yield inspect
    finally:
        context.close()
