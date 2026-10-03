"""Click every visible control on every screen and report the ones that misbehave.

    python tests/browser/explore.py http://127.0.0.1:8790 out/acceptance/explore.json

For each control: reload the screen, click it, then record what happened:
navigation, an opened dialog (closed again with Escape), a DOM change in the
main area, network requests, a download. Flags clicks with no observable
effect, page errors, failed requests, and disabled controls without a reason.
Mutating controls do run, so point it at a disposable workspace.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from crawl import targets  # noqa: E402

from playwright.sync_api import sync_playwright  # noqa: E402

SEL = ("#main button:visible, #main a[href]:visible, #main [role=tab]:visible, "
       "#main summary:visible, header button:visible, header select:visible, "
       "#main select:visible, #main input[type=checkbox]:visible")
SKIP_TEXT = ("Cancel run",)


def ready(page):
    page.wait_for_function(
        "() => { const m = document.querySelector('#main'); return m && m.children.length"
        " && !m.querySelector('.loading'); }", timeout=20000)
    page.wait_for_timeout(300)


def main_hash(page):
    return hashlib.md5(page.locator("#main").inner_html().encode()).hexdigest()


def describe(el):
    return el.evaluate("""e => {
      const t = (e.innerText || e.value || e.getAttribute('aria-label') || e.title || '').trim();
      return {tag: e.tagName.toLowerCase(), text: t.slice(0, 60), href: e.getAttribute('href'),
              disabled: !!e.disabled, title: e.title || null,
              type: e.getAttribute('type'), role: e.getAttribute('role')};
    }""")


def run(base, out):
    report = {"routes": {}, "problems": []}
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, bypass_csp=True,
                            accept_downloads=True)
        page = ctx.new_page()
        log = []
        page.on("pageerror", lambda e: log.append(("pageerror", str(e))))
        page.on("console", lambda m: log.append(("console", m.text)) if m.type == "error" else None)
        page.on("response", lambda r: log.append(("http", f"{r.status} {r.request.method} {r.url}"))
                if r.status >= 400 else None)
        reqs = []
        page.on("request", lambda r: reqs.append(r.method + " " + r.url))
        for name, path in targets(base):
            page.goto(base + path)
            ready(page)
            n = page.locator(SEL).count()
            items = []
            for i in range(min(n, 80)):
                page.goto(base + path)
                try:
                    ready(page)
                except Exception as e:  # noqa: BLE001
                    report["problems"].append({"route": name, "issue": f"reload failed: {e}"})
                    break
                els = page.locator(SEL)
                if i >= els.count():
                    break
                el = els.nth(i)
                d = describe(el)
                if any(s in d["text"] for s in SKIP_TEXT):
                    continue
                if d["href"] and (d["href"].startswith("http") and base not in d["href"]):
                    continue
                if d["disabled"]:
                    near = el.evaluate("e => (e.closest('section,.card,div')||e).innerText.slice(0,400)")
                    has_reason = bool(d["title"]) or any(w in near.lower() for w in (
                        "requires", "must", "first", "need", "not ", "no ", "only", "until"))
                    items.append({**d, "effect": "disabled", "reason_visible": has_reason})
                    if not has_reason:
                        report["problems"].append({"route": name, "control": d,
                                                   "issue": "disabled without a visible reason"})
                    continue
                before_url, before = page.url, main_hash(page)
                log.clear()
                reqs.clear()
                effect = []
                try:
                    if d["tag"] == "select":
                        opts = el.evaluate("e => [...e.options].map(o => o.value)")
                        cur = el.input_value()
                        alt = next((o for o in opts if o != cur), None)
                        if alt is None:
                            continue
                        with page.expect_download(timeout=1500) as dl:
                            el.select_option(alt)
                        effect.append("download")
                    else:
                        with page.expect_download(timeout=1500) as dl:
                            el.click(timeout=5000)
                        effect.append(f"download {dl.value.suggested_filename}")
                except Exception:  # noqa: BLE001 - no download is the normal case
                    pass
                page.wait_for_timeout(700)
                if page.url != before_url:
                    effect.append("navigated")
                if page.locator("dialog[open]").count():
                    title = page.locator("dialog[open] h2").first.inner_text() \
                        if page.locator("dialog[open] h2").count() else "dialog"
                    effect.append(f"dialog: {title}")
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(200)
                    if page.locator("dialog[open]").count():
                        report["problems"].append({"route": name, "control": d,
                                                   "issue": "dialog does not close on Escape"})
                if page.locator("#toasts .toast").count():
                    effect.append("toast: " + page.locator("#toasts .toast").last.inner_text()[:60])
                try:
                    if page.url == before_url and main_hash(page) != before:
                        effect.append("dom changed")
                except Exception:  # noqa: BLE001
                    effect.append("page replaced")
                api = [r for r in reqs if "/api/" in r or "/v1/" in r]
                if api:
                    effect.append(f"{len(api)} api call(s)")
                errs = [e for e in log if not (e[0] == "http" and " 409 " in e[1])]
                item = {**d, "effect": effect or ["NONE"], "errors": errs}
                items.append(item)
                if errs:
                    report["problems"].append({"route": name, "control": d, "issue": "errors",
                                               "errors": errs})
                if not effect and d["tag"] not in ("summary",) and d["type"] != "checkbox":
                    report["problems"].append({"route": name, "control": d,
                                               "issue": "click had no observable effect"})
            report["routes"][name] = items
            print(f"  {name:<12} {len(items):>3} controls", flush=True)
        b.close()
    with open(out, "w") as f:
        json.dump(report, f, indent=2)
    print(f"{len(report['problems'])} problem(s) -> {out}")
    for pr in report["problems"]:
        c = pr.get("control", {})
        print(f"  [{pr['route']}] {c.get('tag')} '{c.get('text')}' — {pr['issue']}"
              + (f" {pr.get('errors')}" if pr.get("errors") else ""))
    return 0 if not report["problems"] else 1


if __name__ == "__main__":
    t0 = time.time()
    rc = run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "out/acceptance/explore.json")
    print(f"{time.time() - t0:.0f}s")
    sys.exit(rc)
