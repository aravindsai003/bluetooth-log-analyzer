"""Real-browser check that the guard's 403 refusals are readable only by listed origins.

A unit test can show which headers a refusal carries; only a browser shows whether a page's
script can actually *read* the refusal. This starts the real API and drives headless Chromium
(Playwright). No HTML is created: the "pages" are empty documents that the browser is handed for
two origins (two tiny local servers), and the scripts under test are the ``fetch`` calls made
from them.

Skipped when Playwright, Chromium, or the web dependencies are not installed (the ordinary pytest
jobs); the "web app" CI job runs it.
"""

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parent.parent

def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _EmptyPage(http.server.BaseHTTPRequestHandler):
    """Answers every request with an empty document: a page for the scripts to run in."""

    def do_GET(self):
        body = b"<!doctype html><title>test page</title>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def origins():
    """Two websites on this computer: the one the operator listed, and any other one."""
    servers, result = [], {}
    for name in ("listed", "unlisted"):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EmptyPage)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        result[name] = f"http://localhost:{server.server_address[1]}"
    yield result
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def api(origins):
    """The real API. Only ``localhost`` is an allowed Host, so ``127.0.0.1`` is a refused one."""
    port = _free_port()
    env = dict(os.environ, BTLA_CORS_ORIGINS=origins["listed"], BTLA_ALLOWED_HOSTS="localhost",
               PYTHONPATH=os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH", "")])))
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.web.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while True:
            try:
                urllib.request.urlopen(f"http://localhost:{port}/api/health", timeout=1).read()
                break
            except Exception:
                if process.poll() is not None or time.time() > deadline:
                    pytest.fail("the API did not start")
                time.sleep(0.2)
        yield port
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch()
        except Exception as exc:  # Chromium is not installed here
            pytest.skip(f"Chromium is not available: {type(exc).__name__}")
        yield instance
        instance.close()


def _fetch_from(browser, origin, url, method="GET"):
    """What a script on ``origin`` sees when it fetches ``url``: status and JSON, or the failure."""
    page = browser.new_page()
    try:
        page.goto(origin + "/")
        return page.evaluate(
            """async ([url, method]) => {
                try {
                    const init = {method};
                    if (method === 'POST') {
                        const form = new FormData();
                        form.append('file', new Blob(['x']), 'x.log');
                        init.body = form;
                    }
                    const response = await fetch(url, init);
                    return {readable: true, status: response.status,
                            retryAfterVisible: response.headers.get('retry-after'),
                            body: await response.json()};
                } catch (error) {
                    return {readable: false, error: String(error)};
                }
            }""",
            [url, method])
    finally:
        page.close()


def test_a_wrong_host_refusal_is_readable_from_a_listed_origin(browser, api, origins):
    result = _fetch_from(browser, origins["listed"], f"http://127.0.0.1:{api}/api/health")

    assert result["readable"] is True
    assert result["status"] == 403
    assert result["body"]["error"]["code"] == "forbidden"
    assert result["body"]["error"]["details"] == {"reason": "host"}


def test_a_wrong_host_refusal_is_not_readable_from_an_unlisted_origin(browser, api, origins):
    result = _fetch_from(browser, origins["unlisted"], f"http://127.0.0.1:{api}/api/health")

    assert result["readable"] is False  # the browser blocks the page from reading it (CORS)


def test_a_refused_post_from_a_listed_origin_is_readable(browser, api, origins):
    result = _fetch_from(browser, origins["listed"], f"http://127.0.0.1:{api}/api/analyze", "POST")

    assert result["readable"] is True and result["status"] == 403
    assert result["body"]["error"]["details"] == {"reason": "host"}


def test_a_cross_site_write_from_an_unlisted_origin_is_refused_and_unreadable(browser, api, origins):
    result = _fetch_from(browser, origins["unlisted"], f"http://localhost:{api}/api/analyze", "POST")

    assert result["readable"] is False
    # ...and it really was refused by the server, not just hidden: nothing was stored.
    listing = json.load(urllib.request.urlopen(f"http://localhost:{api}/api/results", timeout=5))
    assert listing["total"] == 0


def test_normal_requests_from_a_listed_origin_still_work(browser, api, origins):
    result = _fetch_from(browser, origins["listed"], f"http://localhost:{api}/api/health")

    assert result["readable"] is True and result["status"] == 200
    assert result["body"]["limits"]["max_lines"] > 0
