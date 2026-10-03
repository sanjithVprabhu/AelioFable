"""Shared Playwright fixtures: one disposable demo workspace seeded through the public API."""
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

SHOTS = os.environ.get("AELIO_BROWSER_SHOTS")


def call(base, method, path, body=None, key=None):
    cfg = json.load(urllib.request.urlopen(base + "/api/v1/config"))["data"]
    headers = {"Content-Type": "application/json", "X-Aelio-CSRF": cfg["csrf_token"]}
    if key:
        headers["Idempotency-Key"] = key
    req = urllib.request.Request(base + "/api/v1" + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        return json.load(urllib.request.urlopen(req))
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{method} {path}: {e.code} {e.read()[:400]!r}") from None


def wait_job(base, job_id, timeout=600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = call(base, "GET", f"/jobs/{job_id}")["data"]
        if j["status"] not in ("pending", "running", "cancelling"):
            return j
        time.sleep(0.5)
    raise AssertionError(f"job {job_id} did not finish")


@pytest.fixture(scope="session")
def journey_server(tmp_path_factory):
    uvicorn = pytest.importorskip("uvicorn")
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        with sync_api.sync_playwright() as p:
            p.chromium.launch().close()
    except Exception:  # noqa: BLE001 - reported as a skip; the release verifier treats it as a failure
        pytest.skip("Playwright Chromium is not installed")
    from aelio.app import create_app
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = create_app(str(tmp_path_factory.mktemp("journeys") / "ws"), demo=True,
                     latency_scale=0.0, job_workers=1)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except OSError:
            time.sleep(0.1)
    for split in ("development", "holdout"):
        d = call(base, "POST", "/demo/benchmark", {"split": split}, key=f"seed-{split}")["data"]
        wait_job(base, d.get("job_id") or d["job"]["job_id"])
    yield base
    srv.should_exit = True
    th.join(10)


@pytest.fixture()
def page(journey_server, request):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
        pg = ctx.new_page()
        problems = []
        pg.on("console", lambda m: problems.append(f"console {m.type}: {m.text}")
              if m.type == "error" else None)
        pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        pg.problems = problems
        pg.set_default_timeout(20000)
        yield pg
        browser.close()
        expected = getattr(pg, "expected_errors", ())
        bad = [x for x in problems if not any(e in x for e in expected)]
        assert not bad, f"browser errors in {request.node.name}: {bad}"


def shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, f"{name}.png"), full_page=True)
