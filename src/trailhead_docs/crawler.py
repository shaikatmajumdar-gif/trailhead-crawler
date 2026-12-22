"""Recursive, de-duplicating crawl that builds the nested content tree.

start page → (trail | trailmix → task → module | project | link) → units.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable

from trailhead_docs.browser import Fetcher
from trailhead_docs.errors import (
    BotBlockedError,
    FetchError,
    InvalidStartUrlError,
    NoBadgesFoundError,
    PrivateProfileError,
)
from trailhead_docs.models import (
    ROOT_TITLE,
    Badge,
    CrawlResult,
    Item,
    Node,
    NodeKind,
    PageContent,
    Unit,
)
from trailhead_docs.urls import (
    BadgeKind,
    Url,
    UrlKind,
    badge_kind,
    canonical_profile_url,
    classify_url,
    is_unit_of,
    normalize_url,
    unit_parent,
)

LOGGER = logging.getLogger(__name__)

type Progress = Callable[[str], None]

_START_KINDS = frozenset({UrlKind.PROFILE, UrlKind.TRAIL, UrlKind.TRAILMIX, UrlKind.BADGE})


def parse_start_url(raw: str) -> tuple[Url, UrlKind]:
    """Validate and canonicalise the user-supplied URL."""
    url = normalize_url(raw)
    kind = classify_url(url) if url else UrlKind.OTHER
    if kind not in _START_KINDS:
        raise InvalidStartUrlError(
            f"Unsupported URL {raw!r}. Expected a public Trailblazer profile "
            "(e.g. https://www.salesforce.com/trailblazer/<handle>), a trail, a "
            "trailmix, or a module/project URL on trailhead.salesforce.com."
        )
    return (canonical_profile_url(url) if kind is UrlKind.PROFILE else url), kind


def _title_from_url(url: Url) -> str:
    return url.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").title()


async def _settle[T](awaitable: Awaitable[T]) -> T | FetchError:
    """Await, returning (not raising) :class:`FetchError` so siblings keep going."""
    try:
        return await awaitable
    except FetchError as exc:
        return exc


MIN_LINK_CHARS = 200
LOCKED_NOTE = (
    "Trailhead does not show this milestone's steps to a signed-out browser (the trail may be "
    "locked or collapsed). Run `trailhead-docs login` once, then re-run with your saved "
    "session (`--auth-state`) to include them."
)
_BADGE_NODE = {
    BadgeKind.MODULE: NodeKind.MODULE,
    BadgeKind.PROJECT: NodeKind.PROJECT,
    BadgeKind.SUPERBADGE: NodeKind.SUPERBADGE,
}


class Crawler:
    def __init__(
        self,
        fetcher: Fetcher,
        *,
        concurrency: int = 3,
        max_depth: int = 2,
        max_badges: int | None = None,
        follow_trails: bool = False,
        fetch_links: bool = True,
        progress: Progress | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._sem = asyncio.Semaphore(concurrency)
        self._max_depth = max_depth
        self._max_badges = max_badges
        self._follow_trails = follow_trails
        self._fetch_links = fetch_links
        self._progress = progress or (lambda _msg: None)
        self._warnings: list[str] = []
        self._expanded: set[Url] = set()

    async def _fetch(self, url: Url) -> PageContent:
        async with self._sem:
            self._progress(f"fetch {url}")
            return await self._fetcher.fetch(url)

    async def _fetch_many(self, urls: Iterable[Url]) -> list[PageContent | FetchError]:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(_settle(self._fetch(u))) for u in urls]
        return [task.result() for task in tasks]

    def _warn(self, message: str) -> None:
        LOGGER.warning(message)
        self._warnings.append(message)

    # -- stage 1: the skeleton (containers and their typed items) -----------
    async def _container(self, url: Url, kind: UrlKind, depth: int) -> Node | FetchError:
        """Fetch a trail/trailmix and turn its listing into nested nodes."""
        page = await _settle(self._fetch(url))
        if isinstance(page, FetchError):
            return page
        self._expanded.add(url)
        node = Node(
            NodeKind.TRAIL if kind is UrlKind.TRAIL else NodeKind.TRAILMIX,
            page.title or _title_from_url(url),
            url,
        )
        if page.items:
            task: Node | None = None
            for item in page.items:
                child = await self._item_node(item, depth)
                if child.kind is NodeKind.TASK:
                    task = child
                    node.children.append(child)
                else:
                    (task or node).children.append(child)
        else:  # unknown layout: fall back to every badge linked from the page
            for link in page.links:
                if classify_url(link.href) is UrlKind.BADGE:
                    node.children.append(self._badge_node(link.href, link.text))
        for entry in node.children:
            entry.children[:] = _dedupe_flat(entry.children)
            if kind is UrlKind.TRAIL and entry.kind is NodeKind.TASK and not entry.children:
                entry.description = entry.description or LOCKED_NOTE
        node.children[:] = _dedupe_flat(node.children)
        return node

    def _badge_node(self, url: Url, title: str, item: Item | None = None) -> Node:
        kind = _BADGE_NODE[badge_kind(url) or BadgeKind.MODULE]
        return Node(
            kind,
            title or _title_from_url(url),
            url,
            description=item.description if item else "",
            duration=item.duration if item else "",
            points=item.points if item else "",
        )

    async def _item_node(self, item: Item, depth: int) -> Node:
        """Classify one listing entry: by URL first, then by its label."""
        href = item.href
        url_kind = classify_url(href) if href else UrlKind.OTHER
        if url_kind is UrlKind.UNIT and (parent := unit_parent(href)):
            return self._badge_node(parent, item.title, item)
        if url_kind is UrlKind.BADGE:
            return self._badge_node(href, item.title, item)
        if url_kind in {UrlKind.TRAIL, UrlKind.TRAILMIX} and depth < self._max_depth:
            if href in self._expanded:
                self._warn(f"Not expanding {href} again (already expanded above).")
            else:
                nested = await self._container(href, url_kind, depth + 1)
                if not isinstance(nested, FetchError):
                    nested.description = item.description
                    nested.duration, nested.points = item.duration, item.points
                    return nested
                self._warn(f"Skipped {href}: {nested.reason}")
        node = Node(
            NodeKind.TASK if item.label.lower() == "task" and not href else NodeKind.LINK,
            item.title or (_title_from_url(href) if href else item.label),
            href,
            item.description,
            item.duration,
            item.points,
        )
        if node.kind is NodeKind.LINK and not href:
            node.note = "This entry has no URL on the Trailhead page."
        return node

    async def _profile(self, start: Url) -> Node:
        page = await self._fetch(start)
        root = Node(NodeKind.ROOT, ROOT_TITLE, start)
        for link in page.links:
            match classify_url(link.href):
                case UrlKind.BADGE:
                    root.children.append(self._badge_node(link.href, link.text))
                case UrlKind.TRAIL | UrlKind.TRAILMIX as kind if (
                    self._follow_trails and self._max_depth > 0 and link.href not in self._expanded
                ):
                    nested = await self._container(link.href, kind, 1)
                    if isinstance(nested, FetchError):
                        self._warn(f"Skipped {link.href}: {nested.reason}")
                    else:
                        root.children.append(nested)
        root.children[:] = _dedupe_flat(root.children)
        if not root.children:
            if page.private:
                raise PrivateProfileError(
                    f"{start} is private. Set the Trailblazer profile and its "
                    "badges to Public, then re-run."
                )
            raise NoBadgesFoundError(f"No badges were found on {start}.")
        return root

    # -- stage 2: badges → units, links → bodies ---------------------------
    async def _build_badge(self, url: Url, hint: str) -> Badge | None:
        page = await _settle(self._fetch(url))
        if isinstance(page, FetchError):
            self._warn(f"Skipped badge {url}: {page.reason}")
            return None
        kind = badge_kind(url) or BadgeKind.MODULE
        title = page.title or hint or _title_from_url(url)
        unit_urls = list(
            dict.fromkeys(link.href for link in page.links if is_unit_of(url, link.href))
        )
        badge = Badge(title=title, url=url, kind=kind)
        if not unit_urls:  # single-page badge: the landing page *is* the content
            badge.units.append(Unit(title, url, page.blocks, page.quiz))
        else:
            for unit_url, unit in zip(unit_urls, await self._fetch_many(unit_urls), strict=True):
                if isinstance(unit, FetchError):
                    self._warn(f"Skipped unit {unit_url}: {unit.reason}")
                    continue
                fallback = _title_from_url(unit_url)
                badge.units.append(Unit(unit.title or fallback, unit_url, unit.blocks, unit.quiz))
        if not badge.units:
            self._warn(f"Skipped badge {url}: none of its units could be fetched")
            return None
        self._progress(f"badge '{title}': {len(badge.units)} unit(s)")
        return badge

    async def _read_link(self, node: Node) -> None:
        """Try to read an external page. Failure is *not* an error: the page becomes a stub."""
        page = await _settle(self._fetch(node.url))
        if isinstance(page, FetchError):
            reason = (
                "HTTP 403: the site's bot protection refuses automated browsers, "
                "which this tool does not try to circumvent"
                if isinstance(page, BotBlockedError)
                else page.reason
            )
            node.note = f"The page could not be read automatically ({reason})."
            return
        if sum(len(b.text) for b in page.blocks) < MIN_LINK_CHARS:
            node.note = "The page has too little readable text to summarise."
            return
        node.page = page

    async def _materialise(self, root: Node) -> None:
        """Fetch units for every badge node and bodies for every link node."""
        badge_nodes = [n for n in root.walk() if n.kind.is_badge]
        urls = list(dict.fromkeys(n.url for n in badge_nodes))
        if self._max_badges is not None:
            keep = set(urls[: self._max_badges])
            urls = urls[: self._max_badges]
            for node in list(root.walk()):
                node.children[:] = [
                    c for c in node.children if not c.kind.is_badge or c.url in keep
                ]
            badge_nodes = [n for n in badge_nodes if n.url in keep]
        self._progress(f"discovered {len(urls)} unique badge page(s)")
        hints = {n.url: n.title for n in badge_nodes}
        async with asyncio.TaskGroup() as group:
            tasks = {u: group.create_task(self._build_badge(u, hints[u])) for u in urls}
        badges = {u: t.result() for u, t in tasks.items()}
        for node in list(root.walk()):
            node.children[:] = [c for c in node.children if not c.kind.is_badge or badges[c.url]]
        for node in root.walk():
            if node.kind.is_badge:
                node.badge = badges[node.url]
                if node.badge:
                    node.title = node.badge.title
        links = [n for n in root.walk() if n.kind is NodeKind.LINK and n.url]
        if links:
            unique: dict[Url, Node] = {}
            for node in links:
                unique.setdefault(node.url, node)
            if self._fetch_links:
                async with asyncio.TaskGroup() as group:
                    for node in unique.values():
                        group.create_task(self._read_link(node))
            else:
                for node in unique.values():
                    node.note = "External pages were not fetched (--no-fetch-links)."
            for node in links:
                first = unique[node.url]
                node.page, node.note = first.page, first.note
        if not any(
            n.kind.is_badge or n.kind is NodeKind.LINK or n.description == LOCKED_NOTE
            for n in root.walk()
        ):
            raise NoBadgesFoundError(f"No badges or links were found on {root.url or 'the input'}.")

    async def crawl_seeds(self, seeds: list[Url], label: str) -> CrawlResult:
        """Crawl an explicit list of badge/trail/trailmix URLs (e.g. from a file)."""
        root = Node(NodeKind.ROOT, ROOT_TITLE, "")
        for seed in seeds:
            kind = classify_url(seed)
            if kind is UrlKind.BADGE:
                root.children.append(self._badge_node(seed, ""))
            elif seed not in self._expanded:
                nested = await self._container(seed, kind, 1)
                if isinstance(nested, FetchError):
                    raise nested
                root.children.append(nested)
        root.children[:] = _dedupe_flat(root.children)
        return await self._finish(label, root)

    async def crawl(self, start_url: str) -> CrawlResult:
        start, kind = parse_start_url(start_url)
        if kind is UrlKind.BADGE:
            root = self._badge_node(start, "")
        elif kind is UrlKind.PROFILE:
            root = await self._profile(start)
        else:
            built = await self._container(start, kind, 0)
            if isinstance(built, FetchError):
                raise built
            root = built
        return await self._finish(start, root)

    async def _finish(self, start: Url, root: Node) -> CrawlResult:
        await self._materialise(root)
        if root.kind.is_badge and root.badge is None:
            raise NoBadgesFoundError("Every discovered badge failed to load.")
        return CrawlResult(start, root, sorted(self._warnings))


def _dedupe_flat(nodes: list[Node]) -> list[Node]:
    """Drop repeated *top-level* entries of one list that point at the same page."""
    seen: set[tuple[NodeKind, Url]] = set()
    out: list[Node] = []
    for node in nodes:
        key = (node.kind, node.url)
        if node.url and key in seen:
            continue
        seen.add(key)
        out.append(node)
    return out
