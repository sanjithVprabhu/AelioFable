"""The console in a real browser: every screen renders without errors.

Skipped unless Playwright and its Chromium build are installed
(`pip install playwright && playwright install chromium`).
"""
import os
import socket
import sys
import threading
import time
import urllib.request

import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")
sync_api = pytest.importorskip("playwright.sync_api")

sys.path.insert(0, os.path.dirname(__file__))
import crawl  # noqa: E402

from aelio.app import create_app  # noqa: E402


def _browser_available() -> bool:
    try:
        with sync_api.sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    if not _browser_available():
        pytest.skip("Playwright Chromium is not installed")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = create_app(str(tmp_path_factory.mktemp("browser") / "ws"), demo=True,
                     latency_scale=0.0, job_workers=1)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except OSError:
            time.sleep(0.1)
    yield base
    srv.should_exit = True
    th.join(10)


def test_every_screen_renders_cleanly(server, tmp_path):
    assert crawl.main(server, str(tmp_path), viewports=("desktop", "phone"),
                      themes=("light", "dark")) == 0
