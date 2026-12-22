"""Domain models: scraped content (dataclasses) and LLM output (pydantic)."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trailhead_docs.urls import BadgeKind, Url

# --------------------------------------------------------------------------
# Scraped content
# --------------------------------------------------------------------------

type BlockKind = str  # h1..h6, p, li, code, quote


@dataclass(frozen=True, slots=True)
class Link:
    href: str
    text: str


@dataclass(frozen=True, slots=True)
class Block:
    kind: BlockKind
    text: str


@dataclass(frozen=True, slots=True)
class QuizItem:
    """A knowledge-check question as scraped (answers are NOT exposed by Trailhead)."""

    question: str
    options: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Item:
    """One entry of a trail/trailmix listing, in document order.

    ``label`` is the type badge Trailhead shows ("Task", "Module", "Project", "Link",
    "Badge", "Community", ...). A milestone heading of a trail is reported as "Task".
    """

    label: str
    title: str
    href: Url = ""
    description: str = ""
    duration: str = ""
    points: str = ""


@dataclass(frozen=True, slots=True)
class PageContent:
    url: Url
    title: str
    blocks: tuple[Block, ...] = ()
    links: tuple[Link, ...] = ()
    quiz: tuple[QuizItem, ...] = ()
    private: bool = False
    items: tuple[Item, ...] = ()


@dataclass(slots=True)
class Unit:
    title: str
    url: Url
    blocks: tuple[Block, ...] = ()
    quiz: tuple[QuizItem, ...] = ()


@dataclass(slots=True)
class Badge:
    title: str
    url: Url
    kind: BadgeKind
    units: list[Unit] = field(default_factory=list)


ROOT_TITLE = "Trailhead study guides"


class NodeKind(StrEnum):
    ROOT = "root"  # synthetic: a profile or an explicit list of seeds
    TRAILMIX = "trailmix"
    TRAIL = "trail"
    TASK = "task"  # trailmix Task / trail milestone: a parent of items (or terminal)
    MODULE = "module"
    PROJECT = "project"
    SUPERBADGE = "superbadge"
    LINK = "link"  # terminal page (external or unclassified)
    UNIT = "unit"  # only used to describe sections of a module in outlines

    @property
    def label(self) -> str:
        return {"root": "Collection", "unit": "Section"}.get(self.value, self.value.title())

    @property
    def emoji(self) -> str:
        return {
            "root": "📚",
            "trailmix": "🧺",
            "trail": "🛤️",
            "task": "📌",
            "module": "🎓",
            "project": "🛠️",
            "superbadge": "🏆",
            "link": "🔗",
            "unit": "📄",
        }[self.value]

    @property
    def is_container(self) -> bool:
        return self in {NodeKind.ROOT, NodeKind.TRAILMIX, NodeKind.TRAIL, NodeKind.TASK}

    @property
    def is_badge(self) -> bool:
        return self in {NodeKind.MODULE, NodeKind.PROJECT, NodeKind.SUPERBADGE}


@dataclass(slots=True)
class Node:
    """A vertex of the content tree discovered on a Trailhead page.

    Containers (root, trail, trailmix, task) own ``children``; modules, projects and
    superbadges own ``badge.units``; links are terminal. Any node may have no children.
    """

    kind: NodeKind
    title: str
    url: Url = ""
    description: str = ""
    duration: str = ""
    points: str = ""
    children: list[Node] = field(default_factory=list)
    badge: Badge | None = None
    page: PageContent | None = None  # fetched body of a link
    note: str = ""  # why a link has no readable body

    def walk(self) -> Iterator[Node]:
        """Pre-order traversal including ``self``."""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(slots=True)
class CrawlResult:
    start_url: Url
    root: Node
    warnings: list[str] = field(default_factory=list)

    @property
    def page_urls(self) -> list[Url]:
        """Unique, ordered list of every page that was consumed."""
        urls: dict[Url, None] = {}
        for node in self.root.walk():
            if node.url:
                urls[node.url] = None
            if node.badge:
                for unit in node.badge.units:
                    urls[unit.url] = None
        return list(urls)


# --------------------------------------------------------------------------
# Study guide (validated LLM / offline output)
# --------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LearningSection(_Strict):
    heading: str = Field(min_length=1, description="Unit or topic name.")
    points: list[str] = Field(min_length=1, description="Self-contained key facts.")


class Term(_Strict):
    term: str = Field(min_length=1)
    definition: str = Field(min_length=1)


class CodeExample(_Strict):
    title: str = Field(min_length=1)
    language: str = Field(default="", description="Fence language, e.g. apex, soql.")
    code: str = Field(min_length=1)


class QuizQuestion(_Strict):
    question: str = Field(min_length=3)
    options: list[str] = Field(min_length=2, max_length=6)
    correct: list[int] = Field(min_length=1, description="0-based indices of every correct option.")
    explanation: str = Field(min_length=1, description="Why the correct option(s) are right.")

    @model_validator(mode="after")
    def _check_indices(self) -> Self:
        if len(set(self.correct)) != len(self.correct):
            raise ValueError("correct contains duplicate indices")
        if any(not 0 <= i < len(self.options) for i in self.correct):
            raise ValueError("correct index out of range")
        return self


class StudyGuide(_Strict):
    overview: str = Field(min_length=1)
    key_learnings: list[LearningSection] = Field(min_length=1)
    glossary: list[Term] = Field(default_factory=list)
    code_examples: list[CodeExample] = Field(default_factory=list)
    revision_checklist: list[str] = Field(default_factory=list)
    quiz: list[QuizQuestion] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class GuideResult:
    guide: StudyGuide
    generator: str
    notes: tuple[str, ...] = ()
