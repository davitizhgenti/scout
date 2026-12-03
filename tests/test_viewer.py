"""viewer/index.html shows scraped text from the web, so it must never turn data into markup,
and it must work offline from a file."""

import re

from opp.testing import REPO

HTML = (REPO / "viewer" / "index.html").read_text()


def test_data_is_never_inserted_as_markup():
    for dangerous in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert dangerous not in HTML, f"{dangerous} would let scraped text become markup"


def test_no_external_resources():
    assert not re.search(r'<(script|link|img|iframe)[^>]+(src|href)="https?://', HTML)
    assert "@import" not in HTML and "url(http" not in HTML


def test_it_only_reads_the_api():
    assert "method:" not in HTML and "POST" not in HTML and "PUT" not in HTML


def test_it_sends_the_token_and_offers_the_feeds():
    assert "Authorization" in HTML and '"/feeds"' in HTML and 'id="token"' in HTML and 'id="feed"' in HTML
    assert "/corpus/items" in HTML and "localStorage.setItem(\"opp-token\"" in HTML
