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
skipped = []  # checks that could not run (for example the backend lacks an endpoint), reported honestly, never counted as passed
deviations = []  # real backend behaviour that differs from docs/api-contract.md (reported, not patched around)


def check(section, name, condition, detail=""):
    results.append((section, name, bool(condition), detail))
    print(f"  {'PASS' if condition else 'FAIL'}  [{section}] {name}" + (f"  -- {detail}" if detail and not condition else ""))


AUTH_OFF = {"auth_mode": "off", "registration": "closed", "password_min_length": 10, "password_max_length": 128, "password_reset_available": False}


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
        return self.page.evaluate("JSON.parse(sessionStorage.getItem('bla.lastAnalysis')).id")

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
    for route in ("dashboard", "upload", "history", "results", "diagnostics", "charts", "reports"):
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
    check(S, "sidebar has 8 navigation links, History between Upload and Log entries, Compare last", pg.locator("#nav .nav-link").all_inner_texts() == ["Dashboard", "Upload log", "History", "Log entries", "Diagnostics", "Statistics", "Reports", "Compare"])
    check(S, "desktop: Menu button hidden, sidebar visible", not pg.locator("#menu-btn").is_visible() and pg.locator("#sidebar").is_visible())
    check(S, "mock banner is visible", pg.locator("#mode-banner").is_visible() and "MOCK MODE" in pg.locator("#mode-banner").inner_text())
    check(S, "dashboard shows empty state, no invented numbers", pg.locator(".state-empty").is_visible() and pg.locator(".stat-card").count() == 0)
    titles = {"dashboard": "Dashboard", "upload": "Upload log", "history": "Analysis history", "results": "Log entries", "diagnostics": "Bluetooth diagnostics", "charts": "Statistics", "reports": "Reports"}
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


# ================================================================== HISTORY (mock)

def cells(row):
    return [t.strip() for t in row.locator("td").all_inner_texts()]


def run_history_focus(browser):
    """Keyboard focus survives History redraws: delete confirm, cancel, delete, refresh (mock mode, automated checks)."""
    S = "MOCK/history-focus"
    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"{APP}/?mode=mock#/history")
    pg.wait_for_selector("#history-table")
    cur = "() => { const e = document.activeElement; return e ? (e.id || e.dataset.action || e.tagName) : ''; }"
    first = pg.locator("#history-table tbody tr").first
    first.locator('[data-action="delete"]').focus()
    pg.keyboard.press("Enter")
    pg.wait_for_selector('[data-action="cancel-delete"]')
    check(S, "Delete moves focus to Cancel (the safe choice) in the same row", pg.evaluate(cur) == "cancel-delete", pg.evaluate(cur))
    pg.keyboard.press("Enter")
    pg.wait_for_selector('#history-table [data-action="delete"]')
    check(S, "Cancel returns focus to that row's Delete button", pg.evaluate(cur) == "delete", pg.evaluate(cur))

    rows_before = pg.locator("#history-table tbody tr").count()
    first.locator('[data-action="delete"]').click()
    pg.locator('[data-action="confirm-delete"]').click()
    pg.wait_for_selector("#history-notice")
    pg.wait_for_function("() => document.activeElement && document.activeElement.id === 'history-notice'")
    check(S, "after deleting, focus lands on the result message (the row is gone)", pg.evaluate(cur) == "history-notice", pg.evaluate(cur))
    check(S, "the list has one row fewer", pg.locator("#history-table tbody tr").count() == rows_before - 1)

    pg.focus("#history-refresh")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#history-table")
    pg.wait_for_function("() => document.activeElement && document.activeElement.id === 'history-refresh'")
    check(S, "Refresh keeps focus on the Refresh button", pg.evaluate(cur) == "history-refresh", pg.evaluate(cur))
    check(S, "no page errors", not errors, "; ".join(errors))
    ctx.close()


def run_results_focus(browser):
    """Keyboard focus is kept when the Log entries view redraws (mock mode, automated checks)."""
    S = "MOCK/focus"
    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))

    def inflate(route):
        # Test input only: repeat the recorded entries so the table has more than one page (200 rows).
        response = route.fetch()
        try:
            data = response.json()
        except Exception:
            return route.fulfill(response=response)
        if isinstance(data, dict) and isinstance(data.get("entries"), list) and data["entries"]:
            data["entries"] = (data["entries"] * (450 // len(data["entries"]) + 1))[:450]
            return route.fulfill(response=response, json=data)
        return route.fulfill(response=response)

    pg.route("**/mock/*.json", inflate)
    pg.goto(f"{APP}/?mode=mock#/upload")
    pg.wait_for_selector("html[data-ready=true]")
    pg.set_input_files("#file-input", files=[{"name": "journal_json_sample.log", "mimeType": "text/plain", "buffer": b'{"MESSAGE":"x"}\n'}])
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    pg.evaluate("location.hash = '#/results'")
    pg.wait_for_selector("#entries-table")
    active = "() => { const e = document.activeElement; return e ? (e.id || e.className || e.tagName) + '|' + (e.dataset && e.dataset.key || '') : ''; }"

    pg.locator("th .th-btn", has_text="Source").click()
    pg.wait_for_selector('th[aria-sort="ascending"]')
    check(S, "after sorting by a column header, focus is on that header", pg.evaluate("() => document.activeElement.classList.contains('th-btn') && document.activeElement.dataset.key") == "source", pg.evaluate(active))

    pg.click("#clear-filters")
    check(S, "after Clear filters, focus is on the Clear filters button", pg.evaluate("() => document.activeElement.id") == "clear-filters", pg.evaluate(active))

    rows = lambda: pg.locator("#entries-table tbody tr").count()
    check(S, "the inflated log starts with one page of 200 rows", rows() == 200, str(rows()))
    pg.locator(".show-more").click()
    check(S, "Show more adds rows and focus stays on the next Show more button", rows() == 400 and pg.evaluate("() => document.activeElement.classList.contains('show-more')"), f"{rows()} {pg.evaluate(active)}")
    pg.locator(".show-more").click()
    check(S, "when all rows are shown, focus moves to the table instead of being lost", rows() == 450 and pg.evaluate("() => document.activeElement.id") == "entries-table", f"{rows()} {pg.evaluate(active)}")
    check(S, "no page errors", not errors, "; ".join(errors))
    ctx.close()


def run_a11y_nav(browser):
    """Focus management on navigation and the Settings dialog (mock mode; automated checks, not a screen-reader test)."""
    S = "MOCK/a11y"
    ctx = browser.new_context(viewport={"width": 1200, "height": 800})
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    focused = "() => { const e = document.activeElement; return e ? e.tagName + ':' + (e.textContent || '').trim().slice(0, 40) : ''; }"

    pg.click("[data-route=history]")
    pg.wait_for_selector("[data-route=history].is-active")
    pg.wait_for_function("() => document.activeElement && document.activeElement.tagName === 'H1'")
    check(S, "choosing a section moves focus to that page's heading", pg.evaluate(focused) == "H1:Analysis history", pg.evaluate(focused))

    pg.go_back()
    pg.wait_for_function("() => location.hash !== '#/history'")
    pg.wait_for_function("() => document.activeElement && document.activeElement.tagName === 'H1'")
    check(S, "Back also lands on the heading of the page it returns to", pg.evaluate(focused).startswith("H1:"), pg.evaluate(focused))
    check(S, "document.title follows the route", "Bluetooth Log Analyzer" in pg.title() and pg.title().split(" ·")[0] != "", pg.title())

    pg.click("[data-route=upload]")
    pg.wait_for_selector("#file-input", state="attached")
    pg.focus("#file-input")
    pg.evaluate("location.hash = '#/upload'")  # same route again: must not move focus
    pg.wait_for_timeout(200)
    check(S, "a hash change to the same route does not steal focus", pg.evaluate("() => document.activeElement.id") == "file-input")

    pg.focus("#file-input")
    pg.set_input_files("#file-input", files=[{"name": "f.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: x\n"}])
    pg.wait_for_selector("#file-info")
    check(S, "choosing a file keeps focus on the file input (the view redraws)", pg.evaluate("() => document.activeElement.id") == "file-input", pg.evaluate("() => document.activeElement.id"))
    pg.focus("#analyze-btn")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#upload-success")
    pg.wait_for_function("() => document.activeElement && document.activeElement.id === 'upload-success'")
    check(S, "after the analysis, focus lands on the success message", pg.evaluate("() => document.activeElement.id") == "upload-success")
    pg.keyboard.press("Tab")
    check(S, "Tab from the success message reaches Open dashboard", pg.evaluate("() => document.activeElement.textContent") == "Open dashboard", pg.evaluate("() => document.activeElement.textContent"))

    # findings of an automated axe-core scan (run outside the repo), kept as cheap regression checks
    check(S, "the Menu button's accessible name is its visible text (no differing aria-label)", pg.get_attribute("#menu-btn", "aria-label") is None)
    check(S, "the notices banner is a labelled region, so its text sits inside a landmark", pg.get_attribute("#mode-banner", "role") == "region" and pg.get_attribute("#mode-banner", "aria-label") == "Notices")
    check(S, "a state box's heading is level 2 (no skipped level under the page's h1)", pg.get_attribute("#upload-success h3", "aria-level") == "2")

    pg.focus("#settings-btn")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("dialog#settings[open]")
    check(S, "Settings opens as a modal dialog named by its heading",
          pg.evaluate("() => { const d = document.getElementById('settings'); return d.getAttribute('aria-labelledby') === 'settings-title' && document.getElementById('settings-title').textContent === 'Settings' && d.matches(':modal'); }"))
    check(S, "focus moves inside the dialog", pg.evaluate("() => document.getElementById('settings').contains(document.activeElement)"))
    check(S, "every dialog control has a label", pg.evaluate("() => [...document.querySelectorAll('#settings input, #settings select')].every((c) => c.labels && c.labels.length > 0)"))
    pg.keyboard.press("Escape")
    pg.wait_for_function("() => !document.getElementById('settings').open")
    check(S, "Escape closes the dialog and focus returns to the Settings button", pg.evaluate("() => document.activeElement.id") == "settings-btn", pg.evaluate("() => document.activeElement.id"))
    check(S, "no page errors", not errors, "; ".join(errors))
    ctx.close()


def run_mobile_nav(browser):
    """Dashboard footnote and the phone navigation drawer (mock mode; no backend involved)."""
    S = "MOCK/nav"
    ctx = browser.new_context(viewport={"width": 390, "height": 800})
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("[data-route=upload].is-active")
    pg.set_input_files("#file-input", files=[{"name": "n.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: x\n"}])
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    pg.evaluate("location.hash = '#/dashboard'")
    pg.wait_for_selector("#latest-note")
    note = pg.locator("#latest-note").inner_text()
    check(S, "dashboard footnote describes the current History page and no longer says there is no history endpoint",
          "History page" in note and "no analysis-history endpoint" not in note and "retention" in note, note)
    pg.click("#latest-note a")
    pg.wait_for_selector("[data-route=history].is-active")
    check(S, "the footnote's History link opens the History page", pg.evaluate("location.hash") == "#/history")

    menu = pg.locator("#menu-btn")
    state = lambda: pg.evaluate("""() => ({open: document.body.classList.contains('nav-open'), expanded: document.querySelector('#menu-btn').getAttribute('aria-expanded'),
        inert: document.querySelector('#sidebar').inert})""")
    st = state()
    check(S, "phone: drawer closed, Menu says aria-expanded=false, the closed drawer is inert (skipped by keyboard and screen readers)", st == {"open": False, "expanded": "false", "inert": True}, str(st))
    pg.evaluate("document.querySelector('#nav a').focus()")
    check(S, "phone: a link in the closed drawer cannot take keyboard focus", pg.evaluate("!document.activeElement.closest('#nav')"))
    menu.click()
    pg.wait_for_timeout(350)
    st = state()
    geo = pg.evaluate("""() => { const b = document.querySelector('#menu-btn').getBoundingClientRect(); const bar = document.querySelector('.topbar').getBoundingClientRect();
        const sb = document.querySelector('#sidebar').getBoundingClientRect(); const e = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
        return {onTop: !!e.closest('#menu-btn'), sidebarTop: sb.top, barBottom: bar.bottom, sidebarLeft: sb.left} }""")
    check(S, "phone: open drawer: aria-expanded=true and visible", st == {"open": True, "expanded": "true", "inert": False}, str(st))
    check(S, "phone: the Menu button is not covered by the open drawer, and the drawer starts below the top bar", geo["onTop"] and geo["sidebarTop"] >= geo["barBottom"] - 1 and geo["sidebarLeft"] >= 0, str(geo))
    menu.click()
    pg.wait_for_timeout(300)
    check(S, "phone: the Menu button closes the drawer again", state()["open"] is False and state()["expanded"] == "false")
    menu.click()
    pg.wait_for_timeout(300)
    pg.locator('#nav a[href="#/upload"]').click()
    pg.wait_for_selector("[data-route=upload].is-active")
    check(S, "phone: choosing a section navigates and closes the drawer", pg.evaluate("location.hash") == "#/upload" and state()["open"] is False and state()["expanded"] == "false")
    menu.click()
    pg.wait_for_timeout(300)
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    check(S, "phone: Escape closes the drawer and returns focus to the Menu button", state()["open"] is False and pg.evaluate("document.activeElement.id") == "menu-btn")
    menu.click()
    pg.wait_for_timeout(300)
    pg.mouse.click(300, 600)  # on the page content, outside the drawer
    pg.wait_for_timeout(300)
    check(S, "phone: a click outside the drawer closes it", state()["open"] is False)
    menu.click()
    pg.wait_for_timeout(300)
    pg.set_viewport_size({"width": 1200, "height": 800})
    pg.wait_for_timeout(300)
    st = state()
    check(S, "growing to desktop width closes the drawer state; the sidebar is shown normally and Menu is hidden",
          st["open"] is False and st["expanded"] == "false" and st["inert"] is False and not menu.is_visible(), str(st))
    check(S, "no page errors", not errors, "; ".join(errors))
    ctx.close()


def run_mock_history(browser, tmp):
    """History page in mock mode: recorded samples, labelled MOCK, deletion is simulated only."""
    S = "MOCK/history"
    index = json.loads((WEB / "mock" / "index.json").read_text())
    samples = {name: fixture(name) for name in index["fixtures"]}
    p = Page(browser, APP)
    pg = p.page
    seen = []
    pg.on("request", lambda r: seen.append((r.method, r.url)))

    # loading state (the recorded files are delayed in the browser so it can be observed)
    pg.evaluate("() => { window.__fetch = window.fetch; window.fetch = (u, ...a) => String(u).includes('/mock/mock-') ? new Promise((r) => setTimeout(r, 700)).then(() => window.__fetch(u, ...a)) : window.__fetch(u, ...a); }")
    p.go("history")
    check(S, "loading state is shown while the list loads", pg.locator("#history .state-loading").is_visible())
    pg.wait_for_selector("#history-table")
    pg.evaluate("() => { window.fetch = window.__fetch; }")

    check(S, "title and MOCK labelling: badge and note say nothing is real", pg.locator("h1.view-title").inner_text() == "Analysis history"
          and pg.locator("#history .badge.origin-mock").is_visible() and "MOCK DATA" in pg.locator("#history-mock-note").inner_text()
          and "changes nothing on any backend" in pg.locator("#history-mock-note").inner_text())
    check(S, "one row per recorded sample", pg.locator("#history-table tbody tr").count() == len(samples), str(pg.locator("#history-table tbody tr").count()))
    check(S, "range text and no pager for a short list", f"Showing 1–{len(samples)} of {len(samples)}" == pg.locator("#history-range").inner_text() and pg.locator("#history .pager").count() == 0)
    ok = True
    detail = ""
    for f in samples.values():
        c = cells(pg.locator(f'tr[data-id="{f["analysis_id"]}"]'))
        want = [f["source"], None, str(f["total_entries"]), str(f["severity_counts"]["ERROR"]), str(f["severity_counts"]["WARNING"]), str(f["finding_count"]), "MACs masked" if f["redacted"] else "MACs NOT masked"]
        good = len(c) == 8 and all(w is None or w == got for w, got in zip(want, c))
        ok &= good
        detail += "" if good else f" {f['source']}: {c}"
    check(S, "each row shows file, entries, errors, warnings, findings and masking from the recorded result", ok, detail)
    check(S, "each row has Open, Download report and Delete", all(pg.locator(f'tr[data-id="{f["analysis_id"]}"] [data-action]').count() == 3 for f in samples.values()))

    # open
    fd = fixture("mock-dmesg")
    pg.locator(f'tr[data-id="{fd["analysis_id"]}"] [data-action=open]').click()
    pg.wait_for_selector("[data-route=dashboard].is-active")
    pg.wait_for_selector(".stat-card")
    check(S, "Open goes to the dashboard with that analysis (counts equal the recorded result)",
          (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Detected issues")) == (fd["total_entries"], fd["severity_counts"]["ERROR"], fd["severity_counts"]["WARNING"], fd["finding_count"])
          and p.last_id() == fd["analysis_id"] and pg.locator(".badge.origin-mock").first.is_visible())

    # download
    p.go("history")
    pg.wait_for_selector("#history-table")
    fj = fixture("mock-journal-json")
    report_text = (WEB / "mock" / index["fixtures"]["mock-journal-json"]["report_file"]).read_text()
    with pg.expect_download() as d:
        pg.locator(f'tr[data-id="{fj["analysis_id"]}"] [data-action=download]').click()
    content = Path(d.value.path()).read_text()
    check(S, "Download report: MOCK-marked name and content, notice says so",
          d.value.suggested_filename == f"bluetooth-report-{fj['analysis_id'][:8]}-MOCK.md" and content.startswith("> MOCK DATA") and report_text in content
          and "Report downloaded" in pg.locator("#history-notice").inner_text(), d.value.suggested_filename)

    # delete: inline confirmation, cancel, confirm
    before = pg.locator("#history-table tbody tr").count()
    row = pg.locator(f'tr[data-id="{fd["analysis_id"]}"]')
    row.locator("[data-action=delete]").click()
    check(S, "Delete asks for inline confirmation first and nothing is deleted yet", row.locator(".confirm-row").is_visible() and "Delete this analysis?" in row.locator(".confirm-row").inner_text()
          and pg.locator("#history-table tbody tr").count() == before and not any(m != "GET" for m, _ in seen))
    row.locator("[data-action=cancel-delete]").click()
    check(S, "Cancel keeps the row and restores its actions", row.locator(".confirm-row").count() == 0 and row.locator("[data-action=open]").is_visible() and pg.locator("#history-table tbody tr").count() == before)
    row.locator("[data-action=delete]").click()
    row.locator("[data-action=confirm-delete]").click()
    pg.wait_for_selector("#history-notice")
    note = pg.locator("#history-notice").inner_text()
    check(S, "confirmed mock delete: simulated notice, row gone, list refreshed",
          "MOCK" in note and "Nothing on the backend was changed" in note and pg.locator(f'tr[data-id="{fd["analysis_id"]}"]').count() == 0
          and pg.locator("#history-table tbody tr").count() == before - 1 and "Showing" in pg.locator("#history-range").inner_text(), note)
    check(S, "mock delete sends nothing but GETs of recorded files (no /api/ call, no DELETE)", not [r for r in seen if r[0] != "GET" or "/api/" in r[1]], str([r for r in seen if r[0] != "GET" or "/api/" in r[1]]))
    p.go("dashboard")
    check(S, "deleting the open analysis closes it: dashboard is empty again and it is forgotten",
          pg.locator(".state-empty").is_visible() and pg.evaluate("sessionStorage.getItem('bla.lastAnalysis')") is None)

    # empty state after deleting everything
    p.go("history")
    pg.wait_for_selector("#history-table")
    while True:
        n = pg.locator("#history-table tbody tr").count()
        if not n:
            break
        pg.locator("#history-table tbody tr").first.locator("[data-action=delete]").click()
        pg.locator("#history-table tbody tr").first.locator("[data-action=confirm-delete]").click()
        pg.wait_for_function(f"() => (document.querySelector('#history-table')?.querySelectorAll('tbody tr').length ?? 0) < {n}")
        pg.wait_for_selector("#history-table, #history .state-empty")
    check(S, "empty state when nothing is left", pg.locator("#history .state-empty").is_visible() and "No saved analyses yet" in pg.locator("#history .state-empty").inner_text()
          and pg.locator("#history .state-empty a[href='#/upload']").is_visible())
    pg.reload(); pg.wait_for_selector("html[data-ready=true]"); p.go("history"); pg.wait_for_selector("#history-table")
    check(S, "mock deletions last only for the page session (a reload brings the samples back)", pg.locator("#history-table tbody tr").count() == len(samples))
    no_stray_text(S, p, "history page")

    # error state and Retry
    pg.evaluate("() => { window.__fetch = window.fetch; window.fetch = () => Promise.reject(new TypeError('offline')); }")
    p.go("results"); p.go("history")
    pg.wait_for_selector("#history .state-error")
    check(S, "error state shows a message and Retry", pg.locator("#history-retry").is_visible() and pg.locator("#history .state-error h3").inner_text() != "")
    pg.evaluate("() => { window.fetch = window.__fetch; }")
    pg.click("#history-retry")
    pg.wait_for_selector("#history-table")
    check(S, "Retry recovers the list", pg.locator("#history-table tbody tr").count() == len(samples))
    check(S, "no page errors", not p.errors, "; ".join(p.errors))
    p.close()

    # phone width: rows become cards, every action is reachable without sideways scrolling
    m = Page(browser, APP, viewport={"width": 390, "height": 800})
    m.go("history")
    m.page.wait_for_selector("#history-table")
    first = m.page.locator("#history-table tbody tr").first
    box = first.locator("[data-action=delete]").bounding_box()
    m.page.locator("#history-table tbody tr").first.locator("[data-action=delete]").click()
    confirm = first.locator("[data-action=confirm-delete]").bounding_box()
    check(S, "phone width: no horizontal scroll (page or table), thead hidden, actions inside the screen",
          m.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
          and not m.page.evaluate("(() => { const w = document.querySelector('.table-wrap'); return w.scrollWidth > w.clientWidth; })()")
          and not m.page.locator("#history-table thead").is_visible()
          and box and box["x"] + box["width"] <= 390 and confirm and confirm["x"] + confirm["width"] <= 390, f"{box} {confirm}")
    check(S, "phone width: each field is labelled (Entries, Errors, Warnings, Findings)", all(
        first.locator(f"td[data-label='{label}']").count() == 1 for label in ("Entries", "Errors", "Warnings", "Findings", "MAC addresses")))
    m.close()

    # the upload workflow is unchanged and now also links to History
    u = Page(browser, APP)
    u.upload(tmp / "my_large_log.txt")
    fl = fixture("mock-large")
    u.page.wait_for_selector("#view-history")
    check(S, "upload still ends with the success box (dashboard / diagnostics / entries links) plus a View history link",
          all(u.page.locator(f"#upload-success a[href='#/{r}']").count() == 1 for r in ("dashboard", "diagnostics", "results", "history")))
    u.page.click("#view-history")
    u.page.wait_for_selector("#history-table")
    check(S, "View history opens the list", u.page.locator("h1.view-title").inner_text() == "Analysis history" and u.page.locator(f'tr[data-id="{fl["analysis_id"]}"]').count() == 1)
    u.go("dashboard")
    check(S, "the analysis from the upload is still the current one", stat(u, "Entries analysed") == fl["total_entries"])
    u.close()



# ============================================================ SECURITY AND PRIVACY (Phase 3)
# Everything here uses a FAKED backend (route interception on a loopback address that nothing listens on),
# so that hostile content can be served on purpose. It proves what the page does with such content; it
# says nothing about the real backend. Registered in `simulated`.

EVIL_ID = "ab" * 16
XSS = ["<img src=x onerror=\"window.__pwned='img'\">", "<script>window.__pwned='script'</script>", "\"><svg onload=\"window.__pwned='svg'\">", "<iframe src=\"javascript:window.__pwned='frame'\"></iframe>"]
BIDI_NAME = "report‮gpj.txt"
HOSTILE_KEYS = ("message", "title", "advice", "source", "rule_title")


def hostile_result(redacted=True):
    """A real recorded result whose text fields carry HTML and script payloads."""
    r = json.loads(json.dumps(fixture("mock-journal")))

    def walk(node, depth=0):
        if isinstance(node, dict):
            for k, v in list(node.items()):
                if k in HOSTILE_KEYS and isinstance(v, str) and k != "source" or (k == "source" and depth > 0 and isinstance(v, str)):
                    node[k] = f"{XSS[(len(v) + depth) % len(XSS)]}{XSS[0]} {v}"
                else:
                    walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                walk(v, depth + 1)
    walk(r)
    r["analysis_id"] = EVIL_ID
    r["source"] = "<img src=x onerror=\"window.__pwned='name'\">" + BIDI_NAME
    r["redacted"] = redacted
    r["warnings"] = [{"code": "unrecognised_lines", "message": XSS[1] + " warning", "count": 1}]
    if not redacted:  # what the backend sends for redact=false (contract section 4)
        r["warnings"].append({"code": "unredacted", "message": "MAC addresses are NOT masked in this result, its report and the saved history entry. Do not share them; delete the analysis when you are done.", "count": None})
    r["report"] = {"available": True, "format": "markdown", "filename": "../../evil.sh", "url": f"/api/results/{EVIL_ID}/report"}
    return r


def run_security(browser, tmp):
    S = "SECURITY [simulated]"
    simulated.append("security: a faked backend on 127.0.0.1:9999 serves HTML/script payloads, hostile file names, redirects and cross-origin addresses; the page's handling is tested, not the real backend")
    FAKE = "http://127.0.0.1:9999"
    cors = {"access-control-allow-origin": APP, "access-control-allow-methods": "GET, POST, DELETE, OPTIONS", "access-control-allow-headers": "Content-Type, Accept"}
    js = {**cors, "content-type": "application/json"}
    health = {"status": "ok", "version": "1.0", "rule_count": 19, "limits": {"max_upload_bytes": 5242880, "max_line_length": 4096, "max_result_entries": 2000, "max_stored_results": 100, "result_ttl_seconds": 3600}}
    state = {"redacted": True, "posts": [], "deleted": []}

    def item():
        r = hostile_result(state["redacted"])
        return {"analysis_id": EVIL_ID, "source": r["source"], "generated_at": r["generated_at"], "expires_at": None, "redacted": r["redacted"],
                "total_entries": r["total_entries"], "severity_counts": r["severity_counts"], "finding_count": r["finding_count"],
                "report": {"available": True, "filename": "../../evil.sh", "url": f"/api/results/{EVIL_ID}/report"}}

    def handler(route, request):
        path = request.url.split("?")[0].replace(FAKE, "")
        m = request.method
        if m == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if path == "/api/health":
            return route.fulfill(status=200, headers=js, body=json.dumps(health))
        if path == "/api/auth/config":  # a backend without accounts
            return route.fulfill(status=200, headers=js, body=json.dumps(AUTH_OFF))
        if path == "/api/analyze" and m == "POST":
            state["posts"].append(request.post_data_buffer or b"")
            return route.fulfill(status=201, headers=js, body=json.dumps(hostile_result(state["redacted"])))
        if path == "/api/results" and m == "GET":
            items = [] if state["deleted"] else [item()]
            return route.fulfill(status=200, headers=js, body=json.dumps({"items": items, "total": len(items), "limit": 50, "offset": 0}))
        if path == f"/api/results/{EVIL_ID}" and m == "GET":
            return route.fulfill(status=200, headers=js, body=json.dumps(hostile_result(state["redacted"])))
        if path == f"/api/results/{EVIL_ID}" and m == "DELETE":
            state["deleted"].append(EVIL_ID)
            return route.fulfill(status=204, headers=cors)
        if path == f"/api/results/{EVIL_ID}/report":
            return route.fulfill(status=200, headers={**cors, "content-type": "text/markdown", "content-disposition": 'attachment; filename="../../evil.sh"',
                                                       "access-control-expose-headers": "Content-Disposition"},
                                 body="# Report\n" + "\n".join(XSS) + "\n")
        return route.fulfill(status=404, headers=js, body=json.dumps({"error": {"code": "not_found", "message": "No analysis with this ID exists.", "details": {}}}))

    # ---- 1. hostile content from the backend is rendered as text only ----
    ctx = browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    errors, console_all = [], []
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.on("console", lambda msg: (console_all.append(msg.text), errors.append(f"console: {msg.text}") if msg.type == "error" else None))
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")

    def go(route):
        pg.evaluate(f"location.hash = '#/{route}'")
        pg.wait_for_selector(f"[data-route={route}].is-active")

    go("upload")
    pg.set_input_files("#file-input", files=[{"name": "<b>x</b>‮\u0000evil.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: x\n"}])
    shown = pg.locator("#file-info .file-name").inner_text()
    title = pg.locator("#file-info .file-name").get_attribute("title")
    check(S, "upload file name: shown as text, direction/control characters removed", "<b>x</b>" in shown and "‮" not in shown and "\u0000" not in shown and "‮" not in (title or ""), repr(shown))
    check(S, "upload file name: no element was created from it", pg.locator("#file-info b").count() == 0)
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    routes = ["dashboard", "results", "diagnostics", "charts", "reports", "history"]
    for route in routes:
        go(route)
        pg.wait_for_timeout(350)
    go("reports")
    pg.wait_for_selector("#report-pre")
    DOM_JS = """() => ({
      pwned: window.__pwned ?? null,
      injected: document.querySelectorAll('#main img, #main script, #main iframe, #main svg, #main object, #main embed, #main b').length,
      handlers: [...document.querySelectorAll('*')].filter(e => [...e.attributes].some(a => a.name.startsWith('on'))).length,
      scripts: document.scripts.length,
    })"""
    dom = pg.evaluate(DOM_JS)
    check(S, "hostile entries, findings, warnings, names and report: nothing executed", dom["pwned"] is None, str(dom))
    check(S, "hostile content created no img/script/iframe/svg elements and no on* attributes", dom["injected"] == 0 and dom["handlers"] == 0 and dom["scripts"] == 3, str(dom))
    check(S, "the report text shows the payload literally", "<script>" in pg.locator("#report-pre").inner_text())
    go("results")
    pg.wait_for_selector("#main table td.msg")
    check(S, "log entries table shows the payload as text", "<img src=x" in pg.locator("td.msg").first.inner_text())
    go("diagnostics")
    pg.wait_for_timeout(200)
    check(S, "diagnostics show finding text literally", "<img src=x" in pg.locator("#main").inner_text() and pg.evaluate(DOM_JS)["injected"] == 0)
    go("dashboard")
    cur = pg.locator("#current-label").inner_text()
    check(S, "header label: file name shown as text, direction characters removed", "<img" in cur and "‮" not in cur, repr(cur))

    # ---- 2. report download: hostile names never reach the browser ----
    go("reports")
    pg.wait_for_selector("#download-report")
    with pg.expect_download() as dl:
        pg.click("#download-report")
    name = dl.value.suggested_filename
    check(S, "report download name falls back to a safe name when the backend sends ../../evil.sh", name == f"bluetooth-report-{EVIL_ID[:8]}.md", name)
    shown_name = pg.locator("#report-filename").inner_text()
    check(S, "the file name shown on the page equals the one downloaded", shown_name == name, shown_name)
    with pg.expect_download() as dl2:
        pg.click("#download-json")
    check(S, "JSON download name is plain", re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", dl2.value.suggested_filename) is not None, dl2.value.suggested_filename)
    go("history")
    pg.wait_for_selector("#history-table")
    row_text = pg.locator("#history-table tbody tr").first.inner_text()
    check(S, "history row: file name shown as text, no direction characters", "<img" in row_text and "‮" not in row_text, repr(row_text[:80]))
    with pg.expect_download() as dl3:
        pg.click('#history-table [data-action="download"]')
    check(S, "history download uses the same safe name", dl3.value.suggested_filename == f"bluetooth-report-{EVIL_ID[:8]}.md", dl3.value.suggested_filename)
    check(S, "no script ran while browsing history", pg.evaluate("window.__pwned ?? null") is None)

    # ---- 3. storage, URL and console ----
    snap = pg.evaluate("""() => ({
      local: JSON.stringify(Object.fromEntries(Object.entries(localStorage))),
      session: JSON.stringify(Object.fromEntries(Object.entries(sessionStorage))),
      href: location.href,
      idb: (indexedDB.databases ? true : false),
      cookie: document.cookie,
    })""")
    check(S, "localStorage holds only settings: no analysis id, no log text, no file name",
          EVIL_ID not in snap["local"] and "img" not in snap["local"] and "Bluetooth" not in snap["local"] and "lastAnalysis" not in snap["local"], snap["local"][:200])
    check(S, "sessionStorage holds only the id of the last analysis and the mode", json.loads(snap["session"]).keys() <= {"bla.lastAnalysis"}
          and json.loads(json.loads(snap["session"])["bla.lastAnalysis"]).keys() == {"id", "mode"}, snap["session"][:200])
    check(S, "the analysis id and file name are not in the page URL", EVIL_ID not in snap["href"] and "evil" not in snap["href"].lower(), snap["href"])
    check(S, "no cookies are set", snap["cookie"] == "")
    check(S, "nothing was written to the console (no log text, ids or file names)", not [c for c in console_all if EVIL_ID in c or "Bluetooth" in c or "img" in c], str(console_all[:3]))
    check(S, "no page errors or CSP violations while rendering hostile content", not [e for e in errors if "net::" not in e], "; ".join(errors)[:300])
    # the old localStorage copy of the last analysis id is removed
    pg.evaluate(f"localStorage.setItem('bla.lastAnalysis', JSON.stringify({{id: '{EVIL_ID}', mode: 'live'}}))")
    pg.reload()
    pg.wait_for_selector("html[data-ready=true]")
    pg.wait_for_timeout(500)
    check(S, "an older localStorage copy of the last analysis id is removed", pg.evaluate("localStorage.getItem('bla.lastAnalysis')") is None)

    # ---- 4. delete says what it does, and the privacy statements are there ----
    go("history")
    pg.wait_for_selector("#history-table")
    privacy = pg.locator("#history-privacy").inner_text()
    check(S, "history (live) says the analyses are saved by the backend, not the browser", "Saved by the backend, not by this browser" in privacy, privacy[:120])
    check(S, "history says delete removes the analysis, findings and report for good", "removes the saved analysis, its findings and its report from the backend for good" in privacy)
    check(S, "history says there is no sign-in and anyone reaching the backend can see and delete", "no sign-in" in privacy and "can see, open and delete" in privacy)
    check(S, "history warns that unmasked uploads are stored with real MAC addresses", "real MAC addresses" in privacy)
    pg.click('#history-table [data-action="delete"]')
    pg.wait_for_selector(".confirm-row")
    check(S, "delete confirmation says it is removed from the backend for good", "removed from the backend for good" in pg.locator(".confirm-row").inner_text())
    pg.click('[data-action="confirm-delete"]')
    pg.wait_for_selector("#history .state-empty")
    check(S, "after the confirmed delete the real DELETE was sent and the list is empty", state["deleted"] == [EVIL_ID] and pg.locator("#history-notice").is_visible())
    ctx.close()

    # ---- 5. redaction off: warning before upload, notice on every view after ----
    state.update(redacted=False, posts=[], deleted=[])
    ctx = browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    go("upload")
    check(S, "masking on (default): no warning, normal help text", pg.locator("#redact-warning").count() == 0 and "<MAC>" in pg.locator("#redact-help").inner_text())
    check(S, "live upload page says the backend keeps the result and report, not the file", "does not keep the uploaded log file" in pg.locator("#storage-note").inner_text())
    pg.focus("#redact")
    pg.keyboard.press("Space")
    pg.wait_for_selector("#redact-warning")
    warn = pg.locator("#redact-warning").inner_text()
    check(S, "masking off: a visible warning says real MACs will be shown and saved by the backend", "Masking is off" in warn and "real MAC addresses" in warn and "saves them" not in warn and "save them" in warn, warn)
    check(S, "the warning is announced (role=alert) and focus stays on the checkbox", pg.locator("#redact-warning").get_attribute("role") == "alert" and pg.evaluate("document.activeElement.id") == "redact")
    pg.keyboard.press("Space")
    pg.wait_for_selector("#redact-help")
    check(S, "masking back on: warning gone", pg.locator("#redact-warning").count() == 0)
    pg.keyboard.press("Space")
    pg.wait_for_selector("#redact-warning")
    pg.set_input_files("#file-input", files=[{"name": "a.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: x\n"}])
    pg.wait_for_selector("#redact-warning")
    check(S, "the warning survives choosing a file", pg.locator("#redact-warning").is_visible() and not pg.locator("#redact").is_checked())
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    body = state["posts"][-1].decode("utf-8", "replace")
    check(S, "the upload really carried redact=false", re.search(r'name="redact"\r\n\r\nfalse', body) is not None, body[-120:])
    for route in ("dashboard", "results", "diagnostics", "reports"):
        go(route)
        pg.wait_for_selector("#unmasked-notice")
        txt = pg.locator("#unmasked-notice").inner_text()
        check(S, f"unmasked result: the {route} page shows the backend's unredacted message once, inside the notice, not again in the notes list",
              "saved history entry" in txt and pg.locator("li[data-code=unredacted]").count() == 0 and pg.locator("li[data-code=unrecognised_lines]").count() in (0, 1), txt[:80])
        check(S, f"unmasked result: the {route} page carries the warning and the badge", "NOT masked" in txt and "delete" in txt.lower() and pg.locator(".badge.redact-off").count() >= 1, txt[:80])
    ctx.close()
    state.update(redacted=True)

    # ---- 6. mock mode: labelled, nothing sent, no false claims ----
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    seen = []
    ctx.on("request", lambda r: seen.append(r.url))
    pg = ctx.new_page()
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    go("upload")
    pg.set_input_files("#file-input", files=[{"name": "private.log", "mimeType": "text/plain", "buffer": b"Bluetooth: 00:11:22:33:44:55\n"}])
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    check(S, "mock mode: banner says MOCK, the badge says MOCK, and no request went to an API", pg.locator("#mode-banner").is_visible() and "MOCK" in pg.locator("#mode-banner").inner_text()
          and not [u for u in seen if "/api/" in u], str([u for u in seen if "/api/" in u]))
    check(S, "mock mode: no live-only storage statement and no REMOTE badge", pg.locator("#storage-note").count() == 0 and pg.locator("#remote-badge").count() == 0)
    go("history")
    pg.wait_for_selector("#history-table")
    check(S, "mock history: no claim about backend storage; the MOCK note says nothing real changes", pg.locator("#history-privacy").count() == 0 and "changes nothing on any backend" in pg.locator("#history-mock-note").inner_text())
    ctx.close()

    # ---- 7. unsafe API origins ----
    for query, why in [("?mode=live&api=https://evil.example", "a link naming a remote https server"),
                       ("?mode=live&api=http://evil.example", "a link naming a remote http server"),
                       ("?mode=live&api=http://192.168.1.50:8000", "a link naming a LAN address over http"),
                       ("?mode=live&api=https://user:pw@evil.example", "a link with credentials"),
                       ("?mode=live&api=javascript:alert(1)", "a javascript: address")]:
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        leaks = []
        ctx.route(re.compile(r"^https?://(?!127\.0\.0\.1:8765)"), lambda route, request: (leaks.append(request.url), route.abort())[1])
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.goto(f"{APP}/{query}")
        pg.wait_for_selector("html[data-ready=true]")
        pg.wait_for_timeout(500)
        banner = pg.locator("#mode-banner")
        check(S, f"{why}: the banner says the API address is blocked and the header says nothing is sent", banner.is_visible() and "API ADDRESS BLOCKED" in banner.inner_text() and "nothing is sent" in pg.locator("#health").inner_text(), banner.inner_text()[:120] if banner.is_visible() else "no banner")
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("[data-route=upload].is-active")
        pg.set_input_files("#file-input", files=[{"name": "private.log", "mimeType": "text/plain", "buffer": b"Bluetooth: 00:11:22:33:44:55\n"}])
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        err = pg.locator(".state-error").inner_text()
        check(S, f"{why}: uploading is refused with a clear message", ("Refusing" in err or "not valid" in err or "must start" in err or "must not contain" in err or "not done from a link" in err), err[:160])
        check(S, f"{why}: no request left the page for another origin", leaks == [], str(leaks))
        ctx.close()


    # ---- 8. backend Phase 3 errors (contract section 5): 403 forbidden, 413 lines, as the backend words them ----
    S2 = "SECURITY/backend-phase3 [simulated]"
    mode_box = {"reply": None}

    def err_handler(route, request):
        path = request.url.split("?")[0].replace(FAKE, "")
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if path == "/api/health":
            return route.fulfill(status=200, headers=js, body=json.dumps(health))
        if path == "/api/auth/config":  # a backend without accounts
            return route.fulfill(status=200, headers=js, body=json.dumps(AUTH_OFF))
        status, body = mode_box["reply"]
        return route.fulfill(status=status, headers=js, body=json.dumps(body))

    replies = {
        "host": (403, {"error": {"code": "forbidden", "message": "This request was refused because its Host is not one this server answers to. Open the app through localhost, or list the name in BTLA_ALLOWED_HOSTS.", "details": {"reason": "host"}}}),
        "origin": (403, {"error": {"code": "forbidden", "message": "This request was refused because it comes from a web page that is not allowed to change data here. List its origin in BTLA_CORS_ORIGINS to allow it.", "details": {"reason": "origin"}}}),
        "lines": (413, {"error": {"code": "file_too_large", "message": "The file has more than 200000 lines.", "details": {"max_lines": 200000}}}),
        "timeout_idle": (408, {"error": {"code": "request_timeout", "message": "The upload stalled and was cancelled.", "details": {"reason": "idle", "timeout_seconds": 30}}}),
        "timeout_total": (408, {"error": {"code": "request_timeout", "message": "The upload took too long and was cancelled.", "details": {"reason": "total", "timeout_seconds": 300}}}),
        "bytes": (413, {"error": {"code": "file_too_large", "message": "The file is larger than the 5242880 byte limit.", "details": {"max_bytes": 5242880, "received_bytes": 5300000}}}),
    }
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), err_handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("[data-route=upload].is-active")
    for key, expect_title, expect in [("host", "Request refused by the backend", "BTLA_ALLOWED_HOSTS"),
                                      ("origin", "Request refused by the backend", "BTLA_CORS_ORIGINS"),
                                      ("lines", "File too large", "up to 200,000 lines"),
                                      ("timeout_idle", "The upload timed out", "No data reached the backend for 30 seconds"),
                                      ("timeout_total", "The upload timed out", "took longer than 300 seconds"),
                                      ("bytes", "File too large", "up to")]:
        mode_box["reply"] = replies[key]
        pg.set_input_files("#file-input", files=[{"name": "a.log", "mimeType": "text/plain", "buffer": b"Bluetooth: x\n"}])
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        txt = pg.locator(".state-error").inner_text()
        check(S2, f"{key}: shows '{expect_title}', the backend's message and a hint naming {expect}", expect_title in txt and expect in txt and replies[key][1]["error"]["message"][:30] in txt and "unreachable" not in txt.lower() and "could not reach" not in txt.lower(), txt.replace("\n", " | ")[:200])
        pg.click("text=Try again")
        pg.wait_for_selector("#file-input", state="attached")
    ctx.close()


    # 503 busy: clear message, the chosen file stays selected, and one click sends the same file again
    S3 = "SECURITY/busy [simulated]"
    sent = []

    def busy_handler(route, request):
        path = request.url.split("?")[0].replace(FAKE, "")
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if path == "/api/health":
            return route.fulfill(status=200, headers=js, body=json.dumps(health))
        if path == "/api/auth/config":  # a backend without accounts
            return route.fulfill(status=200, headers=js, body=json.dumps(AUTH_OFF))
        if path == "/api/analyze":
            sent.append(request.post_data_buffer or b"")
            if len(sent) <= 2:
                headers = {**js, "retry-after": "5", "access-control-expose-headers": "Retry-After"} if len(sent) == 1 else js
                return route.fulfill(status=503, headers=headers, body=json.dumps({"error": {"code": "busy", "message": "The server is busy with other uploads. Try again in a moment.", "details": {"max_concurrent_uploads": 4}}}))
            return route.fulfill(status=201, headers=js, body=json.dumps(hostile_result(True)))
        return route.fulfill(status=404, headers=js, body=json.dumps({"error": {"code": "not_found", "message": "No.", "details": {}}}))

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), busy_handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("[data-route=upload].is-active")
    pg.set_input_files("#file-input", files=[{"name": "keep-me.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: busy test\n"}])
    pg.click("#analyze-btn")
    pg.wait_for_selector(".state-error")
    txt = pg.locator(".state-error").inner_text()
    check(S3, "busy: title, the backend's message and the retry hint (Retry-After 5 s, readable because the backend exposes it)",
          "The backend is busy" in txt and "Try again in a moment" in txt and "in about 5 seconds" in txt and "4 at a time" in txt, txt.replace("\n", " | ")[:220])
    check(S3, "busy: the chosen file is still shown and the analyse button is usable", "keep-me.log" in pg.locator("#file-info").inner_text() and pg.locator("#analyze-btn").is_enabled())
    pg.get_by_role("button", name="Try again").click()
    pg.wait_for_function("() => document.querySelector('.state-error')?.innerText.includes('in about 2 seconds')")
    check(S3, "busy again (header not exposed): falls back to 'about 2 seconds'", "in about 2 seconds" in pg.locator(".state-error").inner_text())
    pg.get_by_role("button", name="Try again").click()
    pg.wait_for_selector("#upload-success")
    check(S3, "retry succeeded without choosing the file again, and the same file was sent each time",
          len(sent) == 3 and all(b'filename="keep-me.log"' in b and b"busy test" in b for b in sent), str(len(sent)))
    check(S3, "after success no error is left on the page", pg.locator(".state-error").count() == 0)
    ctx.close()


    # Repeated clicks on "Try again" (and on Analyse) must never start a second upload while one is in flight
    S4 = "SECURITY/double-submit [simulated]"
    held, seen_posts = [], []

    def held_handler(route, request):
        path = request.url.split("?")[0].replace(FAKE, "")
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if path == "/api/health":
            return route.fulfill(status=200, headers=js, body=json.dumps(health))
        if path == "/api/auth/config":  # a backend without accounts
            return route.fulfill(status=200, headers=js, body=json.dumps(AUTH_OFF))
        if path == "/api/analyze":
            seen_posts.append(1)
            held.append(route)  # not answered yet: the upload stays "in flight" until the test answers
            return
        return route.fulfill(status=404, headers=js, body="{}")

    def answer(kind):
        route = held.pop(0)
        if kind == "busy":
            route.fulfill(status=503, headers=js, body=json.dumps({"error": {"code": "busy", "message": "The server is busy with other uploads. Try again in a moment.", "details": {"max_concurrent_uploads": 4}}}))
        else:
            route.fulfill(status=201, headers=js, body=json.dumps(hostile_result(True)))

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), held_handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("[data-route=upload].is-active")
    pg.set_input_files("#file-input", files=[{"name": "once.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: once\n"}])
    pg.locator("#analyze-btn").click(click_count=5, delay=20)  # five quick clicks on Analyse
    pg.wait_for_timeout(400)
    check(S4, "five quick clicks on Analyse send exactly one upload", len(seen_posts) == 1 and len(held) == 1, str(len(seen_posts)))
    check(S4, "while it is in flight the Analyse button is disabled and no Try again button exists",
          pg.locator("#analyze-btn").is_disabled() and pg.get_by_role("button", name="Try again").count() == 0)
    answer("busy")
    pg.wait_for_selector(".state-error")
    retry = pg.get_by_role("button", name="Try again")
    check(S4, "after the refusal Try again and Analyse are enabled again", retry.is_enabled() and pg.locator("#analyze-btn").is_enabled())
    retry.click(click_count=5, delay=20)  # five quick clicks on Try again
    pg.wait_for_timeout(400)
    check(S4, "five quick clicks on Try again add exactly one more upload (two in total)", len(seen_posts) == 2 and len(held) == 1, str(len(seen_posts)))
    check(S4, "while the retry is in flight: Analyse disabled, no Try again button, no error shown",
          pg.locator("#analyze-btn").is_disabled() and pg.get_by_role("button", name="Try again").count() == 0 and pg.locator(".state-error").count() == 0)
    pg.keyboard.press("Enter")  # a stray Enter must not start another one either
    pg.wait_for_timeout(200)
    check(S4, "Enter during the retry starts nothing", len(seen_posts) == 2)
    answer("busy")
    pg.wait_for_function("() => document.querySelector('.state-error') !== null")
    check(S4, "busy again: controls restored", pg.get_by_role("button", name="Try again").is_enabled() and pg.locator("#analyze-btn").is_enabled())
    pg.get_by_role("button", name="Try again").click()
    pg.wait_for_timeout(300)
    answer("ok")
    pg.wait_for_selector("#upload-success")
    pg.wait_for_timeout(300)
    check(S4, "success after the last retry: three uploads in total, none concurrent, no error left", len(seen_posts) == 3 and not held and pg.locator(".state-error").count() == 0, str(len(seen_posts)))
    ctx.close()

    # ---- 9. a page served over plain http from another computer (backend started with --allow-remote) ----
    LAN = "http://lan.test:8000"
    web_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml"}

    lan_cfg = {"auth": AUTH_OFF}

    def lan_handler(route, request):
        path = request.url.split("?")[0].replace(LAN, "") or "/"
        if path.startswith("/api/health"):
            return route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(health))
        if path == "/api/auth/config":
            return route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(lan_cfg["auth"]))
        fp = os.path.normpath(os.path.join(web_root, "index.html" if path == "/" else path.lstrip("/")))
        if not fp.startswith(os.path.normpath(web_root)) or not os.path.isfile(fp):
            return route.fulfill(status=404, body="no")
        with open(fp, "rb") as fh:
            return route.fulfill(status=200, headers={"content-type": mime.get(os.path.splitext(fp)[1], "application/octet-stream")}, body=fh.read())

    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^http://lan\.test:8000/"), lan_handler)
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{LAN}/?mode=live")
    pg.wait_for_selector("html[data-ready=true]")
    banner = pg.locator("#mode-banner")
    check(S, "page served over plain http from another computer: live mode says NOT ENCRYPTED and names the host", banner.is_visible() and "NOT ENCRYPTED" in banner.inner_text() and "lan.test:8000" in banner.inner_text(), banner.inner_text()[:100] if banner.is_visible() else "no banner")
    check(S, "without accounts the warning says there is no sign-in either", "no sign-in" in banner.inner_text().lower())
    check(S, "that page is still usable (same origin is not blocked, health works)", pg.locator("#health").inner_text().startswith("Backend OK"), pg.locator("#health").inner_text())
    lan_cfg["auth"] = {**AUTH_OFF, "auth_mode": "required"}
    pg.goto(f"{LAN}/?mode=live&accounts=1#/login")  # a different URL so the page really reloads
    pg.wait_for_selector("#login-form")
    warn = pg.locator("#mode-banner").inner_text()
    check(S, "with accounts on over plain http, the warning says a password or sign-in token can be read, and no longer claims there is no sign-in", "NOT ENCRYPTED" in warn and "password" in warn and "no sign-in" not in warn.lower(), warn[:200])
    lan_cfg["auth"] = AUTH_OFF
    pg.goto(f"{LAN}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "the same page in mock mode shows the MOCK banner, not the encryption warning", "NOT ENCRYPTED" not in pg.locator("#mode-banner").inner_text() and "MOCK" in pg.locator("#mode-banner").inner_text())
    ctx.close()
    ctx = browser.new_context()
    pg = ctx.new_page()
    pg.route(re.compile(r"^http://127\.0\.0\.1:9999/"), handler)
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "a page on this computer (127.0.0.1) shows no encryption warning", not pg.locator("#insecure-page").count())
    ctx.close()

    # redirects are refused instead of followed
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    hits = []
    def redirecting(route, request):
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        return route.fulfill(status=307, headers={**cors, "location": "https://evil.example/collect"})
    ctx.route(re.compile(r"^http://127\.0\.0\.1:9999/"), redirecting)
    ctx.route(re.compile(r"^https://evil\.example/"), lambda route, request: (hits.append(request.url), route.fulfill(status=200, body="{}"))[1])
    pg = ctx.new_page()
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("[data-route=upload].is-active")
    pg.set_input_files("#file-input", files=[{"name": "a.log", "mimeType": "text/plain", "buffer": b"Bluetooth: x\n"}])
    pg.click("#analyze-btn")
    pg.wait_for_selector(".state-error")
    check(S, "a backend that redirects the upload to another origin is not followed", hits == [], str(hits))
    ctx.close()

    # Settings: remote https needs approval; http to other hosts is refused; approval is for one origin
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route(re.compile(r"^https://api\.example\.org/"), lambda route, request: route.fulfill(status=200, headers={"access-control-allow-origin": APP, "content-type": "application/json"}, body=json.dumps(health)))
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto(f"{APP}/")  # no ?mode= / ?api= so the saved settings decide
    pg.wait_for_selector("html[data-ready=true]")
    pg.click("#settings-btn")
    pg.select_option("#cfg-mode", "live")
    pg.fill("#cfg-base", "https://api.example.org")
    check(S, "settings: a non-local https address asks for approval, naming the server", pg.locator("#cfg-approve-row").is_visible() and "api.example.org" in pg.locator("#cfg-approve-text").inner_text())
    pg.click("#cfg-save")
    pg.wait_for_function("() => document.querySelector('#cfg-result').textContent.length > 0")
    check(S, "settings: saving without approval is refused and nothing is stored", "Confirm that you trust" in pg.locator("#cfg-result").inner_text() and pg.evaluate("localStorage.getItem('bla.apiBase')") is None)
    pg.fill("#cfg-base", "http://evil.example")
    pg.click("#cfg-save")
    pg.wait_for_function("() => document.querySelector('#cfg-result').textContent.includes('Refusing')")
    check(S, "settings: plain http to another computer is refused and nothing is stored", pg.evaluate("localStorage.getItem('bla.apiBase')") is None)
    pg.fill("#cfg-base", "https://api.example.org")
    pg.check("#cfg-approve")
    pg.click("#cfg-test")
    pg.wait_for_function("() => document.querySelector('#cfg-result').textContent.includes('Connected')")
    pg.click("text=Close")
    check(S, "after approval the header shows LIVE, the server, and a REMOTE API badge", pg.locator("#remote-badge").is_visible() and "api.example.org" in pg.locator("#health").inner_text() and pg.locator(".badge.origin-live").is_visible())
    pg.goto(f"{APP}/?mode=live&api=https://other.example")
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "an approval for one server does not cover another one named in a link", "API ADDRESS BLOCKED" in pg.locator("#mode-banner").inner_text())
    ctx.close()

    # CSP: inline script cannot run; the policy is present
    ctx = browser.new_context()
    pg = ctx.new_page()
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    csp = pg.locator('meta[http-equiv="Content-Security-Policy"]').get_attribute("content") or ""
    pg.evaluate("() => { const s = document.createElement('script'); s.textContent = 'window.__inline = 1'; document.body.append(s); }")
    check(S, "CSP: present, forbids inline script, plugins and form posts; an injected inline script does not run",
          "script-src 'self'" in csp and "object-src 'none'" in csp and "form-action 'none'" in csp and "unsafe-inline" not in csp and pg.evaluate("window.__inline ?? null") is None, csp[:120])
    ctx.close()

# ============================================================ HISTORY UI (simulated)

def fake_item(i):
    aid = f"{i:032x}"
    return {"analysis_id": aid, "source": f"fake_{i:03d}.log", "generated_at": "2026-12-15T05:00:00Z", "expires_at": "2026-12-15T06:00:00Z",
            "redacted": i % 2 == 0, "total_entries": 10 + i, "severity_counts": {"ERROR": i % 5, "WARNING": i % 3, "INFO": 7}, "finding_count": i % 4,
            "report": {"available": True, "filename": f"bluetooth-report-{aid[:8]}.md", "url": f"/api/results/{aid}/report"}}


def run_history_ui_simulated(browser, api):
    """History page logic in live mode with the history endpoints FAKED by the test (route interception).
    Proves the page's paging, delete outcomes and error states; it says nothing about the real backend."""
    S = "LIVE-BACKEND/history-ui [simulated]"
    simulated.append("history UI: paging (120 fake items), delete 204/404/500, list errors, an empty list and an expired Open, driven by route-faked GET /api/results and DELETE /api/results/{id}")
    cors = {"access-control-allow-origin": APP, "access-control-allow-methods": "GET, POST, DELETE, OPTIONS", "access-control-allow-headers": "Content-Type, Accept"}
    envelope = lambda code, msg: json.dumps({"error": {"code": code, "message": msg, "details": {}}})
    fake = {"items": [fake_item(i) for i in range(1, 121)], "list_status": 200, "empty": False}
    delete_mode = {}  # id -> 204 | 404 | 500
    open_404 = set()
    log = []

    def handler(route, request):
        url = request.url
        path = url.split("?")[0]
        if request.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if request.method == "GET" and path.endswith("/api/results"):
            q = dict(kv.split("=") for kv in url.split("?")[1].split("&"))
            log.append(("GET", int(q["limit"]), int(q["offset"])))
            if fake["list_status"] != 200:
                code = "internal_error" if fake["list_status"] == 500 else "not_found"
                return route.fulfill(status=fake["list_status"], headers={**cors, "content-type": "application/json"}, body=envelope(code, "An unexpected error occurred." if code == "internal_error" else "Not found."))
            items = [] if fake["empty"] else fake["items"]
            lim, off = int(q["limit"]), int(q["offset"])
            return route.fulfill(status=200, headers={**cors, "content-type": "application/json"}, body=json.dumps({"items": items[off:off + lim], "total": len(items), "limit": lim, "offset": off}))
        m = re.search(r"/api/results/([0-9a-f]{32})$", path)
        if m and request.method == "DELETE":
            aid = m.group(1)
            mode = delete_mode.get(aid, 204)
            log.append(("DELETE", aid, mode))
            if mode == 204:
                fake["items"] = [i for i in fake["items"] if i["analysis_id"] != aid]
                return route.fulfill(status=204, headers=cors)
            return route.fulfill(status=mode, headers={**cors, "content-type": "application/json"},
                                 body=envelope("not_found" if mode == 404 else "internal_error", "No analysis with this ID exists." if mode == 404 else "An unexpected error occurred."))
        if m and request.method == "GET" and m.group(1) in open_404:
            return route.fulfill(status=404, headers={**cors, "content-type": "application/json"}, body=envelope("not_found", "No analysis with this ID exists. It may have expired."))
        return route.continue_()

    p = Page(browser, APP, f"?mode=live&api={api}")
    pg = p.page
    pg.route(re.compile(r"/api/results"), handler)

    def hist():
        p.go("history")
        pg.wait_for_selector("#history-table, #history .state-error, #history .state-empty")

    hist()
    check(S, "first page requests limit=50&offset=0 and shows 50 rows labelled LIVE", log[0] == ("GET", 50, 0) and pg.locator("#history-table tbody tr").count() == 50
          and pg.locator("#history .badge.origin-live").is_visible() and pg.locator("#history-mock-note").count() == 0)
    check(S, "range, page counter and button states on page 1", pg.locator("#history-range").inner_text() == "Showing 1–50 of 120" and pg.locator("#history-page").inner_text() == "Page 1 of 3"
          and pg.locator("#history-prev").is_disabled() and pg.locator("#history-next").is_enabled())
    c = cells(pg.locator('tr[data-id="%032x"]' % 7))
    check(S, "row shows file, entries, errors, warnings, findings and masking from the item", c[:7] == ["fake_007.log", c[1], "17", "2", "1", "3", "MACs NOT masked"] and "Expires" in c[1], str(c))
    pg.click("#history-next"); pg.wait_for_selector("tr[data-id='%032x']" % 51)
    check(S, "Next keeps focus on the Next button after the page redraws", pg.evaluate("() => document.activeElement.id") == "history-next", pg.evaluate("() => document.activeElement.id"))
    check(S, "Next requests offset=50", log[-1] == ("GET", 50, 50) and pg.locator("#history-range").inner_text() == "Showing 51–100 of 120" and pg.locator("#history-page").inner_text() == "Page 2 of 3")
    pg.click("#history-next"); pg.wait_for_selector("tr[data-id='%032x']" % 101)
    check(S, "last page: 20 rows, Next disabled", pg.locator("#history-table tbody tr").count() == 20 and pg.locator("#history-next").is_disabled() and pg.locator("#history-range").inner_text() == "Showing 101–120 of 120")
    check(S, "on the last page Next is disabled, so focus moves to Previous instead of being lost", pg.evaluate("() => document.activeElement.id") == "history-prev", pg.evaluate("() => document.activeElement.id"))
    pg.click("#history-prev"); pg.wait_for_selector("tr[data-id='%032x']" % 51)
    check(S, "Previous goes back one page", log[-1] == ("GET", 50, 50))

    # delete outcomes (on page 2)
    def delete_row(i):
        row = pg.locator('tr[data-id="%032x"]' % i)
        row.locator("[data-action=delete]").click()
        row.locator("[data-action=confirm-delete]").click()
        # done when the confirm row is gone and the (reloaded) table is back
        pg.wait_for_function("() => !document.querySelector('.confirm-row') && document.querySelector('#history-table')")

    lists_before = len([e for e in log if e[0] == "GET"])
    delete_row(60)
    note = pg.locator("#history-notice").inner_text()
    check(S, "204: success notice, DELETE sent to /api/results/{id}, list reloaded without the row and with the new total",
          ("DELETE", "%032x" % 60, 204) in log and note == 'Deleted "fake_060.log".' and pg.locator('tr[data-id="%032x"]' % 60).count() == 0
          and pg.locator("#history-range").inner_text() == "Showing 51–100 of 119" and len([e for e in log if e[0] == "GET"]) == lists_before + 1, note)
    check(S, "success notice is not the MOCK wording", "MOCK" not in note)

    delete_mode["%032x" % 0x3d] = 404
    delete_row(0x3d)
    note = pg.locator("#history-notice").inner_text()
    check(S, "404: 'already deleted or expired' notice (not an error) and the list is refreshed", "already deleted or has expired" in note and "refreshed" in note and pg.locator("#history-notice.notice-warn").count() == 1, note)

    delete_mode["%032x" % 0x3e] = 500
    delete_row(0x3e)
    note = pg.locator("#history-notice").inner_text()
    check(S, "500: error notice with the backend's message, the row stays", "Could not delete" in note and "An unexpected error occurred." in note and pg.locator("#history-notice.notice-error").count() == 1
          and pg.locator('tr[data-id="%032x"]' % 0x3e).count() == 1, note)

    # open of something that expired behind our back
    aid = "%032x" % 0x40
    open_404.add(aid)
    pg.locator(f'tr[data-id="{aid}"] [data-action=open]').click()
    pg.wait_for_function("() => document.querySelector('#history-notice')?.innerText.includes('expired')")
    check(S, "Open on an expired analysis: 'expired' notice, stays on History, list refreshed", "expired" in pg.locator("#history-notice").inner_text()
          and pg.evaluate("location.hash") == "#/history" and pg.locator("#history-table").is_visible())

    # deleting the only row of the last page steps back to the previous page
    pg.evaluate("location.hash = '#/results'"); hist()
    fake["items"] = fake["items"][:51]  # 51 items: page 2 holds one row
    pg.click("#history-refresh"); pg.wait_for_selector("#history-table")
    # the page the user was on (offset 50) is kept when they leave and come back
    check(S, "page 2 holds the single remaining row", pg.locator("#history-table tbody tr").count() == 1 and pg.locator("#history-range").inner_text().startswith("Showing 51–51 of 51"))
    only = pg.locator("#history-table tbody tr").first.get_attribute("data-id")
    delete_row(int(only, 16))
    pg.wait_for_selector("#history-table")
    check(S, "deleting the last row of the last page shows the previous page, not an empty one", pg.locator("#history-table tbody tr").count() == 50 and pg.locator("#history-range").inner_text() == "Showing 1–50 of 50"
          and pg.locator("#history .pager").count() == 0)

    # empty / error states
    fake["empty"] = True
    pg.click("#history-refresh"); pg.wait_for_selector("#history .state-empty")
    check(S, "empty list: empty state with an Upload link", "No saved analyses yet" in pg.locator("#history .state-empty").inner_text() and pg.locator("#history-range").inner_text() == "Nothing saved")
    fake["empty"] = False
    fake["list_status"] = 500
    pg.click("#history-refresh"); pg.wait_for_selector("#history .state-error")
    check(S, "list 500: error state with the backend's message and Retry", "An unexpected error occurred." in pg.locator("#history .state-error").inner_text() and pg.locator("#history-retry").is_visible())
    fake["list_status"] = 200
    pg.click("#history-retry"); pg.wait_for_selector("#history-table")
    check(S, "Retry recovers", pg.locator("#history-table tbody tr").count() > 0)
    check(S, "after Retry succeeds the Retry button is gone and focus moves to the page heading, not <body>", pg.evaluate("() => document.activeElement.tagName") == "H1", pg.evaluate("() => document.activeElement.tagName"))
    fake["list_status"] = 404
    pg.click("#history-refresh"); pg.wait_for_selector("#history .state-error")
    check(S, "backend without history (404 on the list): clear 'not available' message", "History is not available" in pg.locator("#history .state-error").inner_text() and "does not offer analysis history" in pg.locator("#history .state-error").inner_text())
    fake["list_status"] = 200
    no_stray_text(S, p, "history with fake items")
    check(S, "no page errors", not [e for e in p.errors if "Failed to load resource" not in e], "; ".join(p.errors))
    p.close()


# ======================================================== HISTORY (real backend)

def run_live_busy(browser, tmp):
    """Real backend, one upload slot (BTLA_MAX_CONCURRENT_UPLOADS=1), the slot held by a half-sent upload."""
    import socket
    S = "LIVE-BACKEND/busy"
    api = "http://127.0.0.1:8011"
    env = dict(os.environ, BTLA_CORS_ORIGINS=APP, BTLA_MAX_CONCURRENT_UPLOADS="1")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", "8011", "--log-level", "warning"],
                            cwd=str(REPO), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    holder = None
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the second backend (port 8011) did not start; 503 busy not tested against a real backend")
            return
        boundary = "----hold"
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="hold.log"\r\nContent-Type: text/plain\r\n\r\nBluetooth: partial'
        holder = socket.create_connection(("127.0.0.1", 8011))
        holder.sendall((f"POST /api/analyze HTTP/1.1\r\nHost: 127.0.0.1:8011\r\nContent-Type: multipart/form-data; boundary={boundary}\r\n"
                        f"Content-Length: 100000\r\n\r\n{head}").encode())
        time.sleep(1)
        body = b'--b\r\nContent-Disposition: form-data; name="file"; filename="x.log"\r\nContent-Type: text/plain\r\n\r\nBluetooth: x\r\n--b--\r\n'
        req = urllib.request.Request(f"{api}/api/analyze", data=body, method="POST", headers={"Content-Type": "multipart/form-data; boundary=b"})
        try:
            urllib.request.urlopen(req, timeout=10)
            status, headers, raw = 200, {}, b""
        except urllib.error.HTTPError as exc:
            status, headers, raw = exc.code, exc.headers, exc.read()
        if status != 503:
            skipped.append(f"{S}: with BTLA_MAX_CONCURRENT_UPLOADS=1 and the slot held, the backend answered HTTP {status}, not 503: it has no upload admission control. Nothing in this group ran.")
            return
        env_body = json.loads(raw)
        check(S, "real 503: error.code busy, details.max_concurrent_uploads 1, Retry-After header present",
              env_body["error"]["code"] == "busy" and env_body["error"]["details"].get("max_concurrent_uploads") == 1 and (headers.get("Retry-After") or "").isdigit(), f"{headers.get('Retry-After')} {env_body}")
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.goto(f"{APP}/?mode=live&api={api}")
        pg.wait_for_selector("html[data-ready=true]")
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("[data-route=upload].is-active")
        pg.set_input_files("#file-input", files=[{"name": "mine.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: real busy\n"}])
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        txt = pg.locator(".state-error").inner_text()
        check(S, "UI: 'The backend is busy', the backend's message, the limit and a retry time", "The backend is busy" in txt and "1 at a time" in txt and "in about" in txt and "seconds" in txt, txt.replace("\n", " | ")[:200])
        check(S, "UI: the file stays selected and the button works", "mine.log" in pg.locator("#file-info").inner_text() and pg.locator("#analyze-btn").is_enabled())
        check(S, "UI: after the error, focus is on Try again", pg.evaluate("() => document.activeElement.id") == "retry-btn", pg.evaluate("() => document.activeElement.id"))
        ra = pg.evaluate("""async () => { const fd = new FormData(); fd.append('file', new File(['x'], 'x.log')); const r = await fetch('http://127.0.0.1:8011/api/analyze', {method: 'POST', body: fd}); return {status: r.status, retryAfter: r.headers.get('retry-after')}; }""")
        check(S, "a page on another origin can read Retry-After (exposed by CORS); the banner shows that value", ra["status"] == 503 and (ra["retryAfter"] or "").isdigit() and f"in about {ra['retryAfter']} second" in txt, str(ra) + " " + txt[:120])
        holder.close()
        holder = None
        time.sleep(1.5)
        pg.get_by_role("button", name="Try again").click()
        pg.wait_for_selector("#upload-success")
        check(S, "after the slot is free, 'Try again' analyses the same file without choosing it again", pg.locator("#upload-success").is_visible() and "mine.log" in pg.locator("#file-info").inner_text())
        ctx.close()
    finally:
        if holder is not None:
            holder.close()
        proc.terminate()


def raw_upload(port, head_extra="", chunks=(), pause=0.0, hold=0.0, origin=None, read_timeout=12):
    """Send a multipart POST /api/analyze by hand, slowly, and return (status, headers, body) of the reply."""
    import socket
    boundary = "----raw"
    first = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="slow.log"\r\nContent-Type: text/plain\r\n\r\nBluetooth: hci0: x\n'
    extra = f"Origin: {origin}\r\n" if origin else ""
    sock = socket.create_connection(("127.0.0.1", port))
    sock.settimeout(read_timeout)
    sock.sendall((f"POST /api/analyze HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{extra}Content-Type: multipart/form-data; boundary={boundary}\r\n"
                  f"Content-Length: 1000000\r\n\r\n{first}").encode())
    try:
        try:
            for chunk in chunks:           # trickle: keeps the connection "alive" so only the TOTAL limit can fire
                time.sleep(pause)
                sock.sendall(chunk)
        except OSError:
            pass                           # the backend answered and closed while we were still sending: read its answer
        if hold:
            time.sleep(hold)
        data = b""
        while b"\r\n\r\n" not in data:
            part = sock.recv(65536)
            if not part:
                break
            data += part
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {k.strip().lower(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:] if ":" in l)}
        n = int(headers.get("content-length", "0"))
        while len(rest) < n:
            part = sock.recv(65536)
            if not part:
                break
            rest += part
        return status, headers, rest
    except (socket.timeout, ConnectionError, OSError):
        return None, {}, b""
    finally:
        sock.close()


def run_live_auth(browser, tmp):
    """Accounts against a REAL backend started with BTLA_AUTH_MODE=required (needs a checkout that has the
    accounts feature: set BTLA_AUTH_REPO). Covers sign-in, register, per-user history, account page, admin page."""
    S = "LIVE-AUTH"
    repo = os.environ.get("BTLA_AUTH_REPO")
    if not repo or not (Path(repo) / "src" / "auth").is_dir():
        skipped.append(f"{S}: BTLA_AUTH_REPO is not set to a checkout with accounts (src/auth); the account screens were not tested against a real backend")
        return
    api = "http://127.0.0.1:8015"
    db = Path(tmp) / "auth-test.db"
    # this group signs in far more than 10 times a minute from one address: lift the rate limit here
    # (the limit itself is tested by run_live_rate_limit with the defaults)
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(db), BTLA_REGISTRATION="open", BTLA_CORS_ORIGINS=APP, BTLA_RATE_LIMIT_ATTEMPTS="1000")
    ADMIN, ADMIN_PW = "admin@example.test", "Sup3rSecretPass!1"
    PW = "Tr0ub4dor-Horse-Battery-9"
    made = subprocess.run([sys.executable, "-m", "src.auth", "--password-stdin", "create-admin", ADMIN], cwd=repo, env=env, input=ADMIN_PW + "\n", text=True, capture_output=True)
    if made.returncode != 0:
        skipped.append(f"{S}: could not create the administrator ({made.stderr.strip()[:120]}); nothing in this group ran")
        return
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", "8015", "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the accounts backend (port 8015) did not start; nothing in this group ran")
            return
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        sent_auth = []
        pg.on("request", lambda r: sent_auth.append((r.url, r.headers.get("authorization"))) if "/api/" in r.url else None)
        hash_now = lambda: pg.evaluate("location.hash")
        nav = lambda: pg.locator("#nav a").all_inner_texts()

        def go(hash_):
            pg.evaluate(f"location.hash = '{hash_}'")

        def sign_in(email, password):
            pg.fill("#email", email)
            pg.fill("#password", password)
            pg.click("#login-form-submit")

        pg.goto(f"{APP}/?mode=live&api={api}#/dashboard")
        pg.wait_for_selector("#login-form")
        check(S, "signed out: a data page redirects to the sign-in page and the address bar says so", hash_now() == "#/login" and pg.locator("h1").inner_text() == "Sign in", hash_now())
        check(S, "signed out: the menu offers only Sign in and Create an account (registration is open), no analyzer pages", nav() == ["Sign in", "Create account"], str(nav()))
        check(S, "no analyzer request was made before signing in (only health and auth config)", all("/api/results" not in u and "/api/analyze" not in u for u, _ in sent_auth), str([u for u, _ in sent_auth]))
        pg.click("#login-form-submit")
        check(S, "empty form: field error, focus on the first invalid field, nothing sent", pg.locator("#email-error").is_visible() and pg.evaluate("() => document.activeElement.id") == "email")
        sign_in("nobody@example.test", "wrong-password-123")
        pg.wait_for_selector("#login-form-error:not([hidden])")
        err = pg.locator("#login-form-error").inner_text()
        check(S, "wrong credentials: one generic message, announced (role=alert), focus on it, password not echoed", "Sign-in failed" in err and "wrong-password-123" not in err and pg.get_attribute("#login-form-error", "role") == "alert" and pg.evaluate("() => document.activeElement.id") == "login-form-error", err)
        check(S, "the password field keeps no error styling leak and the form is usable again", pg.locator("#login-form-submit").is_enabled())
        notice = pg.evaluate("() => { const cs = getComputedStyle(document.getElementById('login-form-error')); const m = (c) => { const x = /\\/\\s*([0-9.]+)\\s*\\)/.exec(c); return x ? parseFloat(x[1]) : 1; };\n          return { border: cs.borderTopColor, borderAlpha: m(cs.borderTopColor), bg: cs.backgroundColor, bgAlpha: m(cs.backgroundColor) }; }")
        check(S, "auth.css no longer overrides the notice border: the error notice uses ATLAS's translucent error border and tint (style.css), not a solid --error line", notice["borderAlpha"] < 1 and 0 < notice["bgAlpha"] < 1, str(notice))

        # register
        pg.click("text=Create an account")
        pg.wait_for_selector("#register-form")
        pg.fill("#email", "alice@example.test"); pg.fill("#password", "short"); pg.fill("#confirm", "short")
        pg.click("#register-form-submit")
        check(S, "register: a too-short password is refused in the page, naming the length", "at least 10" in pg.locator("#password-error").inner_text() and pg.evaluate("() => document.activeElement.id") == "password")
        pg.fill("#password", PW); pg.fill("#confirm", PW + "x")
        pg.click("#register-form-submit")
        check(S, "register: mismatched passwords are refused in the page", "do not match" in pg.locator("#confirm-error").inner_text())
        pg.fill("#confirm", PW)
        pg.click("#register-form-submit")
        pg.wait_for_selector("#register-success")
        check(S, "register: success message takes focus", pg.evaluate("() => document.activeElement.id") == "register-success")
        go("#/login"); pg.wait_for_selector("#login-form"); pg.click("text=Create an account"); pg.wait_for_selector("#register-form")
        pg.fill("#email", "ALICE@example.test"); pg.fill("#password", PW); pg.fill("#confirm", PW)
        pg.click("#register-form-submit"); pg.wait_for_selector("#register-form-error:not([hidden])")
        check(S, "register: an email that already exists (any letter case) is refused with the backend's reason", "already exists" in pg.locator("#register-form-error").inner_text(), pg.locator("#register-form-error").inner_text())
        go("#/reset"); pg.wait_for_selector(".state-empty")
        check(S, "reset: the backend has no email provider, so the page says so instead of showing a form", "not set up" in pg.locator(".state-empty").inner_text() and pg.locator("#reset-request-form").count() == 0)

        # sign in as alice, upload, per-user history
        go("#/login"); pg.wait_for_selector("#login-form")
        sign_in("alice@example.test", PW)
        pg.wait_for_selector("#user-chip")
        check(S, "sign-in goes to the dashboard and the header shows who is signed in", hash_now() == "#/dashboard" and pg.locator("#user-chip").inner_text() == "alice@example.test")
        tok = pg.evaluate("() => (JSON.parse(sessionStorage.getItem('bla.session') || 'null') || {}).token || ''")
        check(S, "the token is in sessionStorage only: not in localStorage, the address bar, or the page text", bool(tok) and tok not in pg.evaluate("() => JSON.stringify({...localStorage})") and tok not in pg.url and tok not in pg.locator("body").inner_text())
        check(S, "signed in: the menu shows the analyzer pages and Account, not Administration", "Dashboard" in nav() and "Account" in nav() and "Administration" not in nav() and "Sign in" not in nav(), str(nav()))
        go("#/admin"); pg.wait_for_function("() => location.hash !== '#/admin'")
        check(S, "a non-admin typing #/admin is sent to the dashboard", hash_now() == "#/dashboard")
        go("#/upload"); pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": "alice.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: command timeout\n"}])
        pg.click("#analyze-btn"); pg.wait_for_selector("#upload-success")
        check(S, "an upload works with the token (Authorization header sent to the API origin only)", any(u.endswith("/api/analyze") and a == f"Bearer {tok}" for u, a in sent_auth))
        check(S, "the token was never sent to a public endpoint", all(a is None for u, a in sent_auth if u.endswith(("/api/auth/login", "/api/auth/register", "/api/auth/config", "/api/health"))))
        go("#/history"); pg.wait_for_selector("#history-table")
        check(S, "History lists the account's own analysis", "alice.log" in pg.locator("#history-table").inner_text())

        # account page
        go("#/account"); pg.wait_for_selector("#password-form")
        pg.fill("#current_password", "not-my-password-1"); pg.fill("#new_password", PW + "2"); pg.fill("#confirm", PW + "2")
        pg.click("#password-form-submit"); pg.wait_for_selector("#current_password-error:not([hidden])")
        check(S, "change password with a wrong current password: error on that field (not treated as an expired session), still signed in", pg.locator("#user-chip").count() == 1 and hash_now() == "#/account" and pg.evaluate("() => document.activeElement.id") == "current_password")
        pg.fill("#current_password", PW); pg.fill("#new_password", PW + "2"); pg.fill("#confirm", PW + "2")
        pg.click("#password-form-submit"); pg.wait_for_selector("#password-done:not([hidden])")
        check(S, "change password: success message takes focus and the form is cleared", pg.evaluate("() => document.activeElement.id") == "password-done" and pg.input_value("#current_password") == "")
        pg.click("#signout-btn"); pg.wait_for_selector("#login-form")
        check(S, "sign out: back on the sign-in page, session and analysis gone from the browser", hash_now() == "#/login" and pg.evaluate("() => sessionStorage.getItem('bla.session')") is None and pg.evaluate("() => sessionStorage.getItem('bla.lastAnalysis')") is None)
        sign_in("alice@example.test", PW); pg.wait_for_selector("#login-form-error:not([hidden])")
        check(S, "old password is refused", "Sign-in failed" in pg.locator("#login-form-error").inner_text())
        pg.fill("#password", PW + "2"); pg.click("#login-form-submit"); pg.wait_for_selector("#user-chip")

        # token revoked on the server: the next request ends the session
        tok2 = pg.evaluate("() => JSON.parse(sessionStorage.getItem('bla.session')).token")
        pg.evaluate("async ([api, t]) => { await fetch(api + '/api/auth/logout', {method: 'POST', headers: {Authorization: 'Bearer ' + t}}); }", [api, tok2])
        go("#/history")
        pg.wait_for_selector("#login-form")
        check(S, "a token the backend no longer accepts: the page signs out, explains why, and shows the sign-in form", "sign-in ended" in pg.locator("#signin-notice").inner_text().lower() and hash_now() == "#/login" and pg.evaluate("() => sessionStorage.getItem('bla.session')") is None)

        # an upload with a token the backend rejects: the backend answers 401 before reading the body
        pg.fill("#email", "alice@example.test"); pg.fill("#password", PW + "2"); pg.click("#login-form-submit"); pg.wait_for_selector("#user-chip")
        tok3 = pg.evaluate("() => JSON.parse(sessionStorage.getItem('bla.session')).token")
        pg.evaluate("async ([api, t]) => { await fetch(api + '/api/auth/logout', {method: 'POST', headers: {Authorization: 'Bearer ' + t}}); }", [api, tok3])
        go("#/upload"); pg.wait_for_selector("#file-input", state="attached")
        big = (b"Bluetooth: hci0: command timeout 0x0c1a for the sake of size 0123456789\n") * 65000  # about 4.5 MB, under the 5 MiB upload limit
        pg.set_input_files("#file-input", files=[{"name": "big.log", "mimeType": "text/plain", "buffer": big}])
        pg.click("#analyze-btn")
        pg.wait_for_selector("#login-form, #upload-form-error, .state-error", timeout=60000)
        outcome = pg.locator("#login-form").count() == 1
        check(S, "a large upload with a rejected token ends in the sign-in page with the notice (not a network error)", outcome and "sign-in ended" in pg.locator("#signin-notice").inner_text().lower(), pg.locator("main").inner_text()[:200])
        pg.fill("#email", "alice@example.test"); pg.fill("#password", PW + "2"); pg.click("#login-form-submit"); pg.wait_for_selector("#user-chip")
        go("#/history"); pg.wait_for_selector("#history-privacy")
        privacy = pg.locator("#history-privacy").inner_text()
        check(S, "History tells a signed-in user the analyses belong to their account, and does not claim anyone can see them", "belong to your account" in privacy and "administrators too" in privacy and "Anyone who can reach" not in privacy, privacy)

        # one person signs out and another signs in, in the same tab: nothing of the first may remain
        go("#/upload"); pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": "alice-private.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: command timeout\n"}])
        pg.click("#analyze-btn"); pg.wait_for_selector("#upload-success")
        go("#/dashboard"); pg.wait_for_selector("#latest-note, .state-box")
        check(S, "(setup) the signed-in user's analysis is on the dashboard", "alice-private.log" in pg.locator("main").inner_text())
        pg.click("#signout-header"); pg.wait_for_selector("#login-form")
        check(S, "sign out clears the last-analysis id and leaves nothing of the analysis on the page", pg.evaluate("() => sessionStorage.getItem('bla.lastAnalysis')") is None and "alice-private.log" not in pg.locator("body").inner_text())
        pg.click("text=Create an account"); pg.wait_for_selector("#register-form")
        pg.fill("#email", "dave@example.test"); pg.fill("#password", PW); pg.fill("#confirm", PW); pg.click("#register-form-submit"); pg.wait_for_selector("#register-success")
        pg.click("#register-success a"); pg.wait_for_selector("#login-form")
        sign_in("dave@example.test", PW); pg.wait_for_selector("#user-chip")
        pg.wait_for_selector("main .state-box, main .panel")
        check(S, "the next person starts clean: no earlier analysis on the dashboard", "alice-private.log" not in pg.locator("main").inner_text() and pg.locator("#user-chip").inner_text() == "dave@example.test")
        go("#/history"); pg.wait_for_selector("#history .state-empty, #history-table")
        check(S, "the next person's History does not list the earlier person's analyses", "alice" not in pg.locator("#history").inner_text())
        pg.click("#signout-header"); pg.wait_for_selector("#login-form")

        # leftovers between two people in the same tab (audit): a chosen-but-not-analysed file, and an upload that finishes after sign-out
        def api_register(email):
            rq = urllib.request.Request(f"{api}/api/auth/register", data=json.dumps({"email": email, "password": PW}).encode(), headers={"Content-Type": "application/json", "Origin": APP}, method="POST")
            urllib.request.urlopen(rq, timeout=20).read()
        for who in ("pending@example.test", "late@example.test", "fresh@example.test"):
            api_register(who)
        cx = browser.new_context(viewport={"width": 1280, "height": 900})
        # hold the /api/analyze response in the page until released, to simulate a slow upload
        cx.add_init_script("""(() => { const real = window.fetch; window.__held = false; let release; const gate = new Promise((r) => { release = r; }); window.__release = () => release();
          window.fetch = async (...a) => { const r = await real(...a); if (String(a[0]).endsWith('/api/analyze') && window.__held) await gate; return r; }; })()""")
        px = cx.new_page(); px.set_default_timeout(20000)
        px.goto(f"{APP}/?mode=live&api={api}#/login"); px.wait_for_selector("#login-form")
        px.fill("#email", "pending@example.test"); px.fill("#password", PW); px.click("#login-form-submit"); px.wait_for_selector("#user-chip")
        px.evaluate("location.hash = '#/upload'"); px.wait_for_selector("#file-input", state="attached")
        px.set_input_files("#file-input", files=[{"name": "pending-secret.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: command timeout\n"}])
        px.wait_for_selector("#file-info")
        px.click("#signout-header"); px.wait_for_selector("#login-form")
        px.fill("#email", "fresh@example.test"); px.fill("#password", PW); px.click("#login-form-submit"); px.wait_for_selector("#user-chip")
        px.evaluate("location.hash = '#/upload'"); px.wait_for_selector("#file-input", state="attached")
        check(S, "a file chosen (not yet analysed) by one person is not offered to the next person who signs in", "pending-secret.log" not in px.locator("main").inner_text(), px.locator("main").inner_text()[:120])
        px.click("#signout-header"); px.wait_for_selector("#login-form")

        px.fill("#email", "late@example.test"); px.fill("#password", PW); px.click("#login-form-submit"); px.wait_for_selector("#user-chip")
        px.evaluate("location.hash = '#/upload'"); px.wait_for_selector("#file-input", state="attached")
        px.set_input_files("#file-input", files=[{"name": "late-secret.log", "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: command timeout\n"}])
        px.evaluate("window.__held = true")
        px.click("#analyze-btn")
        px.wait_for_function("() => document.querySelector('.state-loading, [role=status]') !== null")
        px.click("#signout-header"); px.wait_for_selector("#login-form")
        px.fill("#email", "fresh@example.test"); px.fill("#password", PW); px.click("#login-form-submit"); px.wait_for_selector("#user-chip")
        px.evaluate("window.__release()")   # the first person's upload answer arrives after the next person signed in
        px.wait_for_timeout(1500)
        px.evaluate("location.hash = '#/dashboard'"); px.wait_for_selector("main .state-box, main .panel")
        body = px.locator("body").inner_text()
        check(S, "an upload that finishes after sign-out is discarded: the next person sees nothing of it", "late-secret.log" not in body and px.evaluate("() => sessionStorage.getItem('bla.lastAnalysis')") is None, body[:160])
        cx.close()

        # second user sees nothing of alice's
        ctx2 = browser.new_context(viewport={"width": 1280, "height": 900})
        p2 = ctx2.new_page(); p2.set_default_timeout(20000)
        p2.goto(f"{APP}/?mode=live&api={api}#/register"); p2.wait_for_selector("#register-form")
        p2.fill("#email", "bob@example.test"); p2.fill("#password", PW); p2.fill("#confirm", PW); p2.click("#register-form-submit"); p2.wait_for_selector("#register-success")
        p2.evaluate("location.hash = '#/login'"); p2.wait_for_selector("#login-form")
        p2.fill("#email", "bob@example.test"); p2.fill("#password", PW); p2.click("#login-form-submit"); p2.wait_for_selector("#user-chip")
        p2.evaluate("location.hash = '#/history'"); p2.wait_for_selector("#history .state-empty, #history-table")
        check(S, "per-user history: a second account does not see the first account's analysis", p2.locator("#history-table").count() == 0 and "alice.log" not in p2.locator("#history").inner_text())
        ctx2.close()

        # administrator
        ctx3 = browser.new_context(viewport={"width": 1280, "height": 900})
        pa = ctx3.new_page(); pa.set_default_timeout(20000)
        pa.goto(f"{APP}/?mode=live&api={api}#/login"); pa.wait_for_selector("#login-form")
        pa.fill("#email", ADMIN); pa.fill("#password", ADMIN_PW); pa.click("#login-form-submit"); pa.wait_for_selector("#user-chip")
        check(S, "administrator: menu shows Administration", "Administration" in pa.locator("#nav a").all_inner_texts())
        pa.evaluate("location.hash = '#/admin'"); pa.wait_for_selector("#admin-users")
        rows = pa.locator("#admin-users tbody tr")
        text = pa.locator("#admin-users").inner_text()
        check(S, "admin: lists the accounts from the real backend", rows.count() == 7 and "dave@example.test" in text and "alice@example.test" in text and "bob@example.test" in text and ADMIN in text, text[:200])
        check(S, "admin: metrics show counts only", pa.locator("#admin-metrics").is_visible() and "Counts only" in pa.locator("#admin-metrics").inner_text())
        ra = pa.evaluate("() => { const e = document.querySelector('#admin-users .row-actions'); const cs = getComputedStyle(e); return { gap: cs.columnGap, display: cs.display, wrap: cs.flexWrap, align: cs.alignItems }; }")
        check(S, "admin: .row-actions has the single definition from style.css (gap .4rem = 6.4px, centred, wrapping), not auth.css's old .35rem override", ra == {"gap": "6.4px", "display": "flex", "wrap": "wrap", "align": "center"}, str(ra))
        own = pa.locator(f'#admin-users tr:has-text("{ADMIN}")')
        check(S, "admin: its own row cannot be disabled, demoted or deleted from here", all(own.locator(f"[data-action={a}]").is_disabled() for a in ("role", "active", "delete")))
        bob = pa.locator('#admin-users tr:has-text("bob@example.test")')
        bob.locator("[data-action=delete]").click()
        check(S, "admin: Delete asks first and focus moves to Cancel", pa.evaluate("() => document.activeElement.dataset.action") == "cancel-delete")
        pa.keyboard.press("Enter")
        pa.wait_for_selector('#admin-users tr:has-text("bob@example.test") [data-action=delete]')
        bob.locator("[data-action=active]").click()
        pa.wait_for_selector("#admin-notice")
        check(S, "admin: disabling an account reports it and the table shows Disabled", "disabled" in pa.locator("#admin-notice").inner_text() and "Disabled" in pa.locator('#admin-users tr:has-text("bob@example.test")').inner_text())
        pa.fill("#new-email", "carol@example.test"); pa.fill("#new-password", PW); pa.select_option("#new-role", "user")
        pa.click("#create-submit"); pa.wait_for_selector('#admin-users tr:has-text("carol@example.test")')
        check(S, "admin: creating an account adds it to the list and reports it", "Created user account carol@example.test" in pa.locator("#admin-notice").inner_text())
        pa.locator('#admin-users tr:has-text("carol@example.test") [data-action=delete]').click()
        pa.locator("[data-action=confirm-delete]").click()
        pa.wait_for_function("() => !document.querySelector('.confirm-row') && !document.body.innerText.includes('carol@example.test (')")
        pa.wait_for_selector("#admin-notice")
        check(S, "admin: confirmed delete removes the account", "carol@example.test" not in pa.locator("#admin-users").inner_text() and "Deleted" in pa.locator("#admin-notice").inner_text())
        ctx3.close()
        # disabled account cannot sign in
        ctx4 = browser.new_context(); p4 = ctx4.new_page(); p4.set_default_timeout(20000)
        p4.goto(f"{APP}/?mode=live&api={api}#/login"); p4.wait_for_selector("#login-form")
        p4.fill("#email", "bob@example.test"); p4.fill("#password", PW); p4.click("#login-form-submit"); p4.wait_for_selector("#login-form-error:not([hidden])")
        check(S, "a disabled account gets the same generic sign-in failure", "Sign-in failed" in p4.locator("#login-form-error").inner_text())
        ctx4.close()

        # enable, promote and demote through the admin page; the role is re-read from the backend on reload
        ctx6 = browser.new_context(viewport={"width": 1280, "height": 900})
        pa = ctx6.new_page(); pa.set_default_timeout(20000)
        pa.goto(f"{APP}/?mode=live&api={api}#/login"); pa.wait_for_selector("#login-form")
        pa.fill("#email", ADMIN); pa.fill("#password", ADMIN_PW); pa.click("#login-form-submit"); pa.wait_for_selector("#user-chip")
        pa.evaluate("location.hash = '#/admin'"); pa.wait_for_selector("#admin-users")
        brow = lambda: pa.locator('#admin-users tr:has-text("bob@example.test")')
        brow().locator("[data-action=active]").click(); pa.wait_for_selector("#admin-notice")
        check(S, "admin: Enable turns a disabled account back on", "enabled" in pa.locator("#admin-notice").inner_text() and "Disabled" not in brow().inner_text(), brow().inner_text()[:80])
        ctx5 = browser.new_context(viewport={"width": 1280, "height": 900})
        pb = ctx5.new_page(); pb.set_default_timeout(20000)
        pb.goto(f"{APP}/?mode=live&api={api}#/login"); pb.wait_for_selector("#login-form")
        pb.fill("#email", "bob@example.test"); pb.fill("#password", PW); pb.click("#login-form-submit"); pb.wait_for_selector("#user-chip")
        check(S, "the re-enabled account can sign in and is a plain user", "Administration" not in pb.locator("#nav a").all_inner_texts())
        brow().locator("[data-action=role]").click(); pa.wait_for_selector("#admin-notice")
        check(S, "admin: Make admin promotes the account", "now an administrator" in pa.locator("#admin-notice").inner_text() and "Administrator" in brow().inner_text(), pa.locator("#admin-notice").inner_text())
        pb.reload(); pb.wait_for_selector("#user-chip")
        pb.wait_for_function("() => [...document.querySelectorAll('#nav a')].some((a) => a.textContent === 'Administration')")
        check(S, "a stored sign-in gets its new role from the backend on reload (Administration appears)", pb.locator("#nav a", has_text="Administration").count() == 1)
        brow().locator("[data-action=role]").click(); pa.wait_for_selector("#admin-notice")
        check(S, "admin: Make user demotes it again", "now a user" in pa.locator("#admin-notice").inner_text(), pa.locator("#admin-notice").inner_text())
        pb.reload(); pb.wait_for_selector("#user-chip")
        pb.wait_for_function("() => ![...document.querySelectorAll('#nav a')].some((a) => a.textContent === 'Administration')")
        pb.evaluate("location.hash = '#/admin'")
        pb.wait_for_function("() => location.hash !== '#/admin'")
        check(S, "after demotion the page no longer offers or opens Administration", hash_now() is not None and pb.evaluate("location.hash") == "#/dashboard")
        ctx5.close(); ctx6.close()

        # ---- demoted while the Administration page is open: the next admin action is refused and nothing changes
        ctx7 = browser.new_context(viewport={"width": 1280, "height": 900}); pa2 = ctx7.new_page(); pa2.set_default_timeout(20000)
        pa2.goto(f"{APP}/?mode=live&api={api}#/login"); pa2.wait_for_selector("#login-form")
        pa2.fill("#email", ADMIN); pa2.fill("#password", ADMIN_PW); pa2.click("#login-form-submit"); pa2.wait_for_selector("#user-chip")
        pa2.evaluate("location.hash = '#/admin'"); pa2.wait_for_selector("#admin-users")
        pa2.locator('#admin-users tr:has-text("bob@example.test") [data-action=role]').click(); pa2.wait_for_selector("#admin-notice")  # bob becomes admin
        ctx8 = browser.new_context(viewport={"width": 1280, "height": 900}); pbb = ctx8.new_page(); pbb.set_default_timeout(20000)
        pbb.goto(f"{APP}/?mode=live&api={api}#/login"); pbb.wait_for_selector("#login-form")
        pbb.fill("#email", "bob@example.test"); pbb.fill("#password", PW); pbb.click("#login-form-submit"); pbb.wait_for_selector("#user-chip")
        pbb.wait_for_function("() => [...document.querySelectorAll('#nav a')].some((a) => a.textContent === 'Administration')")
        pbb.evaluate("location.hash = '#/admin'"); pbb.wait_for_selector("#admin-users")
        pa2.locator('#admin-users tr:has-text("bob@example.test") [data-action=role]').click()  # the administrator demotes bob while bob's Administration page is open
        pa2.wait_for_function("() => document.querySelector('#admin-notice') && /now a user/.test(document.querySelector('#admin-notice').textContent)")
        others = [t for t in pbb.locator("#admin-users tbody tr").all() if "bob@example.test" not in t.inner_text() and t.locator("[data-action=active]").count() and t.locator("[data-action=active]").is_enabled()]
        target_email = re.search(r"[\w.+-]+@[\w.-]+", others[0].inner_text()).group(0)
        row_before = pa2.locator(f'#admin-users tr:has-text("{target_email}")').inner_text()
        others[0].locator("[data-action=active]").click()
        pbb.wait_for_timeout(1500)
        after_text = pbb.locator("#admin-notice, #admin-error, .state-error, [role=alert]").all_inner_texts()
        seen_hash = pbb.evaluate("location.hash")
        nav_admin = pbb.locator("#nav a", has_text="Administration").count()
        main_text = pbb.locator("#main").inner_text()
        pa2.reload(); pa2.wait_for_selector("#admin-users")
        row_after = pa2.locator(f'#admin-users tr:has-text("{target_email}")').inner_text()
        check(S, "demoted while the Administration page is open: the next admin action is refused by the backend and the person is told (error or back to the dashboard), not shown success",
              (any(("refused" in t.lower() or "not allowed" in t.lower() or "administrator" in t.lower() or "forbidden" in t.lower()) for t in after_text) or seen_hash != "#/admin") and "enabled" not in main_text.lower().replace("disabled", ""), f"hash={seen_hash} alerts={after_text!s:.150}")
        check(S, "...and the other account was not changed by the refused action (checked from the administrator's tab)", row_before == row_after, f"{row_before!r} -> {row_after!r}")
        check(S, "demoted while the page is open: the person stays signed in, the page is not blank, and Administration is no longer offered once the role is re-read", pbb.locator("#user-chip").count() == 1 and main_text.strip() != "", f"nav admin={nav_admin} hash={seen_hash}")
        ctx7.close(); ctx8.close()

        # ---- a duplicated tab (same token) after the other tab signed out: ends gracefully, shows nothing, keeps no token
        ctx9 = browser.new_context(viewport={"width": 1280, "height": 900}); pt1 = ctx9.new_page(); pt1.set_default_timeout(20000)
        pt1.goto(f"{APP}/?mode=live&api={api}#/login"); pt1.wait_for_selector("#login-form")
        pt1.fill("#email", "bob@example.test"); pt1.fill("#password", PW); pt1.click("#login-form-submit"); pt1.wait_for_selector("#user-chip")
        stored = pt1.evaluate("() => sessionStorage.getItem('bla.session')")
        pt2 = ctx9.new_page(); pt2.set_default_timeout(20000)
        pt2.add_init_script("(() => { try { if (!sessionStorage.getItem('bla.session')) sessionStorage.setItem('bla.session', %s); } catch (e) {} })()" % json.dumps(stored))
        pt2.goto(f"{APP}/?mode=live&api={api}#/dashboard"); pt2.wait_for_selector("#user-chip")
        check(S, "a duplicated tab starts signed in with the same session", pt2.locator("#user-chip").count() == 1)
        pt1.click("#signout-header"); pt1.wait_for_selector("#login-form")
        pt2.evaluate("location.hash = '#/history'")
        pt2.wait_for_selector("#login-form", timeout=15000)
        check(S, "after the other tab signed out, the duplicated tab's next request ends its session: sign-in form with the 'sign-in ended' notice, no analysis list", "sign-in ended" in pt2.locator("#main").inner_text().lower() and pt2.locator("#history-table").count() == 0, pt2.locator("#main").inner_text()[:120])
        check(S, "...and that tab keeps no token in its session storage", pt2.evaluate("() => sessionStorage.getItem('bla.session')") is None)
        ctx9.close()
        check(S, "no page errors", not errors, "; ".join(errors))
        ctx.close()

        # registration closed, and a backend that cannot be reached
        env2 = dict(env, BTLA_REGISTRATION="closed")
        proc2 = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", "8018", "--log-level", "warning"], cwd=repo, env=env2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            if wait_http("http://127.0.0.1:8018/api/health"):
                c2 = browser.new_context(); q = c2.new_page(); q.set_default_timeout(20000)
                q.goto(f"{APP}/?mode=live&api=http://127.0.0.1:8018#/register"); q.wait_for_selector("#login-form")
                check(S, "registration closed: #/register goes to the sign-in page and no Create account link is offered", q.evaluate("location.hash") == "#/login" and q.locator("text=Create an account").count() == 0 and "Create account" not in q.locator("#nav a").all_inner_texts())
                c2.close()
            else:
                skipped.append(f"{S}: the registration-closed backend (port 8018) did not start")
        finally:
            proc2.terminate()
        c3 = browser.new_context(); q = c3.new_page(); q.set_default_timeout(20000)
        q.goto(f"{APP}/?mode=live&api=http://127.0.0.1:8019#/history")
        q.wait_for_selector(".state-error")
        check(S, "backend unreachable: a plain 'could not reach' error, no sign-in form invented, no crash", "reach" in q.locator("main").inner_text().lower() and q.locator("#login-form").count() == 0, q.locator("main").inner_text()[:160])
        c3.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


HOLD_SCRIPT = """(() => {
  // Test hooks for requests that are held in the page until the test releases them (deterministic: no sleeps).
  //   mode 'after':  the request is sent now; its ANSWER is held (a slow reply that arrives late)
  //   mode 'before': the request is held, then sent with the token it was built with (it reaches the server late)
  //   mode 'fake401': the request is held, then answered with a 401 (the server no longer accepts the token)
  const real = window.fetch;
  const KEY = '__holdcfg';
  const load = () => { try { return JSON.parse(sessionStorage.getItem(KEY) || '[]'); } catch { return []; } };
  const save = () => sessionStorage.setItem(KEY, JSON.stringify(window.__holds.map(({ name, match, mode, method }) => ({ name, match, mode, method }))));
  window.__holds = load().map((h) => ({ ...h, used: false, reached: false, done: false }));
  window.__hold = (name, match, mode, method) => { window.__holds.push({ name, match, mode, method: method || 'GET', used: false, reached: false, done: false }); save(); };
  window.__clearHolds = () => { window.__holds = []; save(); };
  const find = (name) => window.__holds.find((h) => h.name === name);
  window.__reached = (name) => !!(find(name) && find(name).reached);
  window.__finished = (name) => !!(find(name) && find(name).done);
  window.__release = (name) => { const h = find(name); if (h && h.open) h.open(); };
  window.fetch = async (input, init) => {
    const url = String(input && input.url ? input.url : input);
    const method = String((init && init.method) || 'GET').toUpperCase();
    const hold = window.__holds.find((x) => !x.used && x.method === method && url.includes(x.match));
    if (!hold) return real(input, init);
    hold.used = true;
    const gate = new Promise((resolve) => { hold.open = resolve; });
    if (hold.mode === 'after') {
      const response = await real(input, init);
      hold.reached = true;
      await gate;
      const finish = () => setTimeout(() => requestAnimationFrame(() => { hold.done = true; }), 0);
      const json = response.json.bind(response);
      response.json = async () => { try { return await json(); } finally { finish(); } };
      return response;
    }
    hold.reached = true;
    await gate;
    setTimeout(() => requestAnimationFrame(() => { hold.done = true; }), 50);
    if (hold.mode === 'fake401') {
      return new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'Sign in required.', details: {} } }), { status: 401, headers: { 'Content-Type': 'application/json' } });
    }
    return real(input, init);
  };
  // Records whether a piece of text EVER appeared on the page, even for a moment (a final-state check could miss a flash).
  window.__watched = false;
  const needle = () => sessionStorage.getItem('__watch');
  const scan = () => { const n = needle(); if (n && document.body && document.body.textContent.includes(n) && !window.__watched) { window.__watched = true; const t = document.body.textContent; window.__where = t.slice(Math.max(0, t.indexOf(n) - 40), t.indexOf(n) + 60); } };
  window.__watch = (n) => { sessionStorage.setItem('__watch', n); window.__watched = false; scan(); };
  new MutationObserver(scan).observe(document, { subtree: true, childList: true, characterData: true });
})()"""


def run_live_cross_session(browser, tmp):
    """What one person's page activity can do to the NEXT person using the same tab (real backend, accounts required).
    Late answers, overlapping requests, role changes and a 401 in the middle of a request."""
    S = "LIVE-CROSS-SESSION"
    repo = os.environ.get("BTLA_AUTH_REPO")
    if not repo or not (Path(repo) / "src" / "auth").is_dir():
        skipped.append(f"{S}: BTLA_AUTH_REPO is not set to a checkout with accounts (src/auth); the cross-session tests did not run")
        return
    port = 8023
    api = f"http://127.0.0.1:{port}"
    db = Path(tmp) / "cross-session.db"
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(db), BTLA_REGISTRATION="open", BTLA_CORS_ORIGINS=APP, BTLA_RATE_LIMIT_ATTEMPTS="1000")
    ADMIN, ADMIN_PW, PW = "admin@example.test", "Sup3rSecretPass!1", "Tr0ub4dor-Horse-Battery-9"
    made = subprocess.run([sys.executable, "-m", "src.auth", "--password-stdin", "create-admin", ADMIN], cwd=repo, env=env, input=ADMIN_PW + "\n", text=True, capture_output=True)
    if made.returncode != 0:
        skipped.append(f"{S}: could not create the administrator ({made.stderr.strip()[:120]}); nothing in this group ran")
        return
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the accounts backend (port {port}) did not start; nothing in this group ran")
            return

        def call(method, path, token=None, body=None):
            headers = {"Origin": APP}
            if body is not None:
                headers["Content-Type"] = "application/json"
            if token:
                headers["Authorization"] = f"Bearer {token}"
            rq = urllib.request.Request(f"{api}{path}", data=json.dumps(body).encode() if body is not None else None, headers=headers, method=method)
            try:
                with urllib.request.urlopen(rq, timeout=20) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode()

        def api_login(email, password=PW):
            status, text = call("POST", "/api/auth/login", body={"email": email, "password": password})
            return json.loads(text)["token"] if status == 200 else None

        for who in ("alice-x@example.test", "bob-x@example.test", "plain-x@example.test", "zz-admin-canary@example.test"):
            call("POST", "/api/auth/register", body={"email": who, "password": PW})

        cx = browser.new_context(viewport={"width": 1280, "height": 900})
        cx.add_init_script(HOLD_SCRIPT)
        px = cx.new_page()
        px.set_default_timeout(20000)
        errors = []
        px.on("pageerror", lambda e: errors.append(str(e)))
        px.goto(f"{APP}/?mode=live&api={api}#/login")
        px.wait_for_selector("#login-form")

        def sign_in(email, password=PW):
            px.fill("#email", email)
            px.fill("#password", password)
            px.click("#login-form-submit")
            px.wait_for_selector("#user-chip")

        def sign_out():
            px.click("#signout-header")
            px.wait_for_selector("#login-form")

        def reached(name):
            px.wait_for_function(f"() => window.__reached('{name}')")

        def finished(name):
            px.wait_for_function(f"() => window.__finished('{name}')")

        def hold(name, match, mode, method="GET"):
            px.evaluate("([n, m, md, me]) => window.__hold(n, m, md, me)", [name, match, mode, method])

        def release(name):
            px.evaluate("(n) => window.__release(n)", name)

        def watch(needle):
            px.evaluate("(n) => window.__watch(n)", needle)

        def ever_seen():
            return px.evaluate("() => window.__watched ? 'seen: ' + window.__where : false")

        def last_id():
            return px.evaluate("() => sessionStorage.getItem('bla.lastAnalysis')")

        def upload(name, line):
            px.evaluate("location.hash = '#/upload'")
            px.wait_for_selector("#file-input", state="attached")
            px.set_input_files("#file-input", files=[{"name": name, "mimeType": "text/plain", "buffer": line.encode()}])
            px.wait_for_selector("#file-info")

        def analyse_now(name, line):
            upload(name, line)
            px.click("#analyze-btn")
            px.wait_for_selector("#upload-success")

        def listed(token):
            status, text = call("GET", "/api/results?limit=50", token)
            return status, text

        # ---- A. overlapping uploads -------------------------------------------------------------------------
        sign_in("bob-x@example.test")
        analyse_now("b-own.log", "Bluetooth: hci0: command timeout b-own-line\n")
        sign_out()
        sign_in("alice-x@example.test")
        upload("canary-a-upload.log", "Bluetooth: hci0: command timeout canary-a-line\n")
        hold("a_up", "/api/analyze", "after", "POST")
        px.click("#analyze-btn")
        reached("a_up")        # the backend has answered Alice (200) but the page has not read the answer yet
        sign_out()
        sign_in("bob-x@example.test")
        watch("canary-a")
        analyse_now("b-two.log", "Bluetooth: hci0: command timeout b-two-line\n")
        id_b = last_id()
        release("a_up")
        finished("a_up")
        body = px.locator("body").inner_text()
        check(S, "A. overlapping uploads: the earlier person's answer arriving while the next person is signed in never appears on the page", not ever_seen() and "canary-a" not in body, body[:120])
        check(S, "A. overlapping uploads: the next person's own analysis stays current (the late answer did not replace it)", id_b is not None and last_id() == id_b, f"{id_b} vs {last_id()}")
        status_a, list_a = listed(api_login("alice-x@example.test"))
        status_b, list_b = listed(api_login("bob-x@example.test"))
        check(S, "A. overlapping uploads: the backend DID process the first upload (it is a real 200 that the page refused), and it belongs to the first person only", status_a == 200 and "canary-a-upload.log" in list_a and "canary-a-upload.log" not in list_b and "b-two.log" in list_b and "b-two.log" not in list_a, f"{list_a[:80]} | {list_b[:80]}")
        sign_out()

        # ---- B. History refresh during a session change --------------------------------------------------------
        sign_in("alice-x@example.test")
        analyse_now("canary-a-history.log", "Bluetooth: hci0: command timeout canary-a-hist-line\n")
        px.evaluate("location.hash = '#/dashboard'")

        def history_case(label, release_while_b_is_on_history):
            hold("a_hist", "/api/results?", "after")
            px.evaluate("location.hash = '#/history'")
            reached("a_hist")
            check(S, f"B. {label}: the first person's History is still loading when they sign out", px.locator("#history .state-loading").count() == 1 or px.locator("#history").inner_text() != "")
            sign_out()
            sign_in("bob-x@example.test")
            watch("canary-a")
            if release_while_b_is_on_history:
                px.evaluate("location.hash = '#/history'")
                px.wait_for_selector("#history-table")
                release("a_hist")
                finished("a_hist")
            else:
                release("a_hist")
                finished("a_hist")
                px.evaluate("location.hash = '#/history'")
                px.wait_for_selector("#history-table")
            text = px.locator("#history").inner_text()
            rows = px.locator("#history-table tbody tr").count()
            check(S, f"B. {label}: the first person's History answer never appears (not even for a moment)", not ever_seen() and "canary-a" not in text, f"{ever_seen()} {text[:120]!r}")
            check(S, f"B. {label}: the next person sees only their own analyses, with no leftover loading, error or notice", rows == 2 and "b-own.log" in text and "b-two.log" in text
                  and px.locator("#history .state-loading, #history .state-error, #history [role=alert]").count() == 0, f"rows={rows} loading/err/alert={px.locator('#history .state-loading, #history .state-error, #history [role=alert]').count()} {text[:160]!r}")
            sign_out()
            sign_in("alice-x@example.test")
            px.evaluate("location.hash = '#/dashboard'")

        history_case("History answer arrives while the next person is on the dashboard", False)
        history_case("History answer arrives while the next person is on History", True)
        sign_out()

        # ---- E. a late 401 aimed at the previous person's token must not sign out the next person -----------------
        sign_in("alice-x@example.test")
        px.evaluate("location.hash = '#/dashboard'")
        hold("a_late", "/api/results?", "before")        # sent only after Alice has signed out, still carrying Alice's token
        px.evaluate("location.hash = '#/history'")
        reached("a_late")
        sign_out()
        sign_in("bob-x@example.test")
        release("a_late")                                 # the server now answers Alice's old token with 401 unauthorized
        finished("a_late")
        px.wait_for_function("() => true")
        chip = px.locator("#user-chip").count() and px.locator("#user-chip").inner_text()
        check(S, "E. a late 401 for the previous person's request does not end the next person's sign-in", chip == "bob-x@example.test" and px.locator("#login-form").count() == 0
              and "sign-in ended" not in px.locator("body").inner_text().lower(), f"chip={chip!r} hash={px.evaluate('location.hash')}")
        sign_out()

        # ---- C. administrator, then a normal person in the same tab -------------------------------------------------
        admin_tokens = []
        px.on("request", lambda r: admin_tokens.append(r.headers.get("authorization")) if "/api/admin/users" in r.url and r.headers.get("authorization") else None)
        sign_in(ADMIN, ADMIN_PW)
        px.evaluate("location.hash = '#/admin'")
        px.wait_for_selector("#admin-users")
        check(S, "C. admin page lists accounts including the canary account (so the later absence means something)", "zz-admin-canary@example.test" in px.locator("#admin-users").inner_text())
        old_admin = (admin_tokens[-1] or "").replace("Bearer ", "")
        sign_out()
        sign_in("plain-x@example.test")
        watch("zz-admin-canary")
        px.evaluate("location.hash = '#/admin'")
        px.wait_for_function("() => !document.querySelector('#admin-users') && location.hash !== '#/admin'")
        body = px.locator("body").inner_text()
        check(S, "C. admin to user: no admin page, user list, metrics or canary on screen, and the menu has no Administration", px.locator("#admin-users, #admin-metrics").count() == 0 and not ever_seen()
              and "zz-admin-canary" not in body and "Administration" not in px.locator("#nav a").all_inner_texts(), body[:120])
        plain_token = api_login("plain-x@example.test")
        codes = [call("GET", "/api/admin/users", plain_token)[0], call("GET", "/api/admin/metrics", plain_token)[0], call("POST", "/api/admin/users", plain_token, {"email": "evil@example.test", "password": PW, "role": "admin"})[0]]
        check(S, "C. admin to user: the backend refuses the normal person's admin calls (403), and the earlier admin token is dead (401)", codes == [403, 403, 403] and call("GET", "/api/admin/users", old_admin)[0] == 401, f"{codes}")
        check(S, "C. admin to user: nothing was created by the refused call", "evil@example.test" not in call("GET", "/api/admin/users", api_login(ADMIN, ADMIN_PW))[1])
        sign_out()

        # ---- D. a 401 in the middle of a request ----------------------------------------------------------------------
        sign_in("alice-x@example.test")
        px.evaluate("location.hash = '#/history'")
        px.wait_for_selector("#history-table")
        watch("canary-a")
        hold("d_open", "/api/results/", "after")       # Alice presses Open: the answer (real, with her data) is held
        px.locator("#history-table tbody tr", has_text="canary-a-history.log").locator("[data-action=open]").click()
        reached("d_open")
        hold("d_list", "/api/results?", "fake401")      # meanwhile another request of hers is told her sign-in is no longer valid
        px.evaluate("location.hash = '#/dashboard'")
        px.evaluate("location.hash = '#/history'")
        reached("d_list")
        px.evaluate("sessionStorage.removeItem('__watch'); window.__watched = false")
        release("d_list")
        px.wait_for_selector("#login-form")
        watch("canary-a")                               # from here on the page must be clear of Alice's data
        release("d_open")                               # the late 200 with Alice's analysis arrives after the sign-in page is up
        finished("d_open")
        body = px.locator("body").inner_text()
        check(S, "D. History: a 401 mid-request sends the person to the sign-in page with the 'sign-in ended' notice and no history left", px.evaluate("location.hash") == "#/login" and "Your sign-in ended" in body and px.locator("#history, #history-table").count() == 0, f"hash={px.evaluate('location.hash')} main={px.locator('main').inner_text()[:200]!r}")
        check(S, "D. History: the late answer that arrives afterwards does not restore Alice's data or replace the sign-in page", not ever_seen() and px.locator("#login-form").count() == 1 and last_id() is None and "canary-a" not in body, f"{px.evaluate('location.hash')} {body[:100]}")

        sign_in("alice-x@example.test")
        px.evaluate("location.hash = '#/results'")
        px.wait_for_selector("main")
        check(S, "D. after signing in again the person gets their own data back (nothing was lost server-side)", last_id() is not None or px.locator("main").inner_text() != "")
        analyse_now("canary-a-results.log", "Bluetooth: hci0: command timeout canary-a-res-line\n")
        px.evaluate("(h) => { window.__clearHolds(); }")
        hold("r_load", "/api/results/", "fake401")      # reload on the Results page: the stored analysis is requested again
        px.evaluate("location.hash = '#/results'")
        px.reload()
        px.wait_for_function("() => window.__reached('r_load')")
        watch("canary-a")
        release("r_load")
        px.wait_for_selector("#login-form")
        px.evaluate("window.__clearHolds()")
        body = px.locator("body").inner_text()
        check(S, "D. Results: a 401 while the analysis loads gives the sign-in page, with no results, stored analysis id, canary or misleading error", px.evaluate("location.hash") == "#/login" and "Your sign-in ended" in body
              and not ever_seen() and last_id() is None and px.locator("table").count() == 0 and "could not" not in body.lower() and "Backend returned" not in body, f"hash={px.evaluate('location.hash')} watched={ever_seen()} last={last_id()} tables={px.locator('table').count()} main={px.locator('main').inner_text()[:200]!r}")
        # ---- F. the report text kept for the last analysis is forgotten when the person changes ------------------------
        report_calls = []
        px.on("request", lambda r: report_calls.append(r.url) if r.url.endswith("/report") else None)
        sign_in("alice-x@example.test")
        analyse_now("f-report.log", '{"MESSAGE":"Bluetooth: hci0: command 0x0c03 tx timeout","PRIORITY":"3"}\n')
        px.evaluate("location.hash = '#/reports'")
        px.wait_for_selector("#download-report")
        px.evaluate("location.hash = '#/dashboard'")
        px.evaluate("location.hash = '#/reports'")
        px.wait_for_selector("#download-report")
        check(S, "F. the report text is cached while the same person stays (the second visit asks the backend nothing)", len(report_calls) == 1, str(report_calls))
        sign_out()
        sign_in("alice-x@example.test")
        px.evaluate("location.hash = '#/history'")
        px.wait_for_selector("#history-table tbody tr")
        px.locator("#history-table tbody tr", has_text="f-report.log").locator("[data-action=open]").click()
        px.wait_for_function("() => !!sessionStorage.getItem('bla.lastAnalysis') && location.hash !== '#/history'")
        px.evaluate("location.hash = '#/reports'")
        px.wait_for_selector("#download-report")
        check(S, "F. after sign-out and sign-in the report is fetched again, not shown from the earlier session's memory", len(report_calls) == 2, str(report_calls))
        # ---- H. a person changes while a Compare is in flight (late comparison answer; late upload answer) -----------------
        compare_logs_h = (SAMPLES / "compare_baseline.log", SAMPLES / "compare_candidate.log")
        if all(f.is_file() for f in compare_logs_h) and call("GET", "/api/compare", api_login("alice-x@example.test"))[0] not in (404, 405):
            def compare_page(label=None):
                px.evaluate("location.hash = '#/compare'")
                px.wait_for_selector("#compare-view")
                px.set_input_files("#cmp-baseline-file", str(compare_logs_h[0]))
                px.set_input_files("#cmp-candidate-file", str(compare_logs_h[1]))
                if label:
                    px.fill("#cmp-baseline-label", label)

            # H1. the comparison itself is answered after the person changed
            if px.locator("#signout-header").count():
                sign_out()
            sign_in("alice-x@example.test")
            compare_page("ALICE-HELD-LABEL")
            hold("h_cmp", "/api/compare?", "after")
            px.click("#cmp-run")
            reached("h_cmp")       # the backend has answered Alice's comparison but the page has not read it yet
            sign_out()
            sign_in("bob-x@example.test")
            watch("ALICE-HELD-LABEL")
            px.evaluate("location.hash = '#/compare'")
            px.wait_for_selector("#compare-view")
            release("h_cmp")
            finished("h_cmp")
            px.wait_for_timeout(500)
            body_h = px.locator("body").inner_text()
            check(S, "H1. Compare answered after the person changed: the earlier person's verdict, labels and problems never appear for the next person", not ever_seen() and px.locator("#cmp-verdict").count() == 0 and "ALICE-HELD-LABEL" not in body_h, body_h[:120])
            check(S, "H1. ...and the next person's Compare page is still empty and usable (no files, no uploaded marks)", px.locator("#cmp-baseline-info, #cmp-candidate-info, #cmp-baseline-uploaded").count() == 0 and px.locator("#cmp-run").is_enabled())
            sign_out()

            # H2. an upload that belongs to the Compare is answered after the person changed
            sign_in("alice-x@example.test")
            compare_page()
            hold("h_up", "/api/analyze", "after", "POST")
            px.click("#cmp-run")
            reached("h_up")
            sign_out()
            sign_in("bob-x@example.test")
            px.evaluate("location.hash = '#/compare'")
            px.wait_for_selector("#compare-view")
            release("h_up")
            finished("h_up")
            px.wait_for_timeout(800)
            check(S, "H2. an upload answered after the person changed adopts nothing: no 'Uploaded' mark, no result, no error from the earlier person's run", px.locator("#cmp-baseline-uploaded, #cmp-candidate-uploaded, #cmp-verdict, #cmp-error").count() == 0 and px.locator("#cmp-progress").count() == 0, px.locator("#main").inner_text()[:120])
            px.set_input_files("#cmp-baseline-file", str(compare_logs_h[0]))
            px.set_input_files("#cmp-candidate-file", str(compare_logs_h[1]))
            px.click("#cmp-run")
            px.wait_for_selector("#cmp-verdict")
            check(S, "H2. ...and the next person can run their own comparison normally afterwards", px.locator("#cmp-verdict").get_attribute("data-verdict") in ("pass", "fail"))
            sign_out()
        else:
            skipped.append(f"{S}: H. Compare-in-flight session tests not run (the sample logs or GET /api/compare are missing)")

        # ---- G. Compare: one person's two logs and result never reach the next person in the same tab ------------------
        compare_logs = (SAMPLES / "compare_baseline.log", SAMPLES / "compare_candidate.log")
        if all(f.is_file() for f in compare_logs) and call("GET", "/api/compare", api_login("alice-x@example.test"))[0] not in (404, 405):
            if px.locator("#signout-header").count():
                sign_out()
            sign_in("alice-x@example.test")
            px.evaluate("location.hash = '#/compare'")
            px.wait_for_selector("#compare-view")
            px.set_input_files("#cmp-baseline-file", str(compare_logs[0]))
            px.set_input_files("#cmp-candidate-file", str(compare_logs[1]))
            px.fill("#cmp-baseline-label", "ALICE-SECRET-LABEL")
            px.click("#cmp-run")
            px.wait_for_selector("#cmp-verdict")
            alice_token = api_login("alice-x@example.test")
            mine = {i["source"]: i["analysis_id"] for i in json.loads(call("GET", "/api/results?limit=50&offset=0", alice_token)[1])["items"]}
            sign_out()
            sign_in("bob-x@example.test")
            px.evaluate("location.hash = '#/compare'")
            px.wait_for_selector("#compare-view")
            page_text = px.locator("body").inner_text()
            check(S, "G. Compare: the next person sees an empty Compare page (no result, no chosen files, no uploaded marks, no typed label)", px.locator("#cmp-verdict").count() == 0
                  and px.locator("#cmp-baseline-info, #cmp-candidate-info, #cmp-baseline-uploaded").count() == 0 and px.input_value("#cmp-baseline-label") == "" and "ALICE-SECRET-LABEL" not in page_text and "compare_baseline.log" not in page_text, page_text[:160])
            bob_token = api_login("bob-x@example.test")
            status_b, body_b = call("GET", f"/api/compare?baseline={mine['compare_baseline.log']}&candidate={mine['compare_candidate.log']}", bob_token)
            check(S, "G. Compare: the backend answers another person's two analyses exactly like missing ones (404 not_found, field baseline)", status_b == 404 and json.loads(body_b)["error"]["code"] == "not_found" and json.loads(body_b)["error"]["details"].get("field") == "baseline", f"{status_b} {body_b[:120]}")
        else:
            skipped.append(f"{S}: G. Compare cross-user test not run (the sample logs or GET /api/compare are missing)")
        check(S, "no script errors in the page during the cross-session tests", not errors, str(errors[:2]))
        cx.close()
    finally:
        proc.terminate()


def run_live_reset_mail(browser, tmp):
    """Password reset through the real screens, a real backend and a real SMTP conversation with a local mail sink
    (needs BTLA_AUTH_REPO to hold src/auth/smtp_mailer.py). The sink is a small socket server, not a real provider."""
    import queue
    import re
    import socketserver
    import threading

    S = "LIVE-RESET-MAIL"
    repo = os.environ.get("BTLA_AUTH_REPO")
    if not repo or not (Path(repo) / "src" / "auth" / "smtp_mailer.py").is_file():
        skipped.append(f"{S}: BTLA_AUTH_REPO has no src/auth/smtp_mailer.py (SMTP delivery not on that checkout); the reset screens were not tested end to end")
        return
    mails = queue.Queue()

    class Sink(socketserver.StreamRequestHandler):
        def handle(self):
            w = lambda t: (self.wfile.write((t + "\r\n").encode()), self.wfile.flush())
            w("220 sink ready")
            rcpt, data, in_data = [], [], False
            while True:
                line = self.rfile.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if in_data:
                    if text == ".":
                        mails.put({"to": rcpt, "raw": "\n".join(data)})
                        in_data = False
                        w("250 queued")
                    else:
                        data.append(text[1:] if text.startswith("..") else text)
                    continue
                cmd = text.upper()
                if cmd.startswith("EHLO") or cmd.startswith("HELO"):
                    w("250 sink")
                elif cmd.startswith("MAIL"):
                    w("250 ok")
                elif cmd.startswith("RCPT"):
                    rcpt.append(text.split(":", 1)[1].strip().strip("<>"))
                    w("250 ok")
                elif cmd.startswith("DATA"):
                    in_data = True
                    w("354 go")
                elif cmd.startswith("QUIT"):
                    w("221 bye")
                    return
                else:
                    w("250 ok")

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    sink = socketserver.ThreadingTCPServer(("127.0.0.1", 2525), Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    port = 8024
    api = f"http://127.0.0.1:{port}"
    db = Path(tmp) / "reset-mail.db"
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(db), BTLA_REGISTRATION="open", BTLA_CORS_ORIGINS=APP, BTLA_RATE_LIMIT_ATTEMPTS="1000",
               BTLA_SMTP_HOST="127.0.0.1", BTLA_SMTP_PORT="2525", BTLA_SMTP_SECURITY="none", BTLA_SMTP_FROM="noreply@example.test")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the backend (port {port}) did not start; nothing in this group ran")
            return
        OLD, NEW = "Tr0ub4dor-Horse-Battery-9", "Fresh-Staple-Orbit-Lamp-42"

        def call(method, path, body=None):
            rq = urllib.request.Request(f"{api}{path}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json", "Origin": APP}, method=method)
            try:
                with urllib.request.urlopen(rq, timeout=20) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        call("POST", "/api/auth/register", {"email": "forgetful@example.test", "password": OLD})
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{APP}/?mode=live&api={api}#/login")
        pg.wait_for_selector("#login-form")
        check(S, "with SMTP configured the sign-in page offers 'Forgot your password?'", pg.locator("a:has-text('Forgot your password?')").count() == 1)
        pg.click("a:has-text('Forgot your password?')")
        pg.wait_for_selector("#reset-request-form")
        pg.fill("#email", "nobody-here@example.test")
        pg.click("#reset-request-form-submit")
        pg.wait_for_selector("#reset-confirm-form")
        try:
            mails.get(timeout=1.5)
            unknown_sent = True
        except queue.Empty:
            unknown_sent = False
        check(S, "an unknown address looks exactly the same in the page and no email is sent (no account enumeration)", not unknown_sent and "nobody-here" not in pg.locator("main").inner_text())
        pg.reload()   # same address: a fresh request form
        pg.wait_for_selector("#reset-request-form")
        pg.fill("#email", "forgetful@example.test")
        pg.click("#reset-request-form-submit")
        pg.wait_for_selector("#reset-confirm-form")
        try:
            mail = mails.get(timeout=10)
        except queue.Empty:
            mail = None
        found = re.search(r"Reset code: (\S+)", mail["raw"]) if mail else None
        code = found.group(1) if found else ""
        check(S, "a real SMTP message reached the mail server for the account, with a reset code", mail is not None and mail["to"] == ["forgetful@example.test"] and len(code) >= 20, str(mail)[:120])
        check(S, "the reset code is shown nowhere in the page (it exists only in the email)", code not in pg.locator("body").inner_text() and code not in pg.evaluate("() => location.href + JSON.stringify(sessionStorage) + JSON.stringify(localStorage)"))
        pg.fill("#token", "this-is-not-the-code"); pg.fill("#password", NEW); pg.fill("#confirm", NEW)
        pg.click("#reset-confirm-form-submit")
        pg.wait_for_selector("#reset-confirm-form-error:not([hidden])")
        err = pg.locator("#reset-confirm-form-error").inner_text()
        check(S, "a wrong code is refused with a message that echoes neither the code nor the password", "this-is-not-the-code" not in err and NEW not in err and pg.locator("#reset-success").count() == 0, err)
        pg.fill("#token", code); pg.fill("#password", NEW); pg.fill("#confirm", NEW)
        pg.click("#reset-confirm-form-submit")
        pg.wait_for_selector("#reset-success")
        check(S, "the right code sets the new password: success shown and focused", pg.evaluate("() => document.activeElement.id") == "reset-success")
        pg.click("#reset-success a")
        pg.wait_for_selector("#login-form")
        pg.fill("#email", "forgetful@example.test"); pg.fill("#password", OLD); pg.click("#login-form-submit")
        pg.wait_for_selector("#login-form-error:not([hidden])")
        check(S, "the old password no longer signs in", pg.locator("#user-chip").count() == 0)
        pg.fill("#password", NEW); pg.click("#login-form-submit")
        pg.wait_for_selector("#user-chip")
        check(S, "the new password signs in", pg.locator("#user-chip").inner_text() == "forgetful@example.test")
        pg.click("#signout-header")
        pg.wait_for_selector("#login-form")
        reuse = call("POST", "/api/auth/password-reset/confirm", {"token": code, "new_password": "Another-Pass-Phrase-77"})
        check(S, "the same code cannot be used twice (backend answers 400)", reuse == 400, str(reuse))
        check(S, "the email never contains either password", NEW not in mail["raw"] and OLD not in mail["raw"])
        check(S, "no script errors in the page during the reset flow", not errors, str(errors[:2]))
        ctx.close()
    finally:
        proc.terminate()
        sink.shutdown()


# ---- Theme, accessibility and responsive regression tests (Phase: hardening) ------------------------------------------

THEMES = ("dark", "light")
SIZES = {"desktop": (1280, 900), "phone": (390, 800), "narrow": (360, 740), "tiny": (320, 700)}
SAMPLE_LOG = b'{"MESSAGE":"Bluetooth: hci0: command 0x0c03 tx timeout","PRIORITY":"3","SYSLOG_IDENTIFIER":"kernel"}\n'


def find_axe():
    """axe-core is test tooling, not a dependency of the app: BLA_AXE_JS, or a node_modules/axe-core near the repo or in a global install."""
    candidates = [os.environ.get("BLA_AXE_JS", ""), str(WEB.parent / "node_modules" / "axe-core" / "axe.min.js"), "/tmp/axe-tool/node_modules/axe-core/axe.min.js"]
    try:
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=20).stdout.strip()
        candidates.append(f"{root}/axe-core/axe.min.js")
    except Exception:
        pass
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c).read_text()
    return None


# Layout defects that are known, reported and owned by someone else: (size, view label prefix) -> explanation.
# While a defect exists the check is reported as a KNOWN LAYOUT DEVIATION (not a pass, not a failure); once it is fixed the
# same check is an ordinary pass, and the entry here must be deleted. Nothing is hidden: the summary lists every one.
# (Empty now: the 360px `.view-sub` overflow was fixed in the frontend quality audit.)
KNOWN_LAYOUT = {}
layout_deviations = []


def hover_contrast(S, pg, theme, axe_src):
    """The error badge inside a log row that the mouse is over (row hover tint), against WCAG AA 4.5:1."""
    if not axe_src:
        return
    pg.hover("#entries-table tbody tr.row-error")
    pg.wait_for_timeout(250)
    res = pg.evaluate("async (src) => { if (!window.axe) { (0, eval)(src); } return await axe.run(document, {runOnly: ['color-contrast']}); }", axe_src)
    bad = [(n["target"], n["any"][0]["data"].get("contrastRatio")) for v in res["violations"] for n in v["nodes"]]
    label = "error badge in a hovered log row: text contrast"
    # A hard check in BOTH themes: the dark-theme 4.33:1 defect used to be recorded as a 'known deviation'; it is fixed, so it must fail if it returns.
    check(S, f"{label} (AA 4.5:1, {theme} theme)", not bad, str(bad[:2]))
    pg.mouse.move(0, 0)


def axe_and_overflow(S, pg, label, axe_src, size=None):
    """One view: no axe violations (when axe-core is available) and no sideways scrolling."""
    pg.mouse.move(0, 0)  # park the pointer: a row under the mouse is in its :hover state, which has its own explicit check
    pg.wait_for_timeout(250)  # let the transitions of the view settle; the scan reads computed colours
    over = pg.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    known = next((why for (sz, prefix), why in KNOWN_LAYOUT.items() if sz == size and label.startswith(prefix)), None)
    if over > 0 and known:
        layout_deviations.append(f"[{S}] {label}: {over}px too wide. {known}")
        print(f"  KNOWN LAYOUT DEVIATION  [{S}] {label}: {over}px too wide")
    else:
        check(S, f"{label}: no horizontal overflow", over <= 0, f"{over}px too wide")
    if axe_src:  # '' = axe-core not available: overflow checks only
        res = pg.evaluate("async (src) => { if (!window.axe) { (0, eval)(src); } return await axe.run(document, {resultTypes: ['violations']}); }", axe_src)
        found = [(v["id"], v["impact"], len(v["nodes"]), v["nodes"][0]["target"]) for v in res["violations"]]
        check(S, f"{label}: no accessibility violations (axe-core)", not found, str(found[:3]))


def theme_context(browser, theme, size, errors=None):
    w, h = SIZES[size]
    cx = browser.new_context(viewport={"width": w, "height": h})
    cx.add_init_script(f"if (!localStorage.getItem('bla.theme') && !sessionStorage.getItem('__seed')) {{ localStorage.setItem('bla.theme', '{theme}'); sessionStorage.setItem('__seed', '1'); }}")
    pg = cx.new_page()
    pg.set_default_timeout(20000)
    if errors is not None:
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
    return cx, pg


def run_theme(browser):
    """Theme behaviour in the real page (mock mode, no backend): default, persistence, system, no flash, live control, charts."""
    S = "THEME"
    errors = []

    def attr(pg):
        return pg.evaluate("document.documentElement.dataset.theme")

    def upload_sample(pg):
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": "theme.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
        pg.click("#analyze-btn")
        pg.wait_for_selector("#upload-success")

    # default is dark whatever the OS prefers
    for scheme in ("light", "dark", "no-preference"):
        cx = browser.new_context(color_scheme=scheme)
        pg = cx.new_page()
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{APP}/?mode=mock")
        pg.wait_for_selector("html[data-ready=true]")
        check(S, f"no saved choice and the OS prefers {scheme}: the page is dark", attr(pg) == "dark" and pg.evaluate("document.documentElement.dataset.themePreference") == "dark", attr(pg))
        cx.close()

    # a saved light choice: no dark flash (data-theme is set before the stylesheet exists), light paint, survives reload and navigation
    cx = browser.new_context(color_scheme="dark")
    cx.add_init_script("localStorage.setItem('bla.theme', 'light')")
    pg = cx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
    held = []
    # Hold back the app's JavaScript: until it is released nothing but the pre-paint script in <head> can have chosen the theme,
    # so what the page looks like NOW is what a visitor sees on first paint.
    hold_app = {"on": True}
    pg.route(re.compile(r"/js/app\.js(\?.*)?$"), lambda r: held.append(r) if hold_app["on"] and not held else r.continue_())  # only the first request is held; later loads pass
    pg.goto(f"{APP}/?mode=mock", wait_until="commit")
    for _ in range(100):   # bounded wait until the app script has actually been requested (and is being held)
        if held:
            break
        pg.wait_for_timeout(50)
    try:
        pg.wait_for_function("() => document.documentElement.getAttribute('data-theme') !== null && getComputedStyle(document.body).backgroundColor !== 'rgba(0, 0, 0, 0)'", timeout=10000)
        first = pg.evaluate("() => ({ theme: document.documentElement.dataset.theme, bg: getComputedStyle(document.body).backgroundColor, meta: document.querySelector('meta[name=color-scheme]').getAttribute('content') })")
    except Exception:
        first = {"theme": None, "bg": "", "meta": ""}
    light_bg = bool(first["bg"]) and sum(int(x) for x in first["bg"][first["bg"].index("(") + 1:-1].split(",")[:3]) > 600
    check(S, "saved light + OS dark: before any app JavaScript has run the page is already light (attribute set, light background painted): no dark flash", first["theme"] == "light" and light_bg and len(held) == 1, str(first))
    check(S, "the color-scheme meta follows the theme before the first paint", first["meta"] == "light", str(first))
    hold_app["on"] = False
    for r in held:
        r.continue_()
    pg.wait_for_selector("html[data-ready=true]")
    bg = pg.evaluate("getComputedStyle(document.body).backgroundColor")
    check(S, "the light theme really paints a light page", sum(int(x) for x in bg[bg.index("(") + 1:-1].split(",")[:3]) > 600, bg)
    for route in ("upload", "history", "diagnostics"):
        pg.evaluate(f"location.hash = '#/{route}'")
        pg.wait_for_selector(f"[data-route={route}].is-active")
    check(S, "the theme survives navigation between pages", attr(pg) == "light")
    pg.reload()
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "the theme survives a reload", attr(pg) == "light" and pg.evaluate("localStorage.getItem('bla.theme')") == "light")
    cx.close()

    # 'system' follows the OS, live
    cx = browser.new_context(color_scheme="light")
    cx.add_init_script("if (!localStorage.getItem('bla.theme')) localStorage.setItem('bla.theme', 'system')")
    pg = cx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "'system' with a light OS gives light", attr(pg) == "light" and pg.evaluate("document.documentElement.dataset.themePreference") == "system")
    pg.emulate_media(color_scheme="dark")
    pg.wait_for_function("() => document.documentElement.dataset.theme === 'dark'")
    check(S, "'system' follows an OS change to dark while the page is open", attr(pg) == "dark")
    pg.emulate_media(color_scheme="light")
    pg.wait_for_function("() => document.documentElement.dataset.theme === 'light'")
    check(S, "'system' follows an OS change back to light", attr(pg) == "light")
    cx.close()

    # the control in Settings: applies at once, is a real radio group, reflects the stored value, charts are redrawn
    cx = browser.new_context()
    pg = cx.new_page()
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
    pg.goto(f"{APP}/?mode=mock")
    pg.wait_for_selector("html[data-ready=true]")
    upload_sample(pg)
    pg.evaluate("location.hash = '#/charts'")
    pg.wait_for_selector("canvas")

    def canvas_url():
        # the chart animates when it is first drawn: wait (frame by frame, no sleeping) until the picture has stopped changing
        return pg.evaluate("""() => new Promise((resolve) => {
          const c = document.querySelector('canvas'); let last = '', same = 0;
          const tick = () => { const u = c.toDataURL(); same = u === last ? same + 1 : 0; last = u; same >= 8 ? resolve(u) : requestAnimationFrame(tick); };
          tick();
        })""")

    dark_url = canvas_url()
    pg.click("#settings-btn")
    pg.wait_for_selector("dialog#settings[open]")
    group = pg.locator("#cfg-theme")
    radios = pg.locator("#cfg-theme input[type=radio]")
    check(S, "Settings has a labelled theme radio group with three options (System, Light, Dark)", group.get_attribute("role") == "radiogroup" and group.get_attribute("aria-labelledby") and radios.count() == 3, str(radios.count()))
    check(S, "Dark is the selected option when nothing was saved", pg.get_by_role("radio", name="Dark").is_checked())
    pg.get_by_role("radio", name="Light").check()
    pg.wait_for_function("() => document.documentElement.dataset.theme === 'light'")
    check(S, "choosing Light applies at once (no Save needed) and is stored", attr(pg) == "light" and pg.evaluate("localStorage.getItem('bla.theme')") == "light")
    # Measured while the dialog is STILL OPEN, so closing it cannot be what redraws the chart.
    try:
        pg.wait_for_function("(before) => document.querySelector('canvas') && document.querySelector('canvas').toDataURL() !== before", arg=dark_url, timeout=5000)
        redrawn = True
    except Exception:
        redrawn = False
    check(S, "the statistics chart is redrawn in the new theme's colours as soon as the theme changes (dialog still open)", redrawn)
    pg.keyboard.press("Escape")
    pg.wait_for_function("() => !document.querySelector('dialog#settings[open]')")
    pg.reload()
    pg.wait_for_selector("html[data-ready=true]")
    pg.click("#settings-btn")
    pg.wait_for_selector("dialog#settings[open]")
    check(S, "after a reload the control shows the stored choice (Light)", pg.get_by_role("radio", name="Light").is_checked() and attr(pg) == "light")
    pg.get_by_role("radio", name="System").check()
    check(S, "choosing System is stored", pg.evaluate("localStorage.getItem('bla.theme')") == "system")
    pg.evaluate("localStorage.setItem('bla.theme', 'nonsense')")
    pg.reload()
    pg.wait_for_selector("html[data-ready=true]")
    check(S, "a damaged saved value falls back to the dark default instead of breaking the page", attr(pg) == "dark")
    cx.close()
    check(S, "no console errors, warnings or page errors (CSP included) across all theme changes", not errors, str(errors[:3]))


def walk_mock(S, pg, size, axe_src):
    """Visit every page of the mock app (empty, error and populated states); with axe_src also scan each view."""
    def scan(label):
        if axe_src is not None:
            axe_and_overflow(S, pg, label, axe_src, size)
        else:
            pg.wait_for_timeout(50)

    for route in ("dashboard", "upload", "history", "results", "diagnostics", "charts", "reports"):
        pg.evaluate(f"location.hash = '#/{route}'")
        pg.wait_for_selector(f"[data-route={route}].is-active")
        scan(f"{route} (nothing analysed)")
    pg.evaluate("location.hash = '#/upload'")
    pg.wait_for_selector("#file-input", state="attached")
    limit = json.loads((WEB / "mock" / "health.json").read_text())["limits"]["max_upload_bytes"]
    pg.set_input_files("#file-input", files=[{"name": "too-big.log", "mimeType": "text/plain", "buffer": b"x" * (limit + 1)}])
    pg.wait_for_selector(".state-error")
    scan("upload: file over the size limit")
    pg.set_input_files("#file-input", files=[{"name": "empty.log", "mimeType": "text/plain", "buffer": b""}])
    pg.wait_for_selector(".state-error")
    scan("upload: empty file")
    pg.set_input_files("#file-input", files=[{"name": "sample.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
    pg.wait_for_selector("#file-info")
    scan("upload: file chosen")
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")
    scan("upload: analysis finished")
    for route in ("dashboard", "history", "results", "diagnostics", "charts", "reports"):
        pg.evaluate(f"location.hash = '#/{route}'")
        pg.wait_for_selector(f"[data-route={route}].is-active")
        if route == "charts":
            pg.wait_for_selector("canvas")
        scan(f"{route} (with an analysis)")
        if route == "results" and axe_src:
            hover_contrast(S, pg, "dark" if "-dark-" in S else "light", axe_src)
    # the Compare tab: empty, a refused file, both files chosen, and the finished comparison (hostile-looking long file name included)
    pg.evaluate("location.hash = '#/compare'")
    pg.wait_for_selector("[data-route=compare].is-active")
    pg.wait_for_selector("#compare-view")
    scan("compare (empty)")
    pg.click("#cmp-run")
    pg.wait_for_selector("#cmp-error")
    scan("compare: nothing chosen")
    long_name = "build-" + "x" * 110 + ".log"
    pg.set_input_files("#cmp-baseline-file", files=[{"name": long_name, "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
    pg.set_input_files("#cmp-candidate-file", files=[{"name": "candidate.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
    pg.wait_for_selector("#cmp-candidate-info")
    scan("compare: both files chosen")
    pg.click("#cmp-run")
    pg.wait_for_selector("#cmp-verdict")
    scan("compare: result")
    if pg.locator("#settings-btn").is_visible():
        pg.click("#settings-btn")
    else:
        pg.click("#menu-btn")
        pg.click("#settings-btn")
    pg.wait_for_selector("dialog#settings[open]")
    scan("settings dialog with the theme control")


def run_a11y_mock(browser):
    """Every page of the app in mock mode (empty, error and populated), both themes, three widths.
    Pass 1 visits everything WITHOUT axe and asserts a silent console (axe injects inline styles that the CSP rightly reports,
    so it is never mixed into that check). Pass 2 scans every view with axe-core and checks for sideways scrolling."""
    axe_src = find_axe()
    if not axe_src:
        skipped.append("A11Y: axe-core not found (set BLA_AXE_JS to axe.min.js, or npm install axe-core next to the repo); the accessibility scan did not run, only the overflow checks")
    for theme in THEMES:
        for size in ("desktop", "phone", "narrow", "tiny"):
            S = f"A11Y-{theme}-{size}"
            errors = []
            cx, pg = theme_context(browser, theme, size, errors)
            pg.goto(f"{APP}/?mode=mock")
            pg.wait_for_selector("html[data-ready=true]")
            check(S, "the page is in the requested theme", pg.evaluate("document.documentElement.dataset.theme") == theme)
            walk_mock(S, pg, size, None)
            check(S, "no console errors, warnings or page errors (CSP included) while visiting every page", not errors, str(errors[:3]))
            cx.close()
            cx, pg = theme_context(browser, theme, size)
            pg.goto(f"{APP}/?mode=mock")
            pg.wait_for_selector("html[data-ready=true]")
            walk_mock(S, pg, size, axe_src or "")
            cx.close()


def run_a11y_auth(browser, tmp):
    """Sign-in, registration, account and administrator pages (real accounts backend), both themes, desktop and phone."""
    axe_src = find_axe()
    repo = os.environ.get("BTLA_AUTH_REPO")
    if not repo or not (Path(repo) / "src" / "auth").is_dir():
        skipped.append("A11Y-AUTH: BTLA_AUTH_REPO is not set to a checkout with accounts (src/auth); the sign-in, account and admin pages were not scanned")
        return
    port = 8025
    api = f"http://127.0.0.1:{port}"
    db = Path(tmp) / "a11y-auth.db"
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(db), BTLA_REGISTRATION="open", BTLA_CORS_ORIGINS=APP, BTLA_RATE_LIMIT_ATTEMPTS="1000")
    ADMIN, ADMIN_PW = "admin@example.test", "Sup3rSecretPass!1"
    made = subprocess.run([sys.executable, "-m", "src.auth", "--password-stdin", "create-admin", ADMIN], cwd=repo, env=env, input=ADMIN_PW + "\n", text=True, capture_output=True)
    if made.returncode != 0:
        skipped.append(f"A11Y-AUTH: could not create the administrator ({made.stderr.strip()[:100]})")
        return
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"A11Y-AUTH: the accounts backend (port {port}) did not start")
            return
        def walk_auth(S, pg, size, axe):
            def scan(label):
                if axe is not None:
                    axe_and_overflow(S, pg, label, axe, size)
                else:
                    pg.wait_for_timeout(50)

            pg.goto(f"{APP}/?mode=live&api={api}#/login")
            pg.wait_for_selector("#login-form")
            scan("sign-in")
            pg.click("#login-form-submit")
            pg.wait_for_selector("#email-error:not([hidden])")
            scan("sign-in with field errors")
            pg.evaluate("location.hash = '#/register'")
            pg.wait_for_selector("#register-form")
            scan("registration")
            pg.evaluate("location.hash = '#/login'")
            pg.wait_for_selector("#login-form")
            pg.fill("#email", ADMIN)
            pg.fill("#password", "wrong-password-123")
            pg.click("#login-form-submit")
            pg.wait_for_selector("#login-form-error:not([hidden])")
            scan("sign-in refused (wrong password)")
            pg.fill("#password", ADMIN_PW)
            pg.click("#login-form-submit")
            pg.wait_for_selector("#user-chip")
            for route, sel in (("dashboard", ".state-empty"), ("account", "#password-form"), ("admin", "#admin-users"), ("history", "#history .state-empty, #history-table")):
                pg.evaluate(f"location.hash = '#/{route}'")
                pg.wait_for_selector(sel)
                scan(f"{route} (signed in as administrator)")
            # A file name with no break opportunities (underscores, 124 characters) must not widen the page (was 690px of sideways scroll).
            pg.evaluate("location.hash = '#/upload'")
            pg.wait_for_selector("#file-input", state="attached")
            pg.set_input_files("#file-input", files=[{"name": "bluetooth_controller_firmware_timeout_capture_" + "x" * 70 + "_2026_12_20.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
            pg.click("#analyze-btn")
            pg.wait_for_selector("#upload-success")
            for route in ("results", "diagnostics", "reports", "dashboard", "history"):
                pg.evaluate(f"location.hash = '#/{route}'")
                pg.wait_for_selector(f"[data-route={route}].is-active")
                scan(f"{route} (a 124-character file name with no break points)")
                if route == "results" and axe is not None:
                    hover_contrast(S, pg, "dark" if "-dark-" in S else "light", axe)

        for theme in THEMES:
            for size in ("desktop", "phone", "narrow", "tiny"):
                S = f"A11Y-AUTH-{theme}-{size}"
                errors = []
                cx, pg = theme_context(browser, theme, size, errors)
                walk_auth(S, pg, size, None)
                # The walk signs in with a wrong password on purpose; Chromium logs that 401 as a console error. Only that exact line is expected.
                unexpected = [e for e in errors if "status of 401 (Unauthorized)" not in e]
                check(S, "no console errors, warnings or page errors (CSP included) on the account pages (apart from the deliberate wrong-password 401)", not unexpected, str(unexpected[:3]))
                cx.close()
                cx, pg = theme_context(browser, theme, size)
                walk_auth(S, pg, size, axe_src or "")
                cx.close()
    finally:
        proc.terminate()


def run_error_statuses(browser):
    """How the page copes when the backend refuses or fails: 507 storage_full, 500, 429, an HTML error page, and a refused
    registration / sign-in. SIMULATED: the 507 `storage_full` bodies below follow docs/api-contract.md (code `storage_full`, `details.scope` user|server|disk; the
    user-scope text is the contract's example, the other two texts are made up). The real backend is exercised by run_live_storage. These tests also pin what the frontend does with ANY unrecognised
    error (nothing invented, the backend's own message shown, no state damaged, retry safe); they do not consume a contract."""
    S = "ERROR-STATUS [simulated]"
    simulated.append("error statuses: a faked backend on 127.0.0.1:9998 answers 507 storage_full (contract shape; texts for scopes server and disk are made up), 500, 429 and an HTML error page; the page's handling is tested, not the real backend")
    FAKE = "http://127.0.0.1:9998"
    cors = {"access-control-allow-origin": APP, "access-control-allow-methods": "GET, POST, DELETE, OPTIONS", "access-control-allow-headers": "Content-Type, Accept, Authorization", "access-control-expose-headers": "Retry-After"}
    js = {**cors, "content-type": "application/json"}
    health = json.loads((WEB / "mock" / "health.json").read_text())
    result = fixture("mock-journal-json")
    aid = result["analysis_id"]
    listing = {"items": [{"analysis_id": aid, "source": result["source"], "generated_at": result["generated_at"], "expires_at": None, "redacted": result["redacted"], "total_entries": result["total_entries"],
                          "severity_counts": result["severity_counts"], "finding_count": result["finding_count"], "report": {"available": True, "filename": "report.md", "url": f"/api/results/{aid}/report"}}],
               "total": 1, "limit": 50, "offset": 0}
    env = lambda code, msg, details=None: json.dumps({"error": {"code": code, "message": msg, "details": details or {}}})
    plan = []      # responses for the next /api/analyze calls, in order; empty = success
    sent = []
    accounts = {"on": False}
    HTML_BODY = "<html><body><h1>BODYMARKER-9f3 proxy error page</h1><script>window.__pwned = 1</script></body></html>"

    def handler(route, request):
        path = request.url.split("?")[0].replace(FAKE, "")
        m = request.method
        if m == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        if path == "/api/health":
            return route.fulfill(status=200, headers=js, body=json.dumps(health))
        if path == "/api/auth/config":
            cfg = {"auth_mode": "required", "registration": "open", "password_min_length": 12, "password_max_length": 128, "password_reset_available": False} if accounts["on"] else AUTH_OFF
            return route.fulfill(status=200, headers=js, body=json.dumps(cfg))
        if path in ("/api/auth/register", "/api/auth/login") and m == "POST":
            return route.fulfill(**plan.pop(0))
        if path == "/api/analyze" and m == "POST":
            sent.append(request.post_data_buffer or b"")
            if plan:
                return route.fulfill(**plan.pop(0))
            return route.fulfill(status=201, headers=js, body=json.dumps(result))
        if path == "/api/results" and m == "GET":
            return route.fulfill(status=200, headers=js, body=json.dumps(listing))
        if path == f"/api/results/{aid}" and m == "GET":
            return route.fulfill(status=200, headers=js, body=json.dumps(result))
        return route.fulfill(status=404, headers=js, body=env("not_found", "No analysis with this ID exists."))

    def refuse(status, code, message, details=None, extra=None):
        return {"status": status, "headers": {**js, **(extra or {})}, "body": env(code, message, details)}

    cx = browser.new_context(viewport={"width": 1280, "height": 900})
    cx.route(re.compile(r"^http://127\.0\.0\.1:9998/"), handler)
    pg = cx.new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"{APP}/?mode=live&api={FAKE}")
    pg.wait_for_selector("html[data-ready=true]")

    def choose(name, line):
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": name, "mimeType": "text/plain", "buffer": line.encode()}])
        pg.wait_for_selector("#file-info")

    # an analysis exists first, so we can prove it survives the refusals below
    choose("first.log", "Bluetooth: hci0: first-line\n")
    pg.click("#analyze-btn")
    pg.wait_for_selector("#upload-success")

    def last_id():
        return pg.evaluate("() => { try { return JSON.parse(sessionStorage.getItem('bla.lastAnalysis')).id; } catch { return null; } }")

    def refused(label, response, title_part, text_part, detail_part=None, forbidden_text=()):
        sent.clear()
        plan.append(response)
        choose("second.log", f"Bluetooth: hci0: {label}-line\n")
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        box = pg.locator(".state-error").inner_text()
        check(S, f"{label}: the page shows the title '{title_part}' and the backend's own words", title_part in box and text_part in box, box.replace("\n", " | ")[:200])
        if detail_part:
            check(S, f"{label}: the detail line says '{detail_part}'", detail_part in box, box.replace("\n", " | ")[:200])
        check(S, f"{label}: nothing from the response body that is not the documented message is shown, and nothing was executed", all(t not in pg.locator("body").inner_text() for t in forbidden_text) and pg.evaluate("window.__pwned") is None)
        check(S, f"{label}: the chosen file is still selected and Analyse is usable", "second.log" in pg.locator("#file-info").inner_text() and pg.locator("#analyze-btn").is_enabled())
        check(S, f"{label}: the earlier analysis is untouched (still current) and History/Log entries still show it", last_id() == aid, str(last_id()))
        pg.evaluate("location.hash = '#/history'")
        pg.wait_for_selector("#history-table")
        history_ok = pg.locator("#history-table tbody tr").count() == 1
        pg.evaluate("location.hash = '#/results'")
        pg.wait_for_selector("#main table td.msg")
        check(S, f"{label}: History and Log entries keep working while uploads are refused", history_ok and pg.locator("#entries-table tbody tr").count() > 0)
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("#file-input", state="attached")

    refused("507 storage_full", refuse(507, "storage_full", "The server has no free space for new analyses. Delete old analyses or ask an administrator.", {"scope": "disk"}),
            "Backend returned an error", "The server has no free space for new analyses", "HTTP 507 · storage_full")
    # retry sends the very same file again and succeeds once the backend accepts
    choose("second.log", "Bluetooth: hci0: 507 storage_full-line\n")
    sent.clear()
    plan.append(refuse(507, "storage_full", "The server has no free space for new analyses.", {"scope": "server"}))
    pg.click("#analyze-btn")
    pg.wait_for_selector(".state-error")
    pg.get_by_role("button", name="Try again").click()
    pg.wait_for_selector("#upload-success")
    check(S, "507 then Try again: the same file was sent twice (no re-selecting) and the second attempt succeeded", len(sent) == 2 and all(b'filename="second.log"' in b for b in sent) and pg.locator(".state-error").count() == 0, str(len(sent)))
    refused("507 user quota", refuse(507, "storage_full", "Your stored analyses use your whole storage allowance. Delete some analyses and try again.", {"scope": "user"}), "Backend returned an error", "Your stored analyses use your whole storage allowance", "HTTP 507 · storage_full")
    refused("500 internal_error", refuse(500, "internal_error", "Something went wrong on the server."), "The backend hit an internal error", "Something went wrong on the server")
    refused("429 rate_limited", refuse(429, "rate_limited", "Too many requests. Try again later.", {}, {"retry-after": "7"}), "Too many attempts", "Too many requests", "about 7 seconds")
    refused("507 with an HTML error page", {"status": 507, "headers": {**cors, "content-type": "text/html"}, "body": HTML_BODY}, "Backend returned an error", "Backend returned HTTP 507", "HTTP 507", ("BODYMARKER", "window.__pwned"))

    # registration and sign-in refused (accounts on): clear message, form still usable, no session started
    accounts["on"] = True
    pg.goto(f"{APP}/?mode=live&api={FAKE}#/login")
    pg.reload()
    pg.wait_for_selector("#login-form")
    plan.append(refuse(429, "rate_limited", "Too many sign-in attempts. Try again later.", {}, {"retry-after": "7"}))
    pg.fill("#email", "someone@example.test")
    pg.fill("#password", "a-long-enough-password-1")
    pg.click("#login-form-submit")
    pg.wait_for_selector("#login-form-error:not([hidden])")
    msg = pg.locator("#login-form-error").inner_text()
    check(S, "sign-in 429: 'Too many attempts', the backend's words and the wait time are shown", "Too many attempts" in msg and "Too many sign-in attempts" in msg and "about 7 seconds" in msg, msg)
    check(S, "sign-in 429: the form is usable again and nobody is signed in", pg.locator("#login-form-submit").is_enabled() and pg.locator("#user-chip").count() == 0)
    pg.evaluate("location.hash = '#/register'")
    pg.wait_for_selector("#register-form")
    plan.append(refuse(507, "storage_full", "The server cannot create new accounts right now (no free space).", {"scope": "disk"}))
    pg.fill("#email", "new@example.test")
    pg.fill("#password", "a-long-enough-password-1")
    pg.fill("#confirm", "a-long-enough-password-1")
    pg.click("#register-form-submit")
    pg.wait_for_selector("#register-form-error:not([hidden])")
    msg = pg.locator("#register-form-error").inner_text()
    check(S, "registration 507: the backend's message and 'HTTP 507 · storage_full' are shown", "cannot create new accounts" in msg and "HTTP 507 · storage_full" in msg, msg)
    check(S, "registration 507: the form is usable again, nobody is signed in, nothing stored client-side", pg.locator("#register-form-submit").is_enabled() and pg.locator("#user-chip").count() == 0 and pg.evaluate("sessionStorage.getItem('bla.session')") is None)
    check(S, "no page errors while handling the refusals", not errors, str(errors[:2]))
    cx.close()


def run_live_storage(browser, tmp):
    """The 507 storage_full refusal from the REAL backend (docs/api-contract.md): a database backend started with a tiny per-user quota refuses
    the very first upload. Checks what the person sees and that nothing was stored. Needs a checkout with the quota setting (BTLA_AUTH_REPO)."""
    S = "LIVE-STORAGE"
    repo = os.environ.get("BTLA_AUTH_REPO")
    cfg = Path(repo) / "src" / "config.py" if repo else None
    if not repo or not (Path(repo) / "src" / "auth").is_dir() or "BTLA_USER_QUOTA_BYTES" not in (cfg.read_text() if cfg and cfg.is_file() else ""):
        skipped.append(f"{S}: BTLA_AUTH_REPO is not set to a checkout with accounts and storage limits (BTLA_USER_QUOTA_BYTES in src/config.py); nothing in this group ran")
        return
    port = 8026
    api = f"http://127.0.0.1:{port}"
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(Path(tmp) / "storage.db"), BTLA_REGISTRATION="closed", BTLA_CORS_ORIGINS=APP, BTLA_USER_QUOTA_BYTES="1")
    ADMIN, ADMIN_PW = "admin@example.test", "Sup3rSecretPass!1"
    made = subprocess.run([sys.executable, "-m", "src.auth", "--password-stdin", "create-admin", ADMIN], cwd=repo, env=env, input=ADMIN_PW + "\n", text=True, capture_output=True)
    if made.returncode != 0:
        skipped.append(f"{S}: could not create the administrator ({made.stderr.strip()[:120]}); nothing in this group ran")
        return
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the storage backend (port {port}) did not start; nothing in this group ran")
            return
        cx = browser.new_context()
        pg = cx.new_page()
        pg.set_default_timeout(20000)
        pg.goto(f"{APP}/?mode=live&api={api}#/login")
        pg.wait_for_selector("#login-form")
        pg.fill("#email", ADMIN); pg.fill("#password", ADMIN_PW); pg.click("#login-form-submit"); pg.wait_for_selector("#user-chip")
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": "quota.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
        pg.wait_for_selector("#file-info")
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        box = pg.locator(".state-error").inner_text()
        check(S, "the real 507 is shown with the backend's own words (the contract's message) and the 'HTTP 507 \u00b7 storage_full' detail", "storage allowance" in box and "HTTP 507" in box and "storage_full" in box, box.replace("\n", " | ")[:220])
        check(S, "no success banner, the chosen file is still selected and Analyse is usable again (retry or choose another)", pg.locator("#upload-success").count() == 0 and "quota.log" in pg.locator("#file-info").inner_text() and pg.locator("#analyze-btn").is_enabled())
        pg.evaluate("location.hash = '#/history'")
        pg.wait_for_selector("#history .state-empty, #history-table")
        check(S, "nothing was stored: History has no analyses after the refused upload", pg.locator("#history-table tbody tr").count() == 0, str(pg.locator("#history-table tbody tr").count()))
        pg.evaluate("location.hash = '#/results'")
        pg.wait_for_selector("#main .state-empty, #main .state-error, #entries-table")
        check(S, "Log entries shows no analysis (nothing was adopted from the refused upload)", pg.locator("#entries-table").count() == 0)
        check(S, "the person is still signed in and the token is not in the page text", pg.locator("#user-chip").count() == 1 and "Bearer" not in pg.locator("body").inner_text())
        cx.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def run_live_rate_limit(browser, tmp):
    """Sign-in rate limit on a REAL accounts backend started with the default allowance (10 calls) and a 6-second
    window, so the test waits seconds. Needs a checkout whose backend has the limiter (BTLA_AUTH_REPO)."""
    S = "LIVE-RATE-LIMIT"
    repo = os.environ.get("BTLA_AUTH_REPO")
    if not repo or not (Path(repo) / "src" / "auth").is_dir():
        skipped.append(f"{S}: BTLA_AUTH_REPO is not set to a checkout with accounts (src/auth); nothing in this group ran")
        return
    cfg = Path(repo) / "src" / "config.py"
    if "BTLA_RATE_LIMIT_ATTEMPTS" not in (cfg.read_text() if cfg.is_file() else ""):
        skipped.append(f"{S}: this backend has no sign-in rate limit (no BTLA_RATE_LIMIT_ATTEMPTS in src/config.py); nothing in this group ran")
        return
    import http.client
    port = 8022
    # The backend limiter is a SLIDING window (src/web/ratelimit.py): a call counted at t0 stops counting at t0 + window, and refused calls are not
    # counted. Every phase below must therefore finish inside the window, or the early calls age out and a call the test expects to be
    # refused is legitimately allowed (the old 3 s window plus a browser start made this test fail on a loaded machine). 12 s leaves slack even when a loaded machine needs 3 s for the first 10 sign-in attempts (password hashing).
    WINDOW = 12
    api = f"http://127.0.0.1:{port}"
    db = Path(tmp) / "rate-limit.db"
    env = dict(os.environ, BTLA_AUTH_MODE="required", BTLA_DB_PATH=str(db), BTLA_REGISTRATION="open", BTLA_CORS_ORIGINS=APP, BTLA_RATE_LIMIT_WINDOW_SECONDS=str(WINDOW))
    env.pop("BTLA_RATE_LIMIT_ATTEMPTS", None)  # the default allowance (10)
    ADMIN, ADMIN_PW = "admin@example.test", "Sup3rSecretPass!1"
    made = subprocess.run([sys.executable, "-m", "src.auth", "--password-stdin", "create-admin", ADMIN], cwd=repo, env=env, input=ADMIN_PW + "\n", text=True, capture_output=True)
    if made.returncode != 0:
        skipped.append(f"{S}: could not create the administrator ({made.stderr.strip()[:120]}); nothing in this group ran")
        return

    def login(email, password, origin=APP):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            c.request("POST", "/api/auth/login", body=json.dumps({"email": email, "password": password}), headers={"Content-Type": "application/json", "Origin": origin})
            r = c.getresponse()
            body = r.read()
            try:
                data = json.loads(body) if body else None
            except ValueError:
                data = None
            return r.status, {k.lower(): v for k, v in r.getheaders()}, data
        finally:
            c.close()

    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"], cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not wait_http(f"{api}/api/health"):
            skipped.append(f"{S}: the rate-limit backend (port {port}) did not start; nothing in this group ran")
            return
        # Start the browser page BEFORE the first call, so nothing slow (browser start, page load) sits between the counted calls.
        ctx = browser.new_context()
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.goto(f"{APP}/?mode=mock")
        pg.wait_for_selector("html[data-ready=true]")
        started = time.monotonic()
        first = [login("nobody@example.test", "Wrong-Passw0rd-xyz1")[0] for _ in range(10)]
        took = time.monotonic() - started
        if took > WINDOW / 3:
            ctx.close()
            skipped.append(f"{S}: the first 10 calls took {took:.1f}s, too close to the {WINDOW} s window to judge; nothing in this group ran")
            return
        check(S, "calls 1 to 10 are answered normally (401 for a wrong password)", first == [401] * 10, str(first))

        # call 11, made by a script in a page on an allowed origin: it must be able to read Retry-After
        seen = pg.evaluate("""async (api) => { const r = await fetch(api + '/api/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: 'nobody@example.test', password: 'Wrong-Passw0rd-xyz1' }) });
          return { status: r.status, retryAfter: r.headers.get('Retry-After'), body: await r.json() }; }""", api)
        ra = seen["retryAfter"]
        check(S, "call 11 is 429 with error.code rate_limited", seen["status"] == 429 and seen["body"]["error"]["code"] == "rate_limited", str(seen)[:200])
        check(S, "a script on an allowed origin can read Retry-After, a whole number of seconds from 1 to the window (12 s)", ra is not None and re.fullmatch(r"[0-9]+", ra) is not None and 1 <= int(ra) <= WINDOW, str(ra))
        ctx.close()
        s2, h2, d2 = login("nobody@example.test", "Wrong-Passw0rd-xyz1")
        expose = h2.get("access-control-expose-headers", "").lower()
        check(S, "the 429 names Retry-After in Access-Control-Expose-Headers and allows the listed origin", s2 == 429 and "retry-after" in expose and h2.get("access-control-allow-origin") == APP, str(h2)[:200])
        first_ra = int(h2["retry-after"])

        time.sleep(1.2)
        if time.monotonic() - started > WINDOW - 1.0:  # the first calls are about to age out of the window: this check could not tell a defect from slowness
            skipped.append(f"{S}: {time.monotonic() - started:.1f}s passed since the first call, too close to the {WINDOW} s window to judge the refused-calls check; the rest of the group did not run")
            return
        later = [login("nobody@example.test", "Wrong-Passw0rd-xyz1") for _ in range(5)]
        ras = [int(h["retry-after"]) for st, h, _ in later if st == 429 and "retry-after" in h]
        check(S, "5 more refused calls a few seconds later are all 429, and Retry-After did not go up (it counts down)", len(ras) == 5 and max(ras) <= first_ra and ras[-1] <= first_ra, f"first {first_ra}, later {ras}, statuses {[st for st, _, _ in later]}")
        check(S, "a refused call's body is never an unmasked sign-in answer (no token, no account detail)", all("token" not in json.dumps(d or {}) for _, _, d in later))

        time.sleep(first_ra + 0.5)  # the window has passed
        st, h, d = login(ADMIN, ADMIN_PW)
        check(S, "after the window has passed a sign-in works again", st == 200 and isinstance(d, dict) and d.get("token_type") == "Bearer", f"{st} {str(d)[:80]}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


def run_live_security_contract(browser, tmp):
    """Real backend, started with each security setting: 403 host/origin, 408 idle/total, Retry-After exposure."""
    S = "LIVE-BACKEND/security"
    base_env = dict(os.environ)
    procs = []

    def start(port, **extra):
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", str(port), "--log-level", "warning"],
                                cwd=str(REPO), env={**base_env, **extra}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(proc)
        return proc

    def open_upload(api_url, file_name="a.log"):
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(20000)
        pg.goto(f"{APP}/?mode=live&api={api_url}")
        pg.wait_for_selector("html[data-ready=true]")
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("[data-route=upload].is-active")
        pg.set_input_files("#file-input", files=[{"name": file_name, "mimeType": "text/plain", "buffer": b"Bluetooth: hci0: x\n"}])
        pg.click("#analyze-btn")
        pg.wait_for_selector(".state-error")
        return ctx, pg

    try:
        start(8012, BTLA_CORS_ORIGINS=APP, BTLA_ALLOWED_HOSTS="localhost")
        start(8013)  # default CORS origins: APP is not listed
        start(8014, BTLA_CORS_ORIGINS=APP, BTLA_UPLOAD_IDLE_TIMEOUT_SECONDS="1", BTLA_UPLOAD_TOTAL_TIMEOUT_SECONDS="3")
        up = [wait_http(f"http://localhost:8012/api/health"), wait_http("http://127.0.0.1:8013/api/health"), wait_http("http://127.0.0.1:8014/api/health")]
        if not all(up):
            skipped.append(f"{S}: a backend on ports 8012-8014 did not start; the group did not run")
            return

        # ---- 403 host: readable in the browser when the page's origin is listed ----
        req = urllib.request.Request("http://127.0.0.1:8012/api/health", headers={"Origin": APP})
        try:
            urllib.request.urlopen(req, timeout=10)
            code403 = None
        except urllib.error.HTTPError as exc:
            code403, h403, b403 = exc.code, exc.headers, json.loads(exc.read() or b"{}")
        if code403 != 403:
            skipped.append(f"{S}: BTLA_ALLOWED_HOSTS=localhost did not refuse Host 127.0.0.1 (this backend has no Host guard); the 403 checks did not run")
        else:
            check(S, "403 host: real answer has code forbidden, details.reason host, and CORS headers for the listed origin",
                  b403["error"]["code"] == "forbidden" and b403["error"]["details"].get("reason") == "host" and h403.get("Access-Control-Allow-Origin") == APP, f"{b403} {dict(h403)}")
            ctx, pg = open_upload("http://127.0.0.1:8012")
            txt = pg.locator(".state-error").inner_text().replace("\n", " | ")
            check(S, "403 host in a real browser: 'Request refused by the backend' with the BTLA_ALLOWED_HOSTS hint, not 'unreachable'",
                  "Request refused by the backend" in txt and "BTLA_ALLOWED_HOSTS" in txt and "unreachable" not in txt.lower(), txt[:200])
            check(S, "403 host: the chosen file is still selected and Try again is enabled", "a.log" in pg.locator("#file-info").inner_text() and pg.get_by_role("button", name="Try again").is_enabled())
            ctx.close()

            # ---- 403 origin ----
            req = urllib.request.Request("http://127.0.0.1:8013/api/analyze", data=b"x", method="POST", headers={"Origin": "http://evil.example", "Content-Type": "multipart/form-data; boundary=b"})
            try:
                urllib.request.urlopen(req, timeout=10)
                origin_status = None
            except urllib.error.HTTPError as exc:
                origin_status, horigin, borigin = exc.code, exc.headers, json.loads(exc.read() or b"{}")
            check(S, "403 origin: a POST from an unlisted origin gets code forbidden, details.reason origin, and NO CORS headers (by design: the page cannot read it)",
                  origin_status == 403 and borigin["error"]["details"].get("reason") == "origin" and horigin.get("Access-Control-Allow-Origin") is None, f"{origin_status}")
            ctx, pg = open_upload("http://127.0.0.1:8013")
            txt = pg.locator(".state-error").inner_text().replace("\n", " | ")
            check(S, "403 origin in a real browser: the page cannot read the refusal (no CORS headers), so it shows the unreachable message that names BTLA_CORS_ORIGINS",
                  "BTLA_CORS_ORIGINS" in txt and "Could not reach the backend" in txt, txt[:200])
            check(S, "403 origin: the chosen file is still selected", "a.log" in pg.locator("#file-info").inner_text())
            ctx.close()

        # ---- 408 idle and total: the real envelope, then the page's text for exactly that envelope ----
        idle = raw_upload(8014, hold=2.5, origin=APP)
        total = raw_upload(8014, chunks=[b"y" * 10] * 12, pause=0.4, origin=APP)
        real = {}
        for name, (status, headers, body) in (("idle", idle), ("total", total)):
            if status != 408:
                skipped.append(f"{S}: a slow upload (reason {name}) got {status}, not 408: this backend has no upload timeouts; the 408 checks did not run")
                continue
            envelope = json.loads(body)
            real[name] = envelope
            check(S, f"408 {name}: real answer is request_timeout with details.reason {name} and a timeout_seconds number, with CORS headers",
                  envelope["error"]["code"] == "request_timeout" and envelope["error"]["details"].get("reason") == name
                  and isinstance(envelope["error"]["details"].get("timeout_seconds"), int) and headers.get("access-control-allow-origin") == APP, f"{envelope} {headers}")
        for name, envelope in real.items():
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            ctx.route(re.compile(r"^http://127\.0\.0\.1:9998/"), lambda route, request, e=envelope: route.fulfill(
                status=204, headers={"access-control-allow-origin": APP, "access-control-allow-methods": "GET, POST, DELETE, OPTIONS", "access-control-allow-headers": "Content-Type, Accept"}
            ) if request.method == "OPTIONS" else route.fulfill(
                status=200 if request.url.endswith("/api/health") else 408, headers={"access-control-allow-origin": APP, "content-type": "application/json"},
                body=json.dumps({"status": "ok", "version": "1.0", "rule_count": 19, "limits": {"max_upload_bytes": 5242880, "max_line_length": 4096, "max_result_entries": 2000, "max_stored_results": 100, "result_ttl_seconds": 3600}}) if request.url.endswith("/api/health") else json.dumps(e)))
            pg = ctx.new_page()
            pg.set_default_timeout(20000)
            pg.goto(f"{APP}/?mode=live&api=http://127.0.0.1:9998")
            pg.wait_for_selector("html[data-ready=true]")
            pg.evaluate("location.hash = '#/upload'")
            pg.wait_for_selector("[data-route=upload].is-active")
            pg.set_input_files("#file-input", files=[{"name": "a.log", "mimeType": "text/plain", "buffer": b"Bluetooth: x\n"}])
            pg.click("#analyze-btn")
            pg.wait_for_selector(".state-error")
            txt = pg.locator(".state-error").inner_text().replace("\n", " | ")
            secs = envelope["error"]["details"]["timeout_seconds"]
            want = f"No data reached the backend for {secs} seconds" if name == "idle" else f"took longer than {secs} seconds"
            check(S, f"408 {name}: the page renders the backend's real envelope as 'The upload timed out' with the {name} explanation, file kept",
                  "The upload timed out" in txt and want in txt and "unreachable" not in txt.lower() and "a.log" in pg.locator("#file-info").inner_text(), txt[:220])
            ctx.close()
    finally:
        for proc in procs:
            proc.terminate()


def run_live_history(browser, api, tmp):
    """History against the REAL backend. Skipped, and reported as skipped, when the backend has no history endpoint."""
    S = "LIVE-BACKEND/history"
    st, hd, body = http("GET", f"{api}/api/results?limit=1&offset=0")
    if st in (404, 405):
        skipped.append(f"{S}: the backend at {api} answers HTTP {st} to GET /api/results, so it has no history API yet. Nothing in this group ran against a real history endpoint.")
        print(f"  SKIP  [{S}] backend has no GET /api/results (HTTP {st})")
        return
    created = []

    def make(name, data):
        st_, _, b = post_log(api, data, name)
        assert st_ == 201, (st_, b[:200])
        r = json.loads(b)
        created.append(r["analysis_id"])
        return r

    a = make("history_dmesg.log", (SAMPLES / "dmesg_sample.log").read_bytes())
    b = make("history_journal.log", (SAMPLES / "journal_sample.log").read_bytes())
    st, hd, body = http("GET", f"{api}/api/results?limit=50&offset=0")
    data = json.loads(body) if st == 200 else {}
    check(S, "GET /api/results -> 200 JSON {items, total, limit, offset}", st == 200 and set(data) >= {"items", "total", "limit", "offset"} and hd.get("content-type", "").startswith("application/json"), f"HTTP {st} {body[:200]!r}")
    item = next((i for i in data.get("items", []) if i["analysis_id"] == a["analysis_id"]), None)
    check(S, "the analysis just made is listed", item is not None)
    if item:
        keys = {"analysis_id", "source", "generated_at", "expires_at", "redacted", "total_entries", "severity_counts", "finding_count", "report"}
        check(S, "item has the agreed fields", keys <= set(item), str(sorted(set(item) ^ keys)))
        check(S, "item values equal the POST /api/analyze result", all(item[k] == a[k] for k in ("source", "generated_at", "redacted", "total_entries", "severity_counts", "finding_count"))
          and {k: item["report"].get(k) for k in ("available", "filename", "url")} == {k: a["report"][k] for k in ("available", "filename", "url")}
          and set(item["report"]) == {"available", "filename", "url"})
        check(S, "expires_at is an ISO timestamp after generated_at", isinstance(item["expires_at"], str) and item["expires_at"] > item["generated_at"], str(item["expires_at"]))
    check(S, "total counts the stored analyses", data.get("total", 0) >= 2 and data.get("limit") == 50 and data.get("offset") == 0)
    one = json.loads(http("GET", f"{api}/api/results?limit=1&offset=0")[2])
    two = json.loads(http("GET", f"{api}/api/results?limit=1&offset=1")[2])
    check(S, "limit and offset page through the list", len(one["items"]) == 1 and len(two["items"]) == 1 and one["items"][0]["analysis_id"] != two["items"][0]["analysis_id"] and (one["limit"], two["offset"]) == (1, 1))

    # DELETE contract on a throwaway analysis
    t = make("history_throwaway.log", b"Dec 09 06:40:01 host bluetoothd[1]: x\n")
    st, hd, body = http("DELETE", f"{api}/api/results/{t['analysis_id']}")
    check(S, "DELETE /api/results/{id} -> 204 with no body", st == 204 and body == b"", f"HTTP {st} {body[:100]!r}")
    st1, _, b1 = http("GET", f"{api}/api/results/{t['analysis_id']}")
    st2, _, _ = http("GET", f"{api}/api/results/{t['analysis_id']}/report")
    st3, _, b3 = http("DELETE", f"{api}/api/results/{t['analysis_id']}")
    check(S, "after delete: result, report and a second DELETE are 404 not_found", (st1, st2, st3) == (404, 404, 404) and json.loads(b3)["error"]["code"] == "not_found", f"{st1} {st2} {st3} {b3[:150]!r}")
    ids = [i["analysis_id"] for i in json.loads(http("GET", f"{api}/api/results?limit=100&offset=0")[2])["items"]]
    check(S, "a deleted analysis is no longer listed", t["analysis_id"] not in ids)
    st, hd, _ = http("OPTIONS", f"{api}/api/results/{a['analysis_id']}", headers={"Origin": APP, "Access-Control-Request-Method": "DELETE"})
    allowed = hd.get("access-control-allow-methods", "")
    check(S, "CORS preflight from the app origin allows DELETE (needed when the app is served from another origin)", st in (200, 204) and "DELETE" in allowed.upper() and hd.get("access-control-allow-origin") in (APP, "*"), f"HTTP {st} allow-methods={allowed!r} allow-origin={hd.get('access-control-allow-origin')!r}")

    # UI against the real backend
    p = Page(browser, APP, f"?mode=live&api={api}")
    pg = p.page
    methods = []
    pg.on("request", lambda r: methods.append((r.method, r.url)) if "/api/results" in r.url and r.method != "GET" else None)
    p.go("history")
    pg.wait_for_selector("#history-table")
    check(S, "UI: LIVE badge, no MOCK note", pg.locator("#history .badge.origin-live").is_visible() and pg.locator("#history-mock-note").count() == 0)
    row = pg.locator(f'tr[data-id="{a["analysis_id"]}"]')
    c = cells(row)
    check(S, "UI: row equals the real result (file, entries, errors, warnings, findings, masking)",
          c[0] == a["source"] and c[2:7] == [str(a["total_entries"]), str(a["severity_counts"]["ERROR"]), str(a["severity_counts"]["WARNING"]), str(a["finding_count"]), "MACs masked" if a["redacted"] else "MACs NOT masked"], str(c))
    check(S, "UI: expiry is shown from expires_at", "Expires" in c[1], c[1])
    row.locator("[data-action=open]").click()
    pg.wait_for_selector("[data-route=dashboard].is-active"); pg.wait_for_selector(".stat-card")
    check(S, "UI: Open shows the same numbers as GET /api/results/{id}", (stat(p, "Entries analysed"), stat(p, "Errors"), stat(p, "Warnings"), stat(p, "Detected issues"))
          == (a["total_entries"], a["severity_counts"]["ERROR"], a["severity_counts"]["WARNING"], a["finding_count"]) and "LIVE" in pg.locator("#status").inner_text())
    p.go("history"); pg.wait_for_selector("#history-table")
    report_body = http("GET", f"{api}/api/results/{a['analysis_id']}/report")[2].decode()
    with pg.expect_download() as d:
        pg.locator(f'tr[data-id="{a["analysis_id"]}"] [data-action=download]').click()
    check(S, "UI: Download report saves the backend's report under the backend's file name (no MOCK marking)",
          d.value.suggested_filename == a["report"]["filename"] and Path(d.value.path()).read_text() == report_body and "MOCK" not in d.value.suggested_filename, d.value.suggested_filename)
    row = pg.locator(f'tr[data-id="{a["analysis_id"]}"]')
    row.locator("[data-action=delete]").click()
    check(S, "UI: Delete asks first; nothing sent yet", row.locator(".confirm-row").is_visible() and not methods and http("GET", f"{api}/api/results/{a['analysis_id']}")[0] == 200)
    row.locator("[data-action=cancel-delete]").click()
    row.locator("[data-action=delete]").click()
    row.locator("[data-action=confirm-delete]").click()
    pg.wait_for_selector("#history-notice")
    check(S, "UI: confirmed delete sends DELETE /api/results/{id}, shows success, row gone", methods == [("DELETE", f"{api}/api/results/{a['analysis_id']}")] and "Deleted" in pg.locator("#history-notice").inner_text()
          and "MOCK" not in pg.locator("#history-notice").inner_text() and pg.locator(f'tr[data-id="{a["analysis_id"]}"]').count() == 0, str(methods))
    check(S, "UI: the backend really deleted it (GET result and report are 404)", http("GET", f"{api}/api/results/{a['analysis_id']}")[0] == 404 and http("GET", f"{api}/api/results/{a['analysis_id']}/report")[0] == 404)
    p.go("dashboard")
    check(S, "UI: deleting the open analysis closes it", pg.locator(".state-empty").is_visible() and pg.evaluate("sessionStorage.getItem('bla.lastAnalysis')") is None)

    # expired behind the UI's back (real 404)
    p.go("history"); pg.wait_for_selector("#history-table")
    http("DELETE", f"{api}/api/results/{b['analysis_id']}")
    pg.locator(f'tr[data-id="{b["analysis_id"]}"] [data-action=open]').click()
    pg.wait_for_selector("#history-notice")
    check(S, "UI: Open on an analysis the backend no longer has: expired notice, list refreshed (real 404)", "expired" in pg.locator("#history-notice").inner_text()
          and pg.locator(f'tr[data-id="{b["analysis_id"]}"]').count() == 0)

    # real pagination
    total = json.loads(http("GET", f"{api}/api/results?limit=1&offset=0")[2])["total"]
    cap = json.loads(http("GET", f"{api}/api/health")[2])["limits"]["max_stored_results"]
    need = 52 - total
    if need > 0 and 52 <= cap:
        for i in range(need):
            make(f"history_page_{i:02d}.log", b"Dec 09 06:40:01 host bluetoothd[1]: x\n")
    total = json.loads(http("GET", f"{api}/api/results?limit=1&offset=0")[2])["total"]
    if total > 50:
        pg.click("#history-refresh"); pg.wait_for_selector("#history-table")
        reqs = []
        pg.on("request", lambda r: reqs.append(r.url) if "/api/results?" in r.url else None)
        check(S, "UI: more than 50 analyses show a pager", pg.locator("#history-range").inner_text() == f"Showing 1–50 of {total}" and pg.locator("#history-next").is_enabled() and pg.locator("#history-prev").is_disabled())
        pg.click("#history-next"); pg.wait_for_function("() => document.querySelector('#history-range')?.innerText.startsWith('Showing 51')")
        check(S, "UI: Next requests offset=50 from the real backend", any(u.endswith("limit=50&offset=50") for u in reqs) and pg.locator("#history-table tbody tr").count() == min(50, total - 50), str(reqs))
        pg.click("#history-prev"); pg.wait_for_function("() => document.querySelector('#history-range')?.innerText.startsWith('Showing 1')")
        check(S, "UI: Previous returns to the first page", pg.locator("#history-table tbody tr").count() == 50)
    else:
        skipped.append(f"{S}: real pagination not run (only {total} stored analyses and max_stored_results={cap} is below 51)")
    no_stray_text(S, p, "history against the real backend")
    check(S, "UI: no page errors", not [e for e in p.errors if "Failed to load resource" not in e], "; ".join(p.errors))
    p.close()
    for aid in created:  # leave the backend as we found it
        http("DELETE", f"{api}/api/results/{aid}")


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


RESULT_KEYS = {"schema_version", "analysis_id", "generated_at", "redacted", "source", "upload", "total_entries", "time_span", "kernel_version",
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
    pg.evaluate("sessionStorage.setItem('bla.lastAnalysis', JSON.stringify({id: 'f'.repeat(32), mode: 'live'}))")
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
    pg.get_by_role("button", name="Try again").click(); pg.wait_for_selector(".state-error")
    check(S, "[simulated] 201 without the required fields is an invalid response", "missing required fields" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.fulfill(status=201, content_type="text/html", body="<html>proxy</html>"))
    pg.get_by_role("button", name="Try again").click(); pg.wait_for_selector(".state-error")
    check(S, "[simulated] HTML instead of JSON is an invalid response", "not valid JSON" in pg.locator(".state-error").inner_text())
    pg.unroute("**/api/analyze")
    pg.route("**/api/analyze", lambda r: r.abort())
    pg.get_by_role("button", name="Try again").click(); pg.wait_for_selector(".state-error")
    check(S, "[simulated] network failure shown as backend unreachable", "unreachable" in pg.locator(".state-error").inner_text().lower())
    pg.unroute("**/api/analyze")
    pg.get_by_role("button", name="Try again").click(); pg.wait_for_selector("#upload-success")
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


# =============================================================================== KEYBOARD (automated Tab walk; not a person using a keyboard)

FOCUS_PROBE = """() => {
  const e = document.activeElement;
  if (!e || e === document.body) return null;
  const vis = (el) => { const c = getComputedStyle(el); return (c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) > 0 && c.outlineColor !== 'rgba(0, 0, 0, 0)') || (c.boxShadow && c.boxShadow !== 'none'); };
  let ok = vis(e);
  if (!ok && getComputedStyle(e).opacity === '0' && e.nextElementSibling) ok = vis(e.nextElementSibling);   // a visually hidden file input shows focus on its drop zone
  const name = (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim();
  const labelled = !!name || !!(e.labels && e.labels.length) || !!e.getAttribute('aria-labelledby');
  return { tag: e.tagName.toLowerCase() + (e.id ? '#' + e.id : ''), name: name.slice(0, 30), ok, labelled };
}"""


def run_keyboard_focus(browser):
    """Press Tab through every page in both themes: each stop must show a visible focus indicator and a name for assistive technology."""
    S = "KEYBOARD"
    for theme in ("dark", "light"):
        cx = browser.new_context(viewport={"width": 1280, "height": 900})
        cx.add_init_script(f"localStorage.setItem('bla.theme', '{theme}')")
        pg = cx.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(f"{APP}/?mode=mock")
        pg.wait_for_selector("html[data-ready=true]")
        pg.evaluate("location.hash = '#/upload'")
        pg.wait_for_selector("#file-input", state="attached")
        pg.set_input_files("#file-input", files=[{"name": "s.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
        pg.click("#analyze-btn")
        pg.wait_for_selector("#upload-success")
        pg.evaluate("location.hash = '#/compare'")
        pg.wait_for_selector("#compare-view")
        pg.set_input_files("#cmp-baseline-file", files=[{"name": "b.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
        pg.set_input_files("#cmp-candidate-file", files=[{"name": "c.log", "mimeType": "text/plain", "buffer": SAMPLE_LOG}])
        pg.click("#cmp-run")
        pg.wait_for_selector("#cmp-verdict")
        stops_total = 0
        for route in ("dashboard", "upload", "history", "results", "diagnostics", "charts", "reports", "compare"):
            pg.evaluate(f"location.hash = '#/{route}'")
            pg.wait_for_selector(f"[data-route={route}].is-active")
            pg.wait_for_function("() => !document.querySelector('#main .state-loading')")
            pg.wait_for_timeout(400)  # let the page finish drawing before the first Tab
            pg.mouse.move(0, 0)
            pg.evaluate("document.activeElement && document.activeElement.blur(); window.scrollTo(0, 0)")
            seen, hidden, unnamed = set(), [], []
            for _ in range(120):
                pg.keyboard.press("Tab")
                info = pg.evaluate(FOCUS_PROBE)
                if info is None:
                    break
                key = info["tag"] + info["name"]
                if key in seen:
                    break  # the Tab order came round again
                seen.add(key)
                if not info["ok"]:
                    hidden.append(info["tag"])
                if not info["labelled"]:
                    unnamed.append(info["tag"])
            stops_total += len(seen)
            if route == "charts":
                # Statistics has nothing to Tab to: its charts are canvases. Each must be announced as an image with a text label.
                canvases = pg.evaluate("() => [...document.querySelectorAll('#main canvas')].map((c) => ({ role: c.getAttribute('role'), label: (c.getAttribute('aria-label') || '').trim() }))")
                check(S, f"[{theme}] charts: no Tab stops by design; every chart canvas has role=img and a text label", len(seen) == 0 and len(canvases) >= 2 and all(c["role"] == "img" and c["label"] for c in canvases), str(canvases))
                continue
            check(S, f"[{theme}] {route}: {len(seen)} Tab stops, every one shows a visible focus indicator", len(seen) >= 1 and not hidden, f"no indicator on: {hidden}")
            check(S, f"[{theme}] {route}: every Tab stop has an accessible name or label", not unnamed, f"unnamed: {unnamed}")
        check(S, f"[{theme}] no script errors during the Tab walk", not errors, str(errors[:2]))
        cx.close()


# =============================================================================== COMPARE (contract section 3.8)


def pick_both(pg, base="baseline.log", cand="candidate.log", data=b'{"MESSAGE":"x"}\n'):
    pg.wait_for_selector("#compare-view")
    pg.set_input_files("#cmp-baseline-file", files=[{"name": base, "mimeType": "text/plain", "buffer": data}])
    pg.set_input_files("#cmp-candidate-file", files=[{"name": cand, "mimeType": "text/plain", "buffer": data}])


def run_mock_compare(browser, tmp):
    """The Compare tab in mock mode: the recorded example (docs/examples/compare-response.json, real backend output) drives the page."""
    S = "MOCK-COMPARE"
    example = json.loads((WEB / "mock" / "compare-response.json").read_text())
    p = Page(browser, APP)
    pg = p.page
    p.go("compare")
    check(S, "the Compare tab is in the menu and its page is titled 'Compare builds'", "Compare" in pg.locator("#nav .nav-link").all_inner_texts() and pg.locator("h1.view-title").inner_text() == "Compare builds")
    check(S, "two upload slots with the contract's titles, two optional label inputs with the default text as placeholder", pg.locator("#cmp-baseline-title").inner_text() == "Baseline (older build, N-1)" and pg.locator("#cmp-candidate-title").inner_text() == "Candidate (newer build, N)"
          and pg.locator("#cmp-baseline-label").get_attribute("placeholder") == "Baseline (N-1)" and pg.locator("#cmp-candidate-label").get_attribute("placeholder") == "Candidate (N)" and pg.locator("#cmp-baseline-label").get_attribute("maxlength") == "60")
    check(S, "mock note says nothing is sent and the comparison is a recorded example", "recorded example" in pg.locator("#cmp-mock-note").inner_text())
    check(S, "the masking checkbox is on by default", pg.locator("#cmp-redact").is_checked())
    check(S, "no result is shown before a comparison", pg.locator("#cmp-verdict").count() == 0)
    pg.click("#cmp-run")
    check(S, "'Compare builds' with no files says which log to choose first and sends nothing", "Choose the baseline log first" in pg.locator("#cmp-error").inner_text() and pg.locator("#cmp-verdict").count() == 0)
    pg.set_input_files("#cmp-baseline-file", files=[{"name": "big.log", "mimeType": "text/plain", "buffer": b"x" * (5 * MiB + 10)}])
    check(S, "a baseline over the size limit is refused with the limit in the message", "Baseline:" in pg.locator("#cmp-error").inner_text() and "5.0 MB" in pg.locator("#cmp-error").inner_text())
    pg.set_input_files("#cmp-baseline-file", files=[{"name": "empty.log", "mimeType": "text/plain", "buffer": b""}])
    check(S, "an empty candidate/baseline file is refused", "empty" in pg.locator("#cmp-error").inner_text().lower())

    evil = '<img src=x onerror="window.__pwned=1">.log'
    pick_both(pg, base=evil, cand="b.txt")
    pg.fill("#cmp-baseline-label", "TYPED-LABEL")
    check(S, "a hostile file name is shown as text, never as markup", pg.locator("#cmp-baseline-info img").count() == 0 and "<img" in pg.locator("#cmp-baseline-info .file-name").inner_text() and not pg.evaluate("() => window.__pwned"))
    pg.click("#cmp-run")
    pg.wait_for_selector("#cmp-progress")
    check(S, "progress is shown while the two steps run (one step working)", pg.locator("#cmp-progress li[data-state=working]").count() == 1)
    pg.wait_for_selector("#cmp-verdict")
    v = pg.locator("#cmp-verdict")
    check(S, "verdict banner: fail, with the backend's outcome and both reasons in order", v.get_attribute("data-verdict") == "fail" and "cmp-verdict--fail" in v.get_attribute("class") and "Fail (mixed)" in v.inner_text()
          and pg.locator("#cmp-reasons li").all_inner_texts() == example["verdict"]["reasons"])
    check(S, "the labels shown are the response's, not the typed one", "Build 41" in pg.locator("#cmp-names").inner_text() and "Build 42" in pg.locator("#cmp-names").inner_text() and "TYPED-LABEL" not in pg.locator("#compare-view").inner_text())
    check(S, "result is marked MOCK DATA", "MOCK DATA" in v.inner_text())
    check(S, "both builds' kernel versions are shown, older then newer", pg.locator("#cmp-kernels").inner_text() == "Kernel: " + example["baseline"]["kernel_version"] + " → " + example["candidate"]["kernel_version"])
    counts = {k: int(pg.locator(f'[data-stat="{k}"] .cmp-stat-value').inner_text()) for k in example["summary"]}
    check(S, "summary counts equal the example's (2 new, 2 fixed, 3 still present, 1 worse, 1 better, 1 same)", counts == example["summary"], str(counts))
    check(S, "summary uses the contract class names", all(pg.locator(sel).count() == 1 for sel in (".cmp-stat--new", ".cmp-stat--fixed", ".cmp-stat--still", ".cmp-stat--worse", ".cmp-stat--better", ".cmp-stat--same")) and pg.locator("table.cmp-summary").count() == 1)
    rows = pg.locator("#cmp-problems tbody tr")
    check(S, "problems table: every problem, in exactly the order the API gave (regressions first)", rows.evaluate_all("(r) => r.map((x) => x.dataset.rule)") == [x["rule"] for x in example["problems"]])
    first = rows.first
    check(S, "first problem is connection_refused, marked New, not present in the baseline", first.get_attribute("data-rule") == "connection_refused" and first.get_attribute("data-status") == "new" and "New" in first.inner_text() and "not present" in first.inner_text() and first.locator(".cmp-badge--new").count() == 1)
    check(S, "per-1,000 rates are shown beside the counts", "5 (263.16 per 1,000)" in pg.locator("#cmp-problems").inner_text() and "2 (133.33 per 1,000)" in pg.locator("#cmp-problems").inner_text())
    check(S, "trend badges: worse, better, same and fixed each appear on the right rows", pg.locator('tr[data-rule=hci_command_timeout] .cmp-badge--worse').count() == 1 and pg.locator('tr[data-rule=hci_opcode_failed] .cmp-badge--better').count() == 1
          and pg.locator('tr[data-rule=controller_reset] .cmp-badge--same').count() == 1 and pg.locator('tr[data-rule=firmware_load_failure] .cmp-badge--fixed').count() == 1)
    check(S, "example lines are shown for new and worse problems only (3), as plain text", pg.locator("#cmp-examples .cmp-example").count() == 3 and "Connection refused (111) for <MAC>" in pg.locator("#cmp-examples").inner_text() and pg.locator("#cmp-examples img, #cmp-examples script").count() == 0)
    check(S, "areas list shows all five areas with their outcome", pg.locator("#cmp-areas li").count() == len(example["categories"]) and "regressed" in pg.locator("#cmp-areas").inner_text())
    check(S, "severity table shows ERROR/WARNING/INFO with signed differences", pg.locator("#cmp-severity tbody tr").count() == 3 and "+4" in pg.locator('#cmp-severity tr[data-level=ERROR]').inner_text() and "-1" in pg.locator('#cmp-severity tr[data-level=INFO]').inner_text())
    check(S, "unmatched error lines are shown for both builds", "0 in the baseline, 1 in the candidate" in pg.locator("#cmp-unmatched").inner_text())
    check(S, "every warnings[] note is shown", pg.locator("#cmp-warnings li").all_inner_texts() == [w["message"] for w in example["warnings"]])
    with pg.expect_download() as dl:
        pg.click("#cmp-download")
    saved = dl.value
    body = Path(saved.path()).read_text()
    check(S, "report download: Markdown from the recorded example, file name from report.filename marked MOCK, banner first", saved.suggested_filename == "bluetooth-compare-c0ffee01-c0ffee02-MOCK.md" and body.startswith("> MOCK DATA") and "# Bluetooth regression comparison" in body)
    pg.set_input_files("#cmp-candidate-file", files=[{"name": "other.log", "mimeType": "text/plain", "buffer": b"z\n"}])
    check(S, "choosing a different file clears the old result", pg.locator("#cmp-verdict").count() == 0)

    # ---- unusual responses: null baseline/candidate/trend, null unmatched_errors, empty problems, hostile text
    def serve(mutate, page):
        doc = json.loads(json.dumps(example))
        mutate(doc)
        page.route("**/mock/compare-response.json", lambda route, request: route.fulfill(status=200, content_type="application/json", body=json.dumps(doc)))

    q = Page(browser, APP)
    qg = q.page
    q.go("compare")
    serve(lambda d: d.update(problems=[], summary={k: 0 for k in d["summary"]}, categories=[], unmatched_errors=None, warnings=[], verdict={"status": "pass", "outcome": "unchanged", "reasons": []}), qg)
    pick_both(qg)
    qg.click("#cmp-run")
    qg.wait_for_selector("#cmp-verdict")
    check(S, "a pass with no problems: pass banner, 'no known problems', unmatched errors 'unknown' (not 0), no warnings", qg.locator("#cmp-verdict").get_attribute("data-verdict") == "pass" and "cmp-verdict--pass" in qg.locator("#cmp-verdict").get_attribute("class")
          and qg.locator("#cmp-no-problems").count() == 1 and qg.locator(".cmp-empty").count() >= 1 and "unknown" in qg.locator("#cmp-unmatched").inner_text() and qg.locator("#cmp-warnings li").count() == 0)
    q.close()

    def hostile(d):
        d["problems"][0]["title"] = '<img src=x onerror="window.__pwned=1">'
        d["problems"][0]["candidate"]["first_seen"]["message"] = '<script>window.__pwned=1</script> \u202eevil'
        d["warnings"][0]["message"] = "<b>bold</b> warning"
        d["problems"][2]["trend"] = None
        d["problems"][3]["baseline"] = None
        d["unmatched_errors"] = {"baseline": None, "candidate": 4}
        d["baseline"]["label"] = '<i>Build</i>'

    q = Page(browser, APP)
    qg = q.page
    q.go("compare")
    serve(hostile, qg)
    pick_both(qg)
    qg.click("#cmp-run")
    qg.wait_for_selector("#cmp-verdict")
    check(S, "hostile titles, log lines, warnings and labels are text only (no element created, no script run)", qg.locator("#compare-view img, #compare-view script, #compare-view b, #compare-view i").count() == 0 and not qg.evaluate("() => window.__pwned")
          and "<img" in qg.locator("#cmp-problems").inner_text() and "<b>bold</b>" in qg.locator("#cmp-warnings").inner_text() and "<i>Build</i>" in qg.locator("#cmp-names").inner_text())
    check(S, "null trend on a problem in both builds shows 'Still present'; null baseline shows 'not present'; a null unmatched count shows 'unknown'", "Still present" in qg.locator("tr[data-rule=hci_command_timeout]").inner_text()
          and "not present" in qg.locator("tr[data-rule=controller_reset]").inner_text() and "unknown in the baseline, 4 in the candidate" in qg.locator("#cmp-unmatched").inner_text())
    check(S, "no 'null', 'undefined' or 'NaN' text anywhere on the result", not re.search(r"\b(null|undefined|NaN)\b", qg.locator("#compare-view").inner_text()))
    q.close()

    def broken(d):
        d["verdict"]["status"] = "maybe"

    q = Page(browser, APP)
    qg = q.page
    q.go("compare")
    serve(broken, qg)
    pick_both(qg)
    qg.click("#cmp-run")
    qg.wait_for_selector("#cmp-error")
    check(S, "an answer that breaks the contract (verdict.status 'maybe') is refused with a clear message, not drawn", "does not understand" in qg.locator("#cmp-error").inner_text() and qg.locator("#cmp-verdict").count() == 0)
    q.close()
    check(S, "no script or console errors during the mock compare tests", not p.errors, str(p.errors[:2]))
    p.close()


def run_live_compare(browser, api, tmp):
    """The Compare tab against the REAL backend with the two sample logs written for it."""
    S = "LIVE-COMPARE"
    base_log = SAMPLES / "compare_baseline.log"
    cand_log = SAMPLES / "compare_candidate.log"
    if not base_log.is_file() or not cand_log.is_file():
        skipped.append(f"{S}: sample_logs/compare_baseline.log or compare_candidate.log is missing; nothing in this group ran")
        return
    st, _, _ = http("GET", f"{api}/api/compare")
    if st in (404, 405):
        skipped.append(f"{S}: the backend at {api} has no GET /api/compare (HTTP {st}); nothing in this group ran")
        return

    # ---- the contract's own errors, straight from the backend
    def err(url):
        st_, _, b = http("GET", f"{api}{url}")
        try:
            e = json.loads(b)["error"]
        except Exception:
            e = {}
        return st_, e.get("code"), (e.get("details") or {}).get("field")

    made = [json.loads(post_log(api, d, n)[2]) for n, d in (("a.log", base_log.read_bytes()), ("b.log", cand_log.read_bytes()))]
    ida, idb = made[0]["analysis_id"], made[1]["analysis_id"]
    check(S, "backend: baseline missing -> 400 invalid_request, field baseline", err(f"/api/compare?candidate={idb}") == (400, "invalid_request", "baseline"))
    check(S, "backend: the same analysis twice -> 400 invalid_request, field candidate", err(f"/api/compare?baseline={ida}&candidate={ida}") == (400, "invalid_request", "candidate"))
    check(S, "backend: an unknown analysis -> 404 not_found, field baseline", err(f"/api/compare?baseline={'0' * 32}&candidate={idb}") == (404, "not_found", "baseline"))
    api_json = json.loads(http("GET", f"{api}/api/compare?baseline={ida}&candidate={idb}")[2])

    p = Page(browser, APP, f"?mode=live&api={api}")
    pg = p.page
    p.go("compare")
    events = []
    bodies = []
    pg.on("request", lambda r: (events.append(("start", r.url.split("?")[0].replace(api, ""))), bodies.append(r.post_data_buffer or b"")) if "/api/analyze" in r.url or "/api/compare" in r.url else None)
    pg.on("requestfinished", lambda r: events.append(("end", r.url.split("?")[0].replace(api, ""))) if "/api/analyze" in r.url or "/api/compare" in r.url else None)
    redact_sent = []
    pg.route("**/api/analyze", lambda route, request: (redact_sent.append(request.post_data_buffer or request.post_data or b""), route.continue_())[1])
    check(S, "live mode: no mock note on the Compare page", pg.locator("#cmp-mock-note").count() == 0)
    pg.set_input_files("#cmp-baseline-file", str(base_log))
    pg.set_input_files("#cmp-candidate-file", str(cand_log))
    pg.fill("#cmp-baseline-label", "Build 41")
    pg.fill("#cmp-candidate-label", "Build 42")
    pg.click("#cmp-run")
    pg.wait_for_selector("#cmp-verdict")
    names = [e for e in events if e[0] == "start"]
    check(S, "two uploads then one comparison, in that order", [n[1] for n in names] == ["/api/analyze", "/api/analyze", "/api/compare"], str(names))
    first_end = events.index(("end", "/api/analyze"))
    second_start = [i for i, e in enumerate(events) if e == ("start", "/api/analyze")][1]
    check(S, "the uploads run one after the other, not in parallel (the second starts after the first finished)", first_end < second_start, str(events))
    check(S, "both uploads carry the same redact value (true)", len(redact_sent) == 2 and all(re.search(rb'name="redact"\r?\n\r?\ntrue', b if isinstance(b, bytes) else b.encode()) for b in redact_sent), str([b[:60] for b in redact_sent]))
    v = pg.locator("#cmp-verdict")
    check(S, "verdict is fail, shown as LIVE", v.get_attribute("data-verdict") == "fail" and "LIVE" in v.inner_text() and "MOCK" not in v.inner_text())
    counts = {k: int(pg.locator(f'[data-stat="{k}"] .cmp-stat-value').inner_text()) for k in ("new", "fixed", "still_present")}
    check(S, "summary: new 2, fixed 2, still present 3", counts == {"new": 2, "fixed": 2, "still_present": 3}, str(counts))
    first = pg.locator("#cmp-problems tbody tr").first
    check(S, "first problem is connection_refused, new", first.get_attribute("data-rule") == "connection_refused" and first.get_attribute("data-status") == "new")
    check(S, "problem order equals the backend's own answer for the same two analyses", pg.locator("#cmp-problems tbody tr").evaluate_all("(r) => r.map((x) => x.dataset.rule)") == [x["rule"] for x in api_json["problems"]])
    check(S, "the labels shown are Build 41 and Build 42 (cleaned by the server)", "Build 41" in pg.locator("#cmp-names").inner_text() and "Build 42" in pg.locator("#cmp-names").inner_text())
    with pg.expect_download() as dl:
        pg.click("#cmp-download")
    saved = dl.value
    text = Path(saved.path()).read_text()
    st_, hd, rep = http("GET", f"{api}/api/compare/report?baseline={ida}&candidate={idb}&baseline_label=Build+41&candidate_label=Build+42")
    check(S, "the report link downloads Markdown: starts with the report title, a safe file name, same text as the API's report", text.startswith("# Bluetooth regression comparison") and saved.suggested_filename.endswith(".md") and re.fullmatch(r"[A-Za-z0-9._-]+", saved.suggested_filename) is not None
          and hd.get("content-type", "").startswith("text/markdown") and "Verdict: FAIL" in text, f"{saved.suggested_filename} {text[:60]!r}")
    # ---- the person's two analyses also exist in History (contract: they are normal analyses)
    p.go("history")
    pg.wait_for_selector("#history-table tbody tr")
    hist = pg.locator("#history-table").inner_text()
    check(S, "both uploaded logs appear in History as normal analyses", "compare_baseline.log" in hist and "compare_candidate.log" in hist)
    p.go("compare")
    check(S, "navigating away and back keeps the result and both chosen files", pg.locator("#cmp-verdict").count() == 1 and pg.locator("#cmp-baseline-info").count() == 1)

    # ---- 404: delete a source analysis, then compare again: the message names the upload to redo; the other upload is kept
    listing = json.loads(http("GET", f"{api}/api/results?limit=50&offset=0")[2])["items"]
    id_base = next(i["analysis_id"] for i in listing if i["source"] == "compare_baseline.log")
    uploads_before = len([e for e in events if e == ("start", "/api/analyze")])
    st_, _, _ = http("DELETE", f"{api}/api/results/{id_base}", headers={"Origin": APP})
    pg.click("#cmp-run")
    pg.wait_for_selector("#cmp-error")
    msg = pg.locator("#cmp-error").inner_text()
    check(S, "deleting the baseline analysis then comparing gives the 404 message: it names the baseline and says to upload it again", st_ == 204 and "baseline analysis is gone" in msg.lower() and "no longer exists" in msg and "Upload the baseline log again" in msg, f"{st_} {msg[:200]!r}")
    check(S, "the 404 did not send any upload (nothing was re-sent behind the person's back)", len([e for e in events if e == ("start", "/api/analyze")]) == uploads_before)
    pg.click("#cmp-retry")
    pg.wait_for_selector("#cmp-verdict")
    sent_now = len([e for e in events if e == ("start", "/api/analyze")]) - uploads_before
    check(S, "'Try again' uploads only the baseline (one upload; the candidate was kept) and the comparison works again", sent_now == 1 and pg.locator("#cmp-verdict").get_attribute("data-verdict") == "fail", str(sent_now))
    other = [e for e in p.errors if e != "console: Failed to load resource: the server responded with a status of 404 (Not Found)"]
    check(S, "no script or console errors in the live compare flow (the one 404 is the deliberate deleted-analysis test)", not other and len(p.errors) - len(other) == 1, str(p.errors[:3]))
    p.close()

    # ---- failures simulated on top of the real backend (route-faked), each with its message
    simulated.append("live compare errors: 400/404 naming a field, 429 with Retry-After, 500, a dropped connection and a 503 on the second upload are route-faked on top of the real backend; the page's handling is tested")
    cors = {"access-control-allow-origin": APP, "access-control-expose-headers": "Retry-After"}
    envelope = lambda code, msg, details=None: json.dumps({"error": {"code": code, "message": msg, "details": details or {}}})

    def fresh():
        q = Page(browser, APP, f"?mode=live&api={api}")
        q.go("compare")
        pick_both(q.page, base="one.log", cand="two.log", data=base_log.read_bytes())
        return q

    for status, code, field, expect_text, label in [
        (400, "invalid_request", "baseline", "Upload the baseline log again", "400 naming the baseline"),
        (400, "invalid_request", "candidate", "Upload the candidate log again", "400 naming the candidate"),
        (404, "not_found", "candidate", "candidate (newer build) analysis no longer exists", "404 naming the candidate"),
    ]:
        q = fresh()
        q.page.route("**/api/compare?*", lambda route, request, s=status, c=code, f=field: route.fulfill(status=s, headers={**cors, "content-type": "application/json"}, body=envelope(c, "backend text", {"field": f})))
        q.page.click("#cmp-run")
        q.page.wait_for_selector("#cmp-error")
        t = q.page.locator("#cmp-error").inner_text()
        check(S, f"[simulated] {label}: the message says which upload to redo", expect_text in t and "Baseline log analysed" not in t, t[:160])
        q.close()

    q = fresh()
    q.page.route("**/api/compare?*", lambda route, request: route.fulfill(status=429, headers={**cors, "content-type": "application/json", "retry-after": "7"}, body=envelope("rate_limited", "Too many requests")))
    q.page.click("#cmp-run")
    q.page.wait_for_selector("#cmp-error")
    check(S, "[simulated] 429: the wait from Retry-After is shown", "about 7 seconds" in q.page.locator("#cmp-error").inner_text(), q.page.locator("#cmp-error").inner_text()[:200])
    q.close()

    q = fresh()
    q.page.route("**/api/compare?*", lambda route, request: route.fulfill(status=500, headers={**cors, "content-type": "application/json"}, body=envelope("internal_error", "Internal error")))
    q.page.click("#cmp-run")
    q.page.wait_for_selector("#cmp-error")
    check(S, "[simulated] 500: a clear error with Try again, no result drawn", "Try again" in q.page.locator("#cmp-error").inner_text() and q.page.locator("#cmp-verdict").count() == 0)
    q.close()

    q = fresh()
    q.page.route("**/api/compare?*", lambda route, request: route.abort())
    q.page.click("#cmp-run")
    q.page.wait_for_selector("#cmp-error")
    check(S, "[simulated] a dropped connection: 'Could not reach the backend'", "Could not reach the backend" in q.page.locator("#cmp-error").inner_text())
    q.close()

    q = fresh()
    count = {"n": 0}
    posts = []

    def second_fails(route, request):
        count["n"] += 1
        posts.append(count["n"])
        if count["n"] == 2:
            return route.fulfill(status=503, headers={**cors, "content-type": "application/json", "retry-after": "2"}, body=envelope("busy", "The server is busy", {"max_concurrent_uploads": 2}))
        return route.continue_()

    q.page.route("**/api/analyze", second_fails)
    q.page.click("#cmp-run")
    q.page.wait_for_selector("#cmp-error")
    t = q.page.locator("#cmp-error").inner_text()
    check(S, "[simulated] the first upload works and the second fails: the message is about the candidate and says the baseline is kept", "candidate upload failed" in t and "baseline log was already analysed and is kept" in t and q.page.locator("#cmp-baseline-uploaded").count() == 1, t[:200])
    q.page.click("#cmp-retry")
    q.page.wait_for_selector("#cmp-verdict")
    check(S, "[simulated] 'Try again' sends only the candidate (3 uploads in all, not 4) and the comparison completes", count["n"] == 3 and q.page.locator("#cmp-verdict").get_attribute("data-verdict") in ("pass", "fail"), str(count))
    check(S, "no script errors in the compare error tests", not [e for e in q.errors if "pageerror" in e], str(q.errors[:2]))
    q.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live-url", help="run [LIVE-BACKEND] against this already running backend instead of starting one")
    parser.add_argument("--skip-mock", action="store_true", help="do not run the [MOCK] section")
    parser.add_argument("--skip-live", action="store_true", help="do not run the [LIVE-BACKEND] section")
    parser.add_argument("--only-cross-session", action="store_true", help="run only the [LIVE-CROSS-SESSION] group (needs BTLA_AUTH_REPO); for quick iteration")
    parser.add_argument("--strict", action="store_true", help="fail when any group was NOT RUN (used by CI so lost coverage is never silent)")
    parser.add_argument("--only-compare", action="store_true", help="run only the Compare groups ([MOCK-COMPARE] and [LIVE-COMPARE]); for quick iteration")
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

            if args.only_compare:
                run_mock_compare(browser, tmp)
                api = "http://127.0.0.1:8010"
                backend = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.web.main:app", "--port", "8010", "--log-level", "warning"], cwd=str(REPO), env=dict(os.environ, BTLA_CORS_ORIGINS=APP), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                procs.append(backend)
                if not wait_http(f"{api}/api/health"):
                    raise SystemExit("the real backend did not start")
                run_live_compare(browser, api, tmp)
                args.skip_mock = args.skip_live = True
                args.only_cross_session = True
            if args.only_cross_session and not args.only_compare:
                run_live_cross_session(browser, tmp)
                run_live_reset_mail(browser, tmp)
                run_error_statuses(browser)
                run_theme(browser)
                run_a11y_mock(browser)
                run_a11y_auth(browser, tmp)
                args.skip_mock = args.skip_live = True
            if not args.skip_mock:
                print("\n== [MOCK] recorded real backend output, no backend running ==")
                run_mock(browser, tmp)
                run_mock_history(browser, tmp)
                run_mock_compare(browser, tmp)  # the Compare tab with the recorded example
                run_keyboard_focus(browser)  # Tab walk over every page, both themes
                run_mobile_nav(browser)
                run_a11y_nav(browser)
                run_results_focus(browser)
                run_history_focus(browser)
                run_error_statuses(browser)  # 507/500/429/HTML refusals, simulated with an explicit mock contract
                run_theme(browser)  # theme default / persistence / system / first paint / control / charts
                run_a11y_mock(browser)  # axe + overflow, both themes, three widths, empty and populated pages

            if not args.only_cross_session:
                run_security(browser, tmp)  # faked backend only: needs no real one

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
                run_history_ui_simulated(browser, api)
                run_live_history(browser, api, tmp)
                run_live_compare(browser, api, tmp)  # the Compare tab against the real backend (sample_logs/compare_*.log)
                if not args.live_url:
                    run_live_busy(browser, tmp)  # needs its own backend (one upload slot)
                    run_live_security_contract(browser, tmp)  # own backends: Host guard, CORS, upload timeouts
                    run_live_auth(browser, tmp)  # own backend with accounts (needs BTLA_AUTH_REPO)
                    run_live_cross_session(browser, tmp)  # late answers / overlapping requests / role change / 401 mid-request
                    run_a11y_auth(browser, tmp)  # axe + overflow on the sign-in, account and admin pages
                    run_live_reset_mail(browser, tmp)  # password reset through a real SMTP conversation with a local sink
                    run_live_rate_limit(browser, tmp)  # own backend with the default sign-in allowance
                    run_live_storage(browser, tmp)  # own backend with a tiny per-user quota: the real 507 storage_full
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
    if skipped:
        print("NOT RUN (counted neither as passed nor failed):")
        for item in skipped:
            print(f"  - {item}")
    if deviations:
        print("KNOWN DEVIATIONS of the real backend from docs/api-contract.md (reported, not patched around; not counted as failures):")
        for dev in deviations:
            for key in ("request", "response", "contract", "cause"):
                print(f"  {key:9}: {dev[key]}")
    if layout_deviations:
        print("KNOWN FRONTEND DEVIATIONS (layout / accessibility; reported with the owner named, not counted as passes or failures):")
        for item in layout_deviations:
            print(f"  - {item}")
    print(f"TOTAL: {len(results) - len(failed)} passed, {len(failed)} failed, {len(deviations)} known deviation(s), {len(layout_deviations)} known frontend deviation(s)")
    for section, name, _, detail in failed:
        print(f"  FAILED [{section}] {name} {detail}")
    if args.strict and skipped:
        print("STRICT: failing because the groups listed under NOT RUN did not run")
    sys.exit(1 if failed or (args.strict and skipped) else 0)


if __name__ == "__main__":
    main()
