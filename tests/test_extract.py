from trailhead_docs.extract import (
    EXTRACT_JS,
    blocks_to_markdown,
    clean_title,
    parse_extraction,
)
from trailhead_docs.models import Block, Item, Link, QuizItem

URL = "https://trailhead.salesforce.com/content/learn/modules/x"


def test_clean_title() -> None:
    assert clean_title("Apex Basics | Salesforce Trailhead") == "Apex Basics"
    assert clean_title("  A   B – Trailhead ") == "A B"
    assert clean_title("", "fb") == "fb"


def test_parse_extraction_full() -> None:
    raw = {
        "title": "Mod | Trailhead",
        "docTitle": "ignored",
        "blocks": [
            {"kind": "h2", "text": "  Hello   world "},
            {"kind": "h2", "text": "Hello world"},  # consecutive duplicate dropped
            {"kind": "p", "text": ""},  # empty dropped
            {"kind": "weird", "text": "x"},  # unknown kind dropped
            {"kind": "code", "text": "\nline1\n  line2\n"},
        ],
        "links": [
            {"href": "/content/learn/modules/x/y?z=1", "text": " Unit  Y "},
            {"href": "mailto:a@b.c", "text": "mail"},
        ],
        "quiz": [
            {"question": " Q1 ? ", "options": ["A one", "B two", "B two", "C three"]},
            {"question": "Q2", "options": ["A custom thing", "other"]},
            {"question": "", "options": ["a", "b"]},
            {"question": "Q3", "options": ["only"]},
            {"question": "Q1 ?", "options": ["one", "two", "three"]},
        ],
        "bodyText": "This profile is private.",
    }
    page = parse_extraction(URL, raw, base="https://trailhead.salesforce.com/en-us/foo")
    assert page.title == "Mod"
    assert page.blocks == (Block("h2", "Hello world"), Block("code", "line1\n  line2"))
    assert page.links == (
        Link("https://trailhead.salesforce.com/content/learn/modules/x/y", "Unit Y"),
    )
    assert page.quiz == (
        QuizItem("Q1 ?", ("one", "two", "three")),
        QuizItem("Q2", ("A custom thing", "other")),
    )
    assert page.private


def test_parse_extraction_empty_and_fallback_title() -> None:
    page = parse_extraction(URL, {"docTitle": "Doc | Salesforce Trailhead"})
    assert (page.title, page.blocks, page.links, page.quiz, page.private) == (
        "Doc",
        (),
        (),
        (),
        False,
    )


def test_blocks_to_markdown() -> None:
    blocks = [
        Block("h2", "Title"),
        Block("p", "Para"),
        Block("li", "Item"),
        Block("quote", "Quote"),
        Block("code", "a ``` b"),
    ]
    assert blocks_to_markdown(blocks) == (
        "## Title\n\nPara\n\n- Item\n\n> Quote\n\n````\na ``` b\n````"
    )
    assert blocks_to_markdown([Block("code", "x")]) == "```\nx\n```"


def test_js_is_an_arrow_function() -> None:
    assert EXTRACT_JS.strip().startswith("() =>")


def test_parse_extraction_items() -> None:
    raw = {
        "items": [
            {"label": "Task", "title": " Config  and Setup ", "href": "", "description": "W 15%"},
            {
                "label": "Module",
                "title": "Platform",
                "href": "/content/learn/modules/p?trailmix_creator_id=x&trailmix_slug=y",
                "description": " Intro ",
                "duration": "~45  mins",
                "points": "+900 points",
            },
            {
                "label": "Module",
                "title": "Platform",
                "href": "/content/learn/modules/p",
                "description": "Intro",
                "duration": "~45 mins",
                "points": "+900 points",
            },
            {
                "label": "Link",
                "title": "KB",
                "href": "https://help.salesforce.com/articleView?id=a.htm&type=5&utm_x=1#frag",
            },
            {"label": "Link", "title": "", "href": "https://x.test/doc/"},
            {"label": "Link", "title": "", "href": ""},  # no title and no href: dropped
            {"label": "", "title": "no label"},  # dropped
        ]
    }
    page = parse_extraction(URL, raw, base="https://trailhead.salesforce.com/x")
    assert page.items == (
        Item("Task", "Config and Setup", "", "W 15%"),
        Item(
            "Module",
            "Platform",
            "https://trailhead.salesforce.com/content/learn/modules/p",
            "Intro",
            "~45 mins",
            "+900 points",
        ),
        Item("Link", "KB", "https://help.salesforce.com/articleView?id=a.htm&type=5"),
        Item("Link", "", "https://x.test/doc"),
    )


def test_items_js_present() -> None:
    assert "collectItems" in EXTRACT_JS and "milestone-title" in EXTRACT_JS
