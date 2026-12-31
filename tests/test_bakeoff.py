"""Tests for the search bake-off (bakeoff.py). No network: HTTP is mocked at
the transport, and every file is written to tmp_path."""
from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

import bakeoff
import evals

SINCE = date(2026, 12, 1)
KEYS = {"PERPLEXITY_API_KEY": "pplx-secret", "EXA_API_KEY": "exa-secret"}


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _capture(payload):
    """A client returning `payload`, plus the list of requests it received."""
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=payload)
    return _client(handler), seen


# --- engines ---------------------------------------------------------------

def test_perplexity_request_and_parsing():
    client, seen = _capture({"results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s", "date": "2026-12-20"},
        {"title": "B", "url": "https://b.com/1", "snippet": "s"}]})
    got = bakeoff.search_perplexity(client, {"question": "Q", "keywords": "k"},
                                    SINCE, 3, KEYS)
    assert str(seen[0].url) == "https://api.perplexity.ai/search"
    assert seen[0].headers["authorization"] == "Bearer pplx-secret"
    assert json.loads(seen[0].content) == {
        "query": "Q", "max_results": 3, "search_after_date_filter": "12/01/2026"}
    assert got == [
        {"title": "A", "url": "https://a.com/1", "published": "2026-12-20"},
        {"title": "B", "url": "https://b.com/1", "published": None}]


def test_exa_request_and_parsing():
    client, seen = _capture({"results": [
        {"title": "A", "url": "https://a.com/1",
         "publishedDate": "2026-12-20T05:31:56Z"},
        {"title": None, "url": "https://b.com/1"}]})
    got = bakeoff.search_exa(client, {"question": "Q", "keywords": "k"},
                             SINCE, 3, KEYS)
    assert str(seen[0].url) == "https://api.exa.ai/search"
    assert seen[0].headers["x-api-key"] == "exa-secret"
    assert json.loads(seen[0].content) == {
        "query": "Q", "type": "auto", "numResults": 3,
        "startPublishedDate": "2026-12-01T00:00:00.000Z"}
    assert got[0]["published"] == "2026-12-20"
    assert got[1] == {"title": "https://b.com/1", "url": "https://b.com/1",
                      "published": None}


def test_hacker_news_uses_keywords_and_pipeline_threshold():
    client, seen = _capture({"hits": [
        {"title": "A", "url": "https://a.com/1", "objectID": "1",
         "created_at_i": 1797724800},
        {"title": "Ask", "url": None, "objectID": "2",
         "created_at_i": 1797724800}]})
    got = bakeoff.search_hn(client, {"question": "Q", "keywords": "k"},
                            SINCE, 3, KEYS)
    params = seen[0].url.params
    assert params["query"] == "k" and params["hitsPerPage"] == "3"
    assert "points>=50" in params["numericFilters"]
    assert got[0]["published"] == "2026-12-20"
    assert got[1]["url"] == "https://news.ycombinator.com/item?id=2"


# --- keys ------------------------------------------------------------------

def test_keys_come_from_env_file_and_environment_wins(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# comment\nPERPLEXITY_API_KEY="from-file"\n'
                   "export EXA_API_KEY=exa-file\n")
    assert bakeoff.load_keys(env, {"PERPLEXITY_API_KEY": "from-env"}) == {
        "PERPLEXITY_API_KEY": "from-env", "EXA_API_KEY": "exa-file"}


def test_env_file_is_git_ignored():
    assert ".env" in (bakeoff.ROOT / ".gitignore").read_text().splitlines()


# --- fetch -----------------------------------------------------------------

@pytest.fixture
def workdir(tmp_path):
    (tmp_path / "queries.yml").write_text(
        "- {question: Q1, keywords: k1}\n- {question: Q2, keywords: k2}\n")
    return tmp_path


def _handler(request):
    """All engines return one shared URL plus one of their own."""
    host = request.url.host
    if host == "hn.algolia.com":
        q = request.url.params["query"]
        return httpx.Response(200, json={"hits": [
            {"title": "Shared", "url": "https://shared.com/x?utm_source=hn",
             "objectID": "1", "created_at_i": 1797724800},
            {"title": "HN own", "url": f"https://hn-own.com/{q}",
             "objectID": "2", "created_at_i": 1797724800}]})
    q = json.loads(request.content)["query"]
    own = "exa-own.com" if host == "api.exa.ai" else "pplx-own.com"
    return httpx.Response(200, json={"results": [
        {"title": "Shared", "url": "https://shared.com/x"},
        {"title": "Own", "url": f"https://{own}/{q}"}]})


def _fetch(workdir, handler=_handler, keys=KEYS):
    return bakeoff.fetch(workdir, client=_client(handler), keys=keys,
                         today=date(2026, 12, 31))


def test_fetch_records_every_engine_and_rank(workdir):
    assert _fetch(workdir) == 0
    rows = evals.read_jsonl(workdir / "results.jsonl")
    assert len(rows) == 12  # 2 questions x 3 engines x 2 results
    assert {r["engine"] for r in rows} == {"perplexity", "exa", "hackernews"}
    assert {r["rank"] for r in rows} == {1, 2}


def test_candidates_are_deduplicated_and_blind(workdir):
    _fetch(workdir)
    rows = evals.read_jsonl(workdir / "candidates.jsonl")
    assert len(rows) == 7  # 1 shared + 3 engines x 2 own
    for row in rows:
        assert not {"engine", "rank", "query"} & row.keys()
    # Snippets differ in style by engine, so they would give the engine away.
    assert all("summary" not in row for row in rows)
    assert {r["source"] for r in rows} == {
        "shared.com", "hn-own.com", "exa-own.com", "pplx-own.com"}


def test_fetch_missing_key_makes_no_requests(workdir, capsys):
    def handler(request):
        raise AssertionError("must not call the network")
    assert _fetch(workdir, handler, {"EXA_API_KEY": "x"}) == 1
    assert "PERPLEXITY_API_KEY" in capsys.readouterr().out
    assert not (workdir / "results.jsonl").exists()


def test_fetch_failure_writes_nothing_and_never_prints_keys(workdir, capsys):
    def handler(request):
        if request.url.host == "api.exa.ai":
            return httpx.Response(401, json={"error": "bad key"})
        return _handler(request)
    assert _fetch(workdir, handler) == 1
    out = capsys.readouterr()
    assert "exa" in out.out and "401" in out.out
    assert "secret" not in out.out + out.err
    # A partial run would look like an engine finding nothing.
    assert not (workdir / "results.jsonl").exists()


def test_fetch_refuses_to_overwrite(workdir):
    _fetch(workdir)
    before = (workdir / "results.jsonl").read_text()
    assert _fetch(workdir) == 1
    assert (workdir / "results.jsonl").read_text() == before


def test_candidates_work_in_the_blind_labeller(workdir):
    _fetch(workdir)
    printed, labels = [], workdir / "labels.jsonl"
    answers = iter(["c", ""] * 7)  # finite, so a rejected key can't loop forever
    evals.label_candidates(evals.read_jsonl(workdir / "candidates.jsonl"), labels,
                           ask=lambda p: next(answers), show=printed.append)
    assert len(evals.read_jsonl(labels)) == 7
    text = "\n".join(printed).lower()
    assert "perplexity" not in text and "hackernews" not in text
    assert "date unknown" in text and "(no summary)" not in text


# --- report ----------------------------------------------------------------

def _row(engine, url):
    return {"engine": engine, "url": url, "query": "Q", "rank": 1}


def test_tally_counts_keeps_and_unique_keeps():
    results = [
        _row("perplexity", "https://s.com/x"), _row("exa", "https://s.com/x?utm_source=a"),
        _row("perplexity", "https://p.com/1"), _row("exa", "https://e.com/1"),
        _row("hackernews", "https://h.com/1"), _row("hackernews", "https://h.com/2"),
    ]
    labels = [{"url": u, "expected_verdict": v} for u, v in [
        ("https://s.com/x", "keep"), ("https://p.com/1", "keep"),
        ("https://e.com/1", "drop"), ("https://h.com/1", "unsure")]]
    t = bakeoff.tally(results, labels)
    assert t["perplexity"] == {
        "returned": 2, "labelled": 2, "clip": 0, "keep": 2, "drop": 0,
        "unsure": 0, "unique_keeps": 1, "unique_clips": 0}
    assert t["exa"] == {
        "returned": 2, "labelled": 2, "clip": 0, "keep": 1, "drop": 1,
        "unsure": 0, "unique_keeps": 0, "unique_clips": 0}
    assert t["hackernews"] == {
        "returned": 2, "labelled": 1, "clip": 0, "keep": 0, "drop": 0,
        "unsure": 1, "unique_keeps": 0, "unique_clips": 0}


def test_tally_understands_the_clip_scale():
    urls = [f"https://a.com/{i}" for i in range(4)]
    labels = [{"url": u, "expected_verdict": v}
              for u, v in zip(urls, ["clip", "digest", "skip", "unsure"])]
    t = bakeoff.tally([_row("exa", u) for u in urls], labels)["exa"]
    # A clip is also a keep; digest-only is a keep but not a clip.
    assert (t["clip"], t["keep"], t["drop"], t["unsure"]) == (1, 2, 1, 1)
    assert (t["unique_clips"], t["unique_keeps"]) == (1, 2)


def test_second_pass_covers_keeps_only_and_overrides(tmp_path):
    urls = [f"https://a.com/{i}" for i in range(3)]
    labels = [{"url": u, "expected_verdict": v}
              for u, v in zip(urls, ["keep", "drop", "keep"])]
    candidates = [{"url": u, "title": u} for u in urls]
    todo = bakeoff.keeps_to_review(candidates, labels)
    assert [c["url"] for c in todo] == [urls[0], urls[2]]
    second = [{"url": urls[0], "expected_verdict": "clip"},
              {"url": urls[2], "expected_verdict": "skip"}]
    t = bakeoff.tally([_row("exa", u) for u in urls], labels + second)["exa"]
    assert (t["clip"], t["keep"], t["drop"]) == (1, 1, 2)


def test_same_article_for_two_questions_counts_once_per_engine():
    results = [_row("exa", "https://a.com/1"), _row("exa", "https://a.com/1")]
    t = bakeoff.tally(results, [{"url": "https://a.com/1",
                                 "expected_verdict": "keep"}])
    assert t["exa"]["returned"] == 1 and t["exa"]["keep"] == 1


def test_report_warns_when_labelling_is_incomplete():
    results = [_row("exa", "https://a.com/1"), _row("exa", "https://a.com/2")]
    labels = [{"url": "https://a.com/1", "expected_verdict": "keep"}]
    text = bakeoff.format_report(results, labels)
    assert "PARTIAL: 1 of 2" in text


def test_shipped_queries_load():
    queries = bakeoff.load_queries(bakeoff.DEFAULT_DIR / "queries.yml")
    assert len(queries) == 8
    assert all(q["question"] and q["keywords"] for q in queries)


def test_candidate_link_keeps_page_id_but_drops_tracking():
    rows = [{"title": "T", "published": None, "url":
             "https://a.com/article?id=7&utm_source=hn&ref=exa#top"}]
    got = bakeoff._blind_candidates(rows, date(2026, 12, 31))
    assert got[0]["url"] == "https://a.com/article?id=7"
