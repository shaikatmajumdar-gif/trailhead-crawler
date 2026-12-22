import json
import runpy
import sys
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar, Self

import pytest
from click.testing import CliRunner

from tests.conftest import BASE, MOD_A, MOD_B, PROFILE, FakeFetcher, item, page
from trailhead_docs import __version__, auth, cli
from trailhead_docs.errors import FetchError
from trailhead_docs.models import Block

U1 = f"{MOD_A}/unit_one"


def pages() -> dict[str, Any]:
    return {
        PROFILE: page(PROFILE, links=(MOD_A, MOD_B)),
        MOD_A: page(MOD_A, "Apex Basics", links=(U1,)),
        U1: page(U1, "Unit One", blocks=(Block("p", "Apex runs on the Salesforce platform."),)),
        MOD_B: page(MOD_B, "Build App"),
    }


class CtxFetcher(FakeFetcher):
    registry: ClassVar[dict[str, Any]] = {}
    kwargs: ClassVar[dict[str, Any]] = {}

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(self.registry)
        type(self).kwargs = kwargs

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, et: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None


@pytest.fixture(autouse=True)
def fake_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    CtxFetcher.registry = pages()
    monkeypatch.setattr(cli, "PlaywrightFetcher", CtxFetcher)
    monkeypatch.setattr(cli, "DEFAULT_AUTH_STATE", Path("/nonexistent/auth.json"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TRAILHEAD_DOCS_API_KEY_HELPER", raising=False)
    monkeypatch.setattr(auth, "SETTINGS_PATH", Path("/nonexistent/settings.json"))


def run(*args: str) -> Any:
    return CliRunner().invoke(cli.main, list(args))


def test_version_and_help() -> None:
    assert __version__ in run("--version").output
    result = run("generate", "-h")
    assert result.exit_code == 0 and "--backend" in result.output


def test_generate_offline(tmp_path: Path) -> None:
    result = run("generate", PROFILE, "-o", str(tmp_path), "--backend", "offline", "--headed", "-v")
    assert result.exit_code == 0, result.output
    assert "Done: 5 file(s) written, 0 summaries reused, 4 unique page(s)" in result.output
    assert (tmp_path / "01-apex-basics" / "01-unit-one" / "README.md").exists()
    assert CtxFetcher.kwargs == {"headless": False, "timeout_s": 30.0, "auth_state": None}


def test_generate_prints_warnings(tmp_path: Path) -> None:
    CtxFetcher.registry[U1] = FetchError(U1, "HTTP 500")
    result = run("generate", PROFILE, "-o", str(tmp_path), "--backend", "offline")
    assert result.exit_code == 0 and "warning: Skipped" in result.output


def test_auto_backend_uses_claude_when_key_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    seen: dict[str, Any] = {}

    class Stub:
        async def summarize(self, badge: Any) -> Any:
            raise AssertionError("not reached with --max-badges 0")

    def build(backend: Any, **kwargs: Any) -> Stub:
        seen.update(backend=backend, **kwargs)
        from trailhead_docs.summarizer import OfflineSummarizer

        return OfflineSummarizer()  # type: ignore[return-value]

    monkeypatch.setattr(cli, "build_summarizer", build)
    result = run("generate", PROFILE, "-o", str(tmp_path), "--model", "m1", "--quiz-size", "4")
    assert result.exit_code == 0, result.output
    assert (
        seen["credentials"].api_key == "sk-test"
        and seen["model"] == "m1"
        and seen["quiz_size"] == 4
    )


def test_claude_backend_without_key_exits_1(tmp_path: Path) -> None:
    result = run("generate", PROFILE, "-o", str(tmp_path), "--backend", "claude")
    assert result.exit_code == 1 and "apiKeyHelper" in result.output


def test_invalid_url_exits_2(tmp_path: Path) -> None:
    result = run("generate", "https://example.com", "-o", str(tmp_path), "--backend", "offline")
    assert result.exit_code == 2 and "Unsupported URL" in result.output


def test_private_profile_exits_3(tmp_path: Path) -> None:
    CtxFetcher.registry[PROFILE] = page(PROFILE, private=True)
    result = run("generate", PROFILE, "-o", str(tmp_path), "--backend", "offline")
    assert result.exit_code == 3 and "private" in result.output


def test_interrupt_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_coro: Any) -> None:
        _coro.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "run", boom)
    result = run("list", PROFILE)
    assert result.exit_code == 130 and "interrupted" in result.output


def test_list_text_and_json() -> None:
    text = run("list", PROFILE, "--max-badges", "1")
    assert text.exit_code == 0
    assert "\U0001f4da Collection: Trailhead study guides" in text.output
    assert "  \U0001f393 Module: Apex Basics https://" in text.output
    assert "      - Unit One:" in text.output and "3 unique page(s)" in text.output
    data = json.loads(run("list", PROFILE, "--json").stdout)
    assert data["type"] == "root"
    assert [c["title"] for c in data["children"]] == ["Apex Basics", "Build App"]
    assert data["children"][0]["units"][0]["title"] == "Unit One"
    assert data["children"][0]["type"] == "module" and data["children"][1]["type"] == "project"


MIX = f"{BASE}/users/x/trailmixes/prep"
DOC = "https://help.salesforce.com/articleView?id=a.htm"


def test_list_trailmix_tree_and_options(tmp_path: Path) -> None:
    CtxFetcher.registry |= {
        MIX: page(
            MIX,
            "Prep",
            items=(
                item("Task", "Setup", description="Weight 15%"),
                item("Module", "Apex Basics", MOD_A, duration="~45 mins", points="+900 points"),
                item("Link", "Doc", DOC, duration="~10 mins"),
                item("Task", "Bare"),
            ),
        ),
        DOC: page(DOC, "Doc", blocks=(Block("p", "x" * 300),)),
    }
    text = run("list", MIX, "--no-fetch-links")
    assert text.exit_code == 0, text.output
    assert "\U0001f9fa Trailmix: Prep" in text.output
    assert "  \U0001f4cc Task: Setup" in text.output
    assert "    \U0001f393 Module: Apex Basics (~45 mins +900 points)" in text.output
    assert "    \U0001f517 Link: Doc (~10 mins) " + DOC in text.output
    data = json.loads(run("list", MIX, "--json").stdout)
    setup, bare = data["children"]
    assert setup["description"] == "Weight 15%" and "children" not in bare
    module, doc = setup["children"]
    assert module["duration"] == "~45 mins" and doc["readable"] is True
    skipped = json.loads(run("list", MIX, "--json", "--no-fetch-links").stdout)
    assert skipped["children"][0]["children"][1]["readable"] is False
    assert "--no-fetch-links" in skipped["children"][0]["children"][1]["note"]
    out = tmp_path / "out"
    gen = run("generate", MIX, "-o", str(out), "--backend", "offline", "--summary-concurrency", "2")
    assert gen.exit_code == 0, gen.output
    assert (out / "01-setup" / "01-apex-basics" / "README.md").exists()
    assert (out / "01-setup" / "02-doc" / "README.md").exists()
    assert (out / "02-bare" / "README.md").exists()


def test_python_dash_m(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["trailhead-docs", "--version"])
    with pytest.raises(SystemExit) as info:
        runpy.run_module("trailhead_docs", run_name="__main__")
    assert info.value.code == 0


def test_from_file(tmp_path: Path) -> None:
    seeds = tmp_path / "urls.txt"
    seeds.write_text(f"{MOD_A}\n{U1}\n{MOD_B}\n")
    listed = run("list", "--from-file", str(seeds))
    assert listed.exit_code == 0 and "Module: Apex Basics" in listed.output
    out = tmp_path / "out"
    gen = run("generate", "--from-file", str(seeds), "-o", str(out), "--backend", "offline")
    assert gen.exit_code == 0, gen.output
    assert f"`{seeds}`" in (out / "README.md").read_text()


def test_from_file_without_urls_exits_2(tmp_path: Path) -> None:
    seeds = tmp_path / "empty.txt"
    seeds.write_text("nothing")
    assert run("list", "--from-file", str(seeds)).exit_code == 2


def test_url_xor_from_file(tmp_path: Path) -> None:
    seeds = tmp_path / "u.txt"
    seeds.write_text(MOD_A)
    assert run("list").exit_code == 2
    both = run("list", PROFILE, "--from-file", str(seeds))
    assert both.exit_code == 2 and "exactly one" in both.output


def test_bot_block_exit_code_4() -> None:
    from trailhead_docs.errors import BotBlockedError

    CtxFetcher.registry[PROFILE] = BotBlockedError(PROFILE)
    result = run("list", PROFILE)
    assert result.exit_code == 4 and "--from-file" in result.output


def test_helper_flag_and_credentials_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.example")
    monkeypatch.setattr(auth, "run_key_helper", lambda cmd, **kw: "tok")
    monkeypatch.setattr(
        cli,
        "build_summarizer",
        lambda backend, **kw: __import__(
            "trailhead_docs.summarizer", fromlist=["x"]
        ).OfflineSummarizer(),
    )
    result = run(
        "generate",
        PROFILE,
        "-o",
        str(tmp_path),
        "--api-key-helper",
        "echo tok",
        "--no-claude-settings",
    )
    assert result.exit_code == 0, result.output
    assert "credentials from apiKeyHelper via https://gw.example" in result.output


def test_broken_helper_degrades_with_auto_but_fails_with_claude(tmp_path: Path) -> None:
    auto = run("generate", PROFILE, "-o", str(tmp_path), "--api-key-helper", "/no/such/helper")
    assert auto.exit_code == 0 and "offline summariser" in auto.output
    strict = run(
        "generate",
        PROFILE,
        "-o",
        str(tmp_path),
        "--api-key-helper",
        "/no/such/helper",
        "--backend",
        "claude",
    )
    assert strict.exit_code == 1 and "apiKeyHelper" in strict.output


def test_auth_state_option_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "auth.json"
    state.write_text("{}")
    result = run("list", PROFILE, "--auth-state", str(state))
    assert result.exit_code == 0, result.output
    assert CtxFetcher.kwargs["auth_state"] == state

    monkeypatch.setattr(cli, "DEFAULT_AUTH_STATE", state)
    assert run("list", PROFILE).exit_code == 0
    assert CtxFetcher.kwargs["auth_state"] == state


def test_login_command_saves_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_save(path: Path, *, wait: Any) -> None:
        seen["path"] = path
        await wait()

    pressed: list[str] = []
    monkeypatch.setattr(cli, "save_login", fake_save)
    monkeypatch.setattr(cli.click, "pause", lambda info: pressed.append(info))
    target = tmp_path / "auth.json"
    result = run("login", "--auth-state", str(target))
    assert result.exit_code == 0, result.output
    assert seen["path"] == target and pressed and "Saved your Trailhead session" in result.output
