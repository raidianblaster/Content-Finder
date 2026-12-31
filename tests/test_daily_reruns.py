"""More than one run on the same day, and days when Claude is unavailable.

Regression for December 2026: two schedulers started the digest each morning.
The second run treated the first run's stories as already seen, so it replaced
the page and the archive with a different set of leftovers.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import yaml

import content_finder as cf

TODAY = date(2026, 12, 31)
WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "daily.yml"


def _items(n: int, prefix: str = "a") -> list[cf.Item]:
    return [
        cf.Item(title=f"Agentic LLM launch {prefix}{i}", url=f"https://example.com/{prefix}{i}",
                source=f"Src{prefix}{i}", published=datetime.now(timezone.utc),
                summary="agentic llm model tooling")
        for i in range(n)
    ]


def _fake_feeds(monkeypatch, items):
    monkeypatch.setattr(cf, "RSS_SOURCES", [("fake", "https://fake/rss")])
    monkeypatch.setattr(cf, "HN_QUERIES", [])
    monkeypatch.setattr(cf, "fetch_rss", lambda *a: list(items))
    monkeypatch.setattr(cf, "today_hkt", lambda: TODAY)


# --- same-day reruns keep the day's stories --------------------------------- #

def _gather(state):
    return cf.gather(days=2, hn_min_points=50, dedup_state=state, today=TODAY, minimum_items=2)[0]


def test_rerun_keeps_stories_first_published_today(monkeypatch):
    items = _items(6)
    _fake_feeds(monkeypatch, items)
    state = {it.url: TODAY.isoformat() for it in items[:3]}
    assert {it.url for it in _gather(state)} == {it.url for it in items}


def test_rerun_does_not_mark_todays_stories_as_seen_before(monkeypatch):
    items = _items(3)
    _fake_feeds(monkeypatch, items)
    out = _gather({it.url: TODAY.isoformat() for it in items})
    assert [it.first_seen for it in out] == [None, None, None]


def test_stories_from_earlier_days_are_still_filtered(monkeypatch):
    items = _items(6)
    _fake_feeds(monkeypatch, items)
    out = _gather({items[0].url: "2026-12-30"})
    assert items[0].url not in {it.url for it in out}


# --- Claude unavailable ----------------------------------------------------- #

def _run_main(monkeypatch, tmp_path, synthesize, *extra):
    _fake_feeds(monkeypatch, _items(12))
    monkeypatch.setattr(cf, "synthesize_with_claude", synthesize)
    out, state = tmp_path / "docs" / "index.html", tmp_path / "state.json"
    out.parent.mkdir()
    monkeypatch.setattr(sys, "argv", [
        "content_finder.py", "--out", str(out), "--dedup-state-path", str(state), *extra])
    assert cf.main() == 0
    return out.read_text(), cf.load_dedup_state(state)


def _outage(items, model):
    raise RuntimeError("503 service unavailable")


def test_outage_publishes_the_ranked_list_with_a_note(monkeypatch, tmp_path, capsys):
    page, state = _run_main(monkeypatch, tmp_path, _outage, "--format", "html")
    assert "Agentic LLM launch a0" in page
    assert '<p class="notice">' in page
    assert len(state) == 12, "published stories must be recorded as seen"
    assert "503" in capsys.readouterr().err


def test_outage_in_markdown_mode_still_lists_the_items(monkeypatch, tmp_path):
    text, _ = _run_main(monkeypatch, tmp_path, _outage)
    assert "Agentic LLM launch a0" in text


def test_normal_brief_and_chosen_ranked_list_carry_no_note():
    md = "## Top story\n- **Real** — Body. [V](https://example.com/v)\n"
    assert 'class="notice"' not in cf.render_digest_html(md, _items(2), page_date=TODAY)
    assert 'class="notice"' not in cf.render_html(_items(2), 5, page_date=TODAY)


# --- workflow: one digest a day --------------------------------------------- #

def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _check(tmp_path, *, page: str | None, rerun: str = "false") -> str:
    """Run the workflow's own check script against a stand-in for `gh`."""
    step = _workflow()["jobs"]["check"]["steps"][0]
    gh = tmp_path / "gh"
    if page is None:  # gh prints the error body to stdout and exits non-zero
        gh.write_text('#!/bin/sh\necho \'{"message":"Not Found"}\'\nexit 1\n')
    else:
        (tmp_path / "page.html").write_text(page)
        gh.write_text(f'#!/bin/sh\ncat "{tmp_path}/page.html"\n')
    gh.chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", step["run"]], check=True, timeout=20,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output),
             "RERUN": rerun, "REPO": "o/r", "BRANCH": "main"},
    )
    return output.read_text().strip()


FULL = "<style>.notice{}</style><h1>Lead</h1>\n" + "x" * 200_000
SIMPLE = '<h1>Lead</h1><p class="notice">Summaries are missing today.</p>\n' + "x" * 200_000


@pytest.mark.parametrize("page, rerun, expected", [
    (None, "false", "run=true"),      # nothing published yet
    (FULL, "false", "run=false"),     # already done
    (FULL, "", "run=false"),          # GitHub's schedule sends no inputs
    (FULL, "true", "run=true"),       # asked for on purpose
    (SIMPLE, "false", "run=true"),    # outage page: try for the full digest
])
def test_check_decides_whether_a_digest_is_needed(tmp_path, page, rerun, expected):
    assert _check(tmp_path, page=page, rerun=rerun) == expected


def test_build_waits_for_the_check():
    build = _workflow()["jobs"]["build"]
    assert build["needs"] == "check"
    assert build["if"] == "needs.check.outputs.run == 'true'"


def test_rerun_is_an_opt_in_tick_box():
    # YAML reads the bare key `on` as True.
    rerun = _workflow()[True]["workflow_dispatch"]["inputs"]["rerun"]
    assert rerun["type"] == "boolean" and rerun["default"] is False


def test_queued_run_checks_out_the_latest_commit():
    """The default is the commit at trigger time, which is stale after a queue
    and made the 2026-12-23 push fail."""
    checkout = next(s for s in _workflow()["jobs"]["build"]["steps"]
                    if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ github.ref_name }}"
