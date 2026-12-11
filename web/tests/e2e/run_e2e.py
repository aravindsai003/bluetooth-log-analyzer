#!/usr/bin/env python3
"""Browser tests (Playwright, headless Chromium).

Two clearly separated sections:

  [MOCK]           app in mock mode, static files only, bundled fixtures.
  [CONTRACT-STUB]  app in live mode against web/dev/contract_stub.py, which
                   implements the PROPOSED contract on top of the analyzer.
                   It is NOT Account 1's backend.

Nothing here tests the real backend. Re-run the [CONTRACT-STUB] section
against Account 1's server (--live-url) once it implements the contract.

Usage:
    python3 web/tests/e2e/run_e2e.py                      # both sections
    python3 web/tests/e2e/run_e2e.py --skip-mock --live-url http://127.0.0.1:8000
         # run only the live section against that server instead of the stub
         # (web/ is served locally; the server needs CORS enabled)
Environment: BLA_REPO = repository root containing src/ (default: web/..)
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[2]
REPO = Path(os.environ.get("BLA_REPO", WEB.parent)).resolve()
SAMPLES = REPO / "sample_logs"

results = []


def check(section, name, condition, detail=""):
    results.append((section, name, bool(condition), detail))
    print(f"  {'PASS' if condition else 'FAIL'}  [{section}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


def wait_http(url, tries=50):
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.1)
    return False


class Page:
    """Fresh browser context + error collection."""

    def __init__(self, browser, base, query="", viewport=None):
        self.ctx = browser.new_context(accept_downloads=True, viewport=viewport or {"width": 1280, "height": 900})
        self.page = self.ctx.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        self.page.on("console", lambda m: self.errors.append(f"console: {m.text}") if m.type == "error" else None)
        self.base = base
        self.page.goto(f"{base}/{query}")
        self.page.wait_for_selector("html[data-ready=true]")

    def go(self, route):
        self.page.evaluate(f"location.hash = '#/{route}'")
        self.page.wait_for_selector(f"[data-route={route}].is-active")

    def upload(self, path, wait_done=True):
        self.go("upload")
        self.page.set_input_files("#file-input", str(path))
        if wait_done:
            self.page.click("#analyze-btn")
            self.page.wait_for_selector("#upload-success", timeout=20000)

    def close(self):
        self.ctx.close()


def stat(p, label):
    return int(p.page.locator(f'[data-stat="{label}"] .stat-value').inner_text())


# --------------------------------------------------------------------------- MOCK

def run_mock(browser, base, tmp):
    S = "MOCK"
    fx = lambda n: json.loads((WEB / "mock" / n).read_text())

    # Page load, banner, navigation, empty dashboard
    p = Page(browser, base)
    pg = p.page
    check(S, "page loads with correct title", "Bluetooth Log Analyzer" in pg.title())
    check(S, "sidebar has 6 navigation links", pg.locator("#nav .nav-link").count() == 6)
    check(S, "desktop: Menu button hidden, sidebar visible", not pg.locator("#menu-btn").is_visible() and pg.locator("#sidebar").is_visible())
    check(S, "mock banner is visible", pg.locator("#mode-banner").is_visible() and "MOCK MODE" in pg.locator("#mode-banner").inner_text())
    check(S, "dashboard shows empty state, no invented numbers", pg.locator(".state-empty").is_visible() and pg.locator(".stat-card").count() == 0)
    titles = {"dashboard": "Dashboard", "upload": "Upload log", "results": "Log entries", "diagnostics": "Bluetooth diagnostics", "charts": "Statistics", "reports": "Reports"}
    ok = True
    for route, title in titles.items():
        p.go(route)
        ok &= pg.locator("h1.view-title").inner_text() == title
    check(S, "navigation reaches every section", ok)
    for route in ("results", "diagnostics", "charts", "reports"):
        p.go(route)
        check(S, f"{route}: empty state when nothing analysed", pg.locator(".state-empty").is_visible())

    # File validation
    bad = tmp / "malware.exe"; bad.write_bytes(b"MZ")
    p.go("upload"); pg.set_input_files("#file-input", str(bad))
    check(S, "rejects unsupported file type", "Unsupported file type" in pg.locator(".state-error").inner_text())
    check(S, "analyse button disabled for invalid file", pg.locator("#analyze-btn").is_disabled())
    empty = tmp / "empty.log"; empty.write_bytes(b"")
    pg.set_input_files("#file-input", str(empty))
    check(S, "rejects empty file", "empty" in pg.locator(".state-error").inner_text().lower())
    huge = tmp / "huge.log"
    with open(huge, "wb") as f:
        f.truncate(11 * 1024 * 1024)
    pg.set_input_files("#file-input", str(huge))
    check(S, "rejects file over the size limit", "limit" in pg.locator(".state-error").inner_text())

    # Drag and drop of two files is refused, one file accepted
    pg.evaluate("""() => { const dt = new DataTransfer(); dt.items.add(new File(['a'],'a.log')); dt.items.add(new File(['b'],'b.log'));
        document.querySelector('#dropzone').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true})); }""")
    check(S, "drop of two files is refused", "exactly one" in pg.locator(".state-error").inner_text())
    pg.evaluate("""() => { const dt = new DataTransfer(); dt.items.add(new File(['Bluetooth: hci0: x\\n'],'dropped.log'));
        document.querySelector('#dropzone').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true})); }""")
    check(S, "drag-and-drop selects a valid file", pg.locator(".file-name").inner_text() == "dropped.log" and pg.locator("#analyze-btn").is_enabled())

    # Upload -> loading state -> completion (journal JSON fixture)
    jf = tmp / "journal.json"; jf.write_text('{"MESSAGE":"x"}\n')
    pg.set_input_files("#file-input", str(jf))
    pg.click("#analyze-btn")
    check(S, "loading state shown while analysing", pg.locator(".state-loading").is_visible() and pg.locator("#analyze-btn").is_disabled())
    check(S, "mock mode says the file is not sent", "NOT sent" in pg.locator(".mock-note").inner_text())
    pg.wait_for_selector("#upload-success")
    check(S, "completion state shown with MOCK DATA badge", "MOCK DATA" in pg.locator("#upload-success").inner_text())

    # Dashboard numbers equal the fixture
    p.go("dashboard")
    fj = fx("mock-journal-json.json")
    check(S, "dashboard counts equal fixture", (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Info events"), stat(p, "Detected issues"))
          == (fj["total_entries"], fj["severity_counts"]["ERROR"], fj["severity_counts"]["WARNING"], fj["severity_counts"]["INFO"], len(fj["findings"])))
    check(S, "latest-analysis panel labelled MOCK DATA", "MOCK DATA" in pg.locator(".panel-head").inner_text())

    # Results: search, severity filter, category filter, sort, empty state
    p.go("results")
    rows = lambda: pg.locator("#entries-table tbody tr").count()
    check(S, "results table lists every entry", rows() == fj["total_entries"])
    pg.fill("#search", "pairing")
    expected = len([e for e in fj["entries"] if "pairing" in (e["message"] + (e["source"] or "") + (e["timestamp"] or "")).lower()])
    check(S, "search narrows rows", rows() == expected and expected > 0, f"{rows()} vs {expected}")
    pg.fill("#search", "zzz-nothing")
    check(S, "no-match empty state", pg.locator(".state-empty").is_visible() and rows() == 0)
    pg.click("#clear-filters")
    pg.click('[data-severity="ERROR"]')
    check(S, "severity filter shows only errors", rows() == fj["severity_counts"]["ERROR"] and pg.locator("#entries-table .badge:not(.sev-error)").count() == 0)
    pg.click('[data-severity="ERROR"]')
    cat = fj["findings"][0]["category"]
    pg.select_option("#category-filter", cat)
    exp_cat = len([e for e in fj["entries"] if any(f["category"] == cat and f["rule"] in e["rules"] for f in fj["findings"])])
    check(S, "category filter works", rows() == exp_cat and exp_cat > 0, f"{rows()} vs {exp_cat}")
    pg.click("#clear-filters")
    pg.select_option("#sort-select", "severity:asc")
    first_badge = pg.locator("#entries-table tbody tr").first.locator(".badge").inner_text()
    check(S, "sort by severity puts ERROR first", first_badge == "ERROR")
    pg.select_option("#sort-select", "timestamp:desc")
    ts = pg.locator("#entries-table tbody tr td:nth-child(3)").all_inner_texts()
    check(S, "sort by timestamp descending", ts == sorted(ts, reverse=True))
    pg.locator("th .th-btn", has_text="Source").click()
    check(S, "clicking a column header sorts by it", pg.locator('th[aria-sort="ascending"]').count() == 1)

    # Diagnostics
    p.go("diagnostics")
    check(S, "diagnostics shows exactly the returned findings", pg.locator(".finding").count() == len(fj["findings"]))
    check(S, "diagnostics grouped by returned categories", {el.get_attribute("data-category") for el in pg.locator(".category-group").all()} == {f["category"] for f in fj["findings"]})
    pg.locator(".finding a", has_text="Show matching entries").first.click()
    pg.wait_for_selector("#entries-table")
    check(S, "'Show matching entries' opens results pre-filtered", pg.locator("#category-filter").input_value() == fj["findings"][0]["category"])

    # Charts (journal fixture has ISO timestamps -> timeline supported)
    p.go("charts")
    pg.wait_for_selector("canvas[data-chart-ready=true]")
    ready = pg.evaluate("[...document.querySelectorAll('canvas')].map(c => !!Chart.getChart(c))")
    check(S, "four charts rendered (journal JSON mock)", len(ready) == 4 and all(ready), str(ready))
    sev_data = pg.evaluate("Chart.getChart(document.querySelector('[data-chart=\"Severity distribution\"] canvas')).data.datasets[0].data")
    check(S, "severity chart data equals fixture", sev_data == [fj["severity_counts"][k] for k in ("ERROR", "WARNING", "INFO")], str(sev_data))

    # dmesg fixture: timeline must be explained, not drawn
    p.upload(tmp / "dmesg_dump.log")
    p.go("charts")
    pg.wait_for_selector("canvas[data-chart-ready=true]")
    check(S, "timeline explained as unavailable for uptime timestamps", pg.locator('[data-chart="Event timeline"][data-unsupported=true]').count() == 1)

    # Partial-data fallback (legacy shape)
    p.upload(tmp / "plain.txt")
    p.go("results")
    check(S, "legacy shape shows 'partial data' notice", pg.locator("#partial-notice").is_visible())
    p.go("charts")
    check(S, "legacy shape: by-source chart unavailable, explained", pg.locator('[data-chart="Errors and warnings by source"][data-unsupported=true]').count() == 1)

    # Reports + downloads
    p.upload(jf)
    p.go("reports")
    pg.wait_for_selector("#report-pre")
    check(S, "report text displayed", "Bluetooth Log Analysis Report" in pg.locator("#report-pre").inner_text())
    with pg.expect_download() as d:
        pg.click("#download-report")
    name = d.value.suggested_filename
    content = Path(d.value.path()).read_text()
    check(S, "report download works, filename flags MOCK", name == "bluetooth-report-mock-journal-json-MOCK.md" and content.startswith("> MOCK REPORT"), name)
    with pg.expect_download() as d:
        pg.click("#download-json")
    check(S, "JSON download is valid JSON", json.loads(Path(d.value.path()).read_text())["total_entries"] == fj["total_entries"])

    # Mock fixture choice follows the documented file-name rule
    named = tmp / "journal_json_sample.log"; named.write_text("x\n")
    p.upload(named)
    check(S, "mock picks the full fixture for a file name containing 'json'", pg.evaluate("JSON.parse(localStorage.getItem('bla.lastAnalysis')).id") == "mock-journal-json")
    p.upload(jf)

    # Persistence across reload
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".stat-card")
    check(S, "latest analysis restored after reload", stat(p, "Entries analysed") == fj["total_entries"])

    # Error handling: fixture fetch fails, then recovers on Retry
    state = {"fail": True}
    def handler(route):
        if state["fail"]:
            route.fulfill(status=500, body="boom")
        else:
            route.continue_()
    pg.route("**/mock/mock-journal-json.json", handler)
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); pg.wait_for_selector(".state-error")
    check(S, "dashboard shows error state on failed load", "HTTP 500" in pg.locator(".state-error").inner_text())
    state["fail"] = False
    pg.click("text=Retry"); pg.wait_for_selector(".stat-card")
    check(S, "Retry recovers", stat(p, "Entries analysed") == fj["total_entries"])

    check(S, "no console or page errors (excluding intentional 500)", not [e for e in p.errors if "500" not in e], "; ".join(p.errors)[:300])
    p.close()

    # Responsive layout
    m = Page(browser, base, viewport={"width": 390, "height": 800})
    visible = m.page.locator("#menu-btn").is_visible()
    off = m.page.evaluate("document.querySelector('#sidebar').getBoundingClientRect().right <= 0")
    m.page.click("#menu-btn")
    time.sleep(0.3)
    on = m.page.evaluate("document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
    no_hscroll = m.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    check(S, "mobile: menu button, off-canvas sidebar toggles, no horizontal scroll", visible and off and on and no_hscroll, f"{visible} {off} {on} {no_hscroll}")
    m.close()

    # Settings dialog
    s = Page(browser, base)
    s.page.click("#settings-btn")
    check(S, "settings dialog opens", s.page.locator("#settings[open]").count() == 1)
    s.close()


# ---------------------------------------------------------------- CONTRACT-STUB

def run_live(browser, base, tmp, api_base=""):
    S = "CONTRACT-STUB"
    q = f"?mode=live&api={api_base}" if api_base else "?mode=live"
    p = Page(browser, base, q)
    pg = p.page
    check(S, "no MOCK banner in live mode", not pg.locator("#mode-banner").is_visible())
    pg.wait_for_selector("#health.health-ok")
    check(S, "health check shows backend OK", "Backend OK" in pg.locator("#health").inner_text())
    check(S, "origin badge says LIVE", "LIVE" in pg.locator("#status").inner_text())

    # Real upload of a real sample log; compare with the API's own JSON
    sample = SAMPLES / "dmesg_decoded_sample.log"
    requests = []
    pg.on("request", lambda r: requests.append(r) if r.url.endswith("/api/analyze") else None)
    p.upload(sample)
    p.go("dashboard")
    aid = pg.evaluate("JSON.parse(localStorage.getItem('bla.lastAnalysis')).id")
    api_json = json.loads(urllib.request.urlopen(f"{api_base or base}/api/results/{aid}").read())
    lines = [l for l in sample.read_text().splitlines() if l.strip()]
    check(S, "POST /api/analyze sent multipart/form-data", len(requests) == 1 and requests[0].method == "POST" and "multipart/form-data; boundary=" in requests[0].all_headers().get("content-type", ""))
    check(S, "the real file reached the backend (name and line count match the sample)", api_json["source"] == sample.name and api_json["total_entries"] == len(lines), f"{api_json['source']} {api_json['total_entries']} vs {len(lines)}")
    check(S, "dashboard numbers equal GET /api/results", (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Info events"), stat(p, "Detected issues"))
          == (api_json["total_entries"], api_json["severity_counts"]["ERROR"], api_json["severity_counts"]["WARNING"], api_json["severity_counts"]["INFO"], len(api_json["findings"])))
    check(S, "LIVE badge on latest analysis", "LIVE" in pg.locator(".panel-head").inner_text())

    p.go("results")
    check(S, "results rows equal entries from API", pg.locator("#entries-table tbody tr").count() == len(api_json["entries"]))
    p.go("charts"); pg.wait_for_selector("canvas[data-chart-ready=true]")
    check(S, "charts render from live data", pg.evaluate("[...document.querySelectorAll('canvas')].every(c => !!Chart.getChart(c))"))

    # Report from the report endpoint
    p.go("reports"); pg.wait_for_selector("#report-pre")
    with pg.expect_download() as d:
        pg.click("#download-report")
    check(S, "report download from /report endpoint", Path(d.value.path()).read_text().startswith("# Bluetooth Log Analysis Report") and "MOCK" not in d.value.suggested_filename, d.value.suggested_filename)

    # Redaction + XSS safety
    risky = tmp / "risky.log"
    risky.write_text('Dec 09 06:40:01 host bluetoothd[1]: Failed to connect AA:BB:CC:DD:EE:FF <img src=x onerror="window.__xss=1">\n')
    p.upload(risky); p.go("results")
    text = pg.locator("#entries-table").inner_text()
    check(S, "MAC masked by default", "AA:BB:CC:DD:EE:FF" not in text, text[:200])
    check(S, "HTML in a log line is shown as text and not executed", "<img src=x" in text and pg.evaluate("window.__xss") is None and pg.locator("#entries-table img").count() == 0)
    p.go("upload"); pg.set_input_files("#file-input", str(risky)); pg.uncheck("#redact"); pg.click("#analyze-btn"); pg.wait_for_selector("#upload-success")
    p.go("results")
    check(S, "redact=false is honoured by the backend and shown", "AA:BB:CC:DD:EE:FF" in pg.locator("#entries-table").inner_text())

    # Backend error responses
    p.go("upload"); pg.set_input_files("#file-input", str(sample))
    pg.route("**/api/analyze", lambda r: r.fulfill(status=500, content_type="application/json", body=json.dumps({"error": {"message": "analyzer crashed"}})))
    pg.click("#analyze-btn"); pg.wait_for_selector(".state-error")
    err = pg.locator(".state-error").inner_text()
    check(S, "HTTP 500 shown with backend message and retry", "analyzer crashed" in err and pg.locator("text=Try again").count() == 1, err[:200])
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.fulfill(status=200, content_type="application/json", body='{"nope":1}'))
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "200 without analysis_id is flagged as an invalid response", "analysis_id" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.fulfill(status=200, content_type="text/html", body="<html>proxy</html>"))
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "HTML instead of JSON is flagged as an invalid response", "not valid JSON" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.abort())
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "network failure shown as backend unreachable", "unreachable" in pg.locator(".state-error").inner_text().lower())
    pg.unroute("**/api/analyze")

    # Results endpoint returning garbage -> error state in dashboard
    aid = pg.evaluate("JSON.parse(localStorage.getItem('bla.lastAnalysis')).id")
    pg.route("**/api/results/*", lambda r: r.fulfill(status=200, content_type="application/json", body='{"hello":"world"}') if not r.request.url.endswith("/report") else r.continue_())
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".state-error")
    check(S, "malformed results document shows an error, not fake numbers", "missing required fields" in pg.locator(".state-error").inner_text() and pg.locator(".stat-card").count() == 0)
    pg.unroute("**/api/results/*")
    pg.route("**/api/results/*", lambda r: r.fulfill(status=404, content_type="application/json", body='{"error":{"message":"No analysis"}}'))
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".state-error")
    check(S, "404 on results shows an error with Retry and Forget", "HTTP 404" in pg.locator(".state-error").inner_text() and pg.locator("text=Forget last analysis").count() == 1)
    pg.unroute("**/api/results/*")
    p.close()

    # Unreachable backend
    d = Page(browser, base, "?mode=live&api=http://127.0.0.1:9")
    d.page.wait_for_selector("#health.health-down")
    check(S, "unreachable API base shows backend unreachable in header", "unreachable" in d.page.locator("#health").inner_text().lower())
    d.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-url", help="run the live section against this server instead of the contract stub")
    parser.add_argument("--skip-mock", action="store_true")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="bla-e2e-"))
    (tmp / "dmesg_dump.log").write_text("[ 1.0] Bluetooth: hci0: x\n")
    (tmp / "plain.txt").write_text("Bluetooth: hci0: x\n")

    procs = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            static = subprocess.Popen([sys.executable, "-m", "http.server", "8765", "-d", str(WEB)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(static)
            assert wait_http("http://127.0.0.1:8765/index.html"), "static server did not start"
            page_base = "http://127.0.0.1:8765"

            if not args.skip_mock:
                print("\n== [MOCK] bundled fixtures, no backend ==")
                run_mock(browser, page_base, tmp)

            if args.live_url:
                # web/ is served locally; the app is pointed at the backend with ?api=
                # (cross-origin, so the backend must send CORS headers).
                print(f"\n== [LIVE-BACKEND] {args.live_url} ==")
                run_live(browser, page_base, tmp, api_base=args.live_url.rstrip("/"))
            else:
                print("\n== [CONTRACT-STUB] web/dev/contract_stub.py (NOT the real backend) ==")
                env = dict(os.environ, BLA_REPO=str(REPO), STUB_QUIET="1")
                stub = subprocess.Popen([sys.executable, str(WEB / "dev" / "contract_stub.py"), "--port", "8766"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                procs.append(stub)
                assert wait_http("http://127.0.0.1:8766/api/health"), "contract stub did not start"
                run_live(browser, "http://127.0.0.1:8766", tmp)
            browser.close()
    finally:
        for proc in procs:
            proc.terminate()

    failed = [r for r in results if not r[2]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    for section, name, _, detail in failed:
        print(f"  FAILED [{section}] {name} {detail}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
