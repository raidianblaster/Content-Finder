"""Story row markup: <article class="story"> around a native <details>.

The why-it-matters line appears only when there is one, and the read button
opens the article in a new tab with a safe rel.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

import content_finder as cf


FIXTURE_MD = """## Top story

- **Lead** — Lead body. [Lead](https://example.com/the-lead)

- **Five Eyes guidance on agentic AI** — Joint guidance warns over-privileged agents are already inside critical infrastructure. **So what:** least-privilege architecture is moving from best practice to compliance. [Five Eyes](https://example.com/five-eyes) {tags: Regulation, Agents}

## Models & capabilities

- **Mistral Medium 3.5 lands** — New mid-tier model with remote-agent support. **So what:** raises pricing pressure on the Sonnet/Haiku tier. [Mistral](https://mistral.ai) {tags: Models}
"""


# ---------------------------------------------------------------------------
# Article wrapper + id contract
# ---------------------------------------------------------------------------

def test_v2_story_uses_story_class_and_story_id():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # Card root carries the V2 .story class (not the old .item class)
    arts = re.findall(r'<article class="story"[^>]*id="story-(\d+)"', out)
    assert len(arts) == 2, f"expected 2 V2 story cards, got {len(arts)}"
    assert arts == ["1", "2"]  # the lead sits outside the numbered list


def test_v2_story_preserves_data_tags_for_chip_filter():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # data-tags stays on the article wrapper so the chip filter JS keeps working
    assert 'data-tags="Regulation Agents"' in out
    assert 'data-tags="Models"' in out


# ---------------------------------------------------------------------------
# Story head — clickable region with ARIA
# ---------------------------------------------------------------------------

def test_v2_story_head_contains_title():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # Headlines render as h3.story-title (not the old item-title button)
    titles = re.findall(r'<h3 class="story-title">([^<]+)</h3>', out)
    assert len(titles) == 2
    assert "Five Eyes guidance on agentic AI" in titles[0]


# ---------------------------------------------------------------------------
# Tags — pastel chips with data-cat
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Source visibility — collapsed AND expanded
# ---------------------------------------------------------------------------

def test_v2_source_short_visible_in_head_meta_row():
    """Source label sits inside .story-head's .story-meta-row so it is visible
    while the card is collapsed (its main job)."""
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    arts = re.findall(r'<article class="story"[^>]*>(.*?)</article>', out, re.DOTALL)
    for art in arts:
        head_m = re.search(r'<summary class="story-head">(.*?)</summary><div class="story-body"', art, re.DOTALL)
        assert head_m, "no .story-head before .story-body"
        head = head_m.group(1)
        assert 'class="src"' in head, "source missing from story-head meta row"


# ---------------------------------------------------------------------------
# So-what callout
# ---------------------------------------------------------------------------

def test_v2_sowhat_callout_renders_when_so_what_present():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # Both fixture items have So-what text
    assert out.count('class="sowhat"') == 2
    assert out.count("<b>Why it matters.</b>") == 2


def test_v2_sowhat_body_wraps_in_paragraph_for_separation():
    out = cf._build_card_html(
        item_id=1,
        data_tags="Models",
        title="Headline",
        snippet="Body sentence.",
        so_what="The implication that matters here.",
        url="https://example.com/x",
        source_name="Example",
    )
    assert '<p class="sowhat"><b>Why it matters.</b> The implication that matters here.</p>' in out


def test_v2_sowhat_callout_omitted_when_so_what_empty():
    """Per CLAUDE.md / V2 spec: hide the callout entirely when there's
    no so-what text rather than rendering an empty box."""
    out = cf._build_card_html(
        item_id=1,
        data_tags="Models",
        title="Headline",
        snippet="Body sentence.",
        so_what="",
        url="https://example.com/x",
        source_name="Example",
    )
    assert 'class="sowhat"' not in out, "empty .sowhat block leaked into card"
    # But the card itself still renders
    assert 'class="story"' in out
    assert 'class="read"' in out


# ---------------------------------------------------------------------------
# Read pill — proper anchor with secure rel
# ---------------------------------------------------------------------------

def test_v2_read_pill_uses_secure_target_blank():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # V2 uses .read (not .read-article) with target=_blank rel="noopener noreferrer"
    reads = re.findall(
        r'<a class="read"\s+href="[^"]+"\s+target="_blank"\s+rel="noopener noreferrer"',
        out,
    )
    assert len(reads) == 3, f"expected 3 .read anchors (lead + 2), got {len(reads)}"


# ---------------------------------------------------------------------------
# Expand/collapse JS
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# CSS contract — class names exist in the embedded stylesheet
# ---------------------------------------------------------------------------

