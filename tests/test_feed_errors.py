"""Phase 1: fetch failures must be visible, and redirects followed.

Before this, fetch_rss/fetch_hn caught every exception and returned [], so
gather() logged a 404 feed as ok with 0 items. Over 14 days the filter log
showed zero failures while the Anthropic feed URL returned 404.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

import content_finder as cf

SINCE = datetime.now(timezone.utc) - timedelta(days=1)


def _status_error(code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://example.com/feed")
    resp = httpx.Response(code, request=req)
    return httpx.HTTPStatusError(f"Client error '{code}'", request=req, response=resp)


class _Resp:
    def __init__(self, content=b"<rss/>", error=None):
        self.content = content
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise self._error

    def json(self):
        return {"hits": []}


def test_fetch_rss_follows_redirects(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        return _Resp()

    monkeypatch.setattr(cf.httpx, "get", fake_get)
    monkeypatch.setattr(cf.feedparser, "parse",
                        lambda b: SimpleNamespace(bozo=False, entries=[]))
    cf.fetch_rss("Example", "https://example.com/feed", SINCE)
    assert seen.get("follow_redirects") is True


def test_fetch_rss_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(cf.httpx, "get",
                        lambda url, **kw: _Resp(error=_status_error(404)))
    with pytest.raises(httpx.HTTPStatusError):
        cf.fetch_rss("Example", "https://example.com/feed", SINCE)


def test_fetch_rss_raises_on_unparseable_feed(monkeypatch):
    monkeypatch.setattr(cf.httpx, "get", lambda url, **kw: _Resp(b"<html>"))
    monkeypatch.setattr(
        cf.feedparser, "parse",
        lambda b: SimpleNamespace(bozo=True, bozo_exception="not xml", entries=[]),
    )
    with pytest.raises(ValueError, match="feed parse error"):
        cf.fetch_rss("Example", "https://example.com/feed", SINCE)


def test_fetch_hn_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(cf.httpx, "get",
                        lambda url, **kw: _Resp(error=_status_error(503)))
    with pytest.raises(httpx.HTTPStatusError):
        cf.fetch_hn("agentic", SINCE)


def test_gather_records_real_http_error(monkeypatch):
    """End to end through the real fetch_rss: a 404 must be logged as a
    failure with its status, not as ok/0 items."""
    monkeypatch.setattr(cf, "RSS_SOURCES", [("Dead Feed", "https://dead.example/rss")])
    monkeypatch.setattr(cf, "HN_QUERIES", [])
    monkeypatch.setattr(cf.httpx, "get",
                        lambda url, **kw: _Resp(error=_status_error(404)))

    _, log = cf.gather(days=1, hn_min_points=50)

    status = log.fetch_status[0]
    assert status["source"] == "Dead Feed"
    assert status["ok"] is False
    assert "404" in status["error"]
