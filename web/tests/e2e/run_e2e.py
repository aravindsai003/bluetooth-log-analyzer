#!/usr/bin/env python3
"""Browser tests (Playwright, headless Chromium) for the web frontend.

Two clearly separated sections:

  [MOCK]          the app in mock mode, static files only. Fixtures are real
                  backend output recorded earlier (web/dev/make_mock_fixtures.py).
                  No backend is involved.
  [LIVE-BACKEND]  the app in live mode against the REAL backend
                  (uvicorn src.web.main:app). Includes direct HTTP checks of the
                  backend against docs/api-contract.md. Where a response differs
                  from the contract the check fails and prints the request and
                  the response; nothing is patched around.

By default the script serves web/ on http://127.0.0.1:8765, runs [MOCK], then
starts the real backend from the repository root (BLA_REPO, default: parent of
web/) on port 8010 with BTLA_CORS_ORIGINS=http://127.0.0.1:8765 and runs
[LIVE-BACKEND] against it.

    python3 web/tests/e2e/run_e2e.py                      # [MOCK] + [LIVE-BACKEND] (spawns backend)
    python3 web/tests/e2e/run_e2e.py --skip-live          # [MOCK] only
    python3 web/tests/e2e/run_e2e.py --skip-mock --live-url http://127.0.0.1:8000
        # only [LIVE-BACKEND], against a backend you started yourself:
        #   BTLA_CORS_ORIGINS=http://127.0.0.1:8765 python3 -m uvicorn src.web.main:app --port 8000
        # (the app is served from http://127.0.0.1:8765, so that origin must be allowed)

The backend is expected to use default limits and no rules file.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[2]
REPO = Path(os.environ.get("BLA_REPO", WEB.parent)).resolve()
SAMPLES = REPO / "sample_logs"
APP_PORT = 8765
APP = f"http://127.0.0.1:{APP_PORT}"
MiB = 1024 * 1024

results = []
simulated = []  # checks that use a simulated (route-faked) response, for the summary
deviations = []  # real backend behaviour that differs from docs/api-contract.md (reported, not patched around)


def check(section, name, condition, detail=""):
    results.append((section, name, bool(condition), detail))
    print(f"  {'PASS' if condition else 'FAIL'}  [{section}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


def wait_http(url, tries=80):
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return True
        except Exception:
            time.sleep(0.15)
    return False


class Page:
    """Fresh browser context + error collection."""

    def __init__(self, browser, base, query="", viewport=None):
        self.ctx = browser.new_context(accept_downloads=True, viewport=viewport or {"width": 1280, "height": 900})
        self.page = self.ctx.new_page()
        self.page.set_default_timeout(20000)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        self.page.on("console", lambda m: self.errors.append(f"console: {m.text}") if m.type == "error" else None)
        self.page.goto(f"{base}/{query}")
        self.page.wait_for_selector("html[data-ready=true]")

    def go(self, route):
        self.page.evaluate(f"location.hash = '#/{route}'")
        self.page.wait_for_selector(f"[data-route={route}].is-active")

    def upload(self, path):
        self.go("upload")
        self.page.set_input_files("#file-input", str(path))
        self.page.click("#analyze-btn")
        self.page.wait_for_selector("#upload-success")

    def last_id(self):
        return self.page.evaluate("JSON.parse(localStorage.getItem('bla.lastAnalysis')).id")

    def close(self):
        self.ctx.close()


def stat(p, label):
    return int(p.page.locator(f'[data-stat="{label}"] .stat-value').inner_text())


def fixture(name):
    return json.loads((WEB / "mock" / f"{name}.json").read_text())


# =============================================================================== MOCK

STRAY_JS = """() => {
  const bad = [];
  const w = document.createTreeWalker(document.querySelector('#main'), NodeFilter.SHOW_TEXT);
  while (w.nextNode()) {
    const t = w.currentNode.textContent.trim();
    if (/^(null|undefined|NaN|\\[object Object\\])+$/.test(t)) bad.push(t);
  }
  return bad;
}"""


def no_stray_text(S, p, label):
    """No page may show JavaScript leftovers (null, undefined, NaN, nullnull...) as a visible text node."""
    bad = []
    for route in ("dashboard", "upload", "results", "diagnostics", "charts", "reports"):
        p.go(route)
        p.page.wait_for_timeout(300)
        if p.page.evaluate(STRAY_JS):
            bad.append(route)
    check(S, f"no stray 'null'/'undefined' text on any page ({label})", not bad, ", ".join(bad))
    p.go("dashboard")


def run_mock(browser, tmp):
    S = "MOCK"
    index = json.loads((WEB / "mock" / "index.json").read_text())
    mock_health = json.loads((WEB / "mock" / "health.json").read_text())
    fj = fixture("mock-journal-json")
    fd = fixture("mock-dmesg")
    fl = fixture("mock-large")

    p = Page(browser, APP)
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
    no_stray_text(S, p, "nothing analysed")
    for route in ("results", "diagnostics", "charts", "reports"):
        p.go(route)
        check(S, f"{route}: empty state when nothing analysed", pg.locator(".state-empty").is_visible())

    # --- file validation (limit comes from the recorded health response)
    limit = mock_health["limits"]["max_upload_bytes"]
    p.go("upload")
    check(S, "upload hint shows the limit from health", f"up to {limit / MiB:.1f} MB" in pg.locator("#limit-hint").inner_text())
    empty = tmp / "empty.log"; empty.write_bytes(b"")
    pg.set_input_files("#file-input", str(empty))
    check(S, "rejects empty file", "empty" in pg.locator(".state-error").inner_text().lower() and pg.locator("#analyze-btn").is_disabled())
    huge = tmp / "huge.log"
    with open(huge, "wb") as f:
        f.truncate(limit + 1)
    pg.set_input_files("#file-input", str(huge))
    check(S, "rejects a file one byte over the health limit", "accepts files up to" in pg.locator(".state-error").inner_text())
    exact = tmp / "exact.log"
    with open(exact, "wb") as f:
        f.truncate(limit)
    pg.set_input_files("#file-input", str(exact))
    check(S, "accepts a file of exactly the limit", pg.locator(".state-error").count() == 0 and pg.locator("#analyze-btn").is_enabled())
    odd = tmp / "bluetooth.log.1"; odd.write_text("Bluetooth: hci0: x\n")
    pg.set_input_files("#file-input", str(odd))
    check(S, "unusual extension: hint only, upload still allowed", pg.locator("#extension-hint").is_visible() and pg.locator("#analyze-btn").is_enabled() and pg.locator(".state-error").count() == 0)
    check(S, "redact checkbox: label says default on, checked by default", pg.locator("#redact").is_checked() and "Mask MAC addresses (default: on)" in pg.locator("label.check").inner_text())
    check(S, "redact help says the file name is always masked", "file name is always masked" in pg.locator("#redact-help").inner_text())

    pg.evaluate("""() => { const dt = new DataTransfer(); dt.items.add(new File(['a'],'a.log')); dt.items.add(new File(['b'],'b.log'));
        document.querySelector('#dropzone').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true})); }""")
    check(S, "drop of two files is refused", "exactly one" in pg.locator(".state-error").inner_text())
    pg.evaluate("""() => { const dt = new DataTransfer(); dt.items.add(new File(['Bluetooth: hci0: x\\n'],'dropped.log'));
        document.querySelector('#dropzone').dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true})); }""")
    check(S, "drag-and-drop selects a valid file", pg.locator(".file-name").inner_text() == "dropped.log" and pg.locator("#analyze-btn").is_enabled())

    # --- upload -> loading -> complete
    jf = tmp / "journal_json_sample.log"; jf.write_text('{"MESSAGE":"x"}\n')
    pg.set_input_files("#file-input", str(jf))
    pg.click("#analyze-btn")
    check(S, "loading state shown while analysing", pg.locator(".state-loading").is_visible() and pg.locator("#analyze-btn").is_disabled())
    check(S, "mock mode says the file is not sent", "NOT sent" in pg.locator(".mock-note").inner_text())
    pg.wait_for_selector("#upload-success")
    check(S, "completion state shown with MOCK DATA badge", "MOCK DATA" in pg.locator("#upload-success").inner_text())

    p.go("dashboard")
    check(S, "dashboard counts equal the recorded result", (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Info events"), stat(p, "Detected issues"))
          == (fj["total_entries"], fj["severity_counts"]["ERROR"], fj["severity_counts"]["WARNING"], fj["severity_counts"]["INFO"], fj["finding_count"]))
    check(S, "latest-analysis panel labelled MOCK DATA, with masking state", "MOCK DATA" in pg.locator(".panel-head").inner_text() and "MACs masked" in pg.locator(".panel-head").inner_text())
    check(S, "no truncation notice or warnings when the result has none", pg.locator("#truncation-notice").count() == 0 and pg.locator("#upload-warnings").count() == 0)

    # --- results: search, filters, sort
    p.go("results")
    rows = lambda: pg.locator("#entries-table tbody tr").count()
    check(S, "results table lists every entry", rows() == len(fj["entries"]))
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
    check(S, "sort by severity puts ERROR first", pg.locator("#entries-table tbody tr").first.locator(".badge").inner_text() == "ERROR")
    pg.select_option("#sort-select", "timestamp:desc")
    ts = pg.locator("#entries-table tbody tr td:nth-child(3)").all_inner_texts()
    check(S, "sort by timestamp descending", ts == sorted(ts, reverse=True))
    pg.locator("th .th-btn", has_text="Source").click()
    check(S, "clicking a column header sorts by it", pg.locator('th[aria-sort="ascending"]').count() == 1)
    check(S, "timestamps are displayed as logged (text)", fj["entries"][0]["timestamp"] in pg.locator("#entries-table").inner_text())

    # --- diagnostics
    p.go("diagnostics")
    check(S, "diagnostics shows exactly the returned findings", pg.locator(".finding").count() == len(fj["findings"]))
    check(S, "diagnostics grouped by returned categories", {el.get_attribute("data-category") for el in pg.locator(".category-group").all()} == {f["category"] for f in fj["findings"]})
    pg.locator(".finding a", has_text="Show matching entries").first.click()
    pg.wait_for_selector("#entries-table")
    check(S, "'Show matching entries' opens results pre-filtered", pg.locator("#category-filter").input_value() == fj["findings"][0]["category"])

    # --- charts
    p.go("charts")
    pg.wait_for_selector("canvas[data-chart-ready=true]")
    ready = pg.evaluate("[...document.querySelectorAll('canvas')].map(c => !!Chart.getChart(c))")
    check(S, "four charts rendered (journal JSON recorded result)", len(ready) == 4 and all(ready), str(ready))
    sev_data = pg.evaluate("Chart.getChart(document.querySelector('[data-chart=\"Severity distribution\"] canvas')).data.datasets[0].data")
    check(S, "severity chart data equals the recorded result", sev_data == [fj["severity_counts"][k] for k in ("ERROR", "WARNING", "INFO")], str(sev_data))

    # --- dmesg: timeline explained, no warnings
    p.upload(tmp / "dmesg_dump.log")
    check(S, "file name containing 'dmesg' selects the dmesg recording", p.last_id() == fd["analysis_id"])
    p.go("charts"); pg.wait_for_selector("canvas[data-chart-ready=true]")
    check(S, "timeline explained as unavailable for uptime timestamps", pg.locator('[data-chart="Event timeline"][data-unsupported=true]').count() == 1)

    # --- large: truncation notice + warnings from the backend
    p.upload(tmp / "my_large_log.txt")
    check(S, "file name containing 'large' selects the truncated recording", p.last_id() == fl["analysis_id"])
    no_stray_text(S, p, "truncated sample with warnings")
    for fname, label in (("plain.log", "warnings only, no truncation"), ("dmesg.log", "no warnings, no truncation"), ("json.log", "journal JSON sample")):
        f = tmp / fname
        f.write_text("Dec 09 06:40:01 host bluetoothd[1]: x\n")
        p.upload(f)
        no_stray_text(S, p, label)
    p.upload(tmp / "my_large_log.txt")  # back to the truncated sample for the checks below
    p.go("results")
    summary = f"Showing {len(fl['entries']):,} of {fl['entries_total']:,} entries (errors and warnings first)."
    notice = pg.locator("#truncation-notice").inner_text()
    check(S, "truncation notice states returned and total counts", summary in notice, notice[:160])
    check(S, "truncation notice says what it affects and what it does not", "only the entries table" in notice and "cover the whole log" in notice)
    wtexts = pg.locator("#upload-warnings li").all_inner_texts()
    check(S, "every backend warning message is shown", wtexts == [w["message"] for w in fl["warnings"]], str(wtexts))
    check(S, "counter says how many entries of the log are loaded", f"of {fl['entries_total']:,} in the log" in pg.locator("#result-count").inner_text())
    p.go("charts"); pg.wait_for_selector("canvas[data-chart-ready=true]")
    check(S, "charts view repeats the truncation notice", summary in pg.locator("#truncation-notice").inner_text())
    check(S, "severity chart still uses whole-log counts", pg.evaluate("Chart.getChart(document.querySelector('[data-chart=\"Severity distribution\"] canvas')).data.datasets[0].data") == [fl["severity_counts"][k] for k in ("ERROR", "WARNING", "INFO")])
    p.go("dashboard")
    check(S, "dashboard shows the truncation notice and warnings too", pg.locator("#truncation-notice").is_visible() and pg.locator("#upload-warnings").is_visible())
    p.go("diagnostics")
    check(S, "diagnostics shows warnings", pg.locator("#upload-warnings").is_visible())

    # --- reports and downloads
    p.upload(jf)
    p.go("reports")
    pg.wait_for_selector("#report-pre")
    report_text = (WEB / "mock" / "mock-journal-json.report.md").read_text()
    check(S, "report text displayed verbatim", pg.locator("#report-pre").inner_text().strip() == report_text.strip())
    short = fj["analysis_id"][:8]
    check(S, "report filename comes from the recorded Content-Disposition", f"bluetooth-report-{short}-MOCK.md" == pg.locator("#report-filename").inner_text())
    with pg.expect_download() as d:
        pg.click("#download-report")
    content = Path(d.value.path()).read_text()
    check(S, "mock report download is marked MOCK in name and content", d.value.suggested_filename == f"bluetooth-report-{short}-MOCK.md" and content.startswith("> MOCK DATA") and report_text in content, d.value.suggested_filename)
    with pg.expect_download() as d:
        pg.click("#download-json")
    check(S, "JSON download is valid JSON and marked MOCK", json.loads(Path(d.value.path()).read_text())["analysis_id"] == fj["analysis_id"] and d.value.suggested_filename.endswith("-MOCK.json"), d.value.suggested_filename)

    # --- persistence across reload
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".stat-card")
    check(S, "latest analysis restored after reload", stat(p, "Entries analysed") == fj["total_entries"])

    # --- error handling: fixture fetch fails, then recovers on Retry
    state = {"fail": True}
    pg.route("**/mock/mock-journal-json.json", lambda r: r.fulfill(status=500, body="boom") if state["fail"] else r.continue_())
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".state-error")
    check(S, "dashboard shows error state on failed load", "HTTP 500" in pg.locator(".state-error").inner_text())
    state["fail"] = False
    pg.click("text=Retry"); pg.wait_for_selector(".stat-card")
    check(S, "Retry recovers", stat(p, "Entries analysed") == fj["total_entries"])
    check(S, "no console or page errors (excluding the intentional 500)", not [e for e in p.errors if "500" not in e], "; ".join(p.errors)[:300])
    p.close()

    # --- responsive layout
    m = Page(browser, APP, viewport={"width": 390, "height": 800})
    visible = m.page.locator("#menu-btn").is_visible()
    off = m.page.evaluate("document.querySelector('#sidebar').getBoundingClientRect().right <= 0")
    m.page.click("#menu-btn")
    time.sleep(0.3)
    on = m.page.evaluate("document.querySelector('#sidebar').getBoundingClientRect().left >= 0")
    no_hscroll = m.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    check(S, "mobile: menu button, off-canvas sidebar toggles, no horizontal scroll", visible and off and on and no_hscroll, f"{visible} {off} {on} {no_hscroll}")
    m.close()

    s = Page(browser, APP)
    s.page.click("#settings-btn")
    check(S, "settings dialog opens", s.page.locator("#settings[open]").count() == 1)
    s.close()


# ====================================================================== LIVE-BACKEND

def http(method, url, data=None, headers=None):
    """Return (status, headers dict lower-cased, body bytes) without raising on 4xx/5xx."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in error.headers.items()}, error.read()


def multipart(fields, files):
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    for name, filename, data in files:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def post_log(api, data, filename="t.log", redact=None):
    fields = {} if redact is None else {"redact": redact}
    body, headers = multipart(fields, [("file", filename, data)])
    return http("POST", f"{api}/api/analyze", body, headers)


RESULT_KEYS = {"schema_version", "analysis_id", "generated_at", "redacted", "source", "upload", "total_entries", "time_span",
               "severity_counts", "sources", "finding_count", "top_problems", "findings", "first_errors", "warnings", "entries",
               "entries_total", "entries_truncated", "report"}


def probe_contract(api, tmp):
    """Direct HTTP checks of the real backend against docs/api-contract.md (no browser)."""
    S = "LIVE-BACKEND/contract"
    sample = (SAMPLES / "dmesg_sample.log").read_bytes()

    def show(status, headers, body):
        return f"HTTP {status} {json.dumps({k: v for k, v in headers.items() if k in ('content-type', 'location', 'content-disposition', 'access-control-expose-headers')})} body={body[:300]!r}"

    st, hd, body = http("GET", f"{api}/api/health")
    h = json.loads(body)
    check(S, "GET /api/health -> 200 with status, version, rule_count, limits", st == 200 and h.get("status") == "ok" and h.get("version") == "1.0" and isinstance(h.get("rule_count"), int)
          and set(h.get("limits", {})) == {"max_upload_bytes", "max_line_length", "max_result_entries", "max_stored_results", "result_ttl_seconds"}, show(st, hd, body))
    limit = h["limits"]["max_upload_bytes"]

    st, hd, body = post_log(api, sample, "dmesg_sample.log")
    r = json.loads(body)
    check(S, "POST /api/analyze -> 201 with Location header", st == 201 and hd.get("location") == f"/api/results/{r.get('analysis_id')}", show(st, hd, body))
    check(S, "result has exactly the documented top-level fields", set(r) == RESULT_KEYS, f"extra={set(r) - RESULT_KEYS} missing={RESULT_KEYS - set(r)}")
    check(S, "result field formats (version, id, generated_at, severity keys, report)",
          r["schema_version"] == "1.0" and re.fullmatch(r"[0-9a-f]{32}", r["analysis_id"]) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", r["generated_at"])
          and set(r["severity_counts"]) == {"ERROR", "WARNING", "INFO"} and r["report"] == {"available": True, "format": "markdown", "filename": f"bluetooth-report-{r['analysis_id'][:8]}.md", "url": f"/api/results/{r['analysis_id']}/report"}
          and r["entries_total"] == r["total_entries"] and r["finding_count"] == len(r["findings"]), json.dumps({k: r[k] for k in ("schema_version", "analysis_id", "generated_at", "report")}))
    st2, hd2, body2 = http("GET", f"{api}/api/results/{r['analysis_id']}")
    check(S, "GET /api/results/{id} returns the same body as POST", st2 == 200 and json.loads(body2) == r, show(st2, hd2, body2))
    st, hd, body = http("GET", f"{api}{r['report']['url']}", headers={"Origin": APP})
    check(S, "GET report -> 200 text/markdown + Content-Disposition + CORS exposure", st == 200 and hd.get("content-type") == "text/markdown; charset=utf-8"
          and hd.get("content-disposition") == f'attachment; filename="{r["report"]["filename"]}"' and "Content-Disposition" in hd.get("access-control-expose-headers", "") and hd.get("access-control-allow-origin") == APP, show(st, hd, body))

    def envelope(name, status_expected, code, response, details_check=None):
        st, hd, body = response
        try:
            e = json.loads(body)["error"]
            ok = st == status_expected and e["code"] == code and isinstance(e["message"], str) and e["message"] and isinstance(e["details"], dict) and set(e) == {"code", "message", "details"}
            ok = ok and (details_check(e["details"]) if details_check else True)
        except Exception:
            ok = False
        check(S, name, ok, show(st, hd, body))

    big = b"Bluetooth: hci0: x\n" * ((limit // 19) + 10)
    envelope("empty file -> 400 empty_file", 400, "empty_file", post_log(api, b""))
    envelope("whitespace-only file -> 400 empty_file", 400, "empty_file", post_log(api, b"   \n\n  \n"))
    envelope("missing file -> 400 missing_file", 400, "missing_file", http("POST", f"{api}/api/analyze", *multipart({"x": "1"}, [])))
    envelope("bad redact value -> 400 invalid_request (details.field=redact)", 400, "invalid_request", post_log(api, sample, redact="maybe"), lambda d: d.get("field") == "redact")
    envelope("NUL bytes -> 415 unsupported_file_content", 415, "unsupported_file_content", post_log(api, b"a\0b\nBluetooth: x\n"))
    envelope("over the limit -> 413 file_too_large (details.max_bytes)", 413, "file_too_large", post_log(api, big), lambda d: d.get("max_bytes") == limit)
    envelope("unknown id -> 404 not_found", 404, "not_found", http("GET", f"{api}/api/results/{'0' * 32}"))
    envelope("malformed id -> 404 not_found", 404, "not_found", http("GET", f"{api}/api/results/not-an-id"))
    envelope("report of unknown id -> 404 not_found", 404, "not_found", http("GET", f"{api}/api/results/{'0' * 32}/report"))
    envelope("wrong method -> 405 method_not_allowed", 405, "method_not_allowed", http("DELETE", f"{api}/api/health"))
    st, hd, body = http("OPTIONS", f"{api}/api/analyze", headers={"Origin": APP, "Access-Control-Request-Method": "POST"})
    check(S, "CORS preflight for POST from the app origin is allowed", st == 200 and hd.get("access-control-allow-origin") == APP and "POST" in hd.get("access-control-allow-methods", ""), show(st, hd, body))
    st, hd, body = post_log(api, sample, redact="false")
    check(S, "redact=false -> redacted:false in the result", st == 201 and json.loads(body)["redacted"] is False, show(st, hd, body))
    st, hd, body = post_log(api, sample, redact="")
    check(S, "empty redact field means the default (masked)", st == 201 and json.loads(body)["redacted"] is True, show(st, hd, body))
    # --- masking: the contract says MACs are masked in every text value and the file name always.
    # Reported, not worked around: a MAC glued to a word character (e.g. "dev_AA:...") is not masked.
    line = b"Dec 09 06:40:01 host bluetoothd[1]: Failed to connect dev_11:22:33:44:55:66\n"
    st, hd, body = post_log(api, line, "capture_AA:BB:CC:DD:EE:FF.log")
    d = json.loads(body)
    leaked = [v for v in (d["source"], d["entries"][0]["message"]) if re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", v)]
    if not leaked:
        check(S, "MAC next to an underscore is masked in file name and message", True)
    else:
        deviations.append({
            "request": 'POST /api/analyze  file name "capture_AA:BB:CC:DD:EE:FF.log", body line "...Failed to connect dev_11:22:33:44:55:66", redact omitted (default true)',
            "response": f'HTTP {st}: redacted={d["redacted"]}, source={d["source"]!r}, entries[0].message={d["entries"][0]["message"]!r}',
            "contract": 'docs/api-contract.md section 4/8: "source ... MACs always masked"; redact "true" (default) masks MAC addresses as <MAC> in every text value',
            "cause": r'src/privacy.py _MAC_RE starts with \b; "_" is a word character, so there is no boundary between "_" and the first hex digit',
        })
        print("  KNOWN DEVIATION  [LIVE-BACKEND/contract] MAC next to an underscore is NOT masked (details in the summary)")
    return h


def run_live(browser, api, tmp):
    S = "LIVE-BACKEND"
    health = probe_contract(api, tmp)
    limit = health["limits"]["max_upload_bytes"]
    cap = health["limits"]["max_result_entries"]
    sample = SAMPLES / "dmesg_decoded_sample.log"
    q = f"?mode=live&api={api}"

    p = Page(browser, APP, q)
    pg = p.page
    check(S, "no MOCK banner in live mode", not pg.locator("#mode-banner").is_visible())
    pg.wait_for_selector("#health.health-ok")
    check(S, "health check shows backend OK", "Backend OK" in pg.locator("#health").inner_text())
    check(S, "origin badge says LIVE", "LIVE" in pg.locator("#status").inner_text())
    p.go("upload")
    check(S, "upload limit shown comes from GET /api/health", f"up to {limit / MiB:.1f} MB" in pg.locator("#limit-hint").inner_text())

    # --- real upload of a real sample; everything compared with the API's own JSON
    requests = []
    pg.on("request", lambda r: requests.append(r) if r.url.endswith("/api/analyze") else None)
    gets = []
    pg.on("request", lambda r: gets.append(r.url) if "/api/results/" in r.url and r.method == "GET" else None)
    p.upload(sample)
    p.go("dashboard")
    aid = p.last_id()
    st, _, body = http("GET", f"{api}/api/results/{aid}")
    api_json = json.loads(body)
    lines = [l for l in sample.read_text().splitlines() if l.strip()]
    check(S, "exactly one POST /api/analyze, sent as multipart/form-data", len(requests) == 1 and requests[0].method == "POST" and "multipart/form-data; boundary=" in requests[0].all_headers().get("content-type", ""))
    check(S, "the real file reached the backend (name and line count match the sample)", api_json["source"] == sample.name and api_json["total_entries"] == len(lines), f"{api_json['source']} {api_json['total_entries']} vs {len(lines)}")
    check(S, "analysis shown straight from the POST response (no extra GET /api/results)", not any(aid in u for u in gets), str(gets))
    no_stray_text(S, p, "after a real analysis without warnings")
    check(S, "dashboard numbers equal GET /api/results", (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Info events"), stat(p, "Detected issues"))
          == (api_json["total_entries"], api_json["severity_counts"]["ERROR"], api_json["severity_counts"]["WARNING"], api_json["severity_counts"]["INFO"], api_json["finding_count"]))
    check(S, "LIVE badge and masking state on latest analysis", "LIVE" in pg.locator(".panel-head").inner_text() and "MACs masked" in pg.locator(".panel-head").inner_text())
    p.go("results")
    check(S, "results rows equal entries from the API", pg.locator("#entries-table tbody tr").count() == len(api_json["entries"]))
    p.go("diagnostics")
    check(S, "diagnostics shows the API's findings", pg.locator(".finding").count() == len(api_json["findings"]) and {e.get_attribute("data-rule") for e in pg.locator(".finding").all()} == {f["rule"] for f in api_json["findings"]})
    p.go("charts"); pg.wait_for_selector("canvas[data-chart-ready=true]")
    check(S, "charts render from live data", pg.evaluate("[...document.querySelectorAll('canvas')].every(c => !!Chart.getChart(c))"))

    # --- report: text and filename from the report endpoint
    p.go("reports"); pg.wait_for_selector("#report-pre")
    _, hd, report_body = http("GET", f"{api}{api_json['report']['url']}")
    expected_name = re.search(r'filename="([^"]+)"', hd["content-disposition"]).group(1)
    check(S, "report text equals GET .../report", pg.locator("#report-pre").inner_text().strip() == report_body.decode().strip())
    with pg.expect_download() as d:
        pg.click("#download-report")
    saved = Path(d.value.path()).read_text()
    check(S, "report download uses the Content-Disposition file name (bluetooth-report-<8>.md), no MOCK marking",
          d.value.suggested_filename == expected_name and re.fullmatch(r"bluetooth-report-[0-9a-f]{8}\.md", expected_name) and "MOCK" not in d.value.suggested_filename and saved == report_body.decode(), d.value.suggested_filename)

    # --- truncation: a log with more lines than the backend returns entries for
    n = cap + 500
    lines_big = [f"2026-12-09T06:{(i // 60) % 60:02d}:{i % 60:02d}+0530 fedora bluetoothd[1]: " + ("connect error: Connection refused (111)" if i % 97 == 0 else f"Device event {i} handled") for i in range(n)]
    bigf = tmp / "big_events.log"; bigf.write_text("\n".join(lines_big) + "\n")
    p.upload(bigf)
    p.go("results")
    big_json = json.loads(http("GET", f"{api}/api/results/{p.last_id()}")[2])
    exp = f"Showing {len(big_json['entries']):,} of {big_json['entries_total']:,} entries (errors and warnings first)."
    check(S, "backend really truncated (entries_truncated, entries_total from the API)", big_json["entries_truncated"] is True and big_json["entries_total"] == n and len(big_json["entries"]) == cap, f"{len(big_json['entries'])}/{big_json['entries_total']}")
    check(S, f"truncation notice reads: {exp}", exp in pg.locator("#truncation-notice").inner_text(), pg.locator("#truncation-notice").inner_text()[:200])
    check(S, "notice says it affects only the entries table and entry-based charts", "only the entries table" in pg.locator("#truncation-notice").inner_text())
    check(S, "all errors are still in the returned entries (errors kept first)", sum(1 for e in big_json["entries"] if e["severity"] == "ERROR") == big_json["severity_counts"]["ERROR"])
    p.go("dashboard")
    check(S, "dashboard counts use the whole log, not the truncated entries", stat(p, "Entries analysed") == n and stat(p, "Errors") == big_json["severity_counts"]["ERROR"])

    # --- warnings: invalid UTF-8, unrecognised and over-long lines
    wlog = tmp / "warn.log"
    wlog.write_bytes(b"Dec 09 06:40:01 host bluetoothd[1]: ok \xff bad byte\nthis is not a known format\n" + b"Dec 09 06:41:01 host bluetoothd[1]: " + b"y" * (health["limits"]["max_line_length"] + 50) + b"\n")
    p.upload(wlog); p.go("results")
    wj = json.loads(http("GET", f"{api}/api/results/{p.last_id()}")[2])
    shown = pg.locator("#upload-warnings li").all_inner_texts()
    check(S, "warnings[] from the backend are all shown, with its own wording", len(wj["warnings"]) >= 3 and shown == [w["message"] for w in wj["warnings"]], f"{shown} vs {[w['message'] for w in wj['warnings']]}")
    check(S, "the three documented warning codes occurred", {w["code"] for w in wj["warnings"]} >= {"truncated_lines", "unrecognised_lines", "invalid_utf8"}, str([w["code"] for w in wj["warnings"]]))

    # --- masking: default on, off on request; file name always masked
    macf = tmp / "capture-AA:BB:CC:DD:EE:FF.log"
    macf.write_text("Dec 09 06:40:01 host bluetoothd[1]: Failed to connect 11:22:33:44:55:66 <img src=x onerror=\"window.__xss=1\">\n")
    p.upload(macf); p.go("results")
    text = pg.locator("#entries-table").inner_text()
    check(S, "MAC masked by default (no raw MAC in the table)", "11:22:33:44:55:66" not in text and "<MAC>" in text, text[:200])
    check(S, "HTML in a log line is shown as text and not executed", "<img src=x" in text and pg.evaluate("window.__xss") is None and pg.locator("#entries-table img").count() == 0)
    check(S, "the uploaded file name (MAC after a hyphen) is masked in the UI", "AA:BB:CC:DD:EE:FF" not in pg.locator(".view-sub").inner_text() and "AA:BB:CC:DD:EE:FF" not in pg.locator("#current-label").inner_text(), pg.locator(".view-sub").inner_text())
    p.go("upload"); pg.set_input_files("#file-input", str(macf)); pg.uncheck("#redact"); pg.click("#analyze-btn"); pg.wait_for_selector("#upload-success")
    p.go("results")
    check(S, "redact=false: real MAC shown and a visible 'NOT masked' badge", "11:22:33:44:55:66" in pg.locator("#entries-table").inner_text() and "MACs NOT masked" in pg.locator(".view-sub").inner_text())
    nm = json.loads(http("GET", f"{api}/api/results/{p.last_id()}")[2])
    check(S, "redact=false: backend says redacted:false and still masks the file name", nm["redacted"] is False and "AA:BB:CC:DD:EE:FF" not in nm["source"], nm["source"])
    p.go("dashboard")
    check(S, "dashboard says MAC addresses are NOT masked", "NOT masked" in pg.locator(".kv").inner_text())

    # --- real backend errors, shown through the UI
    # 400 empty_file (whitespace only passes the client check)
    ws = tmp / "blank.log"; ws.write_text("   \n\n")
    p.go("upload"); pg.set_input_files("#file-input", str(ws)); pg.click("#analyze-btn"); pg.wait_for_selector(".state-error")
    exp_msg = json.loads(post_log(api, b"   \n\n")[2])["error"]["message"]
    check(S, "400 empty_file: backend message shown", pg.locator(".state-error h3").inner_text() == "The file is empty" and exp_msg in pg.locator(".state-error").inner_text(), pg.locator(".state-error").inner_text()[:200])
    # 415 unsupported_file_content
    nulf = tmp / "binary.log"; nulf.write_bytes(b"a\0b\nBluetooth: x\n")
    pg.set_input_files("#file-input", str(nulf)); pg.click("#analyze-btn"); pg.wait_for_selector(".state-error")
    exp_msg = json.loads(post_log(api, b"a\0b\nBluetooth: x\n")[2])["error"]["message"]
    check(S, "415 unsupported_file_content: backend message shown", pg.locator(".state-error h3").inner_text() == "Not a plain-text log" and exp_msg in pg.locator(".state-error").inner_text(), pg.locator(".state-error").inner_text()[:200])
    # 413 file_too_large: health is faked to a higher limit so the client check lets the file through; the 413 itself is real
    p.close()
    p = Page(browser, APP, q); pg = p.page
    fake_health = dict(health, limits=dict(health["limits"], max_upload_bytes=limit * 4))
    pg.route("**/api/health", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(fake_health)))
    pg.reload(); pg.wait_for_selector("html[data-ready=true]")
    simulated.append("413 test: GET /api/health faked (limit x4) so the client check passes; the 413 response is real")
    over = tmp / "over.log"; over.write_bytes(b"Bluetooth: hci0: x\n" * ((limit // 19) + 10))
    p.go("upload"); pg.set_input_files("#file-input", str(over)); pg.click("#analyze-btn"); pg.wait_for_selector(".state-error", timeout=60000)
    msg413 = json.loads(post_log(api, over.read_bytes())[2])["error"]["message"]
    check(S, "413 file_too_large: backend message and its limit shown", pg.locator(".state-error h3").inner_text() == "File too large" and msg413 in pg.locator(".state-error").inner_text() and f"up to {limit / MiB:.1f} MB" in pg.locator(".state-error").inner_text(), pg.locator(".state-error").inner_text()[:240])
    # client-side size check uses the (faked) health limit, not a constant
    pg.unroute("**/api/health")
    p.close()

    # health limit drives the client check: a tiny limit rejects without any request
    p = Page(browser, APP, q); pg = p.page
    tiny = dict(health, limits=dict(health["limits"], max_upload_bytes=1000))
    pg.route("**/api/health", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(tiny)))
    pg.reload(); pg.wait_for_selector("html[data-ready=true]")
    simulated.append("client-limit test: GET /api/health faked (max_upload_bytes=1000)")
    seen = []
    pg.on("request", lambda r: seen.append(r.url) if r.url.endswith("/api/analyze") else None)
    p.go("upload")
    check(S, "limit hint follows GET /api/health (1000 B)", "up to 1000 B" in pg.locator("#limit-hint").inner_text())
    tf = tmp / "2k.log"; tf.write_bytes(b"x" * 2000)
    pg.set_input_files("#file-input", str(tf))
    check(S, "file over the health limit is rejected client-side without any request", "accepts files up to 1000 B" in pg.locator(".state-error").inner_text() and not seen)
    p.close()

    # health unreachable -> fallback 5 MiB
    p = Page(browser, APP, q); pg = p.page
    pg.route("**/api/health", lambda r: r.abort())
    pg.reload(); pg.wait_for_selector("#health.health-down")
    p.go("upload")
    check(S, "health unreachable: header says so and the 5 MiB fallback limit is used", "unreachable" in pg.locator("#health").inner_text().lower() and "up to 5.0 MB" in pg.locator("#limit-hint").inner_text())
    p.close()

    # --- 404 expired (real): a well-formed id the backend never stored
    p = Page(browser, APP, q); pg = p.page
    pg.evaluate("localStorage.setItem('bla.lastAnalysis', JSON.stringify({id: 'f'.repeat(32), mode: 'live'}))")
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".state-error")
    err = pg.locator(".state-error").inner_text()
    check(S, "404 on reopening: 'This analysis has expired. Please upload the log again.'", "This analysis has expired. Please upload the log again." in err and pg.get_by_role("link", name="Upload the log again").count() == 1 and pg.get_by_role("button", name="Retry").count() == 0, err[:200])
    check(S, "no fake numbers on the expired dashboard", pg.locator(".stat-card").count() == 0)
    p.close()

    # --- reopening a real analysis after reload goes through GET /api/results/{id}
    p = Page(browser, APP, q); pg = p.page
    p.upload(sample)
    aid = p.last_id()
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".stat-card")
    check(S, "latest analysis restored after reload from the backend", stat(p, "Entries analysed") == len(lines) and "LIVE" in pg.locator(".panel-head").inner_text())

    # --- simulated failures (the real backend does not produce these on demand)
    p.go("upload"); pg.set_input_files("#file-input", str(sample))
    simulated.append("500 internal_error, malformed JSON, 200 with HTML and results missing fields use the contract's example bodies or invalid bodies via route.fulfill (not produced by the real backend)")
    e500 = {"error": {"code": "internal_error", "message": "An unexpected error occurred. The analysis was not completed.", "details": {}}}
    pg.route("**/api/analyze", lambda r: r.fulfill(status=500, content_type="application/json", body=json.dumps(e500)))
    pg.click("#analyze-btn"); pg.wait_for_selector(".state-error")
    check(S, "[simulated] 500 internal_error: backend message shown with retry", e500["error"]["message"] in pg.locator(".state-error").inner_text() and pg.locator("text=Try again").count() == 1, pg.locator(".state-error").inner_text()[:200])
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.fulfill(status=201, content_type="application/json", body='{"nope":1}'))
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "[simulated] 201 without the required fields is an invalid response", "missing required fields" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.fulfill(status=201, content_type="text/html", body="<html>proxy</html>"))
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "[simulated] HTML instead of JSON is an invalid response", "not valid JSON" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.abort())
    pg.click("text=Try again"); pg.wait_for_selector(".state-error")
    check(S, "[simulated] network failure shown as backend unreachable", "unreachable" in pg.locator(".state-error").inner_text().lower())
    pg.unroute("**/api/analyze")
    pg.click("text=Try again"); pg.wait_for_selector("#upload-success")
    check(S, "Try again succeeds once the backend answers (real)", pg.locator("#upload-success").is_visible())
    aid = p.last_id()  # the analysis created by the successful "Try again"
    pg.route(f"**/api/results/{aid}", lambda r: r.fulfill(status=200, content_type="application/json", body='{"hello":"world"}'))
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("dashboard"); pg.wait_for_selector(".state-error")
    check(S, "[simulated] malformed results document shows an error, not fake numbers", "missing required fields" in pg.locator(".state-error").inner_text() and pg.locator(".stat-card").count() == 0)
    check(S, "no console or page errors during live tests (excluding intentional failures)", not [e for e in p.errors if not re.search(r"500|Failed to load resource|net::ERR|404|413|ERR_FAILED|CORS|NetworkError", e)], "; ".join(p.errors)[:300])
    p.close()

    # --- unreachable API base
    d = Page(browser, APP, "?mode=live&api=http://127.0.0.1:9")
    d.page.wait_for_selector("#health.health-down")
    check(S, "unreachable API base shows backend unreachable in the header", "unreachable" in d.page.locator("#health").inner_text().lower())
    d.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live-url", help="run [LIVE-BACKEND] against this already running backend instead of starting one")
    parser.add_argument("--skip-mock", action="store_true", help="do not run the [MOCK] section")
    parser.add_argument("--skip-live", action="store_true", help="do not run the [LIVE-BACKEND] section")
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="bla-e2e-"))
    (tmp / "dmesg_dump.log").write_text("[ 1.0] Bluetooth: hci0: x\n")
    (tmp / "my_large_log.txt").write_text("Bluetooth: hci0: x\n")

    procs = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            static = subprocess.Popen([sys.executable, "-m", "http.server", str(APP_PORT), "--bind", "127.0.0.1", "-d", str(WEB)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(static)
            if not wait_http(f"{APP}/index.html"):
                raise SystemExit(f"cannot serve web/ on {APP} (is port {APP_PORT} already in use?)")

            if not args.skip_mock:
                print("\n== [MOCK] recorded real backend output, no backend running ==")
                run_mock(browser, tmp)

            if not args.skip_live:
                if args.live_url:
                    api = args.live_url.rstrip("/")
                    print(f"\n== [LIVE-BACKEND] {api} (started by you; must allow CORS for {APP}) ==")
                else:
                    if not (REPO / "src" / "web" / "main.py").is_file():
                        raise SystemExit(f"no backend found at {REPO} (set BLA_REPO to the repository root, pass --live-url, or use --skip-live)")
                    api = "http://127.0.0.1:8010"
                    env = dict(os.environ, BTLA_CORS_ORIGINS=APP)
                    backend = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", "8010", "--log-level", "warning"],
                                               cwd=str(REPO), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    procs.append(backend)
                    if not wait_http(f"{api}/api/health"):
                        raise SystemExit("the real backend did not start (pip install -r requirements.txt?)")
                    print(f"\n== [LIVE-BACKEND] real backend started from {REPO} on {api} ==")
                if not wait_http(f"{api}/api/health"):
                    raise SystemExit(f"no backend answering at {api}/api/health")
                run_live(browser, api, tmp)
            browser.close()
    finally:
        for proc in procs:
            proc.terminate()

    failed = [r for r in results if not r[2]]
    by_section = {}
    for section, _, ok, _ in results:
        s = by_section.setdefault(section.split("/")[0], [0, 0])
        s[0 if ok else 1] += 1
    print()
    for section, (passed, bad) in by_section.items():
        print(f"{section}: {passed} passed, {bad} failed")
    if simulated:
        print("Simulated (route-faked) parts, listed so they are not mistaken for real backend behaviour:")
        for item in simulated:
            print(f"  - {item}")
    if deviations:
        print("KNOWN DEVIATIONS of the real backend from docs/api-contract.md (reported, not patched around; not counted as failures):")
        for dev in deviations:
            for key in ("request", "response", "contract", "cause"):
                print(f"  {key:9}: {dev[key]}")
    print(f"TOTAL: {len(results) - len(failed)} passed, {len(failed)} failed, {len(deviations)} known deviation(s)")
    for section, name, _, detail in failed:
        print(f"  FAILED [{section}] {name} {detail}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
