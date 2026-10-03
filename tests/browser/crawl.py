"""Drive the console in Chromium: visit every screen, collect errors, save screenshots.

Usage: python tests/browser/crawl.py http://127.0.0.1:8787 out/acceptance/screenshots
Exits non-zero when a screen fails to render or the page logs an error.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

VIEWPORTS = {"desktop": (1440, 900), "laptop": (1024, 768), "tablet": (768, 1024),
             "phone": (390, 844)}


def api(base, path):
    with urllib.request.urlopen(base + "/api/v1" + path) as r:
        return json.load(r)


def ensure_data(page, base, shots):
    total = api(base, "/runs?limit=1")["meta"]["total"]
    if total:
        return
    page.goto(base + "/app/overview")
    page.get_by_role("button", name="Run the demo benchmark").click()
    t0 = time.time()
    while time.time() - t0 < 600:
        if api(base, "/runs?limit=1")["meta"]["total"] and not [
                j for j in api(base, "/jobs")["data"] if j["status"] in ("pending", "running")]:
            break
        time.sleep(2)
    page.screenshot(path=os.path.join(shots, "00-benchmark-finished.png"))


def targets(base):
    fam = "product_recommendation"
    variants = api(base, f"/families/{fam}/variants")["data"]
    runs = api(base, "/runs?limit=5&family=" + fam)["data"]
    run = runs[0]
    wfs = api(base, "/workflows")["data"]
    exps = api(base, "/experiments")["data"]
    t = [("overview", "/app/overview"), ("families", "/app/families"),
         ("family", f"/app/families/{fam}"),
         ("family-map", f"/app/families/{fam}?tab=map"),
         ("variant", f"/app/variants/{variants[0]['variant_id']}"),
         ("compare", f"/app/compare?family={fam}&variants="
          + ",".join(v["variant_id"] for v in variants[:3])),
         ("runs", "/app/runs"), ("run", f"/app/runs/{run['run_id']}"),
         ("task", f"/app/tasks/{run['task_id']}"),
         ("session", f"/app/sessions/{run['session_id']}"),
         ("experiments", "/app/experiments"), ("workflows", "/app/workflows"),
         ("policies", "/app/policies"), ("playground", "/app/playground"),
         ("connections", "/app/connections"), ("settings", "/app/settings")]
    if wfs:
        t.append(("workflow", f"/app/workflows/{wfs[0]['workflow_id']}"))
    if exps:
        t.append(("experiment", f"/app/experiments/{exps[0]['experiment_id']}"))
    return t


def main(base, shots, viewports=("desktop",), themes=("light",)):
    os.makedirs(shots, exist_ok=True)
    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for vp in viewports:
            for theme in themes:
                ctx = browser.new_context(viewport=dict(zip(("width", "height"), VIEWPORTS[vp])),
                                          color_scheme="dark" if theme == "dark" else "light",
                                          bypass_csp=True)
                page = ctx.new_page()
                errs = []
                page.on("console", lambda m: errs.append(f"console.{m.type}: {m.text}")
                        if m.type == "error" else None)
                page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
                page.on("response", lambda r: errs.append(f"HTTP {r.status} {r.url}")
                        if r.status >= 500 else None)
                ensure_data(page, base, shots)
                for name, path in targets(base):
                    errs.clear()
                    page.goto(base + path)
                    try:
                        page.wait_for_function(
                            "() => { const m = document.querySelector('#main');"
                            " return m && m.children.length && !m.querySelector('.loading'); }",
                            timeout=15000)
                    except Exception:  # noqa: BLE001
                        errs.append("screen did not finish loading in 15s")
                    page.wait_for_timeout(400)
                    if page.locator("#main .state.error").count():
                        errs.append("error state: " + page.locator("#main .state.error").first
                                    .inner_text()[:200])
                    over = page.evaluate("() => document.documentElement.scrollWidth - "
                                         "document.documentElement.clientWidth")
                    if over > 2:
                        errs.append(f"horizontal page overflow {over}px")
                    if page.locator("iframe").count():
                        errs.append("screen nests an iframe")
                    page.screenshot(path=os.path.join(shots, f"{vp}-{theme}-{name}.png"),
                                    full_page=vp == "desktop")
                    if errs:
                        problems.append({"viewport": vp, "theme": theme, "screen": name,
                                         "path": path, "errors": list(errs)})
                ctx.close()
        browser.close()
    print(json.dumps(problems, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
    shots = sys.argv[2] if len(sys.argv) > 2 else "out/acceptance/screenshots"
    vps = sys.argv[3].split(",") if len(sys.argv) > 3 else ["desktop"]
    themes = sys.argv[4].split(",") if len(sys.argv) > 4 else ["light"]
    sys.exit(main(base, shots, vps, themes))
