"""Archive list page must share the homepage's look: same styles, fonts and header."""
from __future__ import annotations

from datetime import datetime

import content_finder as cf
import render_index as ri


def _sample_entries():
    return [
        (datetime(2026, 5, 7), "2026-05-07.html"),
        (datetime(2026, 5, 6), "2026-05-06.html"),
    ]


# ---------------------------------------------------------------------------
# Shared design tokens — single source of truth
# ---------------------------------------------------------------------------

def test_archive_reuses_homepage_css_tokens():
    """The archive must embed the same HTML_CSS as the homepage so tokens
    cannot drift between the two pages."""
    out = ri.render_archive_html(_sample_entries())
    # The cheapest guarantee: the homepage CSS string itself is present.
    assert cf.HTML_CSS in out


def test_archive_loads_v2_fonts():
    out = ri.render_archive_html(_sample_entries())
    assert "fonts.googleapis.com" in out
    assert "Hanken+Grotesk" in out
    assert "Newsreader" in out


# ---------------------------------------------------------------------------
# Page shell parity — V2 topbar + masthead
# ---------------------------------------------------------------------------

def test_archive_uses_v2_topbar():
    out = ri.render_archive_html(_sample_entries())
    assert 'class="topbar"' in out
    assert "Content Finder" in out


def test_archive_topbar_links_back_to_latest():
    out = ri.render_archive_html(_sample_entries())
    assert 'href="index.html"' in out


def test_archive_title_is_archive_specific():
    out = ri.render_archive_html(_sample_entries())
    # V2 spec: "Archive · Content Finder"
    assert "<title>Archive · Content Finder</title>" in out


# ---------------------------------------------------------------------------
# Content rendering — must keep working through the redesign
# ---------------------------------------------------------------------------

def test_archive_lists_entries_with_date_and_day():
    out = ri.render_archive_html(_sample_entries())
    # Date strings (formatted) and weekdays both render.
    assert "07 May 2026" in out
    assert "Thursday" in out
    assert "06 May 2026" in out
    assert "Wednesday" in out
    # Each entry links into the dated archive file.
    assert 'href="archive/2026-05-07.html"' in out
    assert 'href="archive/2026-05-06.html"' in out


def test_archive_handles_empty_archive():
    out = ri.render_archive_html([])
    assert "No archived digests yet." in out or "0 archived" in out
    # V2 shell still wraps the masthead even with no entries.
    assert '<section class="masthead">' in out
    assert cf.HTML_CSS in out


def test_archive_escapes_filenames():
    out = ri.render_archive_html(
        [(datetime(2026, 5, 7), '2026-05-07"<bad>.html')]
    )
    assert '"<bad>' not in out  # raw injection must be escaped
    assert "&quot;&lt;bad&gt;" in out or "&#34;&lt;bad&gt;" in out
