"""Archive list page: a heading, then one dated row per issue, newest first."""
from __future__ import annotations

import re
from datetime import datetime, date

import render_index as ri


def _entries(n: int = 5):
    """Generate n entries newest-first ending on 26 May 2026."""
    out = []
    base = date(2026, 5, 26)
    for i in range(n):
        d = datetime(base.year, base.month, base.day - i)
        out.append((d, f"{d.strftime('%Y-%m-%d')}.html"))
    return out


# ---------------------------------------------------------------------------
# Topbar + nav (Archive active)
# ---------------------------------------------------------------------------

def test_archive_topbar_marks_archive_link_active():
    out = ri.render_archive_html(_entries(3))
    assert 'class="topbar"' in out
    # Both Today and Archive links present in the topnav
    assert ">Today</a>" in out
    # Archive link carries the active class
    assert re.search(r'<a [^>]*class="active"[^>]*>Archive</a>', out)


# ---------------------------------------------------------------------------
# Masthead — kicker + accented title + subtitle
# ---------------------------------------------------------------------------

def test_archive_heading_and_issue_count():
    out = ri.render_archive_html(_entries(3))
    assert "<h1>All past digests</h1>" in out
    assert "<p>3 issues, newest first.</p>" in out
    assert "<p>1 issue, newest first.</p>" in ri.render_archive_html(_entries(1))


# ---------------------------------------------------------------------------
# Flat list of dated rows
# ---------------------------------------------------------------------------

def test_archive_list_renders_one_row_per_entry():
    out = ri.render_archive_html(_entries(5))
    rows = re.findall(r'<a class="arch-row[^"]*"[^>]*href="archive/[^"]+\.html"', out)
    assert len(rows) == 5


def test_archive_row_shows_date_and_weekday():
    out = ri.render_archive_html(_entries(3))
    # First row = today (26 May 2026, Tuesday)
    assert "26 May 2026" in out
    assert "Tuesday" in out


def test_archive_row_links_to_dated_html_files():
    out = ri.render_archive_html(_entries(3))
    assert 'href="archive/2026-05-26.html"' in out
    assert 'href="archive/2026-05-25.html"' in out
    assert 'href="archive/2026-05-24.html"' in out


# ---------------------------------------------------------------------------
# Today highlight
# ---------------------------------------------------------------------------

def test_archive_first_row_has_today_modifier_and_pill():
    """First entry is the newest = today, gets .is-today + a Latest label."""
    out = ri.render_archive_html(_entries(3))
    # First row carries .is-today
    first_row = re.search(
        r'(<a class="arch-row[^"]*"[^>]*href="archive/2026-05-26\.html"[^>]*>.*?</a>)',
        out, re.DOTALL,
    )
    assert first_row, "first row not found"
    first = first_row.group(1)
    assert "is-today" in first
    assert '<span class="today-pill">Latest</span>' in first


def test_archive_non_today_rows_omit_today_pill():
    out = ri.render_archive_html(_entries(3))
    # The second row (25 May) must NOT carry the Today pill
    second_row_m = re.search(
        r'<a class="arch-row[^"]*"[^>]*href="archive/2026-05-25\.html"[^>]*>(.*?)</a>',
        out, re.DOTALL,
    )
    assert second_row_m
    assert "today-pill" not in second_row_m.group(1)
    assert "is-today" not in second_row_m.group(0)


# ---------------------------------------------------------------------------
# Today highlight — wall-clock independence + the explicit `today=` override
#
# These pin the contract that let the CI --deselect be removed. The default
# (today=None) path must never consult the machine clock, or this file goes
# back to passing only on the date its fixtures are pinned to.
# ---------------------------------------------------------------------------

def _row_for(out: str, name: str) -> str:
    """Return the full <a class="arch-row"> markup linking to `name`."""
    m = re.search(
        r'(<a class="arch-row[^"]*"[^>]*href="archive/' + re.escape(name) + r'"[^>]*>.*?</a>)',
        out, re.DOTALL,
    )
    assert m, f"row for {name} not found"
    return m.group(1)


def test_archive_today_highlight_ignores_wall_clock():
    """With today=None the newest row is 'Today' whatever the machine clock says.

    Dates deliberately far from any plausible run date: if the renderer ever
    reintroduces a datetime.now() comparison, row 0 stops being highlighted and
    this fails on every day of the year rather than passing on exactly one.
    """
    entries = [
        (datetime(2019, 3, 14), "2019-03-14.html"),
        (datetime(2019, 3, 13), "2019-03-13.html"),
    ]
    out = ri.render_archive_html(entries)
    assert "is-today" in _row_for(out, "2019-03-14.html")
    assert "is-today" not in _row_for(out, "2019-03-13.html")
    # Exactly one pill on the page.
    assert out.count('<span class="today-pill">Latest</span>') == 1


def test_archive_explicit_today_matches_by_calendar_date():
    """today=<date> highlights the row for that date, not merely the first row."""
    out = ri.render_archive_html(_entries(3), today=date(2026, 5, 25))
    assert "is-today" in _row_for(out, "2026-05-25.html")
    assert "is-today" not in _row_for(out, "2026-05-26.html")
    assert out.count('<span class="today-pill">Latest</span>') == 1


def test_archive_explicit_today_absent_from_entries_highlights_nothing():
    """A today= with no matching entry leaves every row unhighlighted."""
    out = ri.render_archive_html(_entries(3), today=date(2020, 1, 1))
    # Scope to the list: the page's <style> block legitimately mentions
    # .today-pill / .is-today as CSS selectors.
    arch_list = re.search(r'<div class="arch-list">(.*?)</div>', out, re.DOTALL)
    assert arch_list
    rows = arch_list.group(1)
    assert "today-pill" not in rows
    assert "is-today" not in rows


# ---------------------------------------------------------------------------
# Container width override — archive uses 760px, not the 920px page col
# ---------------------------------------------------------------------------

def test_archive_overrides_col_width_to_760():
    out = ri.render_archive_html(_entries(3))
    # The archive narrows --col so the list reads as a focused column.
    assert "760px" in out


# ---------------------------------------------------------------------------
# Empty + escaping
# ---------------------------------------------------------------------------

def test_archive_empty_state_still_renders_shell():
    out = ri.render_archive_html([])
    assert '<section class="masthead">' in out
    assert "No archived digests yet" in out or "0 archived" in out


def test_archive_escapes_dangerous_filenames():
    out = ri.render_archive_html(
        [(datetime(2026, 5, 7), '2026-05-07"<bad>.html')]
    )
    assert '"<bad>' not in out
    assert "&quot;&lt;bad&gt;" in out or "&#34;&lt;bad&gt;" in out
