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
