"""Click command line interface."""

import asyncio
import json
import logging
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import click

from trailhead_docs import __version__
from trailhead_docs.auth import resolve_credentials
from trailhead_docs.browser import DEFAULT_AUTH_STATE, PlaywrightFetcher, save_login
from trailhead_docs.crawler import Crawler
from trailhead_docs.errors import SummarizerError, TrailheadDocsError
from trailhead_docs.models import Node, NodeKind
from trailhead_docs.pipeline import generate
from trailhead_docs.seeds import extract_seed_urls
from trailhead_docs.summarizer import Backend, Summarizer, build_summarizer

EXIT_INTERRUPTED = 130


def _echo(message: str) -> None:
    click.echo(message, err=True)


def _crawl_options(func: Callable[..., Any]) -> Callable[..., Any]:
    options = [
        click.option(
            "--from-file",
            "from_file",
            type=click.Path(exists=True, dir_okay=False, path_type=Path),
            default=None,
            help="Read badge/trail URLs from a text or saved-HTML file "
            "instead of URL (use when a profile page blocks automated browsers).",
        ),
        click.option(
            "--max-depth",
            type=click.IntRange(0, 6),
            default=2,
            show_default=True,
            help="Max trail/trailmix recursion depth (with --follow-trails).",
        ),
        click.option(
            "--follow-trails/--no-follow-trails",
            default=False,
            show_default=True,
            help="Also crawl trails/trailmixes linked from the page.",
        ),
        click.option(
            "--fetch-links/--no-fetch-links",
            default=True,
            show_default=True,
            help="Read external Link pages (those that cannot be read become stub pages).",
        ),
        click.option(
            "--max-badges",
            type=click.IntRange(min=1),
            default=None,
            help="Only process the first N unique badges.",
        ),
        click.option(
            "--concurrency",
            type=click.IntRange(1, 8),
            default=3,
            show_default=True,
            help="Concurrent browser pages.",
        ),
        click.option(
            "--timeout",
            type=click.FloatRange(min=1),
            default=30.0,
            show_default=True,
            help="Per-page navigation timeout (seconds).",
        ),
        click.option(
            "--auth-state",
            "auth_state",
            type=click.Path(exists=True, dir_okay=False, path_type=Path),
            default=None,
            envvar="TRAILHEAD_DOCS_AUTH_STATE",
            help="Saved Trailhead session from `trailhead-docs login` (default: "
            f"{DEFAULT_AUTH_STATE} when it exists). Needed for trails you have unlocked.",
        ),
        click.option("--headed", is_flag=True, help="Show the browser window (debugging)."),
        click.option("-v", "--verbose", is_flag=True, help="Debug logging."),
    ]
    for option in reversed(options):
        func = option(func)
    return func


def _auth_state(explicit: Path | None) -> Path | None:
    """The session file to use: the explicit one, else the default if it exists."""
    found = explicit if explicit is not None else None
    if found is None and DEFAULT_AUTH_STATE.exists():
        found = DEFAULT_AUTH_STATE
    if found is None:
        _echo(
            "Not signed in: unlocked or personalised trails show no steps. "
            "Run `trailhead-docs login` first."
        )
    else:
        _echo(f"Using your saved Trailhead session: {found}")
    return found


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="trailhead-docs")
def main() -> None:
    """Turn a public Trailhead page into GFM study guides for every badge."""


@main.command("generate")
@click.argument("url", required=False)
@click.option(
    "-o",
    "--output",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("trailhead_output"),
    show_default=True,
    help="Output directory.",
)
@click.option(
    "--backend",
    type=click.Choice([b.value for b in Backend]),
    default=Backend.AUTO.value,
    show_default=True,
    help="auto = claude if ANTHROPIC_API_KEY is set, else offline.",
)
@click.option(
    "--model",
    default=None,
    help="Claude model id (default: gateway model from Claude settings, else claude-sonnet-5-5).",
)
@click.option(
    "--api-key-helper",
    default=None,
    help="Command that prints an API key (default: apiKeyHelper from ~/.claude/settings.json).",
)
@click.option(
    "--no-claude-settings",
    is_flag=True,
    help="Ignore ~/.claude/settings.json (apiKeyHelper, gateway URL/headers/model).",
)
@click.option(
    "--quiz-size",
    type=click.IntRange(1, 30),
    default=8,
    show_default=True,
    help="Minimum quiz questions per badge.",
)
@click.option(
    "--max-chars",
    type=click.IntRange(min=2000),
    default=120_000,
    show_default=True,
    help="Max characters of badge content sent to the model.",
)
@click.option(
    "--summary-concurrency",
    type=click.IntRange(1, 16),
    default=4,
    show_default=True,
    help="Concurrent summarisation requests.",
)
@click.option("--force", is_flag=True, help="Regenerate summaries instead of reusing saved ones.")
@click.option(
    "--fallback/--no-fallback",
    default=True,
    show_default=True,
    help="Fall back to the offline summariser if Claude fails for a badge.",
)
@_crawl_options
def generate_cmd(
    url: str | None,
    from_file: Path | None,
    output_dir: Path,
    backend: str,
    model: str | None,
    api_key_helper: str | None,
    no_claude_settings: bool,
    quiz_size: int,
    max_chars: int,
    summary_concurrency: int,
    force: bool,
    fallback: bool,
    max_depth: int,
    follow_trails: bool,
    fetch_links: bool,
    max_badges: int | None,
    concurrency: int,
    timeout: float,
    auth_state: Path | None,
    headed: bool,
    verbose: bool,
) -> None:
    """Crawl URL and write nested, numbered study-guide folders for all of its content."""
    _setup_logging(verbose)

    async def run() -> None:
        start, seeds, label = _source(url, from_file)
        summarizer = _make_summarizer(
            Backend(backend), api_key_helper, not no_claude_settings, model, max_chars, quiz_size
        )
        async with PlaywrightFetcher(
            headless=not headed, timeout_s=timeout, auth_state=_auth_state(auth_state)
        ) as fetcher:
            report = await generate(
                start_url=start,
                seeds=seeds,
                seeds_label=label,
                output_dir=output_dir,
                fetcher=fetcher,
                summarizer=summarizer,
                concurrency=concurrency,
                summary_concurrency=summary_concurrency,
                max_depth=max_depth,
                max_badges=max_badges,
                follow_trails=follow_trails,
                fetch_links=fetch_links,
                force=force,
                fallback_offline=fallback,
                progress=_echo,
            )
        click.echo(
            f"Done: {len(report.written)} file(s) written, {len(report.skipped)} "
            f"summaries reused, {report.page_count} unique page(s) consumed -> {output_dir}"
        )
        for warning in report.warnings:
            _echo(f"warning: {warning}")

    _run(run())


@main.command("list")
@click.argument("url", required=False)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
@_crawl_options
def list_cmd(
    url: str | None,
    from_file: Path | None,
    as_json: bool,
    max_depth: int,
    follow_trails: bool,
    fetch_links: bool,
    max_badges: int | None,
    concurrency: int,
    timeout: float,
    auth_state: Path | None,
    headed: bool,
    verbose: bool,
) -> None:
    """Crawl URL and print the unique, ordered list of pages (no output files)."""
    _setup_logging(verbose)

    async def run() -> None:
        start, seeds, label = _source(url, from_file)
        async with PlaywrightFetcher(
            headless=not headed, timeout_s=timeout, auth_state=_auth_state(auth_state)
        ) as fetcher:
            crawler = Crawler(
                fetcher,
                concurrency=concurrency,
                max_depth=max_depth,
                max_badges=max_badges,
                follow_trails=follow_trails,
                fetch_links=fetch_links,
                progress=_echo,
            )
            result = await (
                crawler.crawl_seeds(seeds, label) if seeds is not None else crawler.crawl(start)
            )
        if as_json:
            click.echo(json.dumps(_node_json(result.root), indent=2))
            return
        for line in _node_lines(result.root):
            click.echo(line)
        click.echo(f"{len(result.page_urls)} unique page(s)")

    _run(run())


def _node_json(node: Node) -> dict[str, Any]:
    """The content tree as plain JSON-able data."""
    data: dict[str, Any] = {"type": node.kind.value, "title": node.title, "url": node.url}
    for key in ("description", "duration", "points", "note"):
        if value := getattr(node, key):
            data[key] = value
    if node.badge:
        data["units"] = [{"title": u.title, "url": u.url} for u in node.badge.units]
    if node.kind is NodeKind.LINK:
        data["readable"] = node.page is not None
    if node.children:
        data["children"] = [_node_json(c) for c in node.children]
    return data


def _node_lines(node: Node, depth: int = 0) -> list[str]:
    """Indented text rendering of the content tree."""
    pad = "  " * depth
    extra = " ".join(p for p in (node.duration, node.points) if p)
    head = f"{pad}{node.kind.emoji} {node.kind.label}: {node.title}"
    lines = [head + (f" ({extra})" if extra else "") + (f" {node.url}" if node.url else "")]
    if node.badge:
        lines += [f"{pad}    - {u.title}: {u.url}" for u in node.badge.units]
    for child in node.children:
        lines += _node_lines(child, depth + 1)
    return lines


def _make_summarizer(
    backend: Backend,
    helper: str | None,
    use_settings: bool,
    model: str | None,
    max_chars: int,
    quiz_size: int,
) -> Summarizer:
    """Resolve credentials; with ``auto`` a broken helper degrades to offline."""
    try:
        creds = resolve_credentials(helper=helper, use_settings=use_settings)
    except SummarizerError as exc:
        if backend is not Backend.AUTO:
            raise
        _echo(f"warning: {exc} Using the offline summariser.")
        creds = None
    if creds:
        _echo(
            f"Claude credentials from {creds.source}"
            + (f" via {creds.base_url}" if creds.base_url else "")
        )
    return build_summarizer(
        backend, credentials=creds, model=model, max_chars=max_chars, quiz_size=quiz_size
    )


def _source(url: str | None, from_file: Path | None) -> tuple[str, list[str] | None, str]:
    """Validate URL / --from-file; return (start_url, seeds, label)."""
    if (url is None) == (from_file is None):
        raise click.UsageError("Provide exactly one of URL or --from-file PATH.")
    if from_file is None:
        return str(url), None, ""
    text = from_file.read_text(encoding="utf-8", errors="replace")
    return "", extract_seed_urls(text), str(from_file)


def _run(coro: Coroutine[Any, Any, None]) -> None:
    """Run the coroutine, translating expected failures into exit codes."""
    try:
        asyncio.run(coro)
    except TrailheadDocsError as exc:
        click.echo(f"error: {exc}", err=True)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        click.echo("interrupted", err=True)
        sys.exit(EXIT_INTERRUPTED)


@main.command("login")
@click.option(
    "--auth-state",
    "auth_state",
    type=click.Path(dir_okay=False, path_type=Path),
    default=DEFAULT_AUTH_STATE,
    show_default=True,
    help="Where to save your Trailhead session.",
)
def login_cmd(auth_state: Path) -> None:
    """Sign in to Trailhead in a browser window and save the session for later runs."""

    async def wait() -> None:
        await asyncio.to_thread(
            click.pause,
            "Sign in on Trailhead in the browser until you see your avatar, then press any key...",
        )

    _run(save_login(auth_state, wait=wait))
    click.echo(f"Saved your Trailhead session to {auth_state} (keep it private).")
