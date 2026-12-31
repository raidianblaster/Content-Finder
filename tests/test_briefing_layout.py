"""Executive briefing layout (stage 1 of the redesign).

Design reference: mockups/briefing.html. One lead story, then a compact list
that opens in place, filtered by quiet category tabs. Light and dark follow
the reader's device. Homepage and archive list share one shell.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

import content_finder as cf
import render_index as ri

DAY = date(2026, 12, 24)

MD = """## Key takeaways
- **Control lags scale** — agent fleets outgrow their guardrails. [METR](https://example.com/lead)

## Top story
- **Agent fleet outgrows its controls** — An assessment found gaps. **So what:** audit before adding seats. [METR](https://example.com/lead) {tags: Agents, Regulation}

## Models & capability releases
- **Model A ships** — It is `fast` & cheap. **So what:** prices fall. [Vendor](https://example.com/a) {tags: Models}
- **Model B ships** — It is slow. **So what:** wait. [Lab](https://example.com/b) {tags: Models, Enterprise}

## Agentic engineering & tooling
- **Harness C lands** — A new harness. **So what:** try it. [Blog](https://example.com/c) {tags: Agents}
"""


def _page(md: str = MD) -> str:
    return cf.wrap_synthesis_html(md, page_date=DAY)


def _lead(out: str) -> str:
    found = re.findall(r'<article class="lead".*?</article>', out, re.DOTALL)
    assert len(found) == 1, f"expected exactly one lead, got {len(found)}"
    return found[0]


def _stories(out: str) -> list[str]:
    return re.findall(r'<article class="story".*?</article>', out, re.DOTALL)


def _items(n: int) -> list[cf.Item]:
    items = [
        cf.Item(title=f"Story {i}", url=f"https://example.com/{i}", source=f"Src{i}",
                published=datetime(2026, 12, 24, tzinfo=timezone.utc), summary="Short.")
        for i in range(n)
    ]
    for i, it in enumerate(items):
        it.score = 9.4 - i
    return items


# --- lead story ------------------------------------------------------------- #

def test_top_story_becomes_the_lead_and_the_only_h1():
    out = _page()
    lead = _lead(out)
    assert "Agent fleet outgrows its controls</h1>" in lead
    assert "audit before adding seats" in lead
    assert 'href="https://example.com/lead"' in lead
    assert out.count("<h1") == 1


def test_lead_is_not_repeated_in_the_list():
    out = _page()
    assert len(_stories(out)) == 3
    assert not any("Agent fleet outgrows" in s for s in _stories(out))
    assert ">Top Story</h2>" not in out


def test_first_story_leads_when_there_is_no_top_story_section():
    out = _page(MD.replace("## Top story", "## Enterprise, regulation & governance"))
    assert "Agent fleet outgrows its controls" in _lead(out)


def test_lead_skips_a_bullet_that_has_nothing_to_read():
    md = "## Top story\n- **Bare headline**\n\n## Models\n- **Real** — Body. [V](https://example.com/v)\n"
    assert "Real</h1>" in _lead(_page(md))


def test_unusable_bullets_do_not_count_as_stories():
    """A page of bare headlines renders nothing, so it must trigger the fallback."""
    _, count = cf._wrap_synthesis_counted("## Top story\n- **Bare headline**\n", page_date=DAY)
    assert count == 0


# --- compact list ----------------------------------------------------------- #

def test_stories_open_with_native_details():
    for story in _stories(_page()):
        assert re.search(r'<details>\s*<summary class="story-head">', story)
        assert "<h3" in story.split("</summary>")[0]
        assert "Why it matters" in story.split("</summary>")[1]


def test_source_shows_while_a_story_is_closed():
    assert '<span class="src">Vendor</span>' in _stories(_page())[0].split("</summary>")[0]


def test_read_button_names_the_source():
    assert "Read at Vendor</a>" in _stories(_page())[0]


def test_inline_code_does_not_show_raw_tags():
    story = _stories(_page())[0]
    assert "code&gt;" not in story
    assert "It is fast &amp; cheap" in story


# --- category filters ------------------------------------------------------- #

def _tabs(out: str) -> dict[str, str]:
    return dict(re.findall(
        r'<button[^>]*data-tag="([^"]+)"[^>]*>[^<]*<span class="n">(\d+)</span>', out))


def test_filter_counts_cover_the_list_below_the_lead():
    assert _tabs(_page()) == {"all": "3", "Models": "2", "Agents": "1", "Enterprise": "1"}


def test_filters_sit_between_the_lead_and_the_list():
    out = _page()
    assert out.index('class="lead"') < out.index('class="cats"') < out.index('class="article-list"')


def test_filters_only_touch_the_list_and_hide_empty_sections():
    js = cf.INTERACTIONS_JS
    assert ".story[data-tags]" in js
    assert ".story:not([hidden])" in js


def test_no_filters_without_tags():
    assert 'class="cats"' not in cf.render_html(_items(3), top_n=3, page_date=DAY)


# --- takeaways -------------------------------------------------------------- #

def test_takeaways_follow_the_stories():
    out = _page()
    assert out.index('class="article-list"') < out.index('id="takeaways"')


def test_takeaway_link_can_reach_the_lead():
    assert ".lead .read" in cf.INTERACTIONS_JS


# --- ranked list (days without Claude) -------------------------------------- #

def test_ranked_page_leads_with_the_top_item_and_lists_the_rest():
    out = cf.render_html(_items(3), top_n=3, page_date=DAY)
    assert "Story 0</h1>" in _lead(out)
    assert len(_stories(out)) == 2
    assert "Why it matters" not in out


def test_empty_page_still_has_a_heading():
    out = cf.render_html([], top_n=5, page_date=DAY)
    assert out.count("<h1") == 1
    assert 'class="story"' not in out


# --- shell and look --------------------------------------------------------- #

def test_date_and_story_count_above_the_lead():
    line = re.search(r'<p class="dateline">(.*?)</p>', _page()).group(1)
    assert "Thursday 24 December 2026" in line
    assert "4 stories" in line


def test_theme_follows_the_device_with_a_cobalt_accent():
    css = cf.HTML_CSS
    assert "color-scheme: light dark" in css
    assert re.search(r"--accent:\s*light-dark\(#1d2bd8,\s*#99a3ff\)", css)
    for out in (_page(), ri.render_archive_html([])):
        assert "data-theme" not in out
        assert out.count('name="theme-color"') == 2


def test_old_look_is_gone():
    for page in (_page(), ri.render_archive_html([])):
        for old in ("#e8b14f", "JetBrains", "pulse", "sec-ghost", "brand-mark", "feTurbulence"):
            assert old not in page, old


def test_homepage_and_archive_share_the_same_head():
    fonts = re.search(r'<link rel="stylesheet"[^>]+>', _page()).group(0)
    archive = ri.render_archive_html([])
    assert fonts in archive
    assert cf.HTML_CSS in archive


def test_every_css_variable_is_defined():
    css = cf.HTML_CSS + ri.ARCHIVE_LIST_CSS
    used = set(re.findall(r"var\((--[\w-]+)", css))
    assert used <= set(re.findall(r"(--[\w-]+)\s*:", css))


# --- reading polish --------------------------------------------------------- #

def test_sentences_keep_their_full_stop():
    out = _page()
    assert "An assessment found gaps.</p>" in out
    assert "audit before adding seats.</p>" in out
    assert "agent fleets outgrow their guardrails.</p>" in out


def test_a_question_does_not_gain_a_full_stop():
    out = _page(MD.replace("An assessment found gaps.", "Who is in control?"))
    assert "Who is in control?</p>" in out


def test_long_lead_headlines_use_a_smaller_size():
    items = _items(1)
    assert "<h1>" in cf.render_html(items, top_n=1, page_date=DAY)
    items[0].title = "How many agents can a language model route over in production? " * 2
    assert '<h1 class="long">' in cf.render_html(items, top_n=1, page_date=DAY)
    assert "h1.long" in cf.HTML_CSS


def test_ranked_dateline_shows_sources_read_time_and_issue():
    out = cf.render_html(_items(3), top_n=3, page_date=DAY, issue_number=142)
    line = re.search(r'<p class="dateline">(.*?)</p>', out).group(1)
    assert "3 stories · 3 sources · 1 min read · Issue 142" in line


def test_feed_text_with_angle_brackets_survives_and_stays_inert():
    items = _items(2)
    items[0].title = items[1].title = "Why List<T> beats <script>alert(1)</script>"
    out = cf.render_html(items, top_n=2, page_date=DAY)
    assert out.count("List&lt;T&gt; beats &lt;script&gt;alert(1)&lt;/script&gt;") == 2


def test_section_blocks_carry_their_display_name():
    names = re.findall(r'<section class="block"><h2 class="sec-title">([^<]+)</h2>', _page())
    assert names == ["Models &amp; Capabilities", "Agentic Engineering"]
