import pytest

from tests.conftest import BASE, MOD_A, MOD_B, PROFILE, FakeFetcher, item, page
from trailhead_docs.crawler import Crawler, parse_start_url
from trailhead_docs.errors import (
    BotBlockedError,
    FetchError,
    InvalidStartUrlError,
    NoBadgesFoundError,
    PrivateProfileError,
)
from trailhead_docs.models import Block, Node, NodeKind, QuizItem
from trailhead_docs.urls import UrlKind

U1, U2 = f"{MOD_A}/unit_one", f"{MOD_A}/unit_two"
TRAIL = f"{BASE}/content/learn/trails/apex"
MOD_C = f"{BASE}/content/learn/modules/extra"


def fetcher(**overrides: object) -> FakeFetcher:
    pages: dict = {
        PROFILE: page(PROFILE, links=(MOD_A, MOD_B, MOD_A + "/", TRAIL, "https://x.com")),
        MOD_A: page(MOD_A, "Apex Basics", links=(U1, U2, U1 + "?x=1", MOD_B)),
        U1: page(U1, "Unit One", blocks=(Block("p", "hi"),), quiz=(QuizItem("q", ("a", "b")),)),
        U2: page(U2, ""),
        MOD_B: page(MOD_B, "", links=()),
        TRAIL: page(TRAIL, links=(MOD_C, MOD_A, f"{BASE}/content/learn/trails/apex")),
        MOD_C: page(MOD_C, "Extra", links=()),
    }
    pages.update(overrides)
    return FakeFetcher(pages)


@pytest.mark.parametrize(
    ("raw", "kind", "url"),
    [
        ("https://www.salesforce.com/trailblazer/jane/#x", UrlKind.PROFILE, PROFILE),
        (f"{BASE}/users/00x/trailmixes", UrlKind.PROFILE, f"{BASE}/users/00x"),
        (TRAIL, UrlKind.TRAIL, TRAIL),
        (f"{BASE}/trailmixes/abc", UrlKind.TRAILMIX, f"{BASE}/trailmixes/abc"),
        (MOD_A + "/", UrlKind.BADGE, MOD_A),
    ],
)
def test_parse_start_url(raw: str, kind: UrlKind, url: str) -> None:
    assert parse_start_url(raw) == (url, kind)


@pytest.mark.parametrize("raw", ["", "not a url", "https://example.com/me/x", f"{U1}"])
def test_parse_start_url_rejects(raw: str) -> None:
    with pytest.raises(InvalidStartUrlError):
        parse_start_url(raw)


def shape(node: Node) -> list:
    """Compact nested representation: ``[kind, title, [children]]``."""
    return [node.kind.value, node.title, [shape(c) for c in node.children]]


async def test_crawl_profile_dedupes_and_orders() -> None:
    messages: list[str] = []
    f = fetcher()
    result = await Crawler(f, progress=messages.append).crawl(PROFILE)
    root = result.root
    assert root.kind is NodeKind.ROOT
    assert [c.url for c in root.children] == [MOD_A, MOD_B]
    assert [c.title for c in root.children] == ["Apex Basics", "Build App"]
    assert [c.kind for c in root.children] == [NodeKind.MODULE, NodeKind.PROJECT]
    assert root.children[0].badge is not None
    assert [u.url for u in root.children[0].badge.units] == [U1, U2]
    assert [u.title for u in root.children[0].badge.units] == ["Unit One", "Unit Two"]
    # single-page badge: landing page is its own unit
    assert root.children[1].badge is not None
    assert [u.url for u in root.children[1].badge.units] == [MOD_B]
    assert result.page_urls == [PROFILE, MOD_A, U1, U2, MOD_B]
    assert f.calls.count(MOD_A) == 1 and TRAIL not in f.calls
    assert any("discovered 2" in m for m in messages)


async def test_follow_trails_recurses_with_depth_limit() -> None:
    result = await Crawler(fetcher(), follow_trails=True, max_depth=1).crawl(PROFILE)
    assert shape(result.root)[2] == [
        ["module", "Apex Basics", []],
        ["project", "Build App", []],
        ["trail", "Apex", [["module", "Extra", []], ["module", "Apex Basics", []]]],
    ]
    shallow = await Crawler(fetcher(), follow_trails=True, max_depth=0).crawl(PROFILE)
    assert [c.url for c in shallow.root.children] == [MOD_A, MOD_B]


async def test_max_badges_prunes_everywhere() -> None:
    result = await Crawler(fetcher(), max_badges=1).crawl(PROFILE)
    assert [c.url for c in result.root.children] == [MOD_A]
    nested = await Crawler(fetcher(), follow_trails=True, max_badges=2).crawl(PROFILE)
    assert shape(nested.root)[2] == [
        ["module", "Apex Basics", []],
        ["project", "Build App", []],
        ["trail", "Apex", [["module", "Apex Basics", []]]],
    ]


async def test_badge_start_url_is_the_root() -> None:
    result = await Crawler(fetcher()).crawl(MOD_A)
    assert result.root.kind is NodeKind.MODULE and result.root.title == "Apex Basics"
    assert result.root.badge is not None and len(result.root.badge.units) == 2


async def test_trail_without_listing_falls_back_to_badge_links() -> None:
    from trailhead_docs.models import Link, PageContent

    trail = PageContent(
        url=TRAIL,
        title="",
        links=(Link(MOD_C, ""), Link(MOD_C, "Hinted"), Link(MOD_B, "Keep"), Link(f"{BASE}/x", "z")),
    )
    f = fetcher(**{TRAIL: trail, MOD_C: page(MOD_C, "")})
    result = await Crawler(f).crawl(TRAIL)
    assert result.root.kind is NodeKind.TRAIL and result.root.title == "Apex"
    assert [c.url for c in result.root.children] == [MOD_C, MOD_B]
    assert [c.title for c in result.root.children] == ["Extra", "Keep"]


async def test_start_page_failure_raises() -> None:
    with pytest.raises(FetchError):
        await Crawler(fetcher(**{PROFILE: FetchError(PROFILE, "HTTP 404")})).crawl(PROFILE)
    with pytest.raises(FetchError):
        await Crawler(fetcher(**{TRAIL: FetchError(TRAIL, "HTTP 404")})).crawl(TRAIL)


async def test_trail_failure_is_warning() -> None:
    f = fetcher(**{TRAIL: FetchError(TRAIL, "HTTP 500")})
    result = await Crawler(f, follow_trails=True).crawl(PROFILE)
    assert result.warnings == [f"Skipped {TRAIL}: HTTP 500"]


async def test_private_profile() -> None:
    f = fetcher(**{PROFILE: page(PROFILE, private=True)})
    with pytest.raises(PrivateProfileError):
        await Crawler(f).crawl(PROFILE)


async def test_no_badges() -> None:
    f = fetcher(**{PROFILE: page(PROFILE)})
    with pytest.raises(NoBadgesFoundError, match="No badges"):
        await Crawler(f).crawl(PROFILE)


async def test_failed_units_and_badges_are_skipped_with_warnings() -> None:
    f = fetcher(**{U2: FetchError(U2, "HTTP 500"), MOD_B: FetchError(MOD_B, "HTTP 404")})
    result = await Crawler(f).crawl(PROFILE)
    assert [c.url for c in result.root.children] == [MOD_A]
    assert result.root.children[0].badge is not None
    assert [u.url for u in result.root.children[0].badge.units] == [U1]
    assert result.warnings == [
        f"Skipped badge {MOD_B}: HTTP 404",
        f"Skipped unit {U2}: HTTP 500",
    ]


async def test_badge_with_all_units_failing_and_all_badges_failing() -> None:
    f = fetcher(**{U1: FetchError(U1, "x"), U2: FetchError(U2, "y"), MOD_B: FetchError(MOD_B, "z")})
    with pytest.raises(NoBadgesFoundError, match="No badges or links"):
        await Crawler(f).crawl(PROFILE)
    root_badge = fetcher(**{U1: FetchError(U1, "x"), U2: FetchError(U2, "y")})
    with pytest.raises(NoBadgesFoundError, match="Every discovered"):
        await Crawler(root_badge).crawl(MOD_A)


async def test_crawl_seeds_mixes_badges_and_trails() -> None:
    result = await Crawler(fetcher(), max_badges=3).crawl_seeds(
        [MOD_B, TRAIL, MOD_A, MOD_B, TRAIL], "list.txt"
    )
    assert result.start_url == "list.txt"
    assert shape(result.root)[2] == [
        ["project", "Build App", []],
        ["trail", "Apex", [["module", "Extra", []], ["module", "Apex Basics", []]]],
        ["module", "Apex Basics", []],
    ]


async def test_crawl_seeds_trail_failure_raises() -> None:
    f = fetcher(**{TRAIL: FetchError(TRAIL, "HTTP 500")})
    with pytest.raises(FetchError):
        await Crawler(f).crawl_seeds([TRAIL], "list.txt")


# -- trailmixes / trails: nested structure ---------------------------------

MIX = f"{BASE}/users/x/trailmixes/prep"
HELP = "https://help.salesforce.com/articleView?id=a.htm&type=5"
BLOCKED = "https://trailheadacademy.salesforce.com/exam"
FORM = "https://docs.google.com/forms/d/e/abc"
LONG = (Block("p", "x" * 250),)
NESTED_TRAIL = f"{BASE}/content/learn/trails/inner"
PROJ = f"{BASE}/content/learn/projects/proj"


def mix_pages(**overrides: object) -> FakeFetcher:
    items = (
        item("Link", "Exam Overview", BLOCKED, description="Top level"),
        item("Task", "Setup", description="Exam Weight 15%", duration="", points=""),
        item("Module", "Apex Basics", MOD_A, duration="~45 mins", points="+900 points"),
        item("Project", "Build App", MOD_B),
        item("Link", "KB", HELP, duration="~10 mins"),
        item("Module", "Apex Basics", MOD_A),  # repeated inside the same task: dropped
        item("Task", "Empty Task", description="Nothing here"),
        item("Task", "Data"),
        item("Module", "Apex Basics", MOD_A),  # same module under another task: kept
        item("Link", "Form", FORM),
        item("Link", "KB again", HELP),
        item("Community", "Join", ""),  # label without a URL -> terminal link with a note
        item("Module", "By unit", f"{MOD_C}/unit_x"),
        item("Link", "", f"{BASE}/en/academy/classes/x"),
    )
    return fetcher(
        **{
            MIX: page(MIX, "Prepare", items=items),
            BLOCKED: BotBlockedError(BLOCKED),
            HELP: page(HELP, "KB", blocks=LONG),
            FORM: page(FORM, "Form", blocks=(Block("p", "short"),)),
            f"{BASE}/en/academy/classes/x": FetchError("u", "timeout", retryable=True),
            **overrides,
        }
    )


async def test_trailmix_task_hierarchy_and_terminals() -> None:
    f = mix_pages()
    result = await Crawler(f).crawl(MIX)
    root = result.root
    assert root.kind is NodeKind.TRAILMIX and root.title == "Prepare"
    assert shape(root)[2] == [
        ["link", "Exam Overview", []],
        [
            "task",
            "Setup",
            [["module", "Apex Basics", []], ["project", "Build App", []], ["link", "KB", []]],
        ],
        ["task", "Empty Task", []],
        [
            "task",
            "Data",
            [
                ["module", "Apex Basics", []],
                ["link", "Form", []],
                ["link", "KB again", []],
                ["link", "Join", []],
                ["module", "Extra", []],
                ["link", "X", []],
            ],
        ],
    ]
    top, setup, empty, data = root.children
    assert top.note.startswith("The page could not be read automatically (HTTP 403")
    assert "circumvent" in top.note and top.page is None
    assert setup.description == "Exam Weight 15%" and not setup.url
    module = setup.children[0]
    assert (module.duration, module.points) == ("~45 mins", "+900 points")
    assert module.badge is not None and len(module.badge.units) == 2
    assert empty.children == [] and empty.description == "Nothing here"
    kb, form, kb_again, join, by_unit, academy = (setup.children[2], *data.children[1:])
    assert kb.page is not None and kb_again.page is kb.page and kb_again.url == HELP
    assert form.page is None and "too little readable text" in form.note
    assert join.url == "" and join.note == "This entry has no URL on the Trailhead page."
    assert by_unit.url == MOD_C and by_unit.badge is not None
    assert academy.note == "The page could not be read automatically (timeout)."
    assert f.calls.count(HELP) == 1 and f.calls.count(MOD_A) == 1
    assert HELP in result.page_urls and U1 in result.page_urls and "" not in result.page_urls


async def test_no_fetch_links_leaves_stubs() -> None:
    f = mix_pages()
    result = await Crawler(f, fetch_links=False).crawl(MIX)
    assert HELP not in f.calls and BLOCKED not in f.calls
    links = [n for n in result.root.walk() if n.kind is NodeKind.LINK and n.url]
    assert links and all("--no-fetch-links" in n.note for n in links)


async def test_max_badges_keeps_links_and_tasks() -> None:
    result = await Crawler(mix_pages(), max_badges=1).crawl(MIX)
    badges = [n.url for n in result.root.walk() if n.kind.is_badge]
    assert badges == [MOD_A, MOD_A]  # only the first unique badge, kept under both tasks
    assert [c.title for c in result.root.children[1].children] == ["Apex Basics", "KB"]


def trail_pages(**overrides: object) -> FakeFetcher:
    items = (
        item("Task", "Milestone 1"),
        item("Badge", "Apex Basics", MOD_A, duration="~10 mins", points="+100 Points"),
        item("Trail", "Inner", NESTED_TRAIL, description="Nested"),
        item("Trailmix", "Again", MIX),
        item("Task", "Milestone 2"),
        item("Trail", "Missing", f"{BASE}/content/learn/trails/missing"),
        item("Project", "Proj", PROJ),
    )
    return fetcher(
        **{
            TRAIL: page(TRAIL, "Big Trail", items=items),
            NESTED_TRAIL: page(
                NESTED_TRAIL, "Inner Trail", items=(item("Module", "Extra", MOD_C),)
            ),
            MIX: page(MIX, "Prep", items=(item("Trail", "Loop", TRAIL),)),
            f"{BASE}/content/learn/trails/missing": FetchError("m", "HTTP 404"),
            PROJ: page(PROJ, "Proj"),
            **overrides,
        }
    )


async def test_trail_nests_trails_and_guards_cycles() -> None:
    result = await Crawler(trail_pages()).crawl(TRAIL)
    assert shape(result.root) == [
        "trail",
        "Big Trail",
        [
            [
                "task",
                "Milestone 1",
                [
                    ["module", "Apex Basics", []],
                    ["trail", "Inner Trail", [["module", "Extra", []]]],
                    ["trailmix", "Prep", [["link", "Loop", []]]],
                ],
            ],
            ["task", "Milestone 2", [["link", "Missing", []], ["project", "Proj", []]]],
        ],
    ]
    inner = result.root.children[0].children[1]
    assert inner.description == "Nested"
    assert any("Not expanding" in w and TRAIL in w for w in result.warnings)
    assert any("Skipped" in w and "HTTP 404" in w for w in result.warnings)


async def test_depth_limit_turns_nested_trails_into_links() -> None:
    result = await Crawler(trail_pages(), max_depth=0).crawl(TRAIL)
    milestone = result.root.children[0]
    assert [c.kind for c in milestone.children] == [
        NodeKind.MODULE,
        NodeKind.LINK,
        NodeKind.LINK,
    ]


async def test_only_tasks_found_is_an_error() -> None:
    f = fetcher(**{MIX: page(MIX, "Empty", items=(item("Task", "Lonely"),))})
    with pytest.raises(NoBadgesFoundError, match="No badges or links"):
        await Crawler(f).crawl(MIX)


LOCKED = f"{BASE}/content/learn/trails/locked-trail"


async def test_locked_trail_lists_milestones_without_steps() -> None:
    f = fetcher(
        **{
            LOCKED: page(
                LOCKED, "Locked", items=(item("Task", "Step one"), item("Task", "Step two"))
            )
        }
    )
    result = await Crawler(f).crawl(LOCKED)
    kids = result.root.children
    assert [k.title for k in kids] == ["Step one", "Step two"]
    assert all(k.kind is NodeKind.TASK and k.description for k in kids)


async def test_crawl_seeds_expands_trailmix() -> None:
    result = await Crawler(mix_pages()).crawl_seeds([MIX], "list.txt")
    assert result.root.kind is NodeKind.ROOT
    assert result.root.children[0].kind is NodeKind.TRAILMIX
