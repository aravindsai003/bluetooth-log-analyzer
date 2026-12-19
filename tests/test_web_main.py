"""Tests for the one-command launcher (src/web/__main__.py).

Only the parts that do not need FastAPI run here; serving real requests is
covered by tests/test_api.py and the CI smoke test.
"""

import pytest

from src.web import __main__ as launcher


def test_defaults_listen_on_this_computer_only():
    args = launcher.build_parser().parse_args([])

    assert args.host == "127.0.0.1"
    assert args.port == 8000
    assert args.api_only is False


def test_options_are_read():
    args = launcher.build_parser().parse_args(["--host", "0.0.0.0", "--port", "9001", "--api-only"])

    assert (args.host, args.port, args.api_only) == ("0.0.0.0", 9001, True)


@pytest.mark.parametrize("bad", ["0", "65536", "-1", "abc", "80.5", ""])
def test_a_bad_port_is_refused(bad, capsys):
    with pytest.raises(SystemExit) as exit_info:
        launcher.build_parser().parse_args(["--port", bad])

    assert exit_info.value.code == 2
    assert "port" in capsys.readouterr().err


def test_startup_text_gives_the_live_url():
    lines = launcher.startup_lines("127.0.0.1", 8000, api_only=False)

    assert "http://127.0.0.1:8000/?mode=live" in lines[0]
    assert "http://127.0.0.1:8000/api/health" in lines[1]
    assert not any(line.startswith("WARNING") for line in lines)


def test_startup_text_for_api_only_has_no_site_url():
    lines = launcher.startup_lines("127.0.0.1", 8000, api_only=True)

    assert lines == ["Bluetooth Log Analyzer API: http://127.0.0.1:8000/api/health"]


def test_listening_everywhere_shows_a_usable_address_and_a_warning():
    lines = launcher.startup_lines("0.0.0.0", 8123, api_only=False)

    assert "http://127.0.0.1:8123/?mode=live" in lines[0]  # not http://0.0.0.0
    assert lines[-1].startswith("WARNING")
    assert "no login" in lines[-1]


def test_the_default_web_folder_is_the_repositorys_web_app():
    folder = launcher.default_web_dir()

    assert (folder / "index.html").is_file()
    assert folder.name == "web"


# --- where analyses are saved --------------------------------------------------

def test_by_default_analyses_go_to_the_history_database():
    settings = launcher.build_settings(in_memory=False, env={})

    assert settings.db_path == "~/.local/share/bluetooth-log-analyzer/analyses.db"
    assert (settings.store_max_items, settings.store_ttl_seconds) == (1000, 30 * 24 * 3600)


def test_the_environment_can_choose_another_database_or_files():
    mine = launcher.build_settings(in_memory=False, env={"BTLA_DB_PATH": "/mine.db"})
    files = launcher.build_settings(in_memory=False, env={"BTLA_STORE_DIR": "/files"})

    assert mine.db_path == "/mine.db"
    assert files.db_path is None and files.store_dir == "/files"


def test_in_memory_ignores_the_environment_and_the_default():
    settings = launcher.build_settings(
        in_memory=True, env={"BTLA_DB_PATH": "/mine.db", "BTLA_STORE_DIR": "/files"}
    )

    assert settings.db_path is None and settings.store_dir is None
    assert (settings.store_max_items, settings.store_ttl_seconds) == (100, 3600)


def test_a_bad_setting_is_still_an_error():
    from src.config import ConfigError

    with pytest.raises(ConfigError):
        launcher.build_settings(in_memory=False, env={"BTLA_STORE_TTL_SECONDS": "soon"})


def test_the_storage_line_says_where_and_for_how_long(tmp_path):
    from src.config import Settings

    database = launcher.describe_storage(Settings(db_path=str(tmp_path / "a.db"), store_ttl_seconds=30 * 86400, store_max_items=1000))
    files = launcher.describe_storage(Settings(store_dir=str(tmp_path / "f"), store_ttl_seconds=7200, store_max_items=100))
    memory = launcher.describe_storage(Settings())

    assert database == f"Analyses are saved in {tmp_path}/a.db (kept 30 days, newest 1000)"
    assert files == f"Analyses are saved as files in {tmp_path}/f (kept 2 hours, newest 100)"
    assert memory == "Analyses are kept in memory only and are lost when the server stops (kept 1 hour, newest 100)"


def test_the_storage_line_is_shown_before_any_warning():
    lines = launcher.startup_lines("0.0.0.0", 8000, api_only=False, storage="STORAGE LINE")

    assert lines.index("STORAGE LINE") < len(lines) - 1
    assert lines[-1].startswith("WARNING")
    assert "list, read and delete every saved analysis" in lines[-1]


def test_the_launcher_makes_uvicorn_ignore_proxy_headers(monkeypatch):
    """The rate limiter needs the real TCP peer; uvicorn would otherwise believe X-Forwarded-For."""
    import uvicorn

    from src.web.__main__ import main

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))

    assert main(["--in-memory", "--api-only"]) == 0

    assert calls and calls[0]["proxy_headers"] is False
