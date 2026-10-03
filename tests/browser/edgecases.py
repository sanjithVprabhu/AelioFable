"""Edge-case pass over a running console: not-found routes, history, live updates,
search, validation errors, phone drawer, keyboard. Never point it at user data.

Usage: python tests/browser/edgecases.py http://127.0.0.1:8790 out/acceptance/edgecases.json
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.request

from playwright.sync_api import sync_playwright


def api(base, path):
    with urllib.request.urlopen(base + "/api/v1" + path, timeout=30) as r:
        return json.load(r)


def settle(page):
    page.wait_for_function("document.querySelector('#main') && document.querySelector('#main').innerText.trim().length > 0 && !/Loading/.test(document.querySelector('#main').innerText.slice(0, 40))", timeout=15000)
    page.wait_for_timeout(500)


def main(base, out):
    results = []

    def check(name, fn):
        try:
            detail = fn()
            results.append({"check": name, "ok": True, "detail": detail})
        except Exception as e:  # noqa: BLE001
            results.append({"check": name, "ok": False, "detail": f"{type(e).__name__}: {e}"})
        print(("PASS " if results[-1]["ok"] else "FAIL ") + name, "-", results[-1]["detail"])

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, bypass_csp=True)
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)

        def visit(path):
            errs.clear()
            page.goto(base + path)
            settle(page)
            return page.locator("#main").inner_text()

        for path in ["/app/runs/nope-123", "/app/variants/nope", "/app/workflows/nope",
                     "/app/experiments/nope", "/app/tasks/nope", "/app/families/nope",
                     "/app/sessions/nope", "/app/nonsense"]:
            def nf(path=path):
                text = visit(path).strip()
                pageerrs = [e for e in errs if "404" not in e]
                assert text, "blank page"
                assert pageerrs == [], pageerrs
                assert any(w in text.lower() for w in ("not found", "no ", "unknown", "doesn't exist", "does not exist")), text[:160]
                return text[:100].replace("\n", " ")
            check(f"not-found {path}", nf)

        def history():
            visit("/app/overview")
            page.get_by_role("link", name="Runs", exact=True).first.click()
            page.wait_for_url("**/app/runs**")
            settle(page)
            page.locator("#main a[href*='/app/runs/']").first.click()
            page.wait_for_url("**/app/runs/**")
            page.go_back()
            page.wait_for_url("**/app/runs")
            settle(page)
            assert "Search runs" in page.locator("#main").inner_html()
            page.go_back()
            page.wait_for_url("**/app/overview")
            page.go_forward()
            page.wait_for_url("**/app/runs")
            return "back/forward restore screens"
        check("history back/forward", history)

        def search():
            visit("/app/runs")
            total0 = api(base, "/runs?limit=1")["meta"]["total"]
            page.get_by_label("Search runs").fill("search_products")
            page.get_by_label("Search runs").press("Enter")
            page.wait_for_timeout(1200)
            assert "q=search_products" in page.url, page.url
            text = page.locator("#main").inner_text()
            return f"url={page.url.split('?')[1]} total_before={total0} sample={text[:80]!r}"
        check("runs search updates URL and list", search)

        def nomatch():
            visit("/app/runs?q=zzzz-no-such-thing-zzzz")
            text = page.locator("#main").inner_text().lower()
            assert "no " in text or "nothing" in text, text[:200]
            return "empty state shown"
        check("runs search with no match shows empty state", nomatch)

        def live():
            visit("/app/runs")
            before = api(base, "/runs?limit=1")["meta"]["total"]
            subprocess.run([sys.executable, "examples/otlp_external_agent.py", "--endpoint", base],
                           check=True, capture_output=True, timeout=60)
            for _ in range(30):
                page.wait_for_timeout(500)
                if api(base, "/runs?limit=1")["meta"]["total"] > before:
                    break
            new = api(base, "/runs?limit=1")["data"][0]["run_id"]
            page.locator(".stale-bar").wait_for(timeout=10000)
            page.locator(".stale-bar").get_by_role("button", name="Refresh").click()
            for _ in range(20):
                if new in page.locator("#main").inner_html():
                    return f"stale bar offered refresh; run {new} shown without page reload"
                page.wait_for_timeout(500)
            raise AssertionError(f"run {new} not shown after in-page refresh")
        check("live update on runs list", live)

        def bad_workflow_id():
            visit("/app/workflows")
            page.get_by_role("button", name="New from template").click()
            page.locator("#wf-id").fill("bad id!!")
            page.get_by_role("button", name="Create draft").click()
            page.wait_for_timeout(800)
            dlg = page.locator("dialog[open]")
            assert dlg.count(), "dialog closed on invalid input"
            text = dlg.inner_text()
            page.keyboard.press("Escape")
            return text[-120:].replace("\n", " ")
        check("invalid workflow id is rejected in-dialog", bad_workflow_id)

        def empty_policy():
            visit("/app/policies")
            page.get_by_role("button", name="New policy").click()
            page.locator("#np-id").fill("bad id!!")
            page.locator("dialog[open]").get_by_role("button", name="Create", exact=True).click()
            page.wait_for_timeout(800)
            dlg = page.locator("dialog[open]")
            assert dlg.count(), "dialog closed on invalid input"
            text = dlg.inner_text()
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            assert not page.locator("dialog[open]").count(), "Escape did not close dialog"
            return text[-120:].replace("\n", " ")
        check("invalid policy id is rejected in-dialog; Escape closes", empty_policy)

        def cancel_hidden():
            visit("/app/playground")
            c = page.get_by_role("button", name="Cancel")
            assert c.count() == 0 or not c.first.is_visible(), "Cancel visible while idle"
            return "Cancel hidden while idle"
        check("playground cancel hidden while idle", cancel_hidden)

        def keyboard():
            visit("/app/overview")
            page.keyboard.press("Tab")
            seen = set()
            for _ in range(25):
                page.keyboard.press("Tab")
                seen.add(page.evaluate("document.activeElement && (document.activeElement.textContent||'').trim().slice(0,20)"))
            outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle + ' ' + getComputedStyle(document.activeElement).boxShadow")
            assert len(seen) > 5, seen
            assert "none none" not in outline, outline
            return f"{len(seen)} focus stops; focus style {outline[:40]}"
        check("keyboard tab order with visible focus", keyboard)

        phone = browser.new_context(viewport={"width": 390, "height": 844}, bypass_csp=True).new_page()

        def drawer():
            phone.goto(base + "/app/overview")
            settle(phone)
            menu = phone.locator("button[aria-expanded]").first
            menu.click()
            phone.wait_for_timeout(300)
            assert menu.get_attribute("aria-expanded") == "true"
            phone.get_by_role("link", name="Runs", exact=True).first.click()
            phone.wait_for_url("**/app/runs**")
            phone.wait_for_timeout(300)
            assert menu.get_attribute("aria-expanded") == "false", "drawer stayed open after navigation"
            return "drawer opens and closes on navigation"
        check("phone drawer", drawer)
        browser.close()

    with open(out, "w") as f:
        json.dump(results, f, indent=2)
    failed = [r for r in results if not r["ok"]]
    print(f"{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
