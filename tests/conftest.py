"""Shared fixtures and fakes."""

from collections.abc import Mapping

import pytest

from trailhead_docs.errors import FetchError
from trailhead_docs.models import Block, Item, Link, PageContent, QuizItem
from trailhead_docs.urls import normalize_url

BASE = "https://trailhead.salesforce.com"
PROFILE = "https://www.salesforce.com/trailblazer/jane"
MOD_A = f"{BASE}/content/learn/modules/apex_basics"
MOD_B = f"{BASE}/content/learn/projects/build_app"


def item(label: str, title: str, href: str = "", **extra: str) -> Item:
    return Item(label, title, href, **extra)


def page(
    url: str,
    title: str = "",
    *,
    links: tuple[str, ...] = (),
    blocks: tuple[Block, ...] = (),
    quiz: tuple[QuizItem, ...] = (),
    private: bool = False,
    items: tuple[Item, ...] = (),
) -> PageContent:
    return PageContent(
        url=url,
        title=title,
        blocks=blocks,
        links=tuple(Link(normalize_url(href), "") for href in links if normalize_url(href)),
        quiz=quiz,
        private=private,
        items=items,
    )


class FakeFetcher:
    """Maps URL → PageContent | FetchError; records calls."""

    def __init__(self, pages: Mapping[str, PageContent | FetchError]) -> None:
        self.pages = dict(pages)
        self.calls: list[str] = []

    async def fetch(self, url: str) -> PageContent:
        self.calls.append(url)
        result = self.pages[url]
        if isinstance(result, FetchError):
            raise result
        return result


@pytest.fixture
def text_blocks() -> tuple[Block, ...]:
    return (
        Block("h2", "Sobjects"),
        Block(
            "p",
            "Every record in Salesforce is natively represented as an sObject in Apex. "
            "Apex developers write triggers and classes against sObjects every day.",
        ),
        Block("li", "Use the insert statement to create records in the database."),
        Block("li", "Instead, use the update statement for existing records."),
        Block("p", "Tip: always bulkify your Apex triggers for large data volumes."),
        Block("p", "Governor Limits: Apex enforces per-transaction limits on resources."),
        Block("li", "Enter SFDX: Create Apex Class and press Enter to continue now."),
        Block("li", "Apex Developer Guide: Introducing Apex"),
        Block("li", "A Very Long Term Name Here: this definition is long enough to count."),
        Block("code", "Account a = new Account(Name='Acme');\ninsert a;"),
    )
