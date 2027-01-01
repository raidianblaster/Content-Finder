"""Showing the thinking: dot field, credits, score bars and "how it was made".

Every number comes from the day's filter log. Anything the log can't support
is left off the page.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest
import yaml

import content_finder as cf
import how_made

DAY = date(2026, 12, 24)


def _entry(n: int, total: float, **extra) -> dict:
    return {
        "title": f"T{n}", "url": f"https://example.com/{n}", "source": "S", "score": total,
        "score_components": {"keyword": total - 3, "recency": 0.5, "recency_term": 1.0,
                             "src_bonus": 2, "hn_bonus": 0.0, "total": total},
        **extra,
    }


def _log(**over) -> dict:
    log = {
        "date": "2026-12-24",
        "pipeline": {"fetched": 649, "after_keyword_filter": 374, "after_dedupe": 347,
                     "after_ttl_filter": 330, "after_source_cap": 4},
        "fetch_status": [{"source": f"f{i}", "kind": "rss", "ok": True} for i in range(20)]
                      + [{"source": f"h{i}", "kind": "hn", "ok": True} for i in range(10)],
        "dropped_source_cap": [],
        "final": [_entry(1, 13.0), _entry(2, 9.0), _entry(3, 7.0), _entry(4, 5.0)],
    }
    return {**log, **over}


MD = """## Top story
- **Lead** — Body. **So what:** Act. [A](https://example.com/3) {tags: Agents}

## Models & capability releases
- **Second** — Body. **So what:** Wait. [B](https://example.com/1?utm_source=x) {tags: Models}
- **Unknown** — Body. [C](https://example.com/not-in-log) {tags: Models}
"""


def _page(log=None, md=MD) -> str:
    return cf.render_digest_html(md, [], page_date=DAY, log=log or _log(), model="claude-sonnet-4-6")


# --- the funnel --------------------------------------------------------------- #

def test_steps_count_every_stage_down_to_published():
    steps = how_made.funnel(_log(), published=2)
    assert [(s.count, s.label) for s in steps] == [
        (649, "found"), (374, "on topic"), (330, "new"), (4, "balanced"), (2, "published")]
    assert "275" in steps[1].note
    assert "44" in steps[2].note
    assert "326" in steps[3].note


def test_steps_that_removed_nothing_say_so():
    log = _log(pipeline={"fetched": 4, "after_keyword_filter": 4, "after_dedupe": 4,
                         "after_ttl_filter": 4, "after_source_cap": 4})
    notes = [s.note for s in how_made.funnel(log, published=4)]
    assert not any(re.search(r"\b0\b", n) for n in notes)


def test_quiet_day_admits_that_seen_stories_were_brought_back():
    log = _log(final=[_entry(1, 9.0), _entry(2, 8.0, first_seen="2026-12-22"),
                      _entry(3, 7.0, first_seen="2026-11-01")])
    # Seen in November is past the five-day window, so it counts as new again.
    assert "1 seen earlier was brought back" in how_made.funnel(log, published=3)[2].note


def test_field_groups_add_up_to_every_article_found():
    groups = [int(n) for n in re.search(r'data-groups="([\d,]+)"', _page()).group(1).split(",")]
    assert groups == [275, 44, 326, 2, 2]
    assert sum(groups) == 649


def test_field_is_described_for_screen_readers():
    assert re.search(r'<svg id="field"[^>]*role="img"[^>]*aria-label="649 dots[^"]*2 published', _page())


def test_published_counts_distinct_articles():
    twice = MD + "- **Again** — Body. [B](https://example.com/1) {tags: Models}\n"
    assert "<strong>2</strong>published" in _page(md=twice)


# --- credits ------------------------------------------------------------------ #

def test_credits_name_sources_and_the_model_that_wrote_it():
    out = _page()
    assert "20 feeds, 10 Hacker News searches" in out
    assert "Claude Sonnet 4.6" in out


def test_failed_feeds_are_reported():
    log = _log()
    log["fetch_status"][0]["ok"] = False
    assert "29 of 30 sources answered" in _page(log)
    assert "sources answered" not in _page()


@pytest.mark.parametrize("model_id, name", [
    ("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    ("claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
    ("claude-sonnet-5", "Claude Sonnet 5"),
    ("something-else", "something-else"),
])
def test_model_names_read_naturally(model_id, name):
    assert how_made.model_name(model_id) == name


def test_perplexity_is_labelled_as_a_trial_not_a_source():
    out = _page()
    assert re.search(r"<dt>In trial</dt><dd>Perplexity Search", out)
    assert "not used in this briefing" in out


# --- the strip: how the system fits together ------------------------------------ #

def _strip(html_text: str) -> list[tuple[str, str]]:
    """(title, text) of each connected step, in order."""
    strip = re.search(r'<ol class="flow">.*?</ol>', html_text, re.DOTALL).group(0)
    return re.findall(r'<li(?: class="ai")?><h3>(.*?)</h3><p>(.*?)</p></li>', strip)


def test_strip_follows_the_day_from_feeds_to_page():
    steps = _strip(_page())
    assert [title for title, _ in steps] == [
        "Sources", "Filter", "Claude Sonnet 4.6", "This page"]
    texts = [text for _, text in steps]
    assert texts[0] == "649 articles from 20 feeds and 10 searches."
    assert "649 to 4" in texts[1]
    assert "Read 4, used 2" in texts[2]


def test_strip_marks_only_the_claude_steps():
    marked = re.findall(r'<li class="ai"><h3>(.*?)</h3>', _page())
    assert marked == ["Claude Sonnet 4.6"]


def test_strip_shows_perplexity_as_not_connected():
    assert re.search(r'<li class="idea"><h3>Perplexity Search</h3><p>In trial, not connected yet', _page())


def test_method_names_hacker_news_only_as_the_search_to_beat():
    how = re.search(r'<section class="how".*?</section>', _page(), re.DOTALL).group(0)
    assert how.count("Hacker News") == 1
    assert "<dt>Hacker News (current)</dt>" in how


def test_strip_without_claude_says_so():
    out = cf.render_html(_items(), 5, page_date=DAY, log=_log())
    assert [t for t, _ in _strip(out)] == ["Sources", "Filter", "Score order", "This page"]
    assert 'class="ai"' not in out


# --- score bars --------------------------------------------------------------- #

def _score_block(html_text: str, marker: str) -> str:
    story = next(s for s in re.findall(r"<article.*?</article>", html_text, re.DOTALL) if marker in s)
    found = re.search(r'<div class="score">.*?</dl></div>', story, re.DOTALL)
    return found.group(0) if found else ""


def test_story_shows_the_parts_of_its_score():
    block = _score_block(_page(), "Second")  # matched despite the tracking tag
    for label, value in [("Topic match", "10.0"), ("Freshness", "1.0"),
                         ("Source trust", "2.0"), ("HN votes", "0.0"), ("Total", "13.0")]:
        assert re.search(rf"<dt>{label}</dt>.*?{re.escape(value)}</dd>", block), label


def test_bars_share_one_scale_across_the_page():
    assert "width:100%" in _score_block(_page(), "Second")  # the day's largest part
    assert "width:40%" in _score_block(_page(), "Lead</h1>")  # 4 of 10


def test_story_that_is_not_in_the_log_shows_no_score():
    assert _score_block(_page(), "Unknown") == ""


def test_lead_explains_where_it_ranked():
    assert "ranked 3rd of 4 on score. Claude moved it to the top." in _page()
    top = _page(md=MD.replace("example.com/3", "example.com/1"))
    assert "It scored highest of the 4 articles" in top


@pytest.mark.parametrize("n, text", [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"),
                                     (11, "11th"), (12, "12th"), (13, "13th"), (21, "21st")])
def test_ordinals(n, text):
    assert how_made.ordinal(n) == text


# --- days without Claude, and pages without a log ------------------------------ #

def _items():
    items = []
    for n, score in ((1, 13.0), (2, 9.0)):
        it = cf.Item(title=f"T{n}", url=f"https://example.com/{n}", source="S",
                     published=cf.datetime.now(cf.timezone.utc), summary="Body")
        it.score = score
        items.append(it)
    return items


def test_ranked_page_does_not_credit_claude():
    out = cf.render_html(_items(), 5, page_date=DAY, log=_log())
    assert "Claude Sonnet" not in out and "Claude moved" not in out
    assert "Score alone, without Claude" in out
    assert "It scored highest" in out


def test_page_without_a_log_has_no_field_or_method():
    out = cf.render_digest_html(MD, [], page_date=DAY)
    for part in ('id="field"', 'id="how"', 'class="score"'):
        assert part not in out


def test_log_from_before_score_parts_were_recorded_still_renders():
    final = [{k: v for k, v in e.items() if k != "score_components"} for e in _log()["final"]]
    out = _page(_log(final=final))
    assert 'id="field"' in out
    assert 'class="score"' not in out


# --- the audit, added after the page is built --------------------------------- #

def _site(tmp_path: Path, judge: dict | None) -> Path:
    page = _page()
    (tmp_path / "docs/archive").mkdir(parents=True)
    (tmp_path / "docs/review").mkdir()
    (tmp_path / "docs/index.html").write_text(page)
    (tmp_path / "docs/archive/2026-12-24.html").write_text(cf.relativize_archived_links(page))
    if judge is not None:
        (tmp_path / "docs/review/2026-12-24.judge.json").write_text(json.dumps(judge))
    return tmp_path


JUDGE = {"date": "2026-12-24", "model": "claude-haiku-4-5-20251001",
         "suspect_drops": [{}] * 10, "suspect_keeps": [{}] * 7}


def test_page_does_not_claim_an_audit_before_it_happens():
    assert "Haiku" not in _page()
    assert len(_strip(_page())) == 4


def test_audit_is_added_to_the_page_and_its_archive_copy(tmp_path):
    root = _site(tmp_path, JUDGE)
    assert how_made.add_audit("2026-12-24", root) is True
    for path in ("docs/index.html", "docs/archive/2026-12-24.html"):
        out = (root / path).read_text()
        assert "Claude Sonnet 4.6, audited by Claude Haiku 4.5" in out
        title, text = _strip(out)[-1]
        assert title == "Claude Haiku 4.5"
        assert "questioned 17" in text
        assert "<!--audit" not in out


def test_missing_audit_leaves_the_page_alone(tmp_path):
    root = _site(tmp_path, None)
    before = (root / "docs/index.html").read_text()
    assert how_made.add_audit("2026-12-24", root) is False
    assert (root / "docs/index.html").read_text() == before


def test_audit_never_lands_on_another_days_homepage(tmp_path):
    root = _site(tmp_path, JUDGE)
    other = cf.render_digest_html(MD, [], page_date=date(2026, 12, 25), log=_log(date="2026-12-25"))
    (root / "docs/index.html").write_text(other)
    how_made.add_audit("2026-12-24", root)
    assert (root / "docs/index.html").read_text() == other


def test_workflow_adds_the_audit_after_the_judge():
    wf = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github/workflows/daily.yml").read_text())
    step = next(s for s in wf["jobs"]["build"]["steps"] if "judge.py run" in s.get("run", ""))
    assert step["continue-on-error"] is True
    assert step["run"].index("judge.py run") < step["run"].index("how_made.py")


# --- assets -------------------------------------------------------------------- #

def test_page_carries_the_field_script_and_defined_colours():
    assert how_made.FIELD_JS in _page()
    css = cf.HTML_CSS + how_made.CSS
    assert set(re.findall(r"var\((--[\w-]+)", css)) <= set(re.findall(r"(--[\w-]+)\s*:", css))
