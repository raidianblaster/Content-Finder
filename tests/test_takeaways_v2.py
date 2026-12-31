"""Key takeaways band: one .take per bullet, with an optional headline and source links."""
from __future__ import annotations

import re
from datetime import date

import content_finder as cf


FIXTURE_MD = """## Key takeaways
- **Guardrails go compliance** — enterprises are being asked to ship agent guardrails. [Five Eyes guidance](https://example.com/five-eyes)
- **Mid-tier is the battleground** — model launches keep accelerating, with mid-tier the new battleground. [Mistral Medium](https://mistral.ai)
- **Joint regulation arrives** — regulation is now arriving from joint multi-country bodies.

## Top story
- **Five Eyes guidance on agentic AI** — Joint guidance warns over-privileged agents are already inside critical infrastructure. **So what:** least-privilege architecture is moving from best practice to compliance. [Five Eyes](https://example.com/five-eyes) {tags: Regulation, Agents}

## Models & capability releases
- **Mistral Medium 3.5 lands** — New mid-tier model with remote-agent support. **So what:** raises pricing pressure on the Sonnet/Haiku tier. [Mistral](https://mistral.ai) {tags: Models}
"""


# ---------------------------------------------------------------------------
# Section wrapper + heading
# ---------------------------------------------------------------------------

def test_takeaways_section_uses_v2_block_with_anchor():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # V2 section uses <section id="takeaways"> so the topnav
    # "Takeaways" link (href="#takeaways") jumps here.
    assert '<section id="takeaways">' in out


# ---------------------------------------------------------------------------
# Takes grid + per-card markup
# ---------------------------------------------------------------------------

def test_takeaways_grid_renders_three_take_cards():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    grid_m = re.search(r'<div class="takes">(.*?)</section>', out, re.DOTALL)
    assert grid_m, "missing .takes grid"
    cards = re.findall(r'<div class="take">(.*?)(?=<div class="take">|$)', grid_m.group(1), re.DOTALL)
    assert len(cards) == 3


def test_takeaways_cards_have_body_with_text():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    bodies = re.findall(r'<p class="take-body">(.*?)</p>', out, re.DOTALL)
    assert len(bodies) == 3
    assert "enterprises are being asked" in bodies[0]
    assert "model launches keep accelerating" in bodies[1]
    assert "regulation is now arriving" in bodies[2]


# ---------------------------------------------------------------------------
# Headline + supporting line (a takeaway leads with a short bold hook headline,
# then one supporting sentence underneath — keeps the 3-col grid scannable).
# ---------------------------------------------------------------------------

def test_takeaway_renders_headline_in_take_head():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    heads = re.findall(r'<h3 class="take-head">(.*?)</h3>', out, re.DOTALL)
    assert len(heads) == 3
    assert "Guardrails go compliance" in heads[0]
    assert "Mid-tier is the battleground" in heads[1]
    assert "Joint regulation arrives" in heads[2]
    # The headline must NOT be duplicated into the supporting body.
    bodies = re.findall(r'<p class="take-body">(.*?)</p>', out, re.DOTALL)
    assert "Guardrails go compliance" not in bodies[0]
    assert "enterprises are being asked" in bodies[0]


def test_takeaway_without_headline_falls_back_to_body_only():
    """A bullet with no bold lead must degrade to today's body-only card (no
    empty .take-head). This is the fallback the bare-bullet fixtures in
    test_design.py / test_tags_and_chips.py / test_filter_rail_v2.py rely on."""
    md = (
        "## Key takeaways\n"
        "- a plain takeaway with no bold lead\n"
        "- another plain takeaway\n"
    )
    out = cf.wrap_synthesis_html(md, page_date=date(2026, 5, 26))
    assert 'class="take-head"' not in out
    bodies = re.findall(r'<p class="take-body">(.*?)</p>', out, re.DOTALL)
    assert "a plain takeaway with no bold lead" in bodies[0]
    assert "another plain takeaway" in bodies[1]


# ---------------------------------------------------------------------------
# Jump links — V2 spec wants real <a> anchors with the article URL
# ---------------------------------------------------------------------------

def test_takeaway_links_render_as_take_link_anchors():
    out = cf.wrap_synthesis_html(FIXTURE_MD, page_date=date(2026, 5, 26))
    # Per V2: <a class="take-link" href="..." data-item-url="...">label</a>
    assert re.search(
        r'<a class="take-link"[^>]*href="https://example\.com/five-eyes"[^>]*>',
        out,
    )
    assert re.search(
        r'<a class="take-link"[^>]*href="https://mistral\.ai"[^>]*>',
        out,
    )


# ---------------------------------------------------------------------------
# Old collapsible markup is fully gone
# ---------------------------------------------------------------------------

