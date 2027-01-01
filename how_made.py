#!/usr/bin/env python3
"""The parts of the page that show how the day's briefing was made.

The dot field, credits, score bars and "How this briefing was made" band are
built from the day's filter log (docs/logs/<date>.json), so every number is
one the run recorded. ``content_finder`` places them on the page.

The Haiku audit runs after the page is built. The page therefore carries two
hidden markers, and ``python how_made.py <date>`` fills them in once
docs/review/<date>.judge.json exists. With no audit, the page claims none.
"""
from __future__ import annotations

import html
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import NamedTuple

# Results of the blind search test (bakeoff.py): kept, judged. One reader,
# eight questions, service names hidden. Update when the trial moves on.
SEARCH_TRIAL = [("Perplexity", 13, 24), ("Hacker News (current)", 10, 19), ("Exa", 10, 24)]

SCORE_PARTS = [
    ("Topic match", "keyword"),
    ("Freshness", "recency_term"),
    ("Source trust", "src_bonus"),
    ("HN votes", "hn_bonus"),
]


class Step(NamedTuple):
    count: int
    label: str
    note: str


def model_name(model_id: str) -> str:
    """claude-haiku-4-5-20251001 -> Claude Haiku 4.5"""
    m = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?", model_id)
    if not m:
        return model_id
    family, major, minor = m.groups()
    return f"Claude {family.title()} {major}" + (f".{minor}" if minor else "")


def ordinal(n: int) -> str:
    suffix = "th" if n % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


# --------------------------------------------------------------------------- #
# Dot field and credits
# --------------------------------------------------------------------------- #

def _brought_back(log: dict, seen_window: int) -> int:
    """Stories seen within the window that a quiet day needed to fill the page."""
    today = date.fromisoformat(log["date"])
    seen = [e["first_seen"] for e in log["final"] + log["dropped_source_cap"] if e.get("first_seen")]
    return sum(0 < (today - date.fromisoformat(d)).days <= seen_window for d in seen)


def funnel(log: dict, published: int, *, by_claude: bool = True, seen_window: int = 5) -> list[Step]:
    """The five stages, each with how many articles were left and why."""
    p = log["pipeline"]
    found, topic = p["fetched"], p["after_keyword_filter"]
    new, balanced = p["after_ttl_filter"], p["after_source_cap"]

    def note(removed: int, text: str, otherwise: str) -> str:
        return f"{removed} {text}" if removed > 0 else otherwise

    new_note = note(topic - new, "were duplicates or had already been covered.",
                    "No duplicates, and nothing covered before.")
    back = _brought_back(log, seen_window)
    if back:
        new_note += f" {back} seen earlier {'was' if back == 1 else 'were'} brought back to fill a quiet day."
    return [
        Step(found, "found", "Everything the feeds and searches returned."),
        Step(topic, "on topic", note(found - topic, "matched none of the topics we follow.",
                                     "Everything matched a topic we follow.")),
        Step(new, "new", new_note),
        Step(balanced, "balanced", note(
            new - balanced, "were set aside so that no single source could crowd out the rest.",
            "Nothing had to be set aside.")),
        Step(published, "published",
             f"Claude read the last {balanced} and used {published}." if by_claude
             else "The highest scores, in order."),
    ]


def _sources(log: dict) -> tuple[int, int, int]:
    """(feeds, Hacker News searches, how many of both answered)"""
    status = log["fetch_status"]
    feeds = sum(s["kind"] == "rss" for s in status)
    return feeds, len(status) - feeds, sum(bool(s["ok"]) for s in status)


def field_html(log: dict, published: int, *, model: str = "", seen_window: int = 5) -> str:
    """The dot field with its five steps, and the credits below it."""
    steps = funnel(log, published, by_claude=bool(model), seen_window=seen_window)
    counts = [s.count for s in steps]
    # Dots grouped by the last step they survived.
    groups = [max(0, a - b) for a, b in zip(counts, [*counts[1:], 0])]
    last = len(steps) - 1
    buttons = "".join(
        f'<button type="button" data-note="{html.escape(s.note)}" '
        f'aria-pressed="{"true" if i == last else "false"}">'
        f'<strong>{s.count}</strong>{s.label}</button>'
        for i, s in enumerate(steps)
    )
    feeds, searches, _ = _sources(log)
    if model:
        credit = ("Written by", f'{html.escape(model_name(model))}<!--audit-credit {log["date"]}-->')
    else:
        credit = ("Ordered by", "Score alone, without Claude")
    kit = [
        ("Found by", f"{feeds} feeds, {searches} Hacker News searches"),
        credit,
        ("In trial", 'Perplexity Search. <a href="#how">See how it works</a>'),
    ]
    rows = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in kit)
    return (
        '<figure class="made">'
        f'<svg id="field" role="img" data-groups="{",".join(map(str, groups))}" '
        f'aria-label="{counts[0]} dots, one for each article found, with the '
        f'{published} published highlighted"></svg>'
        f'<div class="steps">{buttons}</div>'
        f'<figcaption aria-live="polite">{html.escape(steps[-1].note)}</figcaption>'
        f'<dl class="kit">{rows}</dl></figure>'
    )


# --------------------------------------------------------------------------- #
# Score bars
# --------------------------------------------------------------------------- #

def _parts(entry: dict) -> list[float]:
    return [float(entry["score_components"][key]) for _, key in SCORE_PARTS]


def score_scale(log: dict) -> float:
    """The day's largest single part, so bars compare across the page."""
    return max((v for e in log["final"] if e.get("score_components") for v in _parts(e)), default=0)


def score_html(entry: dict | None, scale: float) -> str:
    if not entry or not entry.get("score_components") or scale <= 0:
        return ""
    rows = "".join(
        f'<div><dt>{label}</dt><dd><span class="bar"><i style="width:{max(0, v) / scale * 100:.0f}%">'
        f'</i></span>{v:.1f}</dd></div>'
        for (label, _), v in zip(SCORE_PARTS, _parts(entry))
    )
    total = entry["score_components"]["total"]
    return (
        f'<div class="score"><dl>{rows}'
        f'<div class="total"><dt>Total</dt><dd>{total:.1f}</dd></div></dl></div>'
    )


def lead_reason_html(entry: dict | None, log: dict) -> str:
    """Why the lead leads: its rank by score, and whether Claude overruled it."""
    bars = score_html(entry, score_scale(log))
    if not bars:
        return ""
    of = len(log["final"])
    rank = 1 + sum(e["score"] > entry["score"] for e in log["final"])
    text = (f"It scored highest of the {of} articles that reached the last step." if rank == 1
            else f"It ranked {ordinal(rank)} of {of} on score. Claude moved it to the top.")
    return (f'<details class="why-lead"><summary>Why this story leads</summary>'
            f'<p>{text}</p>{bars}</details>')


# --------------------------------------------------------------------------- #
# "How this briefing was made"
# --------------------------------------------------------------------------- #

def _step(title: str, text: str, kind: str = "") -> str:
    attr = f' class="{kind}"' if kind else ""
    return f"<li{attr}><h3>{title}</h3><p>{text}</p></li>"


def method_html(log: dict, published: int, *, model: str = "") -> str:
    """The strip (how the system fits together) and the search trial below it."""
    feeds, searches, ok = _sources(log)
    total = feeds + searches
    missing = "" if ok == total else f" {ok} of {total} sources answered."
    found, balanced = log["pipeline"]["fetched"], log["pipeline"]["after_source_cap"]
    flow = [
        _step("Sources", f"{found} articles from {feeds} feeds and {searches} searches.{missing}"),
        _step("Filter", f"Scored and narrowed from {found} to {balanced}."),
        _step(html.escape(model_name(model)),
              f"Read {balanced}, used {published}, chose the lead and wrote the briefing.", "ai")
        if model else
        _step("Score order", "Claude did not write this page. The highest score leads."),
        _step("This page", "Rebuilt once a day. No server behind it."),
    ]
    race = "".join(
        f'<div><dt>{name}</dt><dd><span class="bar"><i style="width:{kept / judged * 100:.0f}%"></i>'
        f'</span>{kept} of {judged} kept</dd></div>'
        for name, kept, judged in SEARCH_TRIAL
    )
    return (
        '<section class="how" id="how"><div class="wrap">'
        '<h2 class="sec-title">How this briefing was made</h2>'
        f'<ol class="flow">{"".join(flow)}<!--audit-step {log["date"]}-->'
        f'{_step("Perplexity Search", "In trial, not connected yet.", "idea")}</ol>'
        '<p class="flow-note">Articles are scored on topic, freshness, source trust and '
        'reader votes, with a limit per source so that none takes over.</p>'
        '<div class="trial"><div><h3>In trial: Perplexity Search</h3>'
        '<p>Meaning-based search, to find what the feeds miss. It was not used in this '
        'briefing. In a blind test, with the service names hidden, it returned the most '
        'articles worth keeping, by a narrow margin.</p></div>'
        f'<dl class="race">{race}</dl></div></div></section>'
    )


def add_audit(day: str, root: Path | str = ".") -> bool:
    """Credit the audit on the day's page and its archive copy, once it exists."""
    docs = Path(root) / "docs"
    report = docs / "review" / f"{day}.judge.json"
    if not report.exists():
        return False
    judge = json.loads(report.read_text())
    if not judge.get("model"):
        return False
    name = html.escape(model_name(judge["model"]))
    questioned = len(judge["suspect_drops"]) + len(judge["suspect_keeps"])
    fills = {
        f"<!--audit-credit {day}-->": f", audited by {name}",
        f"<!--audit-step {day}-->": _step(
            name, f"Checked a sample of the filter's decisions and questioned {questioned or 'none'}.", "ai"),
    }
    for page in (docs / "index.html", docs / "archive" / f"{day}.html"):
        if not page.exists():
            continue
        text = page.read_text()
        for marker, fill in fills.items():
            text = text.replace(marker, fill)
        page.write_text(text)
    return True


# --------------------------------------------------------------------------- #
# Styles and script
# --------------------------------------------------------------------------- #

CSS = """
:root { --dot: light-dark(#c5c8dc, #3a3d50); }
.lead[data-field] { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: clamp(32px, 5vw, 76px); }
.lead[data-field] .lead-body { grid-template-columns: minmax(0, 1fr); }

.made { margin: 0; }
#field { display: block; width: 100%; height: auto; }
#field circle { fill: var(--accent); transition: fill .35s, opacity .35s; }
#field .out { fill: var(--dot); opacity: .6; }
.steps { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); margin-top: 18px; border-top: 1px solid var(--line); }
.steps button {
  min-height: 64px; margin-top: -1px; padding: 10px 4px 8px 0; text-align: left;
  border: 0; border-top: 2px solid transparent; background: none;
  color: var(--soft); font-size: 14px; line-height: 1.25;
}
.steps strong { display: block; font: 500 25px/1.1 var(--font-display); color: var(--ink); }
.steps [aria-pressed="true"] { border-top-color: var(--accent); color: var(--ink); }
.steps [aria-pressed="true"] strong { color: var(--accent); }
figcaption { min-height: 3.1em; margin-top: 8px; color: var(--soft); font-size: 15px; }
dl, dd { margin: 0; }
.kit { margin-top: 14px; border-top: 1px solid var(--line); font-size: 15px; }
.kit div { display: grid; grid-template-columns: 96px minmax(0, 1fr); gap: 12px; padding: 9px 0; border-bottom: 1px solid var(--line); }
.kit dt { color: var(--soft); }

.bar { height: 6px; border-radius: 3px; background: var(--line); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--accent); }
.story-body { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 20px 40px; }
.story-body > :first-child { flex: 1 1 320px; }
.score { flex: 0 1 360px; font-size: 14px; }
.score dl > div { display: grid; grid-template-columns: 100px minmax(0, 1fr); gap: 10px; margin-top: 5px; }
.score dt { color: var(--soft); }
.score dd { display: grid; grid-template-columns: minmax(0, 1fr) 34px; gap: 10px; align-items: center; text-align: right; }
.score .total { font-weight: 500; }
.score .total dt { color: var(--ink); }
.score .total dd { grid-template-columns: 1fr; }
.why-lead { margin-top: 18px; max-width: 430px; font-size: 15px; }
.why-lead summary { display: inline-block; padding: 10px 0; color: var(--soft); text-decoration: underline; text-underline-offset: 3px; cursor: pointer; }
.why-lead summary::-webkit-details-marker { display: none; }

.how { padding: clamp(36px, 5vw, 72px) max(5vw, 20px); margin-inline: calc(-1 * max(5vw, 20px)); }
.how .sec-title { font-size: clamp(28px, 3.2vw, 40px); line-height: 1.08; }
.how h3 { font-size: 22px; line-height: 1.2; margin-bottom: 6px; }
.flow { list-style: none; margin: 32px 0 0; padding: 0; display: grid; grid-auto-columns: minmax(0, 1fr); gap: 34px; font-size: 15px; line-height: 1.4; }
.flow li { position: relative; grid-row: 1; padding: 14px; border: 1px solid var(--ink); border-radius: 4px; }
.flow h3 { font-size: 19px; }
.flow p { color: var(--soft); }
.flow .ai { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.flow .ai h3 { color: var(--accent); }
.flow .idea { grid-area: 2 / 2; border-style: dashed; border-color: var(--soft); }
/* Arrows sit in the gap: a line, then its head. */
.flow li + li::before { content: ""; position: absolute; right: calc(100% + 5px); top: 50%; width: 26px; border-top: 1px solid var(--ink); }
.flow li + li::after { content: ""; position: absolute; right: calc(100% + 5px); top: 50%; width: 7px; height: 7px; border: solid var(--ink); border-width: 1px 1px 0 0; transform: translateY(-3px) rotate(45deg); }
.flow li.idea::before { right: 50%; top: auto; bottom: calc(100% + 5px); width: 0; height: 26px; border: 0; border-left: 1px dashed var(--soft); }
.flow li.idea::after { right: calc(50% - 3px); top: auto; bottom: calc(100% + 23px); border-color: var(--soft); transform: rotate(-45deg); }
.flow-note { margin-top: 20px; max-width: 68ch; color: var(--soft); font-size: 15px; }
.trial { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr); gap: 24px 48px; margin-top: 36px; padding-top: 24px; border-top: 1px solid var(--line); font-size: 16px; }
.race > div { display: grid; grid-template-columns: 150px minmax(0, 1fr); gap: 12px; margin-top: 8px; font-size: 15px; }
.race dd { display: grid; grid-template-columns: minmax(0, 1fr) 98px; gap: 12px; align-items: center; }
.race .bar { height: 12px; border-radius: 0; }

@media (max-width: 820px) {
  .lead[data-field], .trial { grid-template-columns: minmax(0, 1fr); }
  .flow li, .flow .idea { grid-area: auto; }
  .flow li + li::before { right: 50%; top: auto; bottom: calc(100% + 5px); width: 0; height: 24px; border: 0; border-left: 1px solid var(--ink); }
  .flow li + li::after { right: calc(50% - 4px); top: auto; bottom: calc(100% + 5px); transform: rotate(135deg); }
  .flow li.idea::before, .flow li.idea::after { display: none; }
}
@media (max-width: 520px) {
  .steps strong { font-size: 21px; }
  .steps button { font-size: 13px; }
  .race > div { grid-template-columns: 92px minmax(0, 1fr); align-items: center; line-height: 1.3; }
}
@media (prefers-reduced-motion: reduce) { #field circle { transition: none; } }
"""

FIELD_JS = """
<script>
(function () {
  var svg = document.getElementById('field');
  var buttons = document.querySelectorAll('.steps button');
  var last = buttons.length - 1;
  // One dot per article, tagged with the last step it survived.
  var dots = [];
  svg.dataset.groups.split(',').forEach(function (n, step) {
    for (var i = 0; i < +n; i++) dots.push(step);
  });
  // Shuffle the same way on every visit, so a day keeps its own pattern.
  var seed = dots.length + 1;
  for (var i = dots.length - 1; i > 0; i--) {
    seed = seed * 16807 % 2147483647;
    var j = seed % (i + 1), swap = dots[i];
    dots[i] = dots[j]; dots[j] = swap;
  }
  // Busy days pack tighter. Quiet days keep the dot size and use less height.
  var cols = Math.max(22, Math.ceil(Math.sqrt(dots.length * 1.7)));
  svg.setAttribute('viewBox', '0 0 ' + cols * 10 + ' ' + Math.ceil(dots.length / cols) * 10);
  svg.innerHTML = dots.map(function (step, i) {
    return '<circle cx="' + (i % cols * 10 + 5) + '" cy="' + (Math.floor(i / cols) * 10 + 5) +
      '" r="' + (step === last ? 4.4 : 2.5) + '"/>';
  }).join('');
  var circles = svg.children;
  function show(step) {
    dots.forEach(function (d, i) { circles[i].setAttribute('class', d < step ? 'out' : ''); });
    buttons.forEach(function (b, i) { b.setAttribute('aria-pressed', i === step); });
    document.querySelector('figcaption').textContent = buttons[step].dataset.note;
  }
  buttons.forEach(function (b, i) { b.addEventListener('click', function () { show(i); }); });
  show(last);
})();
</script>
"""


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: how_made.py YYYY-MM-DD")
    print("audit added" if add_audit(sys.argv[1]) else "no audit to add")
