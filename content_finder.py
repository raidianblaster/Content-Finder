#!/usr/bin/env python3
"""Content Finder — credible agentic-AI news digest for AI product managers.

Pulls from a curated set of RSS feeds plus Hacker News, scores items for
relevance to agentic engineering / LLM industry trends, and prints a digest
to stdout (optionally synthesised by Claude into a themed brief).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import httpx
import yaml

import how_made


HK_TZ = ZoneInfo("Asia/Hong_Kong")


def today_hkt(now: datetime | None = None) -> date:
    """Return today's calendar date in Hong Kong (HKT, UTC+8).

    Why: GitHub Actions runs in UTC, so a 23:00-UTC cron lands at 07:00 HKT
    the *next* day. Using `datetime.now()` for the page header puts the wrong
    date on every cron run; we anchor on HKT instead.
    """
    now = now or datetime.now(timezone.utc)
    return now.astimezone(HK_TZ).date()


# Fixed taxonomy used both in the LLM prompt and the category tabs.
TAG_TAXONOMY: list[str] = [
    "Models", "Agents", "Tooling", "Regulation", "Enterprise", "Research",
]
_TAG_LOOKUP = {t.lower(): t for t in TAG_TAXONOMY}


# --------------------------------------------------------------------------- #
# Source configuration — loaded from sources.yml
# --------------------------------------------------------------------------- #

@dataclass
class SourceConfig:
    rss_sources: list[tuple[str, str]]    # (name, url)
    hn_queries: list[str]
    keyword_weights: dict[int, list[str]]
    trusted_weights: dict[str, int]        # source_name → credibility bonus


def load_sources(path: "Path | None" = None) -> SourceConfig:
    """Load and validate sources.yml.  Raises FileNotFoundError or ValueError on bad input."""
    from pathlib import Path as _Path

    if path is None:
        path = _Path(__file__).resolve().parent / "sources.yml"

    path = _Path(path)
    if not path.exists():
        raise FileNotFoundError(f"sources.yml not found at {path}")

    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    # --- required top-level keys ---
    for key in ("rss_sources", "hn_queries", "keyword_weights"):
        if key not in raw:
            raise ValueError(f"sources.yml missing required key: '{key}'")

    # --- rss_sources ---
    rss_raw = raw["rss_sources"]
    if not isinstance(rss_raw, list) or len(rss_raw) == 0:
        raise ValueError("rss_sources must be a non-empty list")

    rss_sources: list[tuple[str, str]] = []
    trusted_weights: dict[str, int] = {}
    seen_names: set[str] = set()

    for i, entry in enumerate(rss_raw):
        if not isinstance(entry, dict):
            raise ValueError(f"rss_sources[{i}] must be a mapping, got {type(entry).__name__}")
        if "name" not in entry:
            raise ValueError(f"rss_sources[{i}] missing required field 'name'")
        if "url" not in entry:
            raise ValueError(f"rss_sources[{i}] missing required field 'url'")

        name = str(entry["name"]).strip()
        url = str(entry["url"]).strip()
        trust = int(entry.get("trust", 0))

        if not name:
            raise ValueError(f"rss_sources[{i}] 'name' must not be empty")
        if name in seen_names:
            raise ValueError(f"Duplicate source name in rss_sources: {name!r}")
        if not url.startswith("https://"):
            raise ValueError(
                f"rss_sources entry {name!r} url must start with https://, got {url!r}"
            )
        if not (0 <= trust <= 5):
            raise ValueError(
                f"rss_sources entry {name!r} trust={trust} is out of range 0-5"
            )

        seen_names.add(name)
        rss_sources.append((name, url))
        if trust > 0:
            trusted_weights[name] = trust

    # --- hn_queries ---
    hn_raw = raw["hn_queries"]
    if not isinstance(hn_raw, list) or len(hn_raw) == 0:
        raise ValueError("hn_queries must be a non-empty list")
    hn_queries: list[str] = []
    for i, q in enumerate(hn_raw):
        if not isinstance(q, str) or not q.strip():
            raise ValueError(f"hn_queries[{i}] must be a non-empty string, got {q!r}")
        hn_queries.append(q)

    # --- keyword_weights ---
    kw_raw = raw["keyword_weights"]
    if not isinstance(kw_raw, dict) or len(kw_raw) == 0:
        raise ValueError("keyword_weights must be a non-empty mapping")
    keyword_weights: dict[int, list[str]] = {}
    for k, terms in kw_raw.items():
        if not isinstance(k, int) or k <= 0:
            raise ValueError(
                f"keyword_weights key must be a positive integer, got {k!r}"
            )
        if not isinstance(terms, list):
            raise ValueError(f"keyword_weights[{k}] must be a list, got {type(terms).__name__}")
        keyword_weights[k] = [str(t) for t in terms]

    return SourceConfig(
        rss_sources=rss_sources,
        hn_queries=hn_queries,
        keyword_weights=keyword_weights,
        trusted_weights=trusted_weights,
    )


# Load once at import time so module-level constants stay backward-compatible.
_SOURCE_CFG: SourceConfig = load_sources()

RSS_SOURCES: list[tuple[str, str]] = _SOURCE_CFG.rss_sources
HN_QUERIES: list[str] = _SOURCE_CFG.hn_queries
KEYWORD_WEIGHTS: dict[int, list[str]] = _SOURCE_CFG.keyword_weights
_TRUSTED_WEIGHTS: dict[str, int] = _SOURCE_CFG.trusted_weights


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #

@dataclass
class Item:
    title: str
    url: str
    source: str
    published: datetime
    summary: str = ""
    score: float = 0.0
    extra: dict = field(default_factory=dict)
    first_seen: "date | None" = None

    @property
    def domain(self) -> str:
        try:
            return urlparse(self.url).netloc.replace("www.", "")
        except Exception:
            return ""

    @property
    def age_hours(self) -> float:
        return (datetime.now(timezone.utc) - self.published).total_seconds() / 3600


# --------------------------------------------------------------------------- #
# Derived fields for the dateline
# --------------------------------------------------------------------------- #

_ARCHIVE_FILE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.html$")


def count_archived_issues(archive_dir: "Path | str") -> int:
    p = Path(archive_dir)
    if not p.is_dir():
        return 0
    return sum(1 for entry in p.iterdir() if entry.is_file() and _ARCHIVE_FILE_RE.match(entry.name))


def relativize_archived_links(html_text: str) -> str:
    """Rewrite root-relative topbar links for a digest copied into docs/archive/.

    docs/index.html links to its siblings as ``index.html`` / ``archive.html``.
    The archived copy lives one directory deeper (docs/archive/<date>.html), so
    those same links must climb out with ``../`` or they 404 — which is exactly
    what happened to the CF brand and the "Today" nav link on every archive
    page. Idempotent: the ``../``-prefixed forms no longer match.
    """
    html_text = html_text.replace('href="index.html"', 'href="../index.html"')
    html_text = html_text.replace('href="archive.html"', 'href="../archive.html"')
    return html_text


def distinct_sources(items: "list[Item]") -> int:
    return len({it.source for it in items if it.source})


def estimated_read_minutes(items: "list[Item]") -> int:
    words = sum(len((it.title + " " + it.summary).split()) for it in items)
    # 250 wpm reading speed; never report below "1 min read"
    return max(1, round(words / 250))


@dataclass
class FilterLog:
    """Structured record of every filtering decision made during a single gather() run."""
    date: str
    prompt_version: str
    fetched: int = 0
    after_keyword: int = 0
    after_dedupe: int = 0
    after_ttl: int = 0
    after_source_cap: int = 0
    # Per-source fetch outcome: {source, kind, ok, items, error}. Lets a quiet
    # day be told apart from silently-broken feeds (2026-06-21).
    fetch_status: list = field(default_factory=list)
    dropped_keyword: list = field(default_factory=list)
    dropped_dedupe: list = field(default_factory=list)
    dropped_ttl: list = field(default_factory=list)
    dropped_source_cap: list = field(default_factory=list)
    final: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "prompt_version": self.prompt_version,
            "pipeline": {
                "fetched": self.fetched,
                "after_keyword_filter": self.after_keyword,
                "after_dedupe": self.after_dedupe,
                "after_ttl_filter": self.after_ttl,
                "after_source_cap": self.after_source_cap,
            },
            "fetch_status": self.fetch_status,
            "dropped_keyword": self.dropped_keyword,
            "dropped_dedupe": self.dropped_dedupe,
            "dropped_ttl": self.dropped_ttl,
            "dropped_source_cap": self.dropped_source_cap,
            "final": self.final,
        }


def _item_log_dict(it: "Item") -> dict:
    d = {
        "title": it.title,
        "summary": it.summary,                       # #9: the text the scorer saw
        "url": it.url,
        "source": it.source,
        "score": round(it.score, 2),
        "score_components": score_components(it),     # #9: per-term feature breakdown
        "age_days": round(it.age_hours / 24, 1),
    }
    if it.first_seen is not None:
        d["first_seen"] = it.first_seen.isoformat()
    return d


def write_filter_log(log: FilterLog, out_dir: Path) -> None:
    """Write log as JSON to <out_dir>/logs/YYYY-MM-DD.json.

    Also writes <out_dir>/logs/latest.json as a stable handoff for
    downstream consumers (e.g. the Hermes Discovery Queue skill) that
    fetch via raw.githubusercontent.com and don't want to guess today's
    filename.
    """
    log_dir = out_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(log.to_dict(), indent=2)
    (log_dir / f"{log.date}.json").write_text(payload)
    (log_dir / "latest.json").write_text(payload)


# --------------------------------------------------------------------------- #
# Fetchers
# --------------------------------------------------------------------------- #

def _to_utc(struct_time) -> datetime:
    if not struct_time:
        return datetime.now(timezone.utc) - timedelta(days=30)
    return datetime.fromtimestamp(time.mktime(struct_time), tz=timezone.utc)


def fetch_rss(source: str, url: str, since: datetime) -> list[Item]:
    items: list[Item] = []
    try:
        r = httpx.get(url, headers={"User-Agent": "ContentFinder/1.0"}, timeout=15)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
    except Exception as exc:
        print(f"[warn] {source}: {exc}", file=sys.stderr)
        return items

    if parsed.bozo and not parsed.entries:
        print(f"[warn] {source}: feed parse error ({parsed.bozo_exception})", file=sys.stderr)
        return items

    for entry in parsed.entries:
        published = _to_utc(
            getattr(entry, "published_parsed", None)
            or getattr(entry, "updated_parsed", None)
        )
        if published < since:
            continue
        title = getattr(entry, "title", "").strip()
        link = getattr(entry, "link", "").strip()
        if not title or not link:
            continue
        summary_html = getattr(entry, "summary", "") or ""
        summary = re.sub(r"<[^>]+>", " ", summary_html)
        summary = re.sub(r"\s+", " ", summary).strip()
        items.append(Item(
            title=title,
            url=link,
            source=source,
            published=published,
            summary=summary[:500],
        ))
    return items


def fetch_hn(query: str, since: datetime, min_points: int = 50) -> list[Item]:
    """Hacker News stories matching a query, recent and with traction."""
    url = "https://hn.algolia.com/api/v1/search"
    params = {
        "query": query,
        "tags": "story",
        "numericFilters": (
            f"created_at_i>{int(since.timestamp())},"
            f"points>={min_points}"
        ),
        "hitsPerPage": 20,
    }
    items: list[Item] = []
    try:
        r = httpx.get(url, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        print(f"[warn] HN '{query}': {exc}", file=sys.stderr)
        return items

    for hit in data.get("hits", []):
        link = hit.get("url") or f"https://news.ycombinator.com/item?id={hit['objectID']}"
        title = hit.get("title") or ""
        if not title:
            continue
        published = datetime.fromtimestamp(hit["created_at_i"], tz=timezone.utc)
        items.append(Item(
            title=title,
            url=link,
            source=f"Hacker News",
            published=published,
            summary=f"{hit.get('points', 0)} points · {hit.get('num_comments', 0)} comments · query: {query}",
            extra={"points": hit.get("points", 0), "comments": hit.get("num_comments", 0)},
        ))
    return items


# --------------------------------------------------------------------------- #
# Scoring + dedupe
# --------------------------------------------------------------------------- #

def keyword_score(text: str) -> int:
    text_l = text.lower()
    score = 0
    for weight, terms in KEYWORD_WEIGHTS.items():
        for t in terms:
            if t in text_l:
                score += weight
    return score


def score_components(item: Item) -> dict:
    """Per-term breakdown behind score_item, logged for #9 / the self-tuning
    scorer (roadmap M2.1).

    ``total`` is computed unrounded and is exactly ``score_item(item)``; the
    other fields are rounded for human-readable logs.
    """
    base = keyword_score(f"{item.title} {item.summary}")

    # Recency bonus: fresher = higher (0..1, linear decay over 7 days).
    recency = max(0.0, 7 - item.age_hours / 24) / 7

    # Source-credibility bonus (loaded from sources.yml).
    src_bonus = _TRUSTED_WEIGHTS.get(item.source, 0)

    # HN points contribute lightly (caps to avoid drowning the rest).
    hn_bonus = 0.0
    if item.source == "Hacker News":
        hn_bonus = min(item.extra.get("points", 0) / 100.0, 4.0)

    recency_term = 2 * recency
    return {
        "keyword": base,
        "recency": round(recency, 4),
        "recency_term": round(recency_term, 4),
        "src_bonus": src_bonus,
        "hn_bonus": round(hn_bonus, 4),
        "total": base + recency_term + src_bonus + hn_bonus,
    }


def score_item(item: Item) -> float:
    return score_components(item)["total"]


# --------------------------------------------------------------------------- #
# Cross-day dedup state (dedup-state.json)
# --------------------------------------------------------------------------- #

DEDUP_STATE_PATH = Path("dedup-state.json")
DEDUP_STATE_VERSION = 1
DEDUP_TTL_DAYS = 5
DEDUP_MAX_AGE_DAYS = 30
MIN_RENDERED_ITEMS = 10


def load_dedup_state(path: "Path | str") -> dict[str, str]:
    """Load the cross-day dedup state file.

    Returns a flat {canonical_url: ISO_first_seen_date} map. Missing,
    malformed, or unknown-version files return {} so the daily cron is
    never broken by state-file corruption.
    """
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[warn] dedup-state load failed ({exc}); proceeding with empty state",
              file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("version") != DEDUP_STATE_VERSION:
        return {}
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return {}
    return {str(k): str(v) for k, v in entries.items()}


def save_dedup_state(path: "Path | str", state: dict[str, str]) -> None:
    """Atomically write the dedup state to disk (write-temp + rename)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": DEDUP_STATE_VERSION, "entries": dict(state)}
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                              sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def update_seen_state(
    state: dict[str, str],
    items: list["Item"],
    *,
    today: date,
    max_age_days: int,
) -> dict[str, str]:
    """Return a new state map with today's items added and old entries pruned.

    Semantics:
    - Items not in state get today's date.
    - Items already in state keep their (earlier) first_seen date.
    - Entries older than max_age_days (inclusive boundary kept) are dropped.
    - Entries with corrupt date strings are dropped (defensive).
    """
    out: dict[str, str] = {}
    cutoff = today - timedelta(days=max_age_days)
    for url, raw in state.items():
        try:
            d = date.fromisoformat(raw)
        except ValueError:
            continue
        if d >= cutoff:
            out[url] = raw
    today_iso = today.isoformat()
    for it in items:
        canon = canonical_url(it.url)
        out.setdefault(canon, today_iso)
    return out


def topup_to_minimum(
    *,
    fresh: list["Item"],
    filtered_out: list["Item"],
    minimum: int,
) -> list["Item"]:
    """If `fresh` has fewer than `minimum` items, top up from `filtered_out`
    by score (highest first). Topped-up items retain their first_seen flag
    so the renderer can show the resurfacing badge. Source cap is applied
    later in the pipeline.
    """
    if len(fresh) >= minimum:
        return list(fresh)
    needed = minimum - len(fresh)
    topup = sorted(filtered_out, key=lambda x: x.score, reverse=True)[:needed]
    return list(fresh) + topup


def annotate_first_seen(items: list["Item"], state: dict[str, str]) -> None:
    """Set Item.first_seen on every item whose canonical URL is in state."""
    for it in items:
        canon = canonical_url(it.url)
        raw = state.get(canon)
        if not raw:
            continue
        try:
            it.first_seen = date.fromisoformat(raw)
        except ValueError:
            continue


def filter_unseen(
    items: list["Item"], *, today: date, ttl_days: int
) -> list["Item"]:
    """Drop items first seen within `ttl_days` of today (inclusive boundary).

    Items with no first_seen always pass through. ttl_days <= 0 disables
    filtering entirely (used by --dedup-ttl-days 0).
    """
    if ttl_days <= 0:
        return list(items)
    out: list[Item] = []
    for it in items:
        if it.first_seen is None:
            out.append(it)
            continue
        age_days = (today - it.first_seen).days
        if age_days > ttl_days:
            out.append(it)
    return out


def canonical_url(url: str) -> str:
    """Strip query string and trailing slash for cross-run URL comparison.

    The same canonicalization is used by within-run dedup() and by the
    cross-day dedup-state filter, so a URL with a tracker tomorrow still
    matches the bare URL stored today.
    """
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    host = parsed.netloc.replace("www.", "")

    query = ""
    if host == "news.ycombinator.com" and path == "/item":
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            if key == "id" and value:
                query = urlencode({"id": value})
                break

    return urlunparse((
        parsed.scheme,
        parsed.netloc,
        path,
        "",
        query,
        "",
    ))


def dedupe(items: list[Item]) -> list[Item]:
    """Drop near-duplicate titles / same URLs across sources."""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[Item] = []
    for it in sorted(items, key=lambda x: x.score, reverse=True):
        u = canonical_url(it.url)
        t_norm = re.sub(r"[^a-z0-9 ]+", "", it.title.lower()).strip()
        t_key = " ".join(t_norm.split()[:8])
        if u in seen_urls or (t_key and t_key in seen_titles):
            continue
        seen_urls.add(u)
        seen_titles.add(t_key)
        out.append(it)
    return out


def apply_source_cap(items: list[Item], max_per_source: int) -> list[Item]:
    """Keep at most `max_per_source` items per source, preferring higher scores.

    Why: a single hot day on arXiv or Simon Willison can otherwise crowd out
    the rest. Balancing per-source preserves diversity for the synthesis
    layer and the no-summarize ranked view alike.
    """
    if max_per_source <= 0:
        return items
    by_source: dict[str, int] = {}
    out: list[Item] = []
    for it in sorted(items, key=lambda x: x.score, reverse=True):
        cnt = by_source.get(it.source, 0)
        if cnt >= max_per_source:
            continue
        by_source[it.source] = cnt + 1
        out.append(it)
    return out


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def render_plain(items: list[Item], top_n: int) -> str:
    lines = [
        f"# Agentic AI Digest — {datetime.now().strftime('%Y-%m-%d')}",
        f"_{len(items)} items collected, top {min(top_n, len(items))} shown_",
        "",
    ]
    for it in items[:top_n]:
        age = f"{int(it.age_hours)}h ago" if it.age_hours < 48 else f"{int(it.age_hours / 24)}d ago"
        lines.append(f"## {it.title}")
        lines.append(f"_{it.source} · {it.domain} · {age} · score {it.score:.1f}_")
        if it.summary:
            lines.append("")
            lines.append(it.summary)
        lines.append("")
        lines.append(it.url)
        lines.append("")
    return "\n".join(lines)


HTML_CSS = """
/* Executive briefing look. Design reference: mockups/briefing.html */
:root {
  color-scheme: light dark;
  --bg:     light-dark(#ffffff, #0d0e14);
  --ink:    light-dark(#14130f, #f2f1ed);
  --soft:   light-dark(#5c5a55, #a9a8a3);
  --line:   light-dark(#dddbd5, #2b2d38);
  --accent: light-dark(#1d2bd8, #99a3ff);
  --panel:  light-dark(#f1f2fb, #151722);
  --font-display: "Newsreader", Georgia, "Times New Roman", serif;
}
* { box-sizing: border-box; min-width: 0; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font: 17px/1.55 "Hanken Grotesk", system-ui, sans-serif;
  overflow-x: clip; overflow-wrap: break-word;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, p { margin: 0; }
h1, h2, h3 { font-family: var(--font-display); font-weight: 500; text-wrap: balance; }
a { color: inherit; text-underline-offset: 3px; text-decoration-color: var(--soft); }
a:hover { text-decoration-color: var(--accent); }
button { font: inherit; color: inherit; cursor: pointer; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
[hidden] { display: none !important; }
.wrap { max-width: 1180px; margin: auto; }
.topbar, main, footer.site-footer { padding-inline: max(5vw, 20px); }

.skip-link {
  position: absolute; left: 12px; top: 8px; z-index: 1;
  padding: 10px 14px; background: var(--ink); color: var(--bg);
  transform: translateY(-200%);
}
.skip-link:focus { transform: none; }

/* Header and footer */
.topbar .wrap {
  display: flex; justify-content: space-between; align-items: center;
  gap: 16px; border-bottom: 1px solid var(--line);
}
.brand { font-weight: 600; text-decoration: none; padding: 16px 0; }
.topnav { display: flex; gap: 22px; }
.topnav a { color: var(--soft); font-size: 15px; text-decoration: none; padding: 16px 0; }
.topnav a:hover, .topnav .active { color: var(--ink); }
footer.site-footer { padding-block: 22px; color: var(--soft); font-size: 14px; }
footer.site-footer .wrap { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 24px; }

/* Lead story */
.lead, .masthead { padding-block: clamp(28px, 4.5vw, 64px); }
.dateline { color: var(--soft); font-size: 15px; margin-bottom: 14px; }
h1 { font-size: clamp(34px, 4.6vw, 56px); line-height: 1.04; letter-spacing: -.018em; max-width: 22ch; }
h1.long { font-size: clamp(27px, 3.2vw, 40px); line-height: 1.12; max-width: 32ch; }
.lead-body { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px clamp(32px, 5vw, 76px); margin-top: 24px; }
.lead-summary { font-size: 18px; max-width: 60ch; }
.sowhat { max-width: 60ch; }
.sowhat b { font-weight: 600; color: var(--accent); }
.notice { margin-top: 24px; padding: 12px 16px; background: var(--panel); font-size: 15px; }
.meta { margin-top: 16px; color: var(--soft); font-size: 15px; }
.read {
  display: inline-flex; align-items: center; min-height: 44px; margin-top: 20px;
  padding: 8px 18px; border: 1px solid var(--line); border-radius: 22px;
  font-size: 15px; font-weight: 500; line-height: 1.25; text-decoration: none;
}
.read:hover { border-color: var(--ink); }
.lead .read { background: var(--ink); border-color: var(--ink); color: var(--bg); }

/* Category tabs */
.cats { display: flex; flex-wrap: wrap; gap: 4px 26px; margin-bottom: 18px; }
.cats button {
  min-height: 44px; padding: 0; border: 0; border-bottom: 2px solid transparent;
  background: none; color: var(--soft); font-weight: 500;
}
.cats button:hover { color: var(--ink); }
.cats [aria-pressed="true"] { color: var(--accent); border-color: var(--accent); }
.cats .n { margin-left: 5px; font-size: 14px; font-weight: 400; color: var(--soft); }

/* Sections and stories */
.article-list { padding-bottom: clamp(40px, 6vw, 80px); }
.block {
  display: grid; grid-template-columns: 200px minmax(0, 1fr); gap: 0 40px;
  border-top: 1px solid var(--ink); padding-top: 14px; margin-bottom: 36px;
}
.block.plain { grid-template-columns: minmax(0, 1fr); }
.sec-title { font-size: 22px; line-height: 1.2; }
.story { border-bottom: 1px solid var(--line); scroll-margin-top: 16px; }
.story:last-child { border-bottom: 0; }
.story-head {
  list-style: none; cursor: pointer; padding: 14px 0 16px;
  display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, auto); gap: 4px 20px;
}
.story-head::-webkit-details-marker { display: none; }
.story:first-child .story-head { padding-top: 0; }
.story-title { font-size: 23px; line-height: 1.2; }
.story-head:hover .story-title { color: var(--accent); }
.story-title::after { content: "+"; margin-left: 10px; font: 400 20px "Hanken Grotesk", sans-serif; color: var(--accent); }
[open] > .story-head .story-title::after { content: "\\2013"; }
.story-summary { grid-column: 1; color: var(--soft); font-size: 16px; max-width: 66ch; }
.src { grid-area: 1 / 2; max-width: 200px; padding-top: 6px; color: var(--soft); font-size: 14px; text-align: right; }
.story-body { padding-bottom: 24px; }
.story-body .meta { margin-top: 0; }

/* Key takeaways */
#takeaways { background: var(--panel); padding: clamp(32px, 4.5vw, 60px) max(5vw, 20px); margin-inline: calc(-1 * max(5vw, 20px)); }
#takeaways .sec-title { font-size: clamp(28px, 3.2vw, 40px); line-height: 1.08; }
.takes { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr)); gap: 28px; margin-top: 28px; }
.take { border-top: 2px solid var(--accent); padding-top: 12px; font-size: 16px; }
.take-head { font-size: 22px; line-height: 1.2; margin-bottom: 6px; }
.take-foot { display: flex; flex-wrap: wrap; gap: 4px 16px; margin-top: 10px; font-size: 15px; }

@media (max-width: 820px) {
  .lead-body, .block { grid-template-columns: minmax(0, 1fr); }
  .block { row-gap: 14px; }
}
@media (max-width: 520px) {
  body { font-size: 16px; }
  .story-head { grid-template-columns: minmax(0, 1fr); }
  .src { grid-area: auto; max-width: none; padding: 0; text-align: left; }
}
"""


# --------------------------------------------------------------------------- #
# Tag post-processing + category tabs
# --------------------------------------------------------------------------- #

_TAG_ELEMENT_RE = re.compile(
    r'^(<li([^>]*)>)(.*?)(</li>)\s*$',
    re.DOTALL,
)
# Match the {tags: ...} literal at the tail of a bullet, tolerating an
# optional closing </p> tag (markdown wraps loose-list items in <p>).
_TAG_SUFFIX_RE = re.compile(r'\s*\{tags:\s*([^}]*)\}\s*(</p>)?\s*$')
_BODY_LI_RE = re.compile(r'<li\b[^>]*>.*?</li>', re.DOTALL)


def _canonicalize_tags(raw: str) -> list[str]:
    """Normalise a comma-separated tag list to canonical taxonomy casing."""
    out: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        key = part.strip().lower()
        if not key:
            continue
        canonical = _TAG_LOOKUP.get(key)
        if canonical and canonical not in seen:
            out.append(canonical)
            seen.add(canonical)
    return out


def transform_tag_element(snippet: str) -> tuple[str, set[str]]:
    """Strip a `{tags: …}` suffix from a single `<li>` and attach `data-tags`.

    Returns the rewritten element and the set of canonical tags found.
    """
    m = _TAG_ELEMENT_RE.match(snippet)
    if not m:
        return snippet, set()
    _open, attrs, content, close = m.groups()
    suffix = _TAG_SUFFIX_RE.search(content)
    if suffix:
        tag_list = _canonicalize_tags(suffix.group(1))
        # Re-attach the closing </p> if the suffix consumed it, so the LI
        # stays well-formed for the structured card parser downstream.
        closing = suffix.group(2) or ""
        content = content[: suffix.start()].rstrip() + closing
    else:
        tag_list = []
    new_open = f'<li{attrs} data-tags="{" ".join(tag_list)}">'
    return new_open + content + close, set(tag_list)


def _process_tags_in_body(body_html: str) -> tuple[str, set[str]]:
    seen: set[str] = set()

    def repl(m: re.Match) -> str:
        new, tags = transform_tag_element(m.group(0))
        seen.update(tags)
        return new

    return _BODY_LI_RE.sub(repl, body_html), seen


def render_chip_bar(counts: dict[str, int] | None, *, total: int) -> str:
    """Category tabs above the story list, each with its count.

    ``counts`` covers the list below the lead. Empty categories are left out,
    and with no tags at all (the key-free ranked list) there is no bar.
    """
    active = [(tag, counts[tag]) for tag in TAG_TAXONOMY if (counts or {}).get(tag)]
    if not active:
        return ""
    buttons = [
        f'<button type="button" data-tag="{key}" '
        f'aria-pressed="{"true" if key == "all" else "false"}">'
        f'{label}<span class="n">{n}</span></button>'
        for key, label, n in [("all", "All", total), *((t, t, n) for t, n in active)]
    ]
    return (
        '<div class="cats" role="group" aria-label="Filter stories by category">'
        f'{"".join(buttons)}</div>'
    )


_ARTICLE_DATA_TAGS_RE = re.compile(
    r'<article class="story"[^>]*\bdata-tags="([^"]*)"', re.IGNORECASE
)


def _count_tags_in_body(body_html: str) -> dict[str, int]:
    """Count taxonomy tags across the story list. The lead is not in the list.

    Items with multiple tags increment each tag — the chip count is "items
    matching this filter," not a partition.
    """
    counts: dict[str, int] = {tag: 0 for tag in TAG_TAXONOMY}
    for match in _ARTICLE_DATA_TAGS_RE.finditer(body_html):
        for tag in match.group(1).split():
            if tag in counts:
                counts[tag] += 1
    return counts


INTERACTIONS_JS = """
<script>
(function () {
  var tabs = document.querySelectorAll('.cats button');
  function applyFilter(tag) {
    tabs.forEach(function (t) {
      t.setAttribute('aria-pressed', t.dataset.tag === tag ? 'true' : 'false');
    });
    document.querySelectorAll('.story[data-tags]').forEach(function (el) {
      var tags = el.dataset.tags.split(' ').filter(Boolean);
      // A story Claude left untagged stays visible under every filter.
      el.hidden = !(tag === 'all' || tags.length === 0 || tags.indexOf(tag) !== -1);
    });
    document.querySelectorAll('.article-list .block').forEach(function (sec) {
      sec.hidden = !sec.querySelector('.story:not([hidden])');
    });
  }
  tabs.forEach(function (t) {
    t.addEventListener('click', function () { applyFilter(t.dataset.tag); });
  });

  // A takeaway link jumps to its story on this page. With no match, or no
  // JavaScript, the browser follows the link to the article itself.
  document.querySelectorAll('.take-link').forEach(function (a) {
    a.addEventListener('click', function (ev) {
      var read = Array.prototype.find.call(
        document.querySelectorAll('.lead .read, .story .read'),
        function (r) { return r.href === a.href; });
      if (!read) return;
      ev.preventDefault();
      applyFilter('all');
      var target = read.closest('article');
      var head = target.querySelector('.story-head');
      if (head) head.parentNode.open = true;
      target.scrollIntoView({ block: 'start' });
      (head || read).focus({ preventScroll: true });
    });
  });
})();
</script>
"""


# --------------------------------------------------------------------------- #
# Card rendering helpers
# --------------------------------------------------------------------------- #

# Display labels for synthesis section headings (per design handoff).
_SECTION_LABELS = {
    "key takeaways": "Key Takeaways",
    "top story": "Top Story",
    "models & capability releases": "Models & Capabilities",
    "agentic engineering & tooling": "Agentic Engineering",
    "enterprise, regulation & governance": "Enterprise & Regulation",
    "worth a deeper read": "Worth a Deeper Read",
}


def _section_display_label(raw: str) -> str:
    # The raw heading text comes from a regex-stripped <h2>, so HTML entities
    # are still entity-encoded (e.g. "Models &amp; capability releases"). The
    # taxonomy map keys on plain text, so decode before lookup.
    decoded = html.unescape(raw).strip()
    return _SECTION_LABELS.get(decoded.lower(), decoded)


def _format_age(age_hours: float) -> str:
    return (
        f"{int(age_hours)}h ago" if age_hours < 48
        else f"{int(age_hours / 24)}d ago"
    )


_LI_OUTER_RE = re.compile(r'<li([^>]*)>(.*)</li>', re.DOTALL)
_LI_TITLE_RE = re.compile(r'\s*<strong>(.*?)</strong>\s*[—–-]?\s*', re.DOTALL)
_LI_SO_WHAT_RE = re.compile(r'<strong>\s*So what:?\s*</strong>\s*', re.IGNORECASE)
_LI_LINK_RE = re.compile(r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL)
# Markdown link literal that survives if the markdown extension somehow misses it.
_RAW_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\((https?://[^)\s]+)\)')


def _strip_p_wrapper(content: str) -> str:
    """Drop a leading ``<p>`` and trailing ``</p>`` if the LI is loose-list shaped.

    Python markdown wraps each ``<li>`` content in ``<p>...</p>`` whenever the
    source markdown has blank lines between bullets. The card parser keys on
    the raw inline HTML, so we normalise both shapes here.
    """
    s = content.strip()
    s = re.sub(r'^<p>\s*', '', s)
    s = re.sub(r'\s*</p>\s*$', '', s)
    return s


def _convert_raw_md_links(content: str) -> str:
    """Last-resort: convert ``[label](url)`` literals to real ``<a>`` tags.

    Only fires if some markdown link slipped past the renderer (e.g. nested
    in a way the ``extra`` extension doesn't expand). Keeps the page clean.
    """
    def repl(m: re.Match) -> str:
        label = html.escape(m.group(1).strip())
        href = html.escape(m.group(2))
        return f'<a href="{href}">{label}</a>'
    return _RAW_MD_LINK_RE.sub(repl, content)


def _fragment_text(fragment: str) -> str:
    """Plain text of a rendered-HTML fragment: tags stripped, entities decoded.

    Values lifted out of the markdown-rendered body are still entity-encoded
    ("M&amp;A"); the renderers escape on output, so decode here or the reader
    sees a literal "M&amp;A".
    """
    return html.unescape(re.sub(r'<[^>]+>', '', fragment)).strip()


def _sentence(text: str) -> str:
    """Tidy the stray " ." a removed source link leaves, and end the sentence."""
    text = text.strip().rstrip(" .").rstrip()
    if not text or re.search(r"""[!?…:]["'”’)]*$|\.["'”’)]+$""", text):
        return text
    return text + "."


def _safe_http_url(url: str) -> str:
    """Return a link URL only when it is safe to render as an article href."""
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return url


def _parse_synthesis_li(li_html: str) -> dict[str, str]:
    """Read a structured synthesis bullet into the fields a story needs.

    Handles both tight-list (`<li><strong>...`) and loose-list
    (`<li><p><strong>...`) shapes, and tolerates Claude moving the source
    link before/after the ``**So what:**`` clause.
    """
    outer = _LI_OUTER_RE.match(li_html)
    if not outer:
        return {}
    attrs, content = outer.group(1), outer.group(2)
    data_tags_match = re.search(r'data-tags="([^"]*)"', attrs)
    data_tags = data_tags_match.group(1) if data_tags_match else ""

    # Normalise both list shapes and rescue any literal markdown links.
    content = _convert_raw_md_links(_strip_p_wrapper(content))

    title_m = _LI_TITLE_RE.match(content)
    if not title_m:
        # Fallback: no leading <strong> headline. Take the first sentence
        # (text before the em-dash) as the headline; if no em-dash, take
        # the first ~80 chars. Still honour any source link found in the
        # bullet so the card stays usable.
        plain = re.sub(r'<[^>]+>', '', content).strip()
        # Drop any trailing {tags:...} literal that escaped earlier passes.
        plain = re.sub(r'\s*\{tags:[^}]*\}\s*$', '', plain).strip()
        if "—" in plain:
            headline, _, body_text = plain.partition("—")
        elif " - " in plain:
            headline, _, body_text = plain.partition(" - ")
        else:
            headline = plain[:80].rstrip(".") + ("…" if len(plain) > 80 else "")
            body_text = plain[80:].strip()
        url, source_name = "", ""
        link_m = _LI_LINK_RE.search(content)
        if link_m:
            url = html.unescape(link_m.group(1))
            source_name = _fragment_text(link_m.group(2))
        return dict(
            data_tags=data_tags,
            title=headline.strip(),
            snippet=body_text.strip() if body_text.strip() else "",
            so_what="",
            url=url,
            source_name=_resolve_source_name(source_name, url),
        )

    title = title_m.group(1).strip()
    rest = content[title_m.end():]
    # Strip any trailing {tags:...} literal that escaped earlier passes.
    rest = re.sub(r'\s*\{tags:[^}]*\}\s*$', '', rest).strip()

    sw_m = _LI_SO_WHAT_RE.search(rest)
    if sw_m:
        snippet_html = rest[:sw_m.start()]
        after_sw = rest[sw_m.end():]
    else:
        snippet_html = rest
        after_sw = ""

    # Source link can appear before OR after "So what:" — search the whole
    # bullet and use the LAST <a> as the citation. That tolerates Claude
    # putting the link wherever feels natural in the prose.
    all_links = list(_LI_LINK_RE.finditer(rest))
    if all_links:
        link_m = all_links[-1]
        url = html.unescape(link_m.group(1))
        source_name = _fragment_text(link_m.group(2))
        # Strip the source-link span out of whichever slice it landed in.
        link_slice_start, link_slice_end = link_m.span()
        if sw_m and link_slice_start >= sw_m.end():
            local_start = link_slice_start - sw_m.end()
            local_end = link_slice_end - sw_m.end()
            after_sw = (after_sw[:local_start] + after_sw[local_end:]).strip()
        else:
            local_start = link_slice_start
            local_end = link_slice_end
            snippet_html = (snippet_html[:local_start] + snippet_html[local_end:]).strip()
    else:
        url, source_name = "", ""

    snippet = _sentence(snippet_html)
    so_what = _sentence(after_sw)

    return dict(
        data_tags=data_tags,
        title=title,
        snippet=snippet,
        so_what=so_what,
        url=url,
        source_name=_resolve_source_name(source_name, url),
    )


_MD_INLINE_TAG_RE = re.compile(r"</?(?:code|em|strong|a)\b[^>]*>")


def _story_text(fragment: str) -> str:
    """Escaped plain text from a rendered-HTML fragment.

    Drops the inline tags Markdown itself makes (``<code>`` from a backticked
    name) and stray ``**`` from truncated content. Any other markup came from
    outside, so it stays visible as inert text.
    """
    text = _MD_INLINE_TAG_RE.sub("", fragment.replace("**", ""))
    return html.escape(html.unescape(text), quote=False).strip()


def _why_html(so_what: str) -> str:
    text = _story_text(so_what)
    return f'<p class="sowhat"><b>Why it matters.</b> {text}</p>' if text else ""


def _read_link(url: str, source_name: str) -> str:
    safe_url = _safe_http_url(url)
    if not safe_url:
        return ""
    label = f"Read at {html.escape(source_name)}" if source_name else "Read the article"
    return (
        f'<a class="read" href="{html.escape(safe_url, quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">{label}</a>'
    )


def _is_readable(story: dict[str, str]) -> bool:
    """A bare headline gives the reader nothing to do, so it is not a story."""
    return any(story.get(k) for k in ("snippet", "so_what", "url", "source_name"))


def _build_card_html(
    *,
    item_id: int,
    data_tags: str,
    title: str,
    snippet: str,
    so_what: str,
    url: str,
    source_name: str,
    meta: str = "",
    badge: str = "",
    score: str = "",
) -> str:
    """One row of the story list. It opens in place through native <details>.

    Every path (brief, fallback, ranked list) renders through here. ``meta`` and
    ``score`` (shown when the row is open) and ``badge`` (always shown) are
    ready-made HTML.
    """
    if not (snippet or so_what or url or source_name):
        return ""
    summary = _story_text(snippet)
    head = f'<h3 class="story-title">{_story_text(title)}</h3>'
    if summary:
        head += f'<p class="story-summary">{summary}</p>'
    if source_name or badge:
        head += f'<span class="src">{html.escape(source_name)}{badge}</span>'
    return (
        f'<article class="story" data-tags="{html.escape(data_tags)}" id="story-{item_id}">'
        f'<details><summary class="story-head">{head}</summary>'
        f'<div class="story-body"><div>{_why_html(so_what)}{meta}'
        f'{_read_link(url, source_name)}</div>{score}</div></details></article>'
    )


def _build_lead_html(
    *,
    dateline: str,
    title: str,
    snippet: str,
    so_what: str,
    url: str,
    source_name: str,
    data_tags: str = "",
    meta: str = "",
    badge: str = "",
    reason: str = "",
    field: str = "",
) -> str:
    """The day's lead story: always open, and never filtered out.

    ``reason`` (why it leads) and ``field`` (the dot field beside it) are
    ready-made HTML from ``how_made``.
    """
    summary = _story_text(snippet)
    # Raw feed titles (key-free days) can run to 100+ characters.
    long_cls = ' class="long"' if len(title) > 70 else ""
    summary_html = f'<p class="lead-summary">{summary}</p>' if summary else ""
    return (
        f'<article class="lead" id="lead"{" data-field" if field else ""}><div>'
        f'<p class="dateline">{html.escape(dateline)}{badge}</p>'
        f'<h1{long_cls}>{_story_text(title)}</h1>'
        f'<div class="lead-body">{summary_html}{_why_html(so_what)}</div>'
        f'{meta}{_read_link(url, source_name)}{reason}</div>{field}</article>'
    )


_H2_RE = re.compile(r'<h2[^>]*>(.*?)</h2>', re.DOTALL)
_BODY_LI_OUTER_RE = re.compile(r'<li[^>]*>.*?</li>', re.DOTALL)


def _split_synthesis_sections(body_html: str) -> list[tuple[str, str]]:
    """Slice the body HTML into [(section_title, section_inner_html), …]."""
    matches = list(_H2_RE.finditer(body_html))
    sections: list[tuple[str, str]] = []
    for i, m in enumerate(matches):
        title = re.sub(r'<[^>]+>', '', m.group(1)).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body_html)
        sections.append((title, body_html[start:end]))
    return sections


_LI_LINK_ITER_RE = re.compile(r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL)


def _extract_takeaways(
    body_html: str,
) -> tuple[list[dict], list[tuple[str, str]]]:
    """Pull the Key Takeaways section out of the body.

    Returns (takeaways, remaining_sections). Each takeaway is::

        {"headline": "...", "text": "...", "links": [{"href": ..., "label": ...}, ...]}

    ``headline`` is the leading ``**bold hook**`` (mirrors the Top-story bullet
    convention); it is ``""`` when the bullet has no bold lead, in which case the
    card degrades to body-only — the same look as before this feature landed.
    """
    sections = _split_synthesis_sections(body_html)
    takeaways: list[dict] = []
    rest: list[tuple[str, str]] = []
    for title, content in sections:
        if title.strip().lower() == "key takeaways":
            for li in _BODY_LI_OUTER_RE.finditer(content):
                inner = re.sub(r'^<li[^>]*>', '', li.group(0))
                inner = re.sub(r'</li>\s*$', '', inner)
                inner = _strip_p_wrapper(inner)

                # Peel a leading bold hook headline if present (reuses the same
                # regex the Top-story card parser uses). No leading <strong> →
                # headline stays "" and the whole bullet renders as the body.
                headline = ""
                title_m = _LI_TITLE_RE.match(inner)
                if title_m:
                    headline = _fragment_text(title_m.group(1))
                    inner = inner[title_m.end():]

                links: list[dict] = []
                for link_m in _LI_LINK_ITER_RE.finditer(inner):
                    label = _fragment_text(link_m.group(2))
                    if not label:
                        continue
                    links.append({"href": html.unescape(link_m.group(1)), "label": label})
                text_html = _LI_LINK_ITER_RE.sub('', inner)
                text = _sentence(_fragment_text(text_html))
                takeaways.append({"headline": headline, "text": text, "links": links})
        else:
            rest.append((title, content))
    return takeaways, rest


# Built once: domain → display source name, derived from RSS_SOURCES so the
# fallback name table stays in lockstep with what we actually fetch. New feeds
# added to RSS_SOURCES get a sensible fallback automatically.
_DOMAIN_TO_SOURCE: dict[str, str] = {
    urlparse(_url).netloc.replace("www.", ""): _name
    for _name, _url in RSS_SOURCES
}

# Generic link labels Claude sometimes emits when it copies the prompt's shape
# placeholder verbatim instead of substituting a real publication name.
_GENERIC_SOURCE_LABELS: frozenset[str] = frozenset({
    "source", "read more", "read", "link", "article", "here", "more",
})


def _prettify_source_from_url(url: str) -> str:
    """Best-effort source name derived from a URL. Used as a fallback when the
    LLM emitted a generic link label instead of a real publication name.
    """
    if not url:
        return ""
    try:
        host = urlparse(url).netloc.replace("www.", "")
    except Exception:
        return url
    if not host:
        return url
    if host in _DOMAIN_TO_SOURCE:
        return _DOMAIN_TO_SOURCE[host]
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        m = re.search(r"/(?:abs|pdf)/(\d+\.\d+)", url)
        return f"arXiv {m.group(1)}" if m else "arXiv"
    if host in {"news.ycombinator.com", "ycombinator.com"}:
        return "Hacker News"
    return host


def _resolve_source_name(source_name: str, url: str) -> str:
    """If the LLM emitted a generic link label, derive a real source name
    from the URL. Otherwise return the LLM's label unchanged.
    """
    if source_name and source_name.strip().lower() not in _GENERIC_SOURCE_LABELS:
        return source_name
    fallback = _prettify_source_from_url(url)
    return fallback or source_name


def render_takeaways_section(takeaways: list[dict]) -> str:
    """The Key takeaways band below the story list.

    Each link points at its article and jumps to the matching story when that
    story is on the page (see INTERACTIONS_JS).
    """
    if not takeaways:
        return ""
    parts = [
        '<section id="takeaways"><div class="wrap">',
        '<h2 class="sec-title">Key takeaways</h2>',
        '<div class="takes">',
    ]
    for t in takeaways:
        parts.append('<div class="take">')
        headline = (t.get("headline") or "").strip()
        if headline:
            parts.append(f'<h3 class="take-head">{html.escape(headline)}</h3>')
        parts.append(f'<p class="take-body">{html.escape(t["text"])}</p>')
        links = [
            f'<a class="take-link" href="{html.escape(url, quote=True)}">'
            f'{html.escape(lnk.get("label") or "Source")}</a>'
            for lnk in t.get("links") or []
            if (url := _safe_http_url(lnk.get("href") or ""))
        ]
        if links:
            parts.append(f'<div class="take-foot">{"".join(links)}</div>')
        parts.append('</div>')
    parts.append('</div></div></section>')
    return "".join(parts)


def _parse_sections(
    rest_sections: list[tuple[str, str]],
) -> list[tuple[str, list[dict[str, str]]]]:
    """[(section label, readable stories)], leaving out empty sections."""
    out = []
    for title, content in rest_sections:
        stories = [_parse_synthesis_li(m.group(0)) for m in _BODY_LI_OUTER_RE.finditer(content)]
        stories = [s for s in stories if _is_readable(s)]
        if stories:
            out.append((_section_display_label(title), stories))
    return out


def _take_lead(
    sections: list[tuple[str, list[dict[str, str]]]],
) -> tuple[dict[str, str] | None, list[tuple[str, list[dict[str, str]]]]]:
    """Split off the lead: the top story, or the first story if there is none."""
    if not sections:
        return None, []
    at = next((i for i, (label, _) in enumerate(sections) if label == "Top Story"), 0)
    label, stories = sections[at]
    rest = [*sections[:at], (label, stories[1:]), *sections[at + 1:]]
    return stories[0], [(lb, st) for lb, st in rest if st]


class _Thinking:
    """The day's filter log, ready to place on the page. Without a log, every
    part is empty and the page renders as plain stories."""

    def __init__(self, log: dict | None, urls: list[str], model: str = ""):
        self.log, self.model = log, model
        self._by_url = {canonical_url(e["url"]): e for e in log["final"]} if log else {}
        self._scale = how_made.score_scale(log) if log else 0
        self._published = len({canonical_url(u) for u in urls} & self._by_url.keys())

    def score(self, url: str) -> str:
        return how_made.score_html(self._by_url.get(canonical_url(url)), self._scale)

    def lead(self, url: str) -> dict[str, str]:
        if not self.log:
            return {}
        return dict(
            reason=how_made.lead_reason_html(self._by_url.get(canonical_url(url)), self.log),
            field=how_made.field_html(self.log, self._published, model=self.model,
                                      seen_window=DEDUP_TTL_DAYS),
        )

    def method(self) -> str:
        return (how_made.method_html(self.log, self._published, model=self.model)
                if self.log else "")


def _render_synthesis_sections(
    sections: list[tuple[str, list[dict[str, str]]]], thinking: _Thinking,
) -> str:
    """The story list: one block per section, its name beside its stories."""
    parts = ['<div class="article-list">']
    item_id = 0
    for label, stories in sections:
        parts.append(
            f'<section class="block"><h2 class="sec-title">{html.escape(label)}</h2>'
            '<div class="stories">'
        )
        for story in stories:
            item_id += 1
            parts.append(_build_card_html(
                item_id=item_id, score=thinking.score(story["url"]), **story))
        parts.append('</div></section>')
    parts.append('</div>')
    return "".join(parts)


def _ranked_story(item: Item) -> dict[str, str]:
    """Story fields for the key-free ranked list, which has no tags or so-what."""
    badge = ""
    if item.first_seen is not None:
        badge = (
            ' <span class="resurfacing" '
            f'title="First seen {item.first_seen.isoformat()}">↻</span>'
        )
    return dict(
        data_tags="",
        # Feed text is plain text, not markup: escape it so "<T>" survives.
        title=html.escape(item.title),
        snippet=html.escape(item.summary or ""),
        so_what="",
        url=item.url,
        source_name=item.source or "",
        meta=(
            f'<p class="meta">{_format_age(item.age_hours)} · '
            f'<span class="score-pill">score {item.score:.1f}</span></p>'
        ),
        badge=badge,
    )


def _render_ranked_card(item: Item, item_id: int, score: str = "") -> str:
    return _build_card_html(item_id=item_id, score=score, **_ranked_story(item))


def render_head(title: str, css: str = "") -> str:
    """``<head>`` shared by the homepage and the archive list."""
    return "\n".join([
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)">',
        '<meta name="theme-color" content="#0d0e14" media="(prefers-color-scheme: dark)">',
        '<link rel="icon" href="data:image/svg+xml,<svg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 100 100\'><text y=\'.9em\' font-size=\'90\'>📡</text></svg>">',
        '<link rel="preconnect" href="https://fonts.googleapis.com">',
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
        'family=Hanken+Grotesk:wght@400;500;600&'
        'family=Newsreader:opsz,wght@6..72,400;6..72,500&display=swap">',
        f"<title>{html.escape(title)}</title>",
        f"<style>{HTML_CSS}{css}</style>",
        "</head>",
    ])


def render_topbar(active: str, archive_href: str = "archive.html") -> str:
    """Site header shared by the homepage and the archive list."""
    links = "".join(
        f'<a href="{html.escape(href)}"'
        f'{" class=\"active\" aria-current=\"page\"" if key == active else ""}>{label}</a>'
        for key, href, label in [
            ("today", "index.html", "Today"), ("archive", archive_href, "Archive"),
        ]
    )
    return (
        '<a class="skip-link" href="#content">Skip to content</a>'
        '<header class="topbar"><div class="wrap">'
        '<a class="brand" href="index.html">Content Finder</a>'
        f'<nav class="topnav">{links}</nav></div></header>'
    )


def render_footer(note: str) -> str:
    return (
        '<footer class="site-footer"><div class="wrap"><span>Generated by '
        '<a href="https://github.com/raidianblaster/Content-Finder">Content Finder</a>'
        f'</span><span>{html.escape(note)}</span></div></footer>'
    )


def _dateline(page_date: date, story_count: int, *extra: str) -> str:
    noun = "story" if story_count == 1 else "stories"
    day = f"{page_date:%A} {page_date.day} {page_date:%B %Y}"
    return " · ".join([day, f"{story_count} {noun}", *extra])


def _page_shell(
    page_date: date,
    *,
    lead_html: str,
    body_html: str = "",
    takeaways_html: str = "",
    archive_href: str = "archive.html",
    notice: str = "",
    how_html: str = "",
) -> str:
    listed = body_html.count('<article class="story"')
    return "\n".join([
        '<!doctype html>',
        '<html lang="en">',
        render_head(f"AI Digest — {page_date.strftime('%a %d %b %Y')}",
                    how_made.CSS if how_html else ""),
        '<body>',
        render_topbar("today", archive_href),
        '<main id="content"><div class="wrap">',
        f'<p class="notice">{html.escape(notice)}</p>' if notice else "",
        lead_html,
        render_chip_bar(_count_tags_in_body(body_html), total=listed),
        body_html,
        '</div>',
        takeaways_html,
        how_html,
        '</main>',
        render_footer(page_date.strftime("%a %d %b %Y")),
        INTERACTIONS_JS,
        how_made.FIELD_JS if how_html else "",
        '</body></html>',
    ])


def _empty_lead(page_date: date) -> str:
    return _build_lead_html(
        dateline=_dateline(page_date, 0), title="No stories today",
        snippet="Nothing passed the filters.", so_what="", url="", source_name="",
    )


def render_html(
    items: list[Item],
    top_n: int,
    *,
    page_date: date | None = None,
    issue_number: int | None = None,
    notice: str = "",
    log: dict | None = None,
) -> str:
    """Key-free ranked list: the top item leads and the rest follow in order."""
    page_date = page_date or today_hkt()
    shown = items[:top_n]
    if not shown:
        return _page_shell(page_date, lead_html=_empty_lead(page_date))
    extra = [f"{distinct_sources(shown)} sources", f"{estimated_read_minutes(shown)} min read"]
    if issue_number is not None:
        extra.append(f"Issue {issue_number}")
    thinking = _Thinking(log, [it.url for it in shown])
    cards = "".join(
        _render_ranked_card(it, i, thinking.score(it.url)) for i, it in enumerate(shown[1:], 1))
    body = (
        '<div class="article-list"><section class="block plain">'
        f'<div class="stories">{cards}</div></section></div>'
    ) if cards else ""
    return _page_shell(
        page_date,
        lead_html=_build_lead_html(
            dateline=_dateline(page_date, len(shown), *extra),
            **_ranked_story(shown[0]), **thinking.lead(shown[0].url),
        ),
        how_html=thinking.method(),
        body_html=body,
        notice=notice,
    )


PROMPT_VERSION = "v2"
SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "synthesis_system.md").read_text()


def synthesize_with_claude(items: list[Item], model: str) -> str:
    try:
        from anthropic import Anthropic
    except ImportError:
        print("[warn] anthropic SDK not installed; falling back to plain output",
              file=sys.stderr)
        return render_plain(items, top_n=25)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[warn] ANTHROPIC_API_KEY not set; falling back to plain output",
              file=sys.stderr)
        return render_plain(items, top_n=25)

    payload_lines = []
    for it in items[:40]:
        age = f"{int(it.age_hours)}h" if it.age_hours < 48 else f"{int(it.age_hours / 24)}d"
        payload_lines.append(
            f"- [{it.source} · {age}] {it.title}\n  {it.url}\n  {it.summary}"
        )
    user_msg = "Articles:\n\n" + "\n".join(payload_lines)

    from tracing import traced_message
    client = Anthropic()
    resp = traced_message(
        client,
        call_site="synthesis",
        prompt_version=PROMPT_VERSION,
        model=model,
        # The full brief (key takeaways + ~9 stories, each with a So-what) runs
        # past 2000 output tokens; that cap truncated the final bullet before its
        # source link, so the last card rendered with no "Read the article" link.
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )
    return resp.content[0].text


def _wrap_synthesis_counted(
    md_text: str,
    *,
    page_date: date | None = None,
    log: dict | None = None,
    model: str = "",
) -> tuple[str, int]:
    """Render the synthesised brief and return (html, story_card_count).

    The count lets callers detect a degenerate synthesis reply (no parseable
    story bullets) and fall back rather than ship a blank page.
    """
    import markdown as md_lib
    page_date = page_date or today_hkt()

    body_html = md_lib.markdown(md_text, extensions=["extra"])
    body_html, _seen_tags = _process_tags_in_body(body_html)

    takeaways, rest = _extract_takeaways(body_html)
    sections = _parse_sections(rest)
    item_count = sum(len(stories) for _, stories in sections)
    lead, listed = _take_lead(sections)
    thinking = _Thinking(log, [s["url"] for _, stories in sections for s in stories], model)
    html_out = _page_shell(
        page_date,
        lead_html=(
            _build_lead_html(
                dateline=_dateline(page_date, item_count), **lead, **thinking.lead(lead["url"]))
            if lead else _empty_lead(page_date)
        ),
        body_html=_render_synthesis_sections(listed, thinking) if listed else "",
        takeaways_html=render_takeaways_section(takeaways),
        how_html=thinking.method() if lead else "",
    )
    return html_out, item_count


def wrap_synthesis_html(md_text: str, *, page_date: date | None = None) -> str:
    """Render a Claude-synthesised brief as the executive briefing page."""
    html_out, _ = _wrap_synthesis_counted(md_text, page_date=page_date)
    return html_out


# daily.yml looks for the class="notice" paragraph to tell a stand-in page from
# a full digest, so that the day's next run tries again.
MISSING_BRIEF_NOTICE = (
    "Summaries are missing today, so this is the ranked list straight from the feeds."
)


def render_digest_html(
    md_output: str,
    items: list[Item],
    *,
    page_date: date | None = None,
    top_n: int = 25,
    issue_number: int | None = None,
    log: dict | None = None,
    model: str = "",
) -> str:
    """Render the Claude brief, falling back to the ranked list when synthesis
    produced no story cards while items exist.

    Why: synthesis builds the whole article list by *parsing* Claude's markdown.
    On a thin day the model may answer with a short prose note that carries none
    of the expected story bullets, yielding an empty page that silently drops
    items the pipeline already approved (the 2026-06-21 blank homepage). The
    ranked ``render_html`` view guarantees those items still ship.
    """
    html_out, item_count = _wrap_synthesis_counted(
        md_output, page_date=page_date, log=log, model=model)
    if item_count == 0 and items:
        return render_html(
            items, top_n=top_n, page_date=page_date, issue_number=issue_number,
            notice=MISSING_BRIEF_NOTICE, log=log,
        )
    return html_out


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def gather(
    days: int,
    hn_min_points: int,
    max_per_source: int = 3,
    *,
    dedup_state: "dict[str, str] | None" = None,
    today: "date | None" = None,
    ttl_days: int = DEDUP_TTL_DAYS,
    minimum_items: int = MIN_RENDERED_ITEMS,
) -> "tuple[list[Item], FilterLog]":
    run_date = today or today_hkt()
    log = FilterLog(date=str(run_date), prompt_version=PROMPT_VERSION)

    since = datetime.now(timezone.utc) - timedelta(days=days)
    items: list[Item] = []

    with ThreadPoolExecutor(max_workers=8) as pool:
        # Map each future to (source_label, kind) so a failure can be attributed
        # to a specific feed rather than logged anonymously to stderr.
        future_meta: dict = {}
        for src, url in RSS_SOURCES:
            future_meta[pool.submit(fetch_rss, src, url, since)] = (src, "rss")
        for q in HN_QUERIES:
            future_meta[pool.submit(fetch_hn, q, since, hn_min_points)] = (
                f"HN: {q}", "hn"
            )
        for fut in as_completed(future_meta):
            src_label, kind = future_meta[fut]
            try:
                result = fut.result()
                items.extend(result)
                log.fetch_status.append({
                    "source": src_label, "kind": kind,
                    "ok": True, "items": len(result), "error": None,
                })
            except Exception as exc:
                print(f"[warn] fetcher failed for {src_label}: {exc}",
                      file=sys.stderr)
                log.fetch_status.append({
                    "source": src_label, "kind": kind,
                    "ok": False, "items": 0, "error": str(exc),
                })

    for it in items:
        it.score = score_item(it)

    log.fetched = len(items)

    # Drop items with no keyword signal (pure noise).
    by_url_pre = {it.url: it for it in items}
    items = [it for it in items if keyword_score(f"{it.title} {it.summary}") > 0]
    after_keyword_urls = {it.url for it in items}
    log.dropped_keyword = [
        _item_log_dict(it) for url, it in by_url_pre.items()
        if url not in after_keyword_urls
    ]
    log.after_keyword = len(items)

    by_url_pre = {it.url: it for it in items}
    items = dedupe(items)
    after_dedupe_urls = {it.url for it in items}
    log.dropped_dedupe = [
        _item_log_dict(it) for url, it in by_url_pre.items()
        if url not in after_dedupe_urls
    ]
    log.after_dedupe = len(items)

    # Cross-day dedup: annotate with first_seen, filter by TTL, top up if needed.
    if dedup_state is not None:
        today = today or today_hkt()
        # A second run on the same day must keep the day's stories. Counting
        # them as seen would replace the published digest with leftovers.
        earlier_days = {
            url: day for url, day in dedup_state.items() if day != today.isoformat()
        }
        annotate_first_seen(items, earlier_days)
        fresh = filter_unseen(items, today=today, ttl_days=ttl_days)

        pre_ttl_urls = {it.url for it in items}
        fresh_urls = {it.url for it in fresh}
        ttl_dropped_map = {it.url: it for it in items if it.url not in fresh_urls}

        if len(fresh) < minimum_items:
            fresh_set = {id(it) for it in fresh}
            filtered_out = [it for it in items if id(it) not in fresh_set]
            items = topup_to_minimum(
                fresh=fresh, filtered_out=filtered_out, minimum=minimum_items
            )
        else:
            items = fresh

        # Items TTL-filtered and not rescued by topup
        final_urls_after_ttl = {it.url for it in items}
        log.dropped_ttl = [
            _item_log_dict(it) for url, it in ttl_dropped_map.items()
            if url not in final_urls_after_ttl
        ]
        log.after_ttl = len(items)
    else:
        log.after_ttl = len(items)

    pre_cap = {it.url: it for it in items}
    capped = apply_source_cap(items, max_per_source=max_per_source)

    # Low-diversity floor: on a quiet day a single source (e.g. a weekend arXiv
    # flood with dead news feeds) can leave the per-source cap below the
    # minimum. The TTL top-up above only guards the TTL stage, so without this
    # the cap is a hard floor -- which shipped a 5-item digest on 2026-06-21.
    # Top up from the capped-out items (highest score first): a fuller
    # single-source digest beats a near-empty page, and diversity is moot when
    # there is only one source to draw from anyway.
    if len(capped) < minimum_items:
        capped_ids = {id(it) for it in capped}
        capped_out = [it for it in items if id(it) not in capped_ids]
        final_items = topup_to_minimum(
            fresh=capped, filtered_out=capped_out, minimum=minimum_items
        )
    else:
        final_items = capped

    final_urls = {it.url for it in final_items}
    log.dropped_source_cap = [
        _item_log_dict(it) for url, it in pre_cap.items()
        if url not in final_urls
    ]
    log.after_source_cap = len(final_items)
    log.final = [_item_log_dict(it) for it in final_items]

    return final_items, log


def main() -> int:
    parser = argparse.ArgumentParser(description="Agentic AI news digest CLI")
    parser.add_argument("--days", type=int, default=2,
                        help="Look-back window in days (default 2)")
    parser.add_argument("--top", type=int, default=25,
                        help="Number of items in plain output (default 25)")
    parser.add_argument("--hn-min-points", type=int, default=50,
                        help="HN minimum points threshold (default 50)")
    parser.add_argument("--max-per-source", type=int, default=3,
                        help="Cap items per source for diversity (default 3, "
                             "0 disables)")
    parser.add_argument("--no-summarize", action="store_true",
                        help="Skip Claude synthesis, dump ranked list")
    parser.add_argument("--format", choices=["markdown", "html"], default="markdown",
                        help="Output format for non-summarised mode (default markdown)")
    parser.add_argument("--model", default="claude-sonnet-4-6",
                        help="Anthropic model id for synthesis")
    parser.add_argument("--out", default="-",
                        help="Output path or '-' for stdout (default '-')")
    parser.add_argument("--no-dedup-state", action="store_true",
                        help="Skip cross-day dedup state load + save")
    parser.add_argument("--dedup-state-path", default=str(DEDUP_STATE_PATH),
                        help=f"Path to cross-day dedup state file "
                             f"(default {DEDUP_STATE_PATH})")
    parser.add_argument("--dedup-ttl-days", type=int, default=DEDUP_TTL_DAYS,
                        help=f"Days an item stays banned after first seen "
                             f"(default {DEDUP_TTL_DAYS}, 0 disables filter "
                             f"but still records state)")
    args = parser.parse_args()

    print(f"[info] gathering last {args.days}d from "
          f"{len(RSS_SOURCES)} feeds + {len(HN_QUERIES)} HN queries...",
          file=sys.stderr)

    page_date = today_hkt()
    state_path = Path(args.dedup_state_path)
    dedup_state = None if args.no_dedup_state else load_dedup_state(state_path)

    items, filter_log = gather(
        args.days,
        args.hn_min_points,
        max_per_source=args.max_per_source,
        dedup_state=dedup_state,
        today=page_date,
        ttl_days=args.dedup_ttl_days,
    )
    print(f"[info] {len(items)} relevant items after filtering", file=sys.stderr)

    if not items:
        print("No relevant items found in window. Try --days 7.", file=sys.stderr)
        return 1

    # Issue number = (count of archived dated files) + 1 for today's new issue.
    # Tomorrow's archived copy is written by the same workflow that moves
    # today's index.html into docs/archive/, so today's run hasn't been
    # archived yet at render time.
    archive_dir = Path(args.out).parent / "archive" if args.out != "-" else None
    issue_no = (count_archived_issues(archive_dir) + 1) if archive_dir else None

    if args.no_summarize:
        if args.format == "html":
            output = render_html(
                items, top_n=args.top, page_date=page_date, issue_number=issue_no,
                log=filter_log.to_dict(),
            )
        else:
            output = render_plain(items, top_n=args.top)
    else:
        try:
            md_output = synthesize_with_claude(items, model=args.model)
        except Exception as exc:
            # An outage must not leave yesterday's page up. An empty brief
            # makes render_digest_html publish the ranked list with a note.
            print(f"[warn] synthesis failed ({exc}); publishing the ranked list",
                  file=sys.stderr)
            md_output = ""
        if args.format == "html":
            output = render_digest_html(
                md_output, items, page_date=page_date,
                top_n=args.top, issue_number=issue_no,
                log=filter_log.to_dict(), model=args.model,
            )
        else:
            output = md_output or render_plain(items, top_n=args.top)

    if args.out == "-":
        print(output)
    else:
        out_path = Path(args.out)
        with open(out_path, "w") as f:
            f.write(output)
        print(f"[info] wrote {args.out}", file=sys.stderr)
        write_filter_log(filter_log, out_path.parent)

    # Update dedup state only after a successful render — items must have been
    # visible to the user before being banned.
    if dedup_state is not None:
        rendered = items[:args.top]
        new_state = update_seen_state(
            dedup_state, rendered,
            today=page_date, max_age_days=DEDUP_MAX_AGE_DAYS,
        )
        save_dedup_state(state_path, new_state)
        print(f"[info] dedup-state: {len(new_state)} entries "
              f"({len(rendered)} rendered today)", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
