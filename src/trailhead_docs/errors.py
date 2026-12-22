"""Exception hierarchy (each maps to a distinct CLI exit code)."""


class TrailheadDocsError(Exception):
    """Base class for all expected, user-reportable failures."""

    exit_code = 1


class InvalidStartUrlError(TrailheadDocsError):
    """The URL supplied on the command line is not a usable Trailhead page."""

    exit_code = 2


class FetchError(TrailheadDocsError):
    """A page could not be fetched (after retries)."""

    def __init__(self, url: str, reason: str, *, retryable: bool = True) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.reason = reason
        self.retryable = retryable


class BotBlockedError(FetchError):
    """The site's bot protection refused automated access (HTTP 403)."""

    exit_code = 4

    def __init__(self, url: str) -> None:
        super().__init__(
            url,
            "HTTP 403 - the site's bot protection refuses automated browsers "
            "(common for www.salesforce.com profile pages). Do not retry. Instead, open "
            "the page in your normal browser, put the badge/trail/module URLs in a text "
            "file (one per line) or save the page, and run again with --from-file PATH.",
            retryable=False,
        )


class PrivateProfileError(TrailheadDocsError):
    """The profile exists but its badges are not public."""

    exit_code = 3


class NoBadgesFoundError(TrailheadDocsError):
    """The crawl completed but found no badges."""

    exit_code = 3


class SummarizerError(TrailheadDocsError):
    """The summarisation backend failed."""
