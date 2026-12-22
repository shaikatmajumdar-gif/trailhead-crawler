import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from trailhead_docs import auth
from trailhead_docs.errors import SummarizerError


def done(out: str = "", code: int = 0, err: str = "") -> Any:
    return lambda argv, **kw: subprocess.CompletedProcess(argv, code, out, err)


def test_parse_headers() -> None:
    assert auth.parse_headers("a: 1\n:bad\nnocolon\nb:  x:y ") == {"a": "1", "b": "x:y"}
    assert auth.parse_headers(None) == {}


def test_load_settings(tmp_path: Path) -> None:
    good = tmp_path / "s.json"
    good.write_text('{"apiKeyHelper": "h"}')
    assert auth.load_settings(good) == {"apiKeyHelper": "h"}
    good.write_text("[1]")
    assert auth.load_settings(good) == {}
    good.write_text("{nope")
    assert auth.load_settings(good) == {}
    assert auth.load_settings(tmp_path / "missing.json") == {}


def test_run_key_helper_uses_shlex_without_shell() -> None:
    seen: list[Any] = []

    def runner(argv: Any, **kw: Any) -> Any:
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, " key\n", "")

    assert auth.run_key_helper("'/App Dir/tool' auth claude", runner=runner) == "key"
    assert seen[0][0] == ["/App Dir/tool", "auth", "claude"] and "shell" not in seen[0][1]


def test_run_key_helper_failures() -> None:
    with pytest.raises(SummarizerError, match="exited with 3"):
        auth.run_key_helper("x", runner=done("", 3, "boom\nlogin required"))
    with pytest.raises(SummarizerError, match="no output"):
        auth.run_key_helper("x", runner=done("  ", 0))
    with pytest.raises(SummarizerError, match="failed to run"):
        auth.run_key_helper("/definitely/not/here")
    with pytest.raises(SummarizerError, match="failed to run"):
        auth.run_key_helper("'unbalanced")


def settings_file(tmp_path: Path, **data: Any) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data))
    return path


def test_settings_helper_wins_over_stale_env_key(tmp_path: Path) -> None:
    path = settings_file(
        tmp_path,
        apiKeyHelper="helper cmd",
        env={
            "ANTHROPIC_BASE_URL": "https://gw",
            "ANTHROPIC_CUSTOM_HEADERS": "x-id: claude",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "us.anthropic.claude-sonnet-5-5",
        },
    )
    creds = auth.resolve_credentials(
        env={"ANTHROPIC_API_KEY": "stale"}, settings_path=path, runner=done("fresh\n")
    )
    assert creds == auth.ClaudeCredentials(
        "fresh",
        "apiKeyHelper",
        "https://gw",
        {"x-id": "claude"},
        "us.anthropic.claude-sonnet-5-5",
        "helper cmd",
    )


def test_process_env_overrides_settings_env(tmp_path: Path) -> None:
    path = settings_file(tmp_path, apiKeyHelper="h", env={"ANTHROPIC_BASE_URL": "https://a"})
    creds = auth.resolve_credentials(
        env={"ANTHROPIC_BASE_URL": "https://b"}, settings_path=path, runner=done("k")
    )
    assert creds is not None and creds.base_url == "https://b" and creds.model is None


def test_flag_and_env_helper_precedence(tmp_path: Path) -> None:
    path = settings_file(tmp_path, apiKeyHelper="settings")
    seen: list[list[str]] = []

    def runner(argv: Any, **kw: Any) -> Any:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "k", "")

    auth.resolve_credentials(
        helper="flag", env={auth.HELPER_ENV: "env"}, settings_path=path, runner=runner
    )
    auth.resolve_credentials(env={auth.HELPER_ENV: "env"}, settings_path=path, runner=runner)
    assert seen == [["flag"], ["env"]]


def test_env_key_and_nothing_configured(tmp_path: Path) -> None:
    creds = auth.resolve_credentials(
        env={"ANTHROPIC_API_KEY": "sk"}, settings_path=tmp_path / "none.json"
    )
    assert creds is not None and creds.source == "ANTHROPIC_API_KEY" and creds.helper is None
    assert auth.resolve_credentials(env={}, settings_path=tmp_path / "none.json") is None


def test_use_settings_false_ignores_file_and_bad_env_block(tmp_path: Path) -> None:
    path = settings_file(tmp_path, apiKeyHelper="h", env="not-a-dict")
    assert auth.resolve_credentials(env={}, use_settings=False, settings_path=path) is None
    creds = auth.resolve_credentials(env={}, settings_path=path, runner=done("k"))
    assert creds is not None and creds.base_url is None
