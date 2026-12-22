"""End-to-end orchestration: crawl → summarise → write the nested output tree."""

import asyncio
import json
import logging
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from trailhead_docs.browser import Fetcher
from trailhead_docs.crawler import Crawler
from trailhead_docs.errors import SummarizerError
from trailhead_docs.models import Badge, GuideResult, Node, NodeKind, StudyGuide, Unit
from trailhead_docs.render import (
    Entry,
    Nav,
    NavLink,
    keycap,
    link,
    meta_detail,
    render_badge,
    render_container,
    render_stub,
    render_unit,
)
from trailhead_docs.summarizer import OfflineSummarizer, Summarizer
from trailhead_docs.urls import BadgeKind, Url
from trailhead_docs.writer import folder_name, write_atomic

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class GenerationReport:
    output_dir: Path
    written: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)  # summaries reused from .guide.json
    warnings: list[str] = field(default_factory=list)
    page_count: int = 0


@dataclass(slots=True)
class Placed:
    """A tree node bound to its output folder."""

    node: Node
    dir: Path
    children: list[Placed] = field(default_factory=list)
    unit_dirs: list[Path] = field(default_factory=list)

    def walk(self) -> Iterator[Placed]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class Job:
    """One summarisation: a single unit (or link body) and where its sidecar lives."""

    single: Badge
    directory: Path


def place(node: Node, directory: Path) -> Placed:
    """Assign every node a folder: ``<parent>/NN-slug``; the root is ``directory`` itself."""
    placed = Placed(node, directory)
    if node.badge:
        total = len(node.badge.units)
        placed.unit_dirs = [
            directory / folder_name(n, total, unit.title)
            for n, unit in enumerate(node.badge.units, 1)
        ]
    total = len(node.children)
    placed.children = [
        place(child, directory / folder_name(n, total, child.title))
        for n, child in enumerate(node.children, 1)
    ]
    return placed


def _jobs(root: Placed) -> dict[Url, Job]:
    """Unique summarisation jobs: a page shown several times is summarised once."""
    jobs: dict[Url, Job] = {}
    for placed in root.walk():
        node = placed.node
        if node.badge:
            for unit, unit_dir in zip(node.badge.units, placed.unit_dirs, strict=True):
                single = Badge(unit.title, unit.url, node.badge.kind, [unit])
                jobs.setdefault(unit.url, Job(single, unit_dir))
        elif node.kind is NodeKind.LINK and node.page:
            unit = Unit(node.title, node.url, node.page.blocks)
            single = Badge(node.title, node.url, BadgeKind.LINK, [unit])
            jobs.setdefault(node.url, Job(single, placed.dir))
    return jobs


async def generate(
    *,
    start_url: str = "",
    seeds: list[str] | None = None,
    seeds_label: str = "seed file",
    output_dir: Path,
    fetcher: Fetcher,
    summarizer: Summarizer,
    concurrency: int = 3,
    summary_concurrency: int = 4,
    max_depth: int = 2,
    max_badges: int | None = None,
    follow_trails: bool = False,
    fetch_links: bool = True,
    force: bool = False,
    fallback_offline: bool = True,
    progress: Callable[[str], None] = lambda _msg: None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> GenerationReport:
    crawler = Crawler(
        fetcher,
        concurrency=concurrency,
        max_depth=max_depth,
        max_badges=max_badges,
        follow_trails=follow_trails,
        fetch_links=fetch_links,
        progress=progress,
    )
    if seeds is not None:
        crawl = await crawler.crawl_seeds(seeds, seeds_label)
    else:
        crawl = await crawler.crawl(start_url)
    report = GenerationReport(output_dir, warnings=list(crawl.warnings))
    report.page_count = len(crawl.page_urls)
    root = place(crawl.root, output_dir)
    sem = asyncio.Semaphore(summary_concurrency)
    offline = OfflineSummarizer()

    async def summarise(job: Job) -> GuideResult:
        if not force and (cached := load_result(job.directory)):
            report.skipped.append(job.directory / "README.md")
            return cached
        async with sem:
            progress(f"summarise '{job.single.title}'")
            try:
                return await summarizer.summarize(job.single)
            except SummarizerError as exc:
                if not fallback_offline:
                    raise
                message = f"'{job.single.title}': {exc}; used the offline summariser"
                LOGGER.warning(message)
                report.warnings.append(message)
                return await offline.summarize(job.single)

    try:
        async with asyncio.TaskGroup() as group:
            tasks = {url: group.create_task(summarise(job)) for url, job in _jobs(root).items()}
    except* SummarizerError as failure:
        raise failure.exceptions[0] from None
    results = {url: task.result() for url, task in tasks.items()}

    def emit(path: Path, text: str) -> None:
        write_atomic(path, text)
        report.written.append(path)

    def write(placed: Placed, nav: Nav) -> None:
        node = placed.node
        if node.badge:
            _write_badge(placed, nav, results, emit)
        elif node.kind is NodeKind.LINK and node.url in results:
            _write_link(placed, nav, results[node.url], emit)
        elif node.kind is NodeKind.LINK:
            emit(placed.dir / "README.md", render_stub(node, nav))
        else:
            is_root = placed is root
            emit(
                placed.dir / "README.md",
                render_container(
                    node,
                    _entries(placed, placed.dir, results),
                    nav,
                    questions=_questions(placed, results),
                    source=crawl.start_url if is_root else "",
                    generated_at=now() if is_root else None,
                    warnings=report.warnings if is_root else (),
                ),
            )
        for index, child in enumerate(placed.children):
            write(child, _child_nav(placed, index))

    first = _first_link(root)
    write(root, Nav(next=first))
    report.written.sort()
    return report


# --------------------------------------------------------------------------
# page writers
# --------------------------------------------------------------------------


def _label(index: int, placed: Placed) -> str:
    return f"{keycap(index + 1)} {placed.node.title}"


def _first_link(placed: Placed) -> NavLink | None:
    """ "Next" target of a landing page that has no sibling: its first child/section."""
    if placed.children:
        return NavLink(_label(0, placed.children[0]), f"{placed.children[0].dir.name}/README.md")
    if placed.node.badge:
        unit = placed.node.badge.units[0]
        return NavLink(f"{keycap(1)} {unit.title}", f"{placed.unit_dirs[0].name}/README.md")
    return None


def _child_nav(parent: Placed, index: int) -> Nav:
    siblings = parent.children

    def sibling(i: int) -> NavLink | None:
        if not 0 <= i < len(siblings):
            return None
        return NavLink(_label(i, siblings[i]), f"../{siblings[i].dir.name}/README.md")

    return Nav(
        up=NavLink(parent.node.title, "../README.md"),
        prev=sibling(index - 1),
        next=sibling(index + 1),
    )


def _write_badge(
    placed: Placed,
    nav: Nav,
    results: dict[Url, GuideResult],
    emit: Callable[[Path, str], None],
) -> None:
    badge = placed.node.badge
    assert badge is not None
    names = [d.name for d in placed.unit_dirs]
    entries = [(n, u, results[u.url]) for n, u in zip(names, badge.units, strict=True)]
    emit(
        placed.dir / "README.md", render_badge(badge, entries, nav, detail=meta_detail(placed.node))
    )
    for number, (unit, unit_dir) in enumerate(zip(badge.units, placed.unit_dirs, strict=True), 1):
        unit_nav = Nav(
            up=NavLink(badge.title, "../README.md"),
            prev=_unit_link(badge, names, number - 2),
            next=_unit_link(badge, names, number),
        )
        result = results[unit.url]
        emit(unit_dir / "README.md", render_unit(badge, unit, result, unit_nav, number))
        save_result(unit_dir, result)


def _unit_link(badge: Badge, names: list[str], index: int) -> NavLink | None:
    if not 0 <= index < len(names):
        return None
    return NavLink(
        f"{keycap(index + 1)} {badge.units[index].title}", f"../{names[index]}/README.md"
    )


def _write_link(
    placed: Placed, nav: Nav, result: GuideResult, emit: Callable[[Path, str], None]
) -> None:
    node = placed.node
    unit = Unit(node.title, node.url, node.page.blocks if node.page else ())
    single = Badge(node.title, node.url, BadgeKind.LINK, [unit])
    parts = ["Link", *([meta_detail(node)] if meta_detail(node) else []), "original page: "]
    context = "> " + " \u00b7 ".join(parts) + link(node.title, node.url)
    emit(placed.dir / "README.md", render_unit(single, unit, result, nav, 1, context=context))
    save_result(placed.dir, result)


def _questions(placed: Placed, results: dict[Url, GuideResult]) -> int:
    total = 0
    for item in placed.walk():
        if item.node.badge:
            total += sum(len(results[u.url].guide.quiz) for u in item.node.badge.units)
        elif item.node.url in results:
            total += len(results[item.node.url].guide.quiz)
    return total


def _entries(placed: Placed, base: Path, results: dict[Url, GuideResult]) -> list[Entry]:
    """Nested outline of ``placed``'s subtree with links relative to ``base``."""

    def href(path: Path) -> str:
        return PurePosixPath(os.path.relpath(path / "README.md", base)).as_posix()

    out: list[Entry] = []
    for child in placed.children:
        node = child.node
        detail = [meta_detail(node)] if meta_detail(node) else []
        kids: tuple[Entry, ...] = ()
        if node.badge:
            kids = tuple(
                Entry(
                    NodeKind.UNIT,
                    unit.title,
                    href(unit_dir),
                    f"{len(results[unit.url].guide.quiz)} questions",
                )
                for unit, unit_dir in zip(node.badge.units, child.unit_dirs, strict=True)
            )
        elif node.kind.is_container:
            kids = tuple(_entries(child, base, results))
        if count := _questions(child, results):
            detail.append(f"{count} questions")
        elif node.kind is NodeKind.LINK:
            detail.append("summary unavailable")
        out.append(
            Entry(
                node.kind,
                node.title,
                href(child.dir),
                " \u00b7 ".join(detail),
                node.description,
                kids,
            )
        )
    return out


SIDECAR = ".guide.json"


def save_result(unit_dir: Path, result: GuideResult) -> None:
    """Persist the structured guide so reruns can rebuild landing pages."""
    payload = {
        "guide": result.guide.model_dump(),
        "generator": result.generator,
        "notes": list(result.notes),
    }
    write_atomic(unit_dir / SIDECAR, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")


def load_result(unit_dir: Path) -> GuideResult | None:
    """Load a saved guide; ``None`` if missing or invalid (-> regenerate)."""
    try:
        data = json.loads((unit_dir / SIDECAR).read_text(encoding="utf-8"))
        return GuideResult(
            StudyGuide.model_validate(data["guide"]), str(data["generator"]), tuple(data["notes"])
        )
    except OSError, ValueError, KeyError, TypeError:
        return None
