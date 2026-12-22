import pytest

from trailhead_docs.urls import (
    BadgeKind,
    UrlKind,
    badge_kind,
    canonical_profile_url,
    classify_url,
    github_anchor,
    is_unit_of,
    item_url,
    md_url,
    normalize_url,
    slugify,
)

B = "https://trailhead.salesforce.com"


@pytest.mark.parametrize(
    ("raw", "base", "expected"),
    [
        (
            "HTTP://Trailhead.Salesforce.com/content/learn/modules/x/?a=1#f",
            None,
            f"{B}/content/learn/modules/x",
        ),
        ("/en-us/content/learn/modules/x", f"{B}/foo", f"{B}/content/learn/modules/x"),
        (
            "//trailhead.salesforce.com//content//learn/modules/x",
            "https://a.b",
            f"{B}/content/learn/modules/x",
        ),
        ("/es-mx/trailmixes/abc", B, f"{B}/trailmixes/abc"),
        ("mailto:a@b.c", None, ""),
        ("javascript:void(0)", None, ""),
        ("", None, ""),
        ("https://", None, ""),
    ],
)
def test_normalize_url(raw: str, base: str | None, expected: str) -> None:
    assert normalize_url(raw, base) == expected


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://www.salesforce.com/trailblazer/jane", UrlKind.PROFILE),
        ("https://trailhead.salesforce.com/me/jane", UrlKind.PROFILE),
        ("https://trailhead.salesforce.com/users/00x/trailmixes", UrlKind.PROFILE),
        (f"{B}/content/learn/modules/x", UrlKind.BADGE),
        (f"{B}/content/learn/projects/x", UrlKind.BADGE),
        (f"{B}/content/learn/superbadges/x", UrlKind.BADGE),
        (f"{B}/content/learn/modules/x/y", UrlKind.UNIT),
        (f"{B}/content/learn/trails/x", UrlKind.TRAIL),
        (f"{B}/content/learn/paths/x", UrlKind.TRAIL),
        (f"{B}/trailmixes/x", UrlKind.TRAILMIX),
        (f"{B}/users/strailhead/trailmixes/prep", UrlKind.TRAILMIX),
        ("https://www.salesforce.com/users/a/trailmixes/b", UrlKind.PROFILE),
        (f"{B}/content/learn/modules/x/y/z", UrlKind.OTHER),
        ("https://example.com/content/learn/modules/x", UrlKind.OTHER),
        (f"{B}/credentials", UrlKind.OTHER),
    ],
)
def test_classify_url(url: str, kind: UrlKind) -> None:
    assert classify_url(url) is kind


def test_canonical_profile_url() -> None:
    assert canonical_profile_url(f"{B}/users/00x/trailmixes") == f"{B}/users/00x"
    assert canonical_profile_url(f"{B}/other") == f"{B}/other"


def test_badge_kind_and_labels() -> None:
    assert badge_kind(f"{B}/content/learn/modules/x") is BadgeKind.MODULE
    assert badge_kind(f"{B}/content/learn/projects/x") is BadgeKind.PROJECT
    assert badge_kind(f"{B}/content/learn/modules/x/y") is None
    assert [k.label for k in BadgeKind] == ["Module", "Project", "Superbadge", "Link"]


def test_is_unit_of() -> None:
    badge = f"{B}/content/learn/modules/x"
    assert is_unit_of(badge, f"{badge}/y")
    assert not is_unit_of(badge, badge)
    assert not is_unit_of(badge, f"{B}/content/learn/modules/z/y")
    assert not is_unit_of(badge, "https://example.com/content/learn/modules/x/y")


def test_slugify() -> None:
    assert slugify("Apex Basics & Database!") == "apex-basics-database"
    assert slugify("Café  Münch") == "cafe-munch"
    assert slugify("日本語") == "untitled"
    assert slugify("日本語", fallback="x") == "x"
    assert slugify("a" * 100, max_len=10) == "a" * 10
    assert slugify("ab cd", max_len=3) == "ab"


def test_github_anchor_and_md_url() -> None:
    assert github_anchor("Quick revision checklist") == "quick-revision-checklist"
    assert github_anchor("  Q&A: Why? ") == "qa-why"
    assert md_url("https://x.y/a (b)") == "https://x.y/a%20%28b%29"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "/en-us/content/learn/modules/x?trail_id=1#a",
            "https://trailhead.salesforce.com/content/learn/modules/x",
        ),
        (
            "https://Help.salesforce.com//articleView?id=a.htm&type=5&_gl=1&utm_source=x#f",
            "https://help.salesforce.com/articleView?id=a.htm&type=5",
        ),
        ("https://x.test/doc/?utm_campaign=z&&", "https://x.test/doc"),
        ("mailto:a@b.c", ""),
        ("", ""),
    ],
)
def test_item_url(raw: str, expected: str) -> None:
    assert item_url(raw, "https://trailhead.salesforce.com/") == expected


def test_link_badge_kind_label() -> None:
    assert BadgeKind.LINK.label == "Link"
