"""Extract Trailhead URLs from a user-supplied text/HTML file (no network)."""

import re

from trailhead_docs.errors import InvalidStartUrlError
from trailhead_docs.urls import (
    TRAILHEAD_HOST,
    Url,
    UrlKind,
    classify_url,
    normalize_url,
    unit_parent,
)

_ABSOLUTE = re.compile(rf"https?://{re.escape(TRAILHEAD_HOST)}/[^\s\"'<>)\\]+", re.I)
_RELATIVE = re.compile(
    r"""(?:href|HREF)=["'](/(?:[a-z]{2}(?:-[a-z]{2,4})?/)?(?:content/learn|trailmixes)/[^"'<>\s]+)"""
)


def extract_seed_urls(text: str) -> list[Url]:
    """Unique, ordered badge/trail/trailmix URLs found in ``text``.

    Unit URLs are mapped to their parent badge. Raises if nothing usable is found.
    """
    hits = [(m.start(), m.group(0)) for m in _ABSOLUTE.finditer(text)]
    hits += [(m.start(), f"https://{TRAILHEAD_HOST}{m.group(1)}") for m in _RELATIVE.finditer(text)]
    candidates = [url for _, url in sorted(hits)]
    found: dict[Url, None] = {}
    for raw in candidates:
        url = normalize_url(raw)
        url = unit_parent(url) or url
        if classify_url(url) in {UrlKind.BADGE, UrlKind.TRAIL, UrlKind.TRAILMIX}:
            found[url] = None
    if not found:
        raise InvalidStartUrlError(
            "No Trailhead badge, trail or trailmix URLs were found in the file."
        )
    return list(found)
