"""Tests for src/config.py."""

import json

import pytest

from src.config import (
    DEFAULT_CORS_ORIGINS,
    MIB,
    ConfigError,
    Settings,
    load_configured_rules,
)
from src.detectors import RuleConfigError


def test_defaults():
    settings = Settings()

    assert settings.max_upload_bytes == 5 * MIB
    assert settings.max_line_length == 4096
    assert settings.max_result_entries == 2000
    assert settings.store_max_items == 100
    assert settings.store_ttl_seconds == 3600
    assert settings.rules_file is None
    assert settings.store_dir is None
    assert settings.cors_origins == DEFAULT_CORS_ORIGINS


def test_from_env_with_nothing_set_gives_defaults():
    assert Settings.from_env({}) == Settings()


def test_from_env_reads_every_variable():
    settings = Settings.from_env({
        "BTLA_MAX_UPLOAD_BYTES": "1048576",
        "BTLA_MAX_LINE_LENGTH": "2048",
        "BTLA_MAX_RESULT_ENTRIES": "500",
        "BTLA_STORE_MAX_ITEMS": "10",
        "BTLA_STORE_TTL_SECONDS": "60",
        "BTLA_RULES_FILE": "/etc/btla/rules.json",
        "BTLA_STORE_DIR": " /var/lib/btla/results ",
        "BTLA_CORS_ORIGINS": "https://app.example.com, http://localhost:8080",
    })

    assert settings.max_upload_bytes == 1048576
    assert settings.max_line_length == 2048
    assert settings.max_result_entries == 500
    assert settings.store_max_items == 10
    assert settings.store_ttl_seconds == 60
    assert settings.rules_file == "/etc/btla/rules.json"
    assert settings.store_dir == "/var/lib/btla/results"
    assert settings.cors_origins == ("https://app.example.com", "http://localhost:8080")


def test_blank_values_fall_back_to_defaults():
    settings = Settings.from_env({
        "BTLA_MAX_UPLOAD_BYTES": "  ",
        "BTLA_RULES_FILE": " ",
        "BTLA_STORE_DIR": "  ",
        "BTLA_CORS_ORIGINS": ",,",
    })

    assert settings == Settings()


def test_star_allows_every_origin():
    assert Settings.from_env({"BTLA_CORS_ORIGINS": "*"}).cors_origins == ("*",)


@pytest.mark.parametrize(
    "name, value",
    [
        ("BTLA_MAX_UPLOAD_BYTES", "abc"),
        ("BTLA_MAX_UPLOAD_BYTES", "0"),
        ("BTLA_MAX_UPLOAD_BYTES", "-5"),
        ("BTLA_MAX_UPLOAD_BYTES", str(101 * MIB)),
        ("BTLA_MAX_LINE_LENGTH", "10"),
        ("BTLA_MAX_LINE_LENGTH", "70000"),
        ("BTLA_MAX_RESULT_ENTRIES", "0"),
        ("BTLA_MAX_RESULT_ENTRIES", "50001"),
        ("BTLA_MAX_RESULT_ENTRIES", "many"),
        ("BTLA_STORE_MAX_ITEMS", "0"),
        ("BTLA_STORE_MAX_ITEMS", "10001"),
        ("BTLA_STORE_TTL_SECONDS", "0"),
        ("BTLA_STORE_TTL_SECONDS", "3.5"),
    ],
)
def test_invalid_numbers_are_rejected_and_name_the_variable(name, value):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({name: value})


@pytest.mark.parametrize(
    "origin",
    ["localhost:3000", "http://localhost:3000/", "ftp://x.com", "http://", "javascript:alert(1)"],
)
def test_invalid_origins_are_rejected(origin):
    with pytest.raises(ConfigError, match="BTLA_CORS_ORIGINS"):
        Settings.from_env({"BTLA_CORS_ORIGINS": origin})


def test_origin_pattern_does_not_accept_a_trailing_newline():
    # "$" would match before a trailing newline; the pattern must use a true
    # end-of-string anchor. (from_env trims whitespace around each value.)
    from src.config import _ORIGIN_RE

    assert _ORIGIN_RE.match("http://localhost:3000")
    assert _ORIGIN_RE.match("http://localhost:3000\n") is None


def test_whitespace_around_origins_is_trimmed():
    settings = Settings.from_env({"BTLA_CORS_ORIGINS": " http://a.example:1 ,\nhttp://b.example\n"})

    assert settings.cors_origins == ("http://a.example:1", "http://b.example")


def test_settings_are_immutable():
    with pytest.raises(Exception):
        Settings().max_upload_bytes = 1  # type: ignore[misc]


def test_load_configured_rules_without_a_file_returns_none():
    assert load_configured_rules(Settings()) is None


def test_load_configured_rules_reads_the_file(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([{"name": "demo", "title": "Demo", "pattern": "x"}]))

    rules = load_configured_rules(Settings(rules_file=str(path)))

    assert [r.name for r in rules] == ["demo"]


def test_load_configured_rules_reports_a_bad_file(tmp_path):
    with pytest.raises(RuleConfigError):
        load_configured_rules(Settings(rules_file=str(tmp_path / "missing.json")))


def test_the_default_origins_include_the_documented_frontend_dev_server():
    # `python3 -m http.server 8080 -d web` is how the frontend's README runs it.
    assert "http://localhost:8080" in DEFAULT_CORS_ORIGINS
    assert "http://127.0.0.1:8080" in DEFAULT_CORS_ORIGINS
