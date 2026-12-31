#!/usr/bin/env python3
"""Rebuild docs/archive.html from the dated digests in docs/archive/.

A heading, then one dated row per issue in a 760px column, newest first and
marked Latest. Styles, head, header and footer come from content_finder.
"""

from __future__ import annotations

import html
import re
import sys
from datetime import datetime, date
from pathlib import Path

from content_finder import render_footer, render_head, render_topbar


DOCS = Path(__file__).parent / "docs"
ARCHIVE_DIR = DOCS / "archive"


ARCHIVE_LIST_CSS = """
.wrap { max-width: 760px; }
.masthead { padding-bottom: 28px; }
.masthead p { margin-top: 14px; color: var(--soft); }
.arch-list { border-top: 1px solid var(--ink); margin-bottom: 48px; }
.arch-row {
  display: flex; justify-content: space-between; align-items: baseline; gap: 16px;
  padding: 14px 0; border-bottom: 1px solid var(--line); text-decoration: none;
}
.arch-date { font: 500 21px/1.3 var(--font-display); }
.arch-row:hover .arch-date { color: var(--accent); }
.arch-day { color: var(--soft); font-size: 15px; }
.today-pill { margin-left: 10px; color: var(--accent); font: 500 15px "Hanken Grotesk", sans-serif; }
.arch-empty { padding: 28px 0; color: var(--soft); }
"""


def _render_arch_row(d: datetime, name: str, *, is_today: bool) -> str:
    """Build a single <a class="arch-row"> for the archive list."""
    cls = "arch-row is-today" if is_today else "arch-row"
    pill = '<span class="today-pill">Latest</span>' if is_today else ""
    return (
        f'<a class="{cls}" href="archive/{html.escape(name, quote=True)}">'
        f'<span class="arch-date">{d.strftime("%d %b %Y")}{(" " + pill) if pill else ""}</span>'
        f'<span class="arch-day">{d.strftime("%A")}</span>'
        f'</a>'
    )


def render_archive_html(
    entries: list[tuple[datetime, str]],
    *,
    today: date | None = None,
) -> str:
    """Render the archive index as a single HTML string.

    Pure function: takes the list of (date, filename) entries already sorted
    in display order (newest first) and returns the full document.
    """
    # Archive UX: the newest digest in the list should be marked
    # "Latest" regardless of the machine clock that generated the page.
    #
    # Why: GitHub Pages hosts static HTML; the label means the newest
    # issue in this list, not one matching the reader's date.
    # We still accept an explicit `today=` override for callers/tests that
    # want calendar matching.
    today_value = today
    count = len(entries)

    parts: list[str] = [
        "<!doctype html>",
        '<html lang="en">',
        render_head("Archive · Content Finder", ARCHIVE_LIST_CSS),
        '<body class="archive">',
        render_topbar("archive"),
        '<main id="content"><div class="wrap">',
        '<section class="masthead">',
        '<h1>All past digests</h1>',
        f'<p>{count} issue{"s" if count != 1 else ""}, newest first.</p>',
        '</section>',
        '<div class="arch-list">',
    ]

    if not entries:
        parts.append(
            '<div class="arch-empty">No archived digests yet.</div>'
        )
    else:
        for i, (d, name) in enumerate(entries):
            is_today = (i == 0) if today_value is None else (d.date() == today_value)
            parts.append(_render_arch_row(d, name, is_today=is_today))

    parts.extend([
        '</div>',  # /.arch-list
        '</div></main>',
        render_footer(f'{count} issue{"s" if count != 1 else ""}'),
        "</body></html>",
    ])
    return "\n".join(parts)


def _collect_entries() -> list[tuple[datetime, str]]:
    files = sorted(ARCHIVE_DIR.glob("*.html"), reverse=True)
    entries: list[tuple[datetime, str]] = []
    for f in files:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", f.stem)
        if not m:
            continue
        try:
            d = datetime.strptime(m.group(1), "%Y-%m-%d")
        except ValueError:
            continue
        entries.append((d, f.name))
    return entries


def main() -> int:
    if not ARCHIVE_DIR.exists():
        print(f"[warn] {ARCHIVE_DIR} does not exist; nothing to index", file=sys.stderr)
        return 0

    entries = _collect_entries()
    out = DOCS / "archive.html"
    out.write_text(render_archive_html(entries))
    print(f"[info] wrote {out} ({len(entries)} entries)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
