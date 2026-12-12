"""Phase 1: Hacker News items are scored on their title, not their search term.

fetch_hn writes "query: MCP" into the summary, and keyword scoring read
title + summary, so every HN hit earned keyword credit for the query that
found it. Off-topic stories (a galaxy map, a Linux TCP flaw) shipped with
keyword=3 from "mcp".
"""
from __future__ import annotations

from datetime import datetime, timezone

import content_finder as cf


def _hn(title: str, query: str = "MCP") -> cf.Item:
    return cf.Item(
        title=title,
        url="https://example.com/" + title.replace(" ", "-"),
        source="Hacker News",
        published=datetime.now(timezone.utc),
        summary=f"331 points · 121 comments · query: {query}",
        extra={"points": 331, "comments": 121, "query": query},
    )


def test_hn_query_term_gives_no_keyword_credit():
    item = _hn("Gaia unveils two-billion-star map of our galaxy")
    assert cf.score_components(item)["keyword"] == 0


def test_hn_on_topic_title_still_scores():
    item = _hn("Anthropic ships MCP server registry")
    assert cf.score_components(item)["keyword"] > 0


def test_rss_items_still_scored_on_title_and_summary():
    item = cf.Item(
        title="Weekly notes",
        url="https://example.com/notes",
        source="Simon Willison",
        published=datetime.now(timezone.utc),
        summary="thoughts on agentic coding",
    )
    assert cf.score_components(item)["keyword"] > 0


def test_fetch_hn_keeps_query_in_extra(monkeypatch):
    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"hits": [{
                "objectID": "1", "title": "Some story", "url": "https://x.example/1",
                "created_at_i": int(datetime.now(timezone.utc).timestamp()),
                "points": 120, "num_comments": 4,
            }]}

    monkeypatch.setattr(cf.httpx, "get", lambda url, **kw: Resp())
    items = cf.fetch_hn("MCP", datetime(2000, 1, 1, tzinfo=timezone.utc))
    assert items[0].extra["query"] == "MCP"


def test_gather_drops_off_topic_hn_story(monkeypatch):
    monkeypatch.setattr(cf, "RSS_SOURCES", [])
    monkeypatch.setattr(cf, "HN_QUERIES", ["MCP"])
    off_topic = _hn("Intel confirms hyper-threading flaw")
    on_topic = _hn("New MCP spec adds agent permissions")
    monkeypatch.setattr(cf, "fetch_hn", lambda *a, **kw: [off_topic, on_topic])

    items, log = cf.gather(days=1, hn_min_points=50, minimum_items=0)

    titles = {it.title for it in items}
    assert on_topic.title in titles
    assert off_topic.title not in titles
    assert off_topic.title in {d["title"] for d in log.dropped_keyword}
