"""Claude credential resolution: apiKeyHelper, Claude Code settings, environment.

Mirrors how Claude Code itself authenticates so the same machine setup (an
``apiKeyHelper`` plus a gateway ``ANTHROPIC_BASE_URL``) works without extra flags.
"""

import json
import os
import shlex
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from trailhead_docs.errors import SummarizerError

SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
HELPER_ENV = "TRAILHEAD_DOCS_API_KEY_HELPER"

type Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True, slots=True)
class ClaudeCredentials:
    api_key: str
    source: str
    base_url: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    model: str | None = None
    helper: str | None = None  # command that can mint a fresh key


def parse_headers(raw: str | None) -> dict[str, str]:
    """Parse ``Name: value`` lines (Claude Code's ANTHROPIC_CUSTOM_HEADERS format)."""
    headers: dict[str, str] = {}
    for line in (raw or "").splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip():
            headers[name.strip()] = value.strip()
    return headers


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """Read Claude Code's settings.json; ``{}`` if absent or unreadable."""
    try:
        data = json.loads((path or SETTINGS_PATH).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def run_key_helper(command: str, *, timeout: float = 30.0, runner: Runner = subprocess.run) -> str:
    """Run an apiKeyHelper command (no shell) and return the trimmed key."""
    try:
        argv = shlex.split(command)
        done = runner(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SummarizerError(f"apiKeyHelper failed to run: {exc}") from exc
    key = done.stdout.strip()
    if done.returncode != 0 or not key:
        detail = (done.stderr or "").strip().splitlines()[-1:] or ["no output"]
        raise SummarizerError(
            f"apiKeyHelper exited with {done.returncode} and returned no key ({detail[0]})."
        )
    return key


def resolve_credentials(
    *,
    helper: str | None = None,
    use_settings: bool = True,
    env: Mapping[str, str] | None = None,
    settings_path: Path | None = None,
    runner: Runner = subprocess.run,
) -> ClaudeCredentials | None:
    """Find credentials. Precedence: --api-key-helper > settings apiKeyHelper > env key.

    Returns ``None`` when nothing is configured.
    """
    environ = os.environ if env is None else env
    settings = load_settings(settings_path) if use_settings else {}
    raw_env = settings.get("env")
    senv: dict[str, str] = (
        {str(k): str(v) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}
    )

    def pick(name: str) -> str | None:
        return environ.get(name) or senv.get(name) or None

    command = helper or environ.get(HELPER_ENV) or settings.get("apiKeyHelper") or None
    if command:
        key, source = run_key_helper(str(command), runner=runner), "apiKeyHelper"
    elif environ.get("ANTHROPIC_API_KEY"):
        key, source, command = environ["ANTHROPIC_API_KEY"], "ANTHROPIC_API_KEY", None
    else:
        return None
    base_url = pick("ANTHROPIC_BASE_URL")
    return ClaudeCredentials(
        api_key=key,
        source=source,
        base_url=base_url,
        headers=parse_headers(pick("ANTHROPIC_CUSTOM_HEADERS")),
        # Gateway model ids (e.g. us.anthropic.claude-sonnet-5-5) differ from public ones.
        model=pick("ANTHROPIC_DEFAULT_SONNET_MODEL") if base_url else None,
        helper=str(command) if command else None,
    )
