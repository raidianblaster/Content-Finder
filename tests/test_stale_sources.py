"""Phase 1: flag RSS feeds that have returned nothing for many runs.

A failing feed now shows as failed immediately. This catches the quieter
case: a feed that responds but has delivered no items for STALE_RUNS runs
in a row (moved, emptied, or filtered by the host).
"""
from __future__ import annotations

import json
from datetime import date

import content_finder as cf


def _status(**counts):
    return [{"source": s, "kind": "rss", "ok": True, "items": n, "error": None}
            for s, n in counts.items()]


def test_source_silent_in_every_run_is_stale():
    history = [_status(Quiet=0, Busy=4) for _ in range(2)]
    assert cf.find_stale_sources(history, _status(Quiet=0, Busy=2), runs=3) == ["Quiet"]


def test_one_item_in_window_clears_stale():
    history = [_status(Quiet=0), _status(Quiet=1)]
    assert cf.find_stale_sources(history, _status(Quiet=0), runs=3) == []


def test_not_enough_history_reports_nothing():
    assert cf.find_stale_sources([_status(Quiet=0)], _status(Quiet=0), runs=3) == []


def test_failed_runs_count_as_silent_and_hn_is_ignored():
    failed = [{"source": "Quiet", "kind": "rss", "ok": False, "items": 0, "error": "404"},
              {"source": "HN: MCP", "kind": "hn", "ok": True, "items": 0, "error": None}]
    assert cf.find_stale_sources([failed, failed], failed, runs=3) == ["Quiet"]


def test_new_source_without_history_is_not_stale():
    history = [_status(Old=3), _status(Old=3)]
    assert cf.find_stale_sources(history, _status(Old=3, New=0), runs=3) == []


def test_load_fetch_history_reads_prior_dated_logs_newest_first(tmp_path):
    for d, n in [("2026-12-01", 1), ("2026-12-02", 2), ("2026-12-03", 3)]:
        (tmp_path / f"{d}.json").write_text(json.dumps({"fetch_status": _status(A=n)}))
    (tmp_path / "latest.json").write_text(json.dumps({"fetch_status": _status(A=9)}))
    (tmp_path / "2026-11-30.json").write_text(json.dumps({"date": "old, no status"}))

    hist = cf.load_fetch_history(tmp_path, before=date(2026, 12, 3), limit=5)
    assert [h[0]["items"] for h in hist] == [2, 1]


def test_stale_sources_serialized_in_filter_log():
    log = cf.FilterLog(date="2026-12-11", prompt_version="v2")
    log.stale_sources = ["Quiet"]
    assert json.loads(json.dumps(log.to_dict()))["stale_sources"] == ["Quiet"]


def test_review_page_lists_stale_sources():
    import review
    from tests.test_review import SAMPLE_LOG
    log = dict(SAMPLE_LOG)
    log["fetch_status"] = _status(Quiet=0, Busy=3)
    log["stale_sources"] = ["Quiet"]
    html = review.render(log)
    assert "No items in" in html
    assert "Quiet" in html


def test_review_page_without_stale_sources_has_no_stale_line():
    import review
    from tests.test_review import SAMPLE_LOG
    log = dict(SAMPLE_LOG)
    log["fetch_status"] = _status(Busy=3)
    assert "No items in" not in review.render(log)
