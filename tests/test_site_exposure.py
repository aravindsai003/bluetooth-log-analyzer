"""Which files of the repository's ``web/`` folder the server makes public.

``python -m src.web`` used to serve every file under ``web/``: the tests, the hand-off notes, the
component-kit demo, the fixture generator and the READMEs, none of which the app loads. These tests
pin down the allowlist (``src.web.site.PUBLIC_SITE_RULES``) from both sides:

* every file the app really loads is public (found by reading the app's own references), so the
  allowlist cannot silently break the site;
* nothing else is public, so a new file does not become public by accident;
* the real launcher serves the real folder that way, over HTTP, including odd spellings of paths.
"""

import asyncio
import json
import re
from pathlib import Path, PurePosixPath

import pytest
from fastapi.testclient import TestClient

from src.config import Settings
from src.web.app import create_app
from src.web.site import PUBLIC_SITE_RULES, SiteRules

WEB = Path(__file__).resolve().parents[1] / "web"

# Files that are public although no script, page or style sheet names them directly.
#  - the demo fixtures named by web/mock/index.json, which api.js reads by name when the app is in
#    demo mode (its default). Only the files that index names count: an extra file dropped into
#    web/mock/ is not "a fixture", so the tests below flag it instead of waving it through;
#  - the two licence files that travel with the vendored chart library and font.
LICENCES = {"vendor/chart.js-LICENSE.md", "vendor/fonts/LICENSE-Inter.txt"}


def url_of(relative: str) -> str:
    return "/" + relative


def all_files():
    return sorted(
        path.relative_to(WEB).as_posix() for path in WEB.rglob("*") if path.is_file()
    )


def resolve(reference: str, referrer: str) -> str:
    """The web-root-relative file a reference inside ``referrer`` points to."""
    base = PurePosixPath(referrer).parent
    parts = []
    for part in (base / reference).parts:
        if part == "..":
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def references(relative: str):
    """Relative files that ``relative`` loads, read from the file itself."""
    if not relative.endswith((".html", ".css", ".js")):
        return []  # fonts and other binary files load nothing
    text = (WEB / relative).read_text(encoding="utf-8")
    found = []
    if relative.endswith(".html"):
        found += re.findall(r'(?:src|href)="([^"#:]+)"', text)
    elif relative.endswith(".css"):
        found += re.findall(r'@import\s+url\("([^"]+)"\)', text)
        found += [u for u in re.findall(r'url\("([^"]+)"\)', text) if not u.startswith("data:")]
    elif relative.endswith(".js") and not relative.startswith("vendor/"):
        found += re.findall(r"""\bfrom\s+['"](\.[^'"]+)['"]""", text)
        found += re.findall(r"""\bimport\(\s*['"](\.[^'"]+)['"]\s*\)""", text)
    return [resolve(reference, relative) for reference in found]


def files_the_app_loads():
    """Walk the app from ``index.html`` and collect every file it pulls in."""
    seen, todo = set(), ["index.html"]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        assert (WEB / current).is_file(), f"{current} is referenced but does not exist"
        seen.add(current)
        todo.extend(references(current))
    return seen


def mock_files():
    """``mock/index.json`` and every file it names (health, each fixture and its report)."""
    index = json.loads((WEB / "mock" / "index.json").read_text(encoding="utf-8"))
    named = {"index.json", index["health"]}
    for name, fixture in index["fixtures"].items():
        named |= {f"{name}.json", fixture["report_file"]}
    # The Compare tab reads these two by name (web/js/api.js, fetchMockFile), not through index.json.
    named |= {"compare-response.json", "compare-report.md"}
    return {f"mock/{name}" for name in named}


def unexpected_public(files):
    """Public files among ``files`` that the app does not need."""
    expected = files_the_app_loads() | mock_files() | LICENCES
    return sorted(f for f in files if PUBLIC_SITE_RULES.allows(url_of(f)) and f not in expected)


def asgi_status(app, path, root_path=""):
    """Status of one GET sent straight to the ASGI app, with the path exactly as written.

    (An HTTP test client rewrites a path such as ``//x`` into a host name, so it cannot send one.)
    """

    async def run():
        sent, asked = [], []

        async def receive():
            if not asked:
                asked.append(True)
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(3600)  # a client that stays connected until the response is done

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": root_path,
            "query_string": b"", "headers": [(b"host", b"localhost")],
            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8000),
        }
        await asyncio.wait_for(app(scope, receive, send), 10)
        return sent[0]["status"]

    return asyncio.run(run())


# --- the rules themselves ------------------------------------------------------


def test_rules_need_at_least_one_pattern_and_absolute_patterns():
    with pytest.raises(ValueError, match="at least one"):
        SiteRules([])
    with pytest.raises(ValueError, match="start with"):
        SiteRules(["css/.*"])


def test_a_pattern_must_match_the_whole_path():
    rules = SiteRules([r"/css/[a-z]+\.css"])

    assert rules.allows("/css/app.css")
    assert not rules.allows("/css/app.css/")
    assert not rules.allows("/css/app.css.bak")
    assert not rules.allows("/x/css/app.css")
    assert not rules.allows("/css/app.css?x")


@pytest.mark.parametrize(
    "path",
    [
        "/css/../tests/unit/api.test.mjs",
        "/js/../../src/config.py",
        "/js/components/../../tests/e2e/run_e2e.py",
        "/css//kit/kit.css",
        "/css/kit/kit.css",
        "/js/.hidden.js",
        "/css/.hidden.css",
        "/CSS/style.css",
        "/Index.html",
        "/js/app.js ",
        "/js/app.js\x00.md",
        "/js/app.js/../../README.md",
        "\\js\\app.js",
        "",
    ],
)
def test_odd_spellings_are_never_public(path):
    assert not PUBLIC_SITE_RULES.allows(path)


# --- the allowlist against the real web/ folder --------------------------------


def test_every_file_the_app_loads_is_public():
    missing = sorted(f for f in files_the_app_loads() if not PUBLIC_SITE_RULES.allows(url_of(f)))

    assert missing == [], f"the app loads these files but the allowlist hides them: {missing}"


def test_the_crawl_really_finds_the_app():
    """Guards the guard: if the crawl found nothing, the test above would pass for no reason."""
    loaded = files_the_app_loads()

    assert {"index.html", "css/style.css", "css/a11y.css", "js/app.js", "js/upload.js",
            "vendor/chart.umd.js", "vendor/fonts/inter-latin-wght-normal.woff2",
            "js/components/theme-control.js", "js/theme-init.js"} <= loaded
    assert len(loaded) >= 30


def test_nothing_is_public_except_what_the_app_needs():
    public = {f for f in all_files() if PUBLIC_SITE_RULES.allows(url_of(f))}
    expected = files_the_app_loads() | mock_files() | LICENCES

    assert unexpected_public(all_files()) == [], "public but not needed by the app"
    assert expected - public == set(), f"needed but not public: {sorted(expected - public)}"


def test_an_extra_file_in_the_demo_folder_is_flagged_not_waved_through():
    """The check above must notice a stray file that the patterns would happily serve."""
    stray = ["mock/internal-notes.md", "mock/dump.json", "js/scratch.js", "css/old.css"]

    assert unexpected_public(all_files() + stray) == sorted(stray)


def test_the_demo_fixtures_named_by_the_index_exist_and_are_public():
    index = json.loads((WEB / "mock" / "index.json").read_text(encoding="utf-8"))
    named = {index["health"]} | {f["report_file"] for f in index["fixtures"].values()}
    named |= {f"{name}.json" for name in index["fixtures"]}

    for name in named:
        assert (WEB / "mock" / name).is_file(), name
        assert PUBLIC_SITE_RULES.allows(f"/mock/{name}"), name


@pytest.mark.parametrize(
    "relative",
    [
        "tests/e2e/run_e2e.py",
        "tests/unit/api.test.mjs",
        "tests/MANUAL_QA.md",
        "docs/ATLAS-HANDOFF.md",
        "dev/make_mock_fixtures.py",
        "css/kit/index.html",
        "css/kit/kit.js",
        "css/kit/kit.css",
        "css/README.md",
        "css/INTEGRATION.md",
        "README.md",
        "API_CONTRACT.md",
    ],
)
def test_internal_files_exist_and_are_not_public(relative):
    """The files that were exposed before exist (so this does not pass for a missing name)."""
    assert (WEB / relative).is_file()
    assert not PUBLIC_SITE_RULES.allows(url_of(relative))


# --- over HTTP, the way the launcher serves it ---------------------------------


@pytest.fixture()
def real_site():
    app = create_app(Settings(), web_dir=WEB, site_rules=PUBLIC_SITE_RULES)
    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


def assert_plain_404(response):
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "Traceback" not in response.text


@pytest.mark.parametrize("relative", sorted(files_the_app_loads() | LICENCES))
def test_each_public_file_is_served(real_site, relative):
    response = real_site.get(url_of(relative))

    assert response.status_code == 200, relative
    assert response.content == (WEB / relative).read_bytes()


def test_the_home_page_and_demo_fixtures_are_served(real_site):
    assert real_site.get("/").status_code == 200
    for name in sorted(mock_files()):
        assert real_site.get(url_of(name)).status_code == 200, name


@pytest.mark.parametrize(
    "path",
    [
        "/tests/e2e/run_e2e.py",
        "/tests/unit/security.test.mjs",
        "/tests/MANUAL_QA.md",
        "/docs/ATLAS-HANDOFF.md",
        "/dev/make_mock_fixtures.py",
        "/css/kit/",
        "/css/kit/index.html",
        "/css/kit/kit.js",
        "/css/README.md",
        "/css/INTEGRATION.md",
        "/README.md",
        "/API_CONTRACT.md",
        "/tests/",
        "/docs/",
        "/dev/",
    ],
)
def test_internal_paths_look_exactly_like_missing_ones(real_site, path):
    denied = real_site.get(path)
    missing = real_site.get("/this-does-not-exist.txt")

    assert_plain_404(denied)
    assert denied.json() == missing.json()


@pytest.mark.parametrize(
    "path",
    [
        "/css/../tests/e2e/run_e2e.py",
        "/css/%2e%2e/tests/e2e/run_e2e.py",
        "/%2e%2e/src/config.py",
        "/js/..%2f..%2fsrc%2fconfig.py",
        "/CSS/kit/index.html",
        "/css/KIT/index.html",
        "/TESTS/e2e/run_e2e.py",
        "/tests/e2e/run_e2e.py/",
        "/.git/config",
        "/js/.hidden.js",
    ],
)
def test_odd_spellings_do_not_reach_internal_files(real_site, path):
    response = real_site.get(path)

    assert response.status_code in (400, 404), path
    assert "run_e2e" not in response.text and "make_mock_fixtures" not in response.text
    assert "BTLA" not in response.text


@pytest.mark.parametrize(
    "path",
    ["//tests/e2e/run_e2e.py", "//js/app.js", "/js//app.js", "/css//kit/kit.js", "/tests//e2e/run_e2e.py"],
)
def test_double_slash_paths_are_not_public(path):
    app = create_app(Settings(), web_dir=WEB, site_rules=PUBLIC_SITE_RULES)

    assert asgi_status(app, path) == 404


def test_the_rules_apply_to_the_path_below_a_root_path_prefix():
    """Behind a URL prefix the page's files must still be served, and the hidden ones still not."""
    app = create_app(Settings(), web_dir=WEB, site_rules=PUBLIC_SITE_RULES)

    assert asgi_status(app, "/btla/js/app.js", root_path="/btla") == 200
    assert asgi_status(app, "/btla/", root_path="/btla") == 200
    # The bare prefix is the home page; the file server answers it with its usual redirect to the
    # trailing-slash form rather than a 404.
    assert asgi_status(app, "/btla", root_path="/btla") in (200, 307)
    assert asgi_status(app, "/btla/tests/e2e/run_e2e.py", root_path="/btla") == 404
    assert asgi_status(app, "/btla/css/kit/index.html", root_path="/btla") == 404
    # A path that only looks like it starts with the prefix is not under it.
    assert asgi_status(app, "/btlaX/js/app.js", root_path="/btla") == 404


def test_other_methods_on_internal_paths_do_not_reveal_them(real_site):
    assert_plain_404(real_site.post("/tests/e2e/run_e2e.py", data={"a": "b"}))
    assert_plain_404(real_site.delete("/docs/ATLAS-HANDOFF.md"))
    assert real_site.head("/tests/e2e/run_e2e.py").status_code == 404


def test_public_files_stay_read_only_and_head_works(real_site):
    assert real_site.post("/js/app.js", data={"a": "b"}).status_code == 405
    head = real_site.head("/js/app.js")
    assert head.status_code == 200 and head.content == b""


def test_the_api_is_not_affected(real_site):
    health = real_site.get("/api/health")

    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert real_site.get("/api/analyze").status_code == 405
    assert real_site.get("/api/tests/e2e").status_code == 404


def test_a_wrong_host_is_still_refused_for_a_public_file():
    app = create_app(Settings(), web_dir=WEB, site_rules=PUBLIC_SITE_RULES)
    rebinding = TestClient(app, base_url="http://evil.example", raise_server_exceptions=False)

    assert rebinding.get("/js/app.js").status_code == 403
    assert rebinding.get("/tests/e2e/run_e2e.py").status_code == 403


def test_without_rules_every_file_is_still_served(tmp_path):
    """The layer is generic: rules are opt-in, which is what its other tests rely on."""
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "index.html").write_text("<title>x</title>", encoding="utf-8")
    (folder / "notes.md").write_text("notes", encoding="utf-8")
    app = create_app(Settings(), web_dir=folder)
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)

    assert client.get("/notes.md").status_code == 200


# --- the real launcher ---------------------------------------------------------


def launched_app(monkeypatch, argv):
    import uvicorn

    from src.web.__main__ import main

    captured = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: captured.append(app))
    assert main(argv) == 0
    return TestClient(captured[0], base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def test_the_launcher_serves_only_the_public_files(monkeypatch):
    client = launched_app(monkeypatch, ["--in-memory"])

    assert client.get("/").status_code == 200
    assert client.get("/js/app.js").status_code == 200
    assert client.get("/vendor/chart.umd.js").status_code == 200
    for hidden in ("/tests/e2e/run_e2e.py", "/docs/ATLAS-HANDOFF.md", "/css/kit/index.html",
                   "/dev/make_mock_fixtures.py", "/README.md", "/API_CONTRACT.md"):
        assert_plain_404(client.get(hidden))


def test_the_launcher_applies_the_same_rules_when_remote_access_is_allowed(monkeypatch):
    client = launched_app(monkeypatch, ["--in-memory", "--allow-remote", "--host", "127.0.0.1"])

    assert client.get("/js/app.js").status_code == 200
    assert_plain_404(client.get("/tests/e2e/run_e2e.py"))
