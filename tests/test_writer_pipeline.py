import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

import pytest
from markdown_it import MarkdownIt

from tests.conftest import BASE, MOD_A, MOD_B, PROFILE, FakeFetcher, item, page
from trailhead_docs.errors import BotBlockedError, SummarizerError
from trailhead_docs.models import Badge, Block, GuideResult, Node, NodeKind
from trailhead_docs.pipeline import Placed, _first_link, generate
from trailhead_docs.summarizer import OfflineSummarizer
from trailhead_docs.writer import folder_name, write_atomic

U1 = f"{MOD_A}/unit_one"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_folder_name_padding() -> None:
    assert folder_name(1, 9, "Apex Basics") == "01-apex-basics"
    assert folder_name(7, 120, "X") == "007-x"


def test_write_atomic(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.md"
    write_atomic(target, "one\n")
    write_atomic(target, "two\n")
    assert target.read_text() == "two\n"
    assert [p.name for p in target.parent.iterdir()] == ["b.md"]


def test_write_atomic_cleans_up_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        write_atomic(tmp_path / "x.md", "data")
    assert list(tmp_path.iterdir()) == []


def make_fetcher() -> FakeFetcher:
    return FakeFetcher(
        {
            PROFILE: page(PROFILE, links=(MOD_A, MOD_B)),
            MOD_A: page(MOD_A, "Apex Basics", links=(U1,)),
            U1: page(
                U1,
                "Unit One",
                blocks=(Block("p", "Apex runs on the Salesforce platform and executes triggers."),),
            ),
            MOD_B: page(MOD_B, "Build App"),
        }
    )


class Failing:
    async def summarize(self, badge: Badge) -> GuideResult:
        raise SummarizerError("nope")


async def test_generate_multi_badge_layout_and_resume(tmp_path: Path) -> None:
    messages: list[str] = []
    report = await generate(
        start_url=PROFILE,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=OfflineSummarizer(),
        progress=messages.append,
        now=lambda: NOW,
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "01-apex-basics",
        "02-build-app",
        "README.md",
    ]
    badge_dir = tmp_path / "01-apex-basics"
    landing = (badge_dir / "README.md").read_text()
    assert landing.startswith("# Apex Basics")
    assert "[1\ufe0f\u20e3 Unit One](01-unit-one/README.md)" in landing
    assert "Back to **Trailhead study guides**](../README.md)" in landing
    assert "Next **2\ufe0f\u20e3 Build App**](../02-build-app/README.md)" in landing
    unit = (badge_dir / "01-unit-one" / "README.md").read_text()
    assert unit.startswith("# Unit One") and "Back to **Apex Basics**](../README.md)" in unit
    assert (badge_dir / "01-unit-one" / ".guide.json").exists()
    # a badge without unit pages becomes its own single section
    assert (tmp_path / "02-build-app" / "01-build-app" / "README.md").exists()
    assert report.page_count == 4 and not report.skipped
    index = (tmp_path / "README.md").read_text()
    assert "(01-apex-basics/README.md)" in index and "2026-01-01" in index

    unit_readme = badge_dir / "01-unit-one" / "README.md"
    unit_readme.write_text("edited\n")
    again = await generate(
        start_url=PROFILE,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=Failing(),
        now=lambda: NOW,
    )
    assert len(again.skipped) == 2 and unit_readme.read_text().startswith("# Unit One")
    assert "(01-apex-basics/README.md)" in (tmp_path / "README.md").read_text()

    (badge_dir / "01-unit-one" / ".guide.json").write_text("{broken")
    healed = await generate(
        start_url=PROFILE,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=OfflineSummarizer(),
        now=lambda: NOW,
    )
    assert len(healed.skipped) == 1 and unit_readme.read_text().startswith("# Unit One")

    forced = await generate(
        start_url=PROFILE,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=OfflineSummarizer(),
        force=True,
        now=lambda: NOW,
    )
    assert not forced.skipped


async def test_single_badge_is_the_output_root(tmp_path: Path) -> None:
    await generate(
        start_url=MOD_A,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=OfflineSummarizer(),
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01-unit-one", "README.md"]
    landing = (tmp_path / "README.md").read_text()
    assert landing.startswith("# Apex Basics") and "\u21a9\ufe0f" not in landing
    assert "Next **1\ufe0f\u20e3 Unit One**](01-unit-one/README.md)" in landing
    unit = (tmp_path / "01-unit-one" / "README.md").read_text()
    assert "Previous" not in unit and "Next" not in unit
    assert "Back to **Apex Basics**](../README.md)" in unit


async def test_multiple_units_link_to_siblings(tmp_path: Path) -> None:
    u2 = f"{MOD_A}/unit_two"
    fetcher = FakeFetcher(
        {
            MOD_A: page(MOD_A, "Apex Basics", links=(U1, u2)),
            U1: page(U1, "Unit One", blocks=(Block("p", "Apex runs on the platform now."),)),
            u2: page(u2, "Unit Two", blocks=(Block("p", "Triggers fire before and after saves."),)),
        }
    )
    await generate(
        start_url=MOD_A, output_dir=tmp_path, fetcher=fetcher, summarizer=OfflineSummarizer()
    )
    first = (tmp_path / "01-unit-one" / "README.md").read_text()
    second = (tmp_path / "02-unit-two" / "README.md").read_text()
    assert "Next **2\ufe0f\u20e3 Unit Two**](../02-unit-two/README.md)" in first
    assert "Previous **1\ufe0f\u20e3 Unit One**](../01-unit-one/README.md)" in second


async def test_generate_falls_back_to_offline(tmp_path: Path) -> None:
    report = await generate(
        start_url=PROFILE,
        output_dir=tmp_path,
        fetcher=make_fetcher(),
        summarizer=Failing(),
    )
    assert len(report.warnings) == 2 and "offline summariser" in report.warnings[0]
    unit = tmp_path / "01-apex-basics" / "01-unit-one" / "README.md"
    assert "Offline extractive summariser" in unit.read_text()
    assert "Warnings" in (tmp_path / "README.md").read_text()


async def test_generate_without_fallback_raises(tmp_path: Path) -> None:
    with pytest.raises(SummarizerError, match="nope"):
        await generate(
            start_url=PROFILE,
            output_dir=tmp_path,
            fetcher=make_fetcher(),
            summarizer=Failing(),
            fallback_offline=False,
        )


async def test_badge_without_pages_still_gets_landing(tmp_path: Path) -> None:
    fetcher = FakeFetcher({MOD_A: page(MOD_A, "Apex Basics")})
    await generate(
        start_url=MOD_A, output_dir=tmp_path, fetcher=fetcher, summarizer=OfflineSummarizer()
    )
    assert (tmp_path / "README.md").exists()


# -- nested trailmix layout --------------------------------------------------

MIX = f"{BASE}/users/x/trailmixes/prep"
HELP = "https://help.salesforce.com/articleView?id=a.htm&type=5"
BLOCKED = "https://trailheadacademy.salesforce.com/exam"
BODY = (Block("p", "Salesforce admins configure objects, fields and page layouts for users. " * 4),)


def mix_fetcher() -> FakeFetcher:
    items = (
        item("Link", "Exam Overview", BLOCKED),
        item("Task", "Configuration", description="Exam Weight 15%"),
        item("Module", "Apex Basics", MOD_A, duration="~45 mins", points="+900 points"),
        item("Link", "Admin Guide", HELP, duration="~10 mins"),
        item("Task", "Automation"),
        item("Module", "Apex Basics", MOD_A),
        item("Project", "Build App", MOD_B),
        item("Task", "Terminal Task"),
    )
    return FakeFetcher(
        {
            MIX: page(MIX, "Admin Prep", items=items),
            BLOCKED: BotBlockedError(BLOCKED),
            HELP: page(HELP, "Admin Guide", blocks=BODY),
            MOD_A: page(MOD_A, "Apex Basics", links=(U1,)),
            U1: page(U1, "Unit One", blocks=(Block("p", "Apex runs on the platform."),)),
            MOD_B: page(MOD_B, "Build App", blocks=BODY),
        }
    )


class Counting:
    def __init__(self) -> None:
        self.titles: list[str] = []
        self.inner = OfflineSummarizer()

    async def summarize(self, badge: Badge) -> GuideResult:
        self.titles.append(badge.title)
        return await self.inner.summarize(badge)


_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")


def check_tree(root: Path) -> int:
    """Every page is valid GFM (no raw HTML), has the frame, and its relative links resolve."""
    md = MarkdownIt("commonmark").enable("table")
    pages = sorted(root.rglob("README.md"))
    for path in pages:
        text = path.read_text()
        tokens = md.parse(text)
        assert not [t for t in tokens if t.type in {"html_block", "html_inline"}], path
        assert "## \U0001f4cb Table of Contents" in text and "(#-table-of-contents)" in text, path
        assert text.rstrip().endswith("---"), path
        for target in _LINK.findall(text):
            if target.startswith(("http", "#", "mailto")):
                continue
            assert (path.parent / unquote(target.split("#")[0])).exists(), (path, target)
    return len(pages)


async def test_trailmix_nested_layout(tmp_path: Path) -> None:
    summarizer = Counting()
    report = await generate(
        start_url=MIX,
        output_dir=tmp_path,
        fetcher=mix_fetcher(),
        summarizer=summarizer,
        now=lambda: NOW,
    )
    rel = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("README.md"))
    assert rel == [
        "01-exam-overview/README.md",
        "02-configuration/01-apex-basics/01-unit-one/README.md",
        "02-configuration/01-apex-basics/README.md",
        "02-configuration/02-admin-guide/README.md",
        "02-configuration/README.md",
        "03-automation/01-apex-basics/01-unit-one/README.md",
        "03-automation/01-apex-basics/README.md",
        "03-automation/02-build-app/01-build-app/README.md",
        "03-automation/02-build-app/README.md",
        "03-automation/README.md",
        "04-terminal-task/README.md",
        "README.md",
    ]
    assert check_tree(tmp_path) == 12
    # a module shown under two tasks is summarised once, the readable link once
    assert sorted(summarizer.titles) == ["Admin Guide", "Build App", "Unit One"]
    assert report.page_count == 6

    root = (tmp_path / "README.md").read_text()
    assert root.startswith("# Admin Prep") and "Next **1\ufe0f\u20e3 Exam Overview**" in root
    assert "[Configuration](02-configuration/README.md) \u00b7 Task" in root
    assert "  - Exam Weight 15%" in root
    assert "[Unit One](02-configuration/01-apex-basics/01-unit-one/README.md)" in root
    assert "generated 2026-01-01" in root

    task = (tmp_path / "02-configuration" / "README.md").read_text()
    assert "Back to **Admin Prep**](../README.md)" in task
    assert "Previous **1\ufe0f\u20e3 Exam Overview**](../01-exam-overview/README.md)" in task
    assert "Next **3\ufe0f\u20e3 Automation**](../03-automation/README.md)" in task
    module = (tmp_path / "02-configuration" / "01-apex-basics" / "README.md").read_text()
    assert "Back to **Configuration**](../README.md)" in module and "~45 mins" in module
    assert "Next **2\ufe0f\u20e3 Admin Guide**](../02-admin-guide/README.md)" in module
    link_page = (tmp_path / "02-configuration" / "02-admin-guide" / "README.md").read_text()
    assert "Link \u00b7 ~10 mins" in link_page and "Key Learnings" in link_page
    assert "Previous **1\ufe0f\u20e3 Apex Basics**" in link_page
    assert (tmp_path / "02-configuration" / "02-admin-guide" / ".guide.json").exists()
    stub = (tmp_path / "01-exam-overview" / "README.md").read_text()
    assert "bot protection" in stub and "Key Learnings" not in stub
    terminal = (tmp_path / "04-terminal-task" / "README.md").read_text()
    assert "terminal item" in terminal and "Previous **3\ufe0f\u20e3 Automation**" in terminal

    again = Counting()
    redo = await generate(
        start_url=MIX, output_dir=tmp_path, fetcher=mix_fetcher(), summarizer=again, now=lambda: NOW
    )
    assert again.titles == [] and len(redo.skipped) == 3
    assert check_tree(tmp_path) == 12


async def test_trail_milestones_with_seed_file(tmp_path: Path) -> None:
    report = await generate(
        seeds=[MIX, MOD_B],
        seeds_label="my.txt",
        output_dir=tmp_path,
        fetcher=mix_fetcher(),
        summarizer=OfflineSummarizer(),
        fetch_links=False,
        now=lambda: NOW,
    )
    root = (tmp_path / "README.md").read_text()
    assert "Source: `my.txt`" in root and "(01-admin-prep/README.md)" in root
    assert check_tree(tmp_path) == len(list(tmp_path.rglob("README.md")))
    assert not [w for w in report.warnings if "Skipped" in w]
    assert "not fetched" in (tmp_path / "01-admin-prep/01-exam-overview/README.md").read_text()


def test_terminal_landing_has_no_first_link() -> None:
    assert _first_link(Placed(Node(NodeKind.TASK, "t"), Path("t"))) is None


class Quizzing:
    """Offline guides plus one quiz question, so question counts are non-zero."""

    async def summarize(self, badge: Badge) -> GuideResult:
        from trailhead_docs.models import QuizQuestion

        result = await OfflineSummarizer().summarize(badge)
        question = QuizQuestion(
            question="Which one?", options=["a", "b"], correct=[0], explanation="x"
        )
        return GuideResult(result.guide.model_copy(update={"quiz": [question]}), "stub")


async def test_question_counts_roll_up_the_tree(tmp_path: Path) -> None:
    await generate(start_url=MIX, output_dir=tmp_path, fetcher=mix_fetcher(), summarizer=Quizzing())
    root = (tmp_path / "README.md").read_text()
    assert "[Configuration](02-configuration/README.md) \u00b7 Task \u00b7 2 questions" in root
    assert (
        "[Unit One](02-configuration/01-apex-basics/01-unit-one/README.md) \u00b7 Section \u00b7 1 questions"
        in root
    )
    assert (
        "[Admin Guide](02-configuration/02-admin-guide/README.md) \u00b7 Link \u00b7 ~10 mins \u00b7 1 questions"
        in root
    )
    assert (
        "[Exam Overview](01-exam-overview/README.md) \u00b7 Link \u00b7 summary unavailable" in root
    )
    assert "4 quiz questions" in root
