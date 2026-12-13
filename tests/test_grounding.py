"""Source grounding, fetch guard, CLI validation, approval EOF."""

import pytest
from pydantic import ValidationError

from briefminion.__main__ import main
from briefminion.agent import ground_sources, make_approval_callback
from briefminion.models import Brief, SourceItem, TimelineEvent
from briefminion.rss import fetch_url_text
from briefminion.tools import FetchedArticle


def _article(url="https://example.com/a"):
    return FetchedArticle(url=url, title="Real title", text="body", published="2026-12-08")


def test_invented_source_is_dropped():
    brief = Brief(
        title="t",
        summary="s",
        sources=[
            {"title": "Invented", "url": "https://invented.example/x"},
            {"title": "Wrong title", "url": "https://example.com/a"},
        ],
    )
    grounded = ground_sources(brief, [_article()])
    assert [s.url for s in grounded.sources] == ["https://example.com/a"]
    assert grounded.sources[0].title == "Real title"
    assert grounded.sources[0].published == "2026-12-08"


def test_no_matching_source_falls_back_to_fetched_list():
    brief = Brief(
        title="t",
        summary="s",
        sources=[{"title": "Invented", "url": "https://invented.example/x"}],
    )
    grounded = ground_sources(brief, [_article()])
    assert [s.url for s in grounded.sources] == ["https://example.com/a"]


def test_source_url_must_be_http():
    with pytest.raises(ValidationError):
        SourceItem(title="x", url="not a url")


def test_timeline_date_must_be_iso():
    with pytest.raises(ValidationError):
        TimelineEvent(date="not-a-date", event="x")
    assert TimelineEvent(date="2026-12-08", event="x").date == "2026-12-08"


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "http://localhost:8080/", "http://127.0.0.1/", "http://192.168.1.1/"],
)
def test_fetch_refuses_local_and_non_http(url):
    with pytest.raises(ValueError):
        fetch_url_text(url)


def test_cli_rejects_empty_topic_and_bad_max_sources():
    with pytest.raises(SystemExit):
        main(["brief", "   "])
    with pytest.raises(SystemExit):
        main(["brief", "topic", "--max-sources", "0"])


def test_approval_denies_on_eof(monkeypatch):
    def raise_eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", raise_eof)
    decide = make_approval_callback(auto_approve=False)
    assert decide("save_brief", {"filename": "x.md"}, "id-1") is False
