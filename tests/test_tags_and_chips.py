"""Tests for per-item tags + chip filter bar (feature 4, option b)."""
from __future__ import annotations

import re

import content_finder as cf


# --- post-processor: strip {tags: …}, attach data-tags to <li>/<p> --------- #

def test_strip_tags_returns_plain_li_and_tag_list():
    src = "<li>Headline — body. {tags: Models, Tooling}</li>"
    out, tags = cf.transform_tag_element(src)
    assert out == '<li data-tags="Models Tooling">Headline — body.</li>'
    assert tags == {"Models", "Tooling"}


def test_strip_tags_handles_missing_tags_gracefully():
    src = "<li>Headline — no tags here</li>"
    out, tags = cf.transform_tag_element(src)
    assert out == '<li data-tags="">Headline — no tags here</li>'
    assert tags == set()


def test_strip_tags_normalises_whitespace_and_case():
    src = "<li>Body. {tags:  models ,  tooling}</li>"
    out, tags = cf.transform_tag_element(src)
    assert 'data-tags="Models Tooling"' in out
    assert tags == {"Models", "Tooling"}


# --- chip bar -------------------------------------------------------------- #

def test_chip_bar_includes_inline_filter_script():
    out = cf.wrap_synthesis_html(
        "## Key takeaways\n- one\n- two\n- three\n", page_date=None
    )
    assert "<script>" in out
    # script should reference the data-tag attribute and toggle visibility
    assert "data-tag" in out
    assert "data-tags" in out


def test_filter_keeps_untagged_items_visible():
    """Untagged <li> (Key takeaways) shouldn't be hidden when filtering by tag."""
    out = cf.wrap_synthesis_html(
        "## Key takeaways\n- one\n- two\n- three\n", page_date=None
    )
    # The script must short-circuit on empty tag lists so synthesis bullets
    # stay pinned across every filter, not just 'All'.
    assert "tags.length === 0" in out


# --- per-tag counts on chip bar (V2 .n badge format) ---------------------- #

def test_render_chip_bar_total_passed_to_all_chip():
    """When the caller passes `total`, the All chip's .n badge shows it.
    Sum-of-counts is misleading when items can carry multiple tags, so the
    caller computes total from item count and passes it explicitly."""
    counts = {"Models": 3, "Agents": 5}
    bar = cf.render_chip_bar(counts=counts, total=7)
    assert re.search(
        r'<button[^>]*data-tag="all"[^>]*>.*?<span class="n">7</span>',
        bar, re.DOTALL,
    )


# --- end-to-end pipeline --------------------------------------------------- #

FIXTURE_MD = """## Key takeaways
- One: enterprises are being asked to ship agent guardrails.
- Two: model launches keep accelerating, with mid-tier the new battleground.
- Three: regulation is now arriving from joint multi-country bodies.

## Top story
- **Five Eyes guidance on agentic AI** — Joint guidance warns over-privileged agents are already inside critical infra. **So what:** least-privilege architecture is moving from best practice to compliance. {tags: Regulation, Agents}

## Models & capability releases
- **Mistral Medium 3.5 lands** — New mid-tier model with remote agent support. **So what:** raises pricing pressure on the Sonnet/Haiku tier. [Mistral](https://mistral.ai) {tags: Models}

## Agentic engineering & tooling
- **Codex CLI 0.128.0 adds /goal** — OpenAI's coding agent gains a Ralph-style goal loop. **So what:** agent harnesses are converging on similar primitives. {tags: Agents, Tooling}

## Enterprise, regulation & governance
- **GitHub buckles under AI load** — Pragmatic Engineer breaks down the recent GitHub outage. **So what:** vendor concentration risk is now visible. {tags: Enterprise}
"""


def test_full_synthesis_pipeline_with_fixture():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=None)

    # (a) category tabs present: All plus the four used below the lead
    assert '<div class="cats"' in out
    assert len(re.findall(r'<button[^>]*data-tag=', out)) == 5

    # (b) at least one rendered element with data-tags (post-redesign this is
    # the <article> card; pre-redesign it was the <li>).
    assert re.search(r'data-tags="[A-Z][^"]*"', out)

    # (c) the top story leads the page and the takeaways close it.
    assert out.index('class="lead"') < out.index('id="takeaways"')

    # (d) no leftover {tags: literal anywhere in the output
    assert "{tags:" not in out


