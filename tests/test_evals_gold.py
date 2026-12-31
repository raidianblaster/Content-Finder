"""Tests for the gold-set builder (evals.py sample / label).

Fixtures are written to tmp_path, so the suite never depends on the real
docs/logs/ contents or on the committed gold set.
"""
from __future__ import annotations

import json
from collections import Counter

import pytest

import evals


def _item(n, source="Src", *, recency=0.5, age_days=3.5, hn_bonus=0.0, **over):
    item = {
        "title": f"Title {n}",
        "summary": f"Summary {n}",
        "url": f"https://example.com/{n}",
        "source": source,
        "score": 9.87,
        "score_components": {"recency": recency, "hn_bonus": hn_bonus},
        "age_days": age_days,
    }
    item.update(over)
    return item


def _write_log(directory, date, **stages):
    (directory / f"{date}.json").write_text(json.dumps({"date": date, **stages}))


@pytest.fixture
def logs(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    _write_log(
        d, "2026-12-01",
        final=[_item(f"f{i}", f"S{i % 3}") for i in range(12)],
        dropped_source_cap=[_item(f"c{i}", "arXiv") for i in range(50)]
        + [_item("c-hn", "Hacker News"), _item("c-ms", "MindStudio")],
        dropped_ttl=[_item(f"t{i}") for i in range(12)],
        dropped_keyword=[_item(f"k{i}") for i in range(12)],
    )
    return d


# --- loading ---------------------------------------------------------------

def test_load_pool_ignores_latest_alias_and_bad_files(logs):
    (logs / "latest.json").write_text(
        json.dumps({"final": [_item("alias")]}))
    (logs / "2026-12-02.json").write_text("{not json")
    urls = {c["url"] for c in evals.load_pool(logs)}
    assert "https://example.com/alias" not in urls
    assert len(urls) == 88


def test_load_pool_skips_items_that_cannot_be_replayed(tmp_path):
    old = _item("old")
    del old["summary"]  # logs before 2026-06-01 have no summary
    uncomponented = _item("nocomp")
    del uncomponented["score_components"]
    _write_log(tmp_path, "2026-05-20", final=[old, uncomponented, _item("ok")])
    assert [c["title"] for c in evals.load_pool(tmp_path)] == ["Title ok"]


def test_load_pool_days_keeps_most_recent(tmp_path):
    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        _write_log(tmp_path, day, final=[_item(day)])
    assert {c["date"] for c in evals.load_pool(tmp_path, days=2)} == {
        "2026-12-02", "2026-12-03"}


def test_candidate_freezes_scorer_inputs(tmp_path):
    _write_log(tmp_path, "2026-12-01", final=[
        _item("a", "Hacker News", recency=0.8845, age_days=0.8, hn_bonus=1.5)])
    c = evals.load_pool(tmp_path)[0]
    assert c["title"] == "Title a" and c["summary"] == "Summary a"
    assert c["source"] == "Hacker News" and c["hn_bonus"] == 1.5
    # Recency is logged to 4dp, age_days only to 1dp: use the finer one.
    assert c["age_days"] == pytest.approx(7 * (1 - 0.8845), abs=1e-3)
    assert c["stage"] == "final" and c["logged_score"] == 9.87


def test_candidate_older_than_recency_window_uses_logged_age(tmp_path):
    _write_log(tmp_path, "2026-12-01",
               final=[_item("a", recency=0.0, age_days=11.2)])
    assert evals.load_pool(tmp_path)[0]["age_days"] == 11.2


# --- sampling --------------------------------------------------------------

def test_sample_is_repeatable_and_seed_sensitive(logs):
    pool = evals.load_pool(logs)
    a = evals.sample_candidates(pool, 30, seed=1)
    assert a == evals.sample_candidates(list(reversed(pool)), 30, seed=1)
    assert a != evals.sample_candidates(pool, 30, seed=2)


def test_sample_hits_size_and_mixes_stages(logs):
    got = evals.sample_candidates(evals.load_pool(logs), 30, seed=0)
    assert len(got) == 30
    assert Counter(c["stage"] for c in got) == {
        "final": 10, "dropped_source_cap": 10,
        "dropped_keyword": 6, "dropped_ttl": 4}


def test_sample_spreads_sources_within_a_stage(logs):
    got = evals.sample_candidates(evals.load_pool(logs), 30, seed=0)
    capped = {c["source"] for c in got if c["stage"] == "dropped_source_cap"}
    assert capped == {"arXiv", "Hacker News", "MindStudio"}


def test_sample_refills_from_other_stages_when_one_is_short(tmp_path):
    _write_log(tmp_path, "2026-12-01", final=[_item("f")],
               dropped_source_cap=[_item(f"c{i}") for i in range(20)])
    assert len(evals.sample_candidates(evals.load_pool(tmp_path), 10)) == 10


def test_sample_has_no_duplicate_urls_across_days(tmp_path):
    _write_log(tmp_path, "2026-12-01", final=[_item("x")])
    _write_log(tmp_path, "2026-12-02", dropped_ttl=[
        _item("x", url="https://example.com/x?utm_source=rss")])
    assert len(evals.sample_candidates(evals.load_pool(tmp_path), 10)) == 1


def test_sample_order_does_not_reveal_stage(logs):
    got = evals.sample_candidates(evals.load_pool(logs), 30, seed=0)
    stages = [c["stage"] for c in got]
    assert stages != sorted(stages, key=stages.index)  # not grouped


def test_cli_sample_refuses_to_overwrite(logs, tmp_path):
    out = tmp_path / "evals" / "candidates.jsonl"
    argv = ["sample", "--logs", str(logs), "--out", str(out), "--n", "10"]
    assert evals.main(argv) == 0
    before = out.read_text()
    assert len(before.splitlines()) == 10
    assert evals.main(argv + ["--seed", "9"]) == 1
    assert out.read_text() == before


def test_cli_sample_with_no_usable_logs_fails_cleanly(tmp_path):
    out = tmp_path / "c.jsonl"
    assert evals.main(["sample", "--logs", str(tmp_path), "--out", str(out)]) == 1
    assert not out.exists()


# --- labelling -------------------------------------------------------------

def _label(candidates, gold, answers):
    """Run the labeller with scripted answers; return everything it printed."""
    replies, printed = iter(answers), []

    def ask(prompt):
        printed.append(prompt)
        reply = next(replies)
        if isinstance(reply, type) and issubclass(reply, BaseException):
            raise reply
        return reply

    evals.label_candidates(candidates, gold, ask=ask, show=printed.append)
    return "\n".join(printed)


@pytest.fixture
def candidates(logs):
    return evals.sample_candidates(evals.load_pool(logs), 5, seed=0)


def test_label_writes_verdict_reason_and_frozen_item(candidates, tmp_path):
    gold = tmp_path / "gold.jsonl"
    _label(candidates[:2], gold, ["c", "useful for PMs", "s", ""])
    rows = evals.read_jsonl(gold)
    assert [r["expected_verdict"] for r in rows] == ["clip", "skip"]
    assert rows[0]["labelled_at"]
    assert {k: rows[0][k] for k in candidates[0]} == candidates[0]


def test_label_is_blind(candidates, tmp_path):
    out = _label(candidates, tmp_path / "g.jsonl", ["u", ""] * 5)
    assert "Title" in out
    assert "9.87" not in out
    for word in ("dropped", "final", "score", "source_cap"):
        assert word not in out


def test_label_reprompts_on_invalid_verdict(candidates, tmp_path):
    gold = tmp_path / "g.jsonl"
    _label(candidates[:1], gold, ["zzz", "", "D", "ok"])
    assert [r["expected_verdict"] for r in evals.read_jsonl(gold)] == ["digest"]


@pytest.mark.parametrize("stop", ["q", EOFError, KeyboardInterrupt])
def test_label_resumes_after_quitting(candidates, tmp_path, stop):
    gold = tmp_path / "g.jsonl"
    _label(candidates, gold, ["c", "first", stop])
    first = gold.read_text()
    _label(candidates, gold, ["s", ""] * 4)
    assert gold.read_text().startswith(first)
    assert [r["url"] for r in evals.read_jsonl(gold)] == [
        c["url"] for c in candidates]


def test_interrupt_at_reason_does_not_save_half_a_label(candidates, tmp_path):
    gold = tmp_path / "g.jsonl"
    _label(candidates[:1], gold, ["c", KeyboardInterrupt])
    assert evals.read_jsonl(gold) == []


def test_label_strips_terminal_control_characters(tmp_path):
    _write_log(tmp_path, "2026-12-01", final=[
        _item("a", title="Bad\x1b[2J title", summary="x\x07y")])
    out = _label(evals.load_pool(tmp_path), tmp_path / "g.jsonl", ["q"])
    assert "\x1b" not in out and "\x07" not in out


def test_cli_label_without_candidates_explains_what_to_do(tmp_path, capsys):
    assert evals.main(["label", "--candidates", str(tmp_path / "no.jsonl"),
                       "--gold", str(tmp_path / "g.jsonl")]) == 1
    assert "evals.py sample" in capsys.readouterr().out


def test_label_decodes_html_entities(tmp_path):
    _write_log(tmp_path, "2026-12-01", final=[
        _item("a", summary="&ldquo;vibes&rdquo;&nbsp;&mdash; ok &#27;[2J")])
    out = _label(evals.load_pool(tmp_path), tmp_path / "g.jsonl", ["q"])
    assert "“vibes” — ok" in out
    assert "\x1b" not in out  # an encoded escape must not slip through


def test_reasons_go_to_a_private_file_only(candidates, tmp_path):
    gold = tmp_path / "gold.jsonl"
    _label(candidates[:2], gold, ["c", "private thought", "s", ""])
    assert "private thought" not in gold.read_text()
    assert all("why" not in r for r in evals.read_jsonl(gold))
    assert evals.read_jsonl(tmp_path / "gold.local.jsonl") == [
        {"url": candidates[0]["url"], "why": "private thought"}]


def test_private_reason_files_are_git_ignored():
    assert "*.local.jsonl" in (evals.ROOT / ".gitignore").read_text().splitlines()


def test_committed_label_files_contain_no_reasons():
    for path in (evals.ROOT / "evals").rglob("*.jsonl"):
        if not path.name.endswith(".local.jsonl"):
            assert all("why" not in r for r in evals.read_jsonl(path)), path


def test_label_offers_the_clip_scale(candidates, tmp_path):
    out = _label(candidates[:1], tmp_path / "g.jsonl", ["q"])
    for option in ("[c]lip", "[d]igest only", "[s]kip", "[u]nsure", "[q]uit"):
        assert option in out
