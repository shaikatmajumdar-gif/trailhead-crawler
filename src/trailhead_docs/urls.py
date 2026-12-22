"""URL normalisation and classification for Trailhead pages."""

import re
import unicodedata
from enum import StrEnum
from urllib.parse import quote, urljoin, urlsplit

TRAILHEAD_HOST = "trailhead.salesforce.com"
PROFILE_HOSTS = frozenset(
    {TRAILHEAD_HOST, "www.salesforce.com", "salesforce.com", "trailblazer.me"}
)

type Url = str


class UrlKind(StrEnum):
    PROFILE = "profile"
    TRAIL = "trail"
    TRAILMIX = "trailmix"
    BADGE = "badge"
    UNIT = "unit"
    OTHER = "other"


class BadgeKind(StrEnum):
    MODULE = "modules"
    PROJECT = "projects"
    SUPERBADGE = "superbadges"
    LINK = "links"  # not a Trailhead URL class: an external page treated as one unit

    @property
    def label(self) -> str:
        return {"modules": "Module", "projects": "Project", "links": "Link"}.get(
            self.value, "Superbadge"
        )


_LOCALE = re.compile(r"^/[a-z]{2}(?:-[a-z]{2,4})?(?=/(?:content|trailmixes)/)")
_PROFILE = re.compile(r"^(/(?:me|id|users|trailblazer|trailblazers)/[^/]+)(?:/.*)?$")
_BADGE = re.compile(r"^/content/learn/(modules|projects|superbadges)/([^/]+)$")
_UNIT = re.compile(r"^/content/learn/(modules|projects|superbadges)/([^/]+)/([^/]+)$")
_TRAIL = re.compile(r"^/content/learn/(?:trails|paths)/[^/]+$")
_TRAILMIX = re.compile(r"^(?:/users/[^/]+)?/trailmixes/[^/]+$")


def normalize_url(url: str, base: str | None = None) -> Url:
    """Return a canonical absolute https URL, or ``""`` if unusable.

    Drops query/fragment/trailing slash and locale prefixes of content paths.
    """
    raw = urljoin(base, url.strip()) if base else url.strip()
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    path = _LOCALE.sub("", re.sub(r"/{2,}", "/", parts.path)).rstrip("/")
    return f"https://{parts.hostname.lower()}{path}"


_TRACKING = re.compile(r"^(?:utm_.*|_gl|_ga|gclid|fbclid|mc_[a-z]+|trail_id|trailmix_.*)$", re.I)


def item_url(url: str, base: str | None = None) -> Url:
    """Canonical URL of a listed item (trail step, trailmix entry).

    Trailhead URLs are normalised like :func:`normalize_url`; external URLs keep their
    query string (it often *is* the identity, e.g. ``articleView?id=...``) minus tracking
    parameters, and lose the fragment.
    """
    if not url.strip():
        return ""
    raw = urljoin(base, url.strip()) if base else url.strip()
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    if parts.hostname.lower() == TRAILHEAD_HOST:
        return normalize_url(raw)
    query = "&".join(
        pair for pair in parts.query.split("&") if pair and not _TRACKING.match(pair.split("=")[0])
    )
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    return f"https://{parts.hostname.lower()}{path}" + (f"?{query}" if query else "")


def classify_url(url: Url) -> UrlKind:
    """Classify a *normalised* URL."""
    parts = urlsplit(url)
    host, path = parts.hostname or "", parts.path
    if host == TRAILHEAD_HOST and _TRAILMIX.match(path):
        return UrlKind.TRAILMIX
    if host in PROFILE_HOSTS and _PROFILE.match(path):
        return UrlKind.PROFILE
    if host != TRAILHEAD_HOST:
        return UrlKind.OTHER
    if _BADGE.match(path):
        return UrlKind.BADGE
    if _UNIT.match(path):
        return UrlKind.UNIT
    if _TRAIL.match(path):
        return UrlKind.TRAIL
    return UrlKind.OTHER


def canonical_profile_url(url: Url) -> Url:
    """Strip profile sub-routes (e.g. ``/users/<id>/trailmixes``)."""
    parts = urlsplit(url)
    match = _PROFILE.match(parts.path)
    return f"https://{parts.hostname}{match.group(1)}" if match else url


def badge_kind(url: Url) -> BadgeKind | None:
    match = _BADGE.match(urlsplit(url).path)
    return BadgeKind(match.group(1)) if match else None


def unit_parent(url: Url) -> Url | None:
    """Badge URL for a unit URL, else ``None``."""
    parts = urlsplit(url)
    if parts.hostname != TRAILHEAD_HOST or not _UNIT.match(parts.path):
        return None
    return f"https://{parts.hostname}{parts.path.rsplit('/', 1)[0]}"


def is_unit_of(badge_url: Url, url: Url) -> bool:
    """True when ``url`` is a unit/step page directly beneath ``badge_url``."""
    parts = urlsplit(url)
    if parts.hostname != TRAILHEAD_HOST or not _UNIT.match(parts.path):
        return False
    return parts.path.rsplit("/", 1)[0] == urlsplit(badge_url).path


def slugify(text: str, *, max_len: int = 60, fallback: str = "untitled") -> str:
    """Filesystem-safe ``[a-z0-9-]`` slug."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug[:max_len].rstrip("-") or fallback


def github_anchor(heading: str) -> str:
    """GitHub's heading → anchor algorithm (for the generated TOC)."""
    cleaned = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return cleaned.replace(" ", "-")


def md_url(url: str) -> str:
    """Percent-encode characters that would break a Markdown link destination."""
    return quote(url, safe=":/?#[]@!$&'*+,;=%-._~")
