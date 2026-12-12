"""Phase 2: Exa neural search as a trial fetcher.

Exa items run through the same scoring, dedupe, TTL and source cap as RSS
and Hacker News. In "shadow" mode (the default) they never reach the
published digest: the pipeline is run a second time with them included, and
the filter log records which Exa items would have been kept and which
published items they would have pushed out. With no EXA_API_KEY nothing is
fetched and the log is unchanged.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import content_finder as cf


# ---------------------------------------------------------------- config ---

_BASE_YML = """
rss_sources:
  - name: "Lab"
    url: "https://lab.example/feed"
hn_queries: ["MCP"]
keyword_weights:
  3: ["agentic"]
"""


def _load(tmp_path, extra: str = "") -> cf.SourceConfig:
    p = tmp_path / "sources.yml"
    p.write_text(_BASE_YML + extra)
    return cf.load_sources(p)


def test_no_exa_block_means_off(tmp_path):
    cfg = _load(tmp_path)
    assert cfg.exa_mode == "off"
    assert cfg.exa_queries == []


def test_exa_block_parsed(tmp_path):
    cfg = _load(tmp_path, """
exa:
  mode: shadow
  num_results: 7
  queries: ["new AI agent frameworks", "MCP news"]
""")
    assert cfg.exa_mode == "shadow"
    assert cfg.exa_queries == ["new AI agent frameworks", "MCP news"]
    assert cfg.exa_num_results == 7


@pytest.mark.parametrize("bad", [
    "exa:\n  mode: sometimes\n  queries: [\"x\"]\n",
    "exa:\n  mode: shadow\n  queries: []\n",
    "exa:\n  mode: shadow\n  queries: [\"\"]\n",
    "exa:\n  mode: shadow\n  num_results: 0\n  queries: [\"x\"]\n",
    "exa:\n  mode: shadow\n  num_results: 101\n  queries: [\"x\"]\n",
])
def test_bad_exa_block_rejected(tmp_path, bad):
    with pytest.raises(ValueError, match="exa"):
        _load(tmp_path, bad)


def test_shipped_config_runs_exa_in_shadow():
    assert cf.EXA_MODE == "shadow"
    assert 1 <= len(cf.EXA_QUERIES) <= 8


def test_exclude_domains_cover_rss_hosts_and_hn():
    domains = cf.exa_exclude_domains([("A", "https://www.a.example/feed"),
                                      ("B", "https://b.example/rss.xml")])
    assert domains == ["a.example", "b.example", "news.ycombinator.com"]


# --------------------------------------------------------------- fetcher ---

class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload or {}
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            req = httpx.Request("POST", "https://api.exa.ai/search")
            raise httpx.HTTPStatusError(
                f"{self.status_code} error", request=req,
                response=httpx.Response(self.status_code, request=req))


def test_fetch_exa_request_shape(monkeypatch):
    seen = {}

    def fake_post(url, *, json, headers, timeout):
        seen.update(url=url, body=json, headers=headers)
        return _Resp({"results": []})

    monkeypatch.setattr(cf.httpx, "post", fake_post)
    since = datetime(2026, 12, 10, tzinfo=timezone.utc)
    cf.fetch_exa("MCP news", since, api_key="k123",
                 exclude_domains=["lab.example"], num_results=5)

    assert seen["url"] == "https://api.exa.ai/search"
    assert seen["headers"]["x-api-key"] == "k123"
    body = seen["body"]
    assert body["query"] == "MCP news"
    assert body["category"] == "news"
    assert body["numResults"] == 5
    assert body["startPublishedDate"].startswith("2026-12-10T00:00:00")
    assert body["excludeDomains"] == ["lab.example"]
    assert body["contents"]["highlights"]


def test_fetch_exa_maps_results(monkeypatch):
    payload = {"results": [
        {"title": "Agentic coding tool ships", "url": "https://news.example/a",
         "publishedDate": "2026-12-11T03:00:00.000Z",
         "highlights": ["First point.", "Second point."]},
        {"title": "No date", "url": "https://news.example/b"},
        {"title": "", "url": "https://news.example/c",
         "publishedDate": "2026-12-11T03:00:00.000Z"},
    ]}
    monkeypatch.setattr(cf.httpx, "post", lambda url, **kw: _Resp(payload))
    items = cf.fetch_exa("agents", datetime.now(timezone.utc), api_key="k",
                         exclude_domains=[], num_results=10)

    assert len(items) == 1
    it = items[0]
    assert it.source == "Exa"
    assert it.url == "https://news.example/a"
    assert it.summary == "First point. Second point."
    assert it.published == datetime(2026, 12, 11, 3, tzinfo=timezone.utc)
    assert it.extra == {"via": "exa", "query": "agents", "domain": "news.example"}


def test_fetch_exa_summary_truncated(monkeypatch):
    payload = {"results": [{"title": "t", "url": "https://n.example/a",
                            "publishedDate": "2026-12-11T03:00:00Z",
                            "highlights": ["x" * 900]}]}
    monkeypatch.setattr(cf.httpx, "post", lambda url, **kw: _Resp(payload))
    items = cf.fetch_exa("q", datetime.now(timezone.utc), api_key="k",
                         exclude_domains=[], num_results=10)
    assert len(items[0].summary) == 500


def test_fetch_exa_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(cf.httpx, "post", lambda url, **kw: _Resp(status=401))
    with pytest.raises(Exception, match="401"):
        cf.fetch_exa("q", datetime.now(timezone.utc), api_key="bad",
                     exclude_domains=[], num_results=10)


# ---------------------------------------------------------------- gather ---

_NOW = datetime.now(timezone.utc)


def _it(title, url, source, summary="agentic agents llm", via=None, hours=2):
    extra = {"via": via, "query": "q", "domain": "x"} if via else {}
    return cf.Item(title=title, url=url, source=source,
                   published=_NOW - timedelta(hours=hours),
                   summary=summary, extra=extra)


def _stub(monkeypatch, rss_items, exa_items, *, mode="shadow", key="k"):
    monkeypatch.setattr(cf, "RSS_SOURCES", [("Lab", "https://lab.example/feed")])
    monkeypatch.setattr(cf, "HN_QUERIES", [])
    monkeypatch.setattr(cf, "SOURCE_CAPS", {})
    monkeypatch.setattr(cf, "EXA_MODE", mode)
    monkeypatch.setattr(cf, "EXA_QUERIES", ["q"])
    monkeypatch.setattr(cf, "fetch_rss", lambda *a, **k: list(rss_items))
    calls = []

    def fake_exa(query, since, *, api_key, exclude_domains, num_results):
        calls.append(query)
        return list(exa_items)

    monkeypatch.setattr(cf, "fetch_exa", fake_exa)
    if key is None:
        monkeypatch.delenv("EXA_API_KEY", raising=False)
    else:
        monkeypatch.setenv("EXA_API_KEY", key)
    return calls


def test_no_key_means_no_exa_and_unchanged_log(monkeypatch):
    calls = _stub(monkeypatch, [_it("agentic a", "https://lab.example/a", "Lab")],
                  [_it("agentic e", "https://e.example/1", "Exa", via="exa")], key=None)
    items, log = cf.gather(days=2, hn_min_points=50, minimum_items=0)
    assert calls == []
    d = log.to_dict()
    assert "exa_trial" not in d and "exa_trial_final" not in d
    assert all(s["kind"] != "exa" for s in d["fetch_status"])


def test_shadow_keeps_exa_out_of_the_digest(monkeypatch):
    rss = [_it(f"agentic rss {i}", f"https://lab.example/{i}", "Lab") for i in range(3)]
    exa = [_it("agentic agents llm exa story", "https://e.example/1", "Exa", via="exa"),
           _it("weather today", "https://e.example/2", "Exa", summary="rain", via="exa")]
    _stub(monkeypatch, rss, exa)

    items, log = cf.gather(days=2, hn_min_points=50, max_per_source=2, minimum_items=0)

    assert all(it.source != "Exa" for it in items)
    assert all(f["source"] != "Exa" for f in log.final)
    d = log.to_dict()
    trial = d["exa_trial"]
    assert trial["mode"] == "shadow"
    assert trial["fetched"] == 2
    assert trial["stages"] == {"final": 1, "dropped_keyword": 1}
    assert [it["url"] for it in d["exa_trial_final"]] == ["https://e.example/1"]
    assert d["exa_trial_final"][0]["query"] == "q"
    assert {s["kind"] for s in d["fetch_status"]} == {"rss", "exa"}


def test_shadow_records_what_exa_would_push_out(monkeypatch):
    # Global cap 1 per source; Exa outscores nothing here, but a cap of 1 on
    # "Lab" plus minimum_items lets us check displacement via a tight cap.
    rss = [_it("agentic", "https://lab.example/low", "Lab", summary="")]
    exa = [_it("agentic agents llm", "https://e.example/hi", "Exa", via="exa")]
    _stub(monkeypatch, rss, exa)
    monkeypatch.setattr(cf, "apply_source_cap",
                        lambda items, max_per_source, per_source=None:
                        sorted(items, key=lambda i: i.score, reverse=True)[:1])

    items, log = cf.gather(days=2, hn_min_points=50, minimum_items=0)

    assert [it.url for it in items] == ["https://lab.example/low"]
    trial = log.to_dict()["exa_trial"]
    assert [x["url"] for x in trial["would_displace"]] == ["https://lab.example/low"]


def test_live_mode_lets_exa_into_the_digest(monkeypatch):
    rss = [_it("agentic rss", "https://lab.example/0", "Lab")]
    exa = [_it("agentic agents llm exa", "https://e.example/1", "Exa", via="exa")]
    _stub(monkeypatch, rss, exa, mode="live")
    items, log = cf.gather(days=2, hn_min_points=50, minimum_items=0)
    assert "https://e.example/1" in [it.url for it in items]
    assert "exa_trial" not in log.to_dict()


def test_shadow_run_does_not_change_published_result(monkeypatch):
    rss = [_it(f"agentic rss {i}", f"https://lab.example/{i}", "Lab", hours=2 + i)
           for i in range(4)]
    exa = [_it("agentic agents llm", "https://e.example/1", "Exa", via="exa")]
    _stub(monkeypatch, rss, exa)
    with_exa, _ = cf.gather(days=2, hn_min_points=50, minimum_items=0)
    _stub(monkeypatch, rss, exa, key=None)
    without, _ = cf.gather(days=2, hn_min_points=50, minimum_items=0)
    assert [i.url for i in with_exa] == [i.url for i in without]


def test_failed_exa_query_is_logged_not_fatal(monkeypatch):
    _stub(monkeypatch, [_it("agentic", "https://lab.example/0", "Lab")], [])

    def boom(*a, **k):
        raise RuntimeError("401 Unauthorized")

    monkeypatch.setattr(cf, "fetch_exa", boom)
    items, log = cf.gather(days=2, hn_min_points=50, minimum_items=0)
    assert [i.url for i in items] == ["https://lab.example/0"]
    exa_status = [s for s in log.fetch_status if s["kind"] == "exa"]
    assert exa_status and exa_status[0]["ok"] is False
    assert exa_status[0]["source"] == "Exa: q"
