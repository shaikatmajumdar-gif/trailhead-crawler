import pytest

from trailhead_docs.errors import InvalidStartUrlError
from trailhead_docs.seeds import extract_seed_urls

B = "https://trailhead.salesforce.com"


def test_extracts_unique_ordered_urls_from_text_and_html() -> None:
    text = f"""
    {B}/content/learn/modules/apex_basics/unit_one?x=1
    {B}/content/learn/modules/apex_basics/
    <a href="/content/learn/projects/build_app">x</a>
    <a href='/en-us/content/learn/trails/apex'>t</a>
    ({B}/trailmixes/abc)
    {B}/users/strailhead/trailmixes/prep
    {B}/credentials/admin
    https://example.com/content/learn/modules/nope
    """
    assert extract_seed_urls(text) == [
        f"{B}/content/learn/modules/apex_basics",
        f"{B}/content/learn/projects/build_app",
        f"{B}/content/learn/trails/apex",
        f"{B}/trailmixes/abc",
        f"{B}/users/strailhead/trailmixes/prep",
    ]


def test_nothing_found() -> None:
    with pytest.raises(InvalidStartUrlError, match="No Trailhead"):
        extract_seed_urls("nothing here")
