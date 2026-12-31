"""Page-level checks that outlived earlier designs: fonts, header, cards, takeaways, shell."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

import content_finder as cf


# ---------------------------------------------------------------------------
# Design tokens / fonts / colours — V2
# ---------------------------------------------------------------------------

def test_fonts_loaded_via_google_fonts():
    out = cf.wrap_synthesis_html("## Key takeaways\n- a\n- b\n- c\n", page_date=date(2026, 5, 2))
    assert "fonts.googleapis.com" in out
    assert "Hanken+Grotesk" in out
    assert "Newsreader" in out


# ---------------------------------------------------------------------------
# Chip bar redesign
# ---------------------------------------------------------------------------

def test_active_chip_styling_uses_aria_pressed():
    css = cf.HTML_CSS
    assert '.cats [aria-pressed="true"]' in css


# ---------------------------------------------------------------------------
# Header bar
# ---------------------------------------------------------------------------

def test_header_bar_shows_date_and_title():
    out = cf.wrap_synthesis_html(
        "## Key takeaways\n- a\n- b\n- c\n",
        page_date=date(2026, 5, 2),
    )
    assert 'class="topbar"' in out
    assert "AI Digest" in out
    assert "Sat 2 May 2026" in out or "Sat 02 May 2026" in out


# ---------------------------------------------------------------------------
# Takeaways extraction + collapsible block
# ---------------------------------------------------------------------------

FIXTURE_MD = """## Key takeaways
- One: enterprises are being asked to ship agent guardrails.
- Two: model launches keep accelerating, with cost the new battleground.
- Three: regulation is now arriving from joint multi-country bodies.

## Top story
- **Five Eyes guidance on agentic AI** — Joint guidance warns over-privileged agents are already inside critical infrastructure. **So what:** least-privilege architecture is moving from best practice to compliance. [Five Eyes](https://example.com/five-eyes) {tags: Regulation, Agents}

## Models & capability releases
- **Mistral Medium 3.5 lands** — New mid-tier model with remote-agent support. **So what:** raises pricing pressure on the Sonnet/Haiku tier. [Mistral](https://mistral.ai) {tags: Models}

## Agentic engineering & tooling
- **Codex CLI 0.128.0 adds /goal** — OpenAI's coding agent gains a Ralph-style goal loop. **So what:** agent harnesses are converging on similar primitives. [Simon Willison](https://example.com/codex) {tags: Agents, Tooling}

## Enterprise, regulation & governance
- **GitHub buckles under AI load** — Pragmatic Engineer breaks down a recent multi-day GitHub outage. **So what:** vendor concentration risk is now visible in your dev pipeline. [Pragmatic Engineer](https://example.com/github) {tags: Enterprise, Tooling}
"""


def test_takeaways_extracted_into_dedicated_v2_section():
    """V2 replaces the collapsible <section class="takeaways"> with a static
    <section id="takeaways"> grid. The data still flows from
    the LLM's `## Key takeaways` markdown bullets."""
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 2))
    assert '<section id="takeaways">' in out
    # Three takeaway bullets → three .take cards
    takeaway_section = re.search(
        r'<section id="takeaways">.*?</section>',
        out, re.DOTALL,
    )
    assert takeaway_section is not None
    cards = re.findall(r'<div class="take">', takeaway_section.group(0))
    assert len(cards) == 3


# ---------------------------------------------------------------------------
# Card-style item layout
# ---------------------------------------------------------------------------

def test_synthesis_li_renders_as_card_article():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 2))
    # Each story bullet becomes an <article class="story" data-tags="...">
    assert re.search(r'<article class="story"[^>]*data-tags="[A-Z][^"]*"', out)
    # The card has a "So what" callout
    assert 'class="sowhat"' in out
    # The card has a "Read the article" CTA pill
    assert "Read at Mistral" in out


def test_item_card_carries_data_tags_for_filter():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 2))
    # All article cards expose data-tags so the chip filter still works.
    cards = re.findall(r'<article[^>]*data-tags="([^"]*)"', out)
    # Three listed stories; the lead is outside the filters.
    assert len(cards) == 3
    assert any("Models" in c for c in cards)
    assert any("Enterprise" in c for c in cards)


def test_synthesis_no_leftover_tags_literal():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 2))
    assert "{tags:" not in out


# ---------------------------------------------------------------------------
# render_html (no-summarize ranked path) gets the card treatment too
# ---------------------------------------------------------------------------

def _stub_item(source: str, score: float, title: str = "T") -> cf.Item:
    it = cf.Item(
        title=title,
        url="https://example.com/x",
        source=source,
        published=datetime(2026, 5, 2, 0, 0, tzinfo=timezone.utc),
        summary="agentic llm",
    )
    it.score = score
    return it


def test_render_html_uses_card_layout_with_score_pill():
    items = [
        _stub_item("Simon Willison", 9.4, "High score story"),
        _stub_item("arXiv cs.AI", 6.1, "Mid score paper"),
    ]
    out = cf.render_html(items, top_n=2, page_date=date(2026, 5, 2))
    # V2 card structure (no-summarize path renders through the same builder)
    assert re.search(r'<article class="story"', out)
    # Score pill (with optional threshold class)
    assert re.search(r'class="score-pill[^"]*"', out)
    # Score value rendered
    assert "9.4" in out
    # Source surfaced
    assert "Simon Willison" in out


# ---------------------------------------------------------------------------
# Route A spec — takeaway → article link rows (the piece previously missing)
# ---------------------------------------------------------------------------

FIXTURE_LINKS = """## Key takeaways
- Agentic infra is converging across vendors. [Claude 4 native MCP](https://anthropic.com/blog) [MCP hits 50k](https://latent.space/)
- EU Act deadline is most actionable. [EU AI Act update](https://importai.com/)
- Open models closing the gap on coding. [Llama 4 Scout](https://simonwillison.net/)

## Top story
- **Five Eyes guidance** — detail. **So what:** implication. [Five Eyes](https://example.com/five-eyes) {tags: Regulation, Agents}

## Models & capability releases
- **Llama 4 Scout drops** — 17B MoE model. **So what:** open coding gap narrows. [Simon Willison](https://simonwillison.net/) {tags: Models, Tooling}
"""


def test_system_prompt_instructs_source_links_in_takeaways():
    """SYSTEM_PROMPT must tell Claude to ground each takeaway with [label](url) links."""
    prompt = cf.SYSTEM_PROMPT
    kta_block = prompt.split("Key takeaways")[1].split("Top story")[0].lower()
    # The block describing takeaway format must mention links/url syntax.
    assert "link" in kta_block or "[" in kta_block


def test_takeaway_links_render_multiple_per_takeaway():
    """All [label](url) links in a takeaway bullet must surface as .take-link anchors."""
    out = cf.wrap_synthesis_html(FIXTURE_LINKS, page_date=date(2026, 5, 2))
    # Both links from takeaway 1
    assert "Claude 4 native MCP" in out
    assert "MCP hits 50k" in out
    # Single link from takeaway 2
    assert "EU AI Act update" in out
    # No leftover {tags: literal anywhere
    assert "{tags:" not in out


# ---------------------------------------------------------------------------
# _page_shell archive_href parameter (2026-05-23 bugfix)
# ---------------------------------------------------------------------------

def test_page_shell_default_archive_href():
    """Homepage uses href="archive.html" (relative, same directory)."""
    html = cf._page_shell(date(2026, 1, 1), lead_html="")
    assert 'href="archive.html"' in html


def test_page_shell_custom_archive_href():
    """Archived copies need href="../archive.html" to resolve one level up."""
    html = cf._page_shell(date(2026, 1, 1), lead_html="", archive_href="../archive.html")
    assert 'href="../archive.html"' in html
    assert 'href="archive.html"' not in html
