#!/usr/bin/env python3
"""Search bake-off: Perplexity vs Exa vs Hacker News (roadmap §7).

Which search service finds the most articles worth having in the digest?

Usage:
    python bakeoff.py fetch     # ask all three -> evals/bakeoff/results.jsonl
    python bakeoff.py label     # verdicts, service hidden -> labels.jsonl
    python bakeoff.py clips     # second pass: which keeps would you clip?
    python bakeoff.py report    # keeps per service

Needs PERPLEXITY_API_KEY and EXA_API_KEY, from the environment or a
git-ignored `.env` file. One run is 8 requests per service (a few cents). This
is an experiment: nothing here touches the daily digest.

Questions live in evals/bakeoff/queries.yml. They are sent to third parties and
the repo is public, so keep them generic.
"""
from __future__ import annotations

import argparse
import json
import os
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import parse_qsl, urlencode, urlparse

import httpx
import yaml

import evals
from content_finder import canonical_url, today_hkt

ROOT = Path(__file__).resolve().parent
DEFAULT_DIR = ROOT / "evals" / "bakeoff"
REQUIRED_KEYS = ("PERPLEXITY_API_KEY", "EXA_API_KEY")
HN_MIN_POINTS = 50  # same threshold as the daily pipeline
# The first run used keep/drop; the labeller now uses clip/digest/skip.
# A clip counts as a keep too.
OUTCOMES = {
    "clip": {"clip", "keep"}, "digest": {"keep"}, "keep": {"keep"},
    "skip": {"drop"}, "drop": {"drop"}, "unsure": {"unsure"},
}
COUNTS = ("clip", "keep", "drop", "unsure")


def load_queries(path: "Path | str") -> list[dict]:
    return yaml.safe_load(Path(path).read_text())


def load_keys(env_file: "Path | str", environ: Mapping[str, str]) -> dict:
    """API keys from `env_file`, with real environment variables winning."""
    keys: dict[str, str] = {}
    env_file = Path(env_file)
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and name.strip() in REQUIRED_KEYS:
                keys[name.strip()] = value.strip().strip("\"'")
    keys.update({k: environ[k] for k in REQUIRED_KEYS if environ.get(k)})
    return keys


# --------------------------------------------------------------------------- #
# Search services. Each returns [{title, url, published}], best match first.
# --------------------------------------------------------------------------- #
def _result(title: "str | None", url: str, published: "str | None") -> dict:
    return {"title": title or url, "url": url,
            "published": published[:10] if published else None}


def search_perplexity(client: httpx.Client, query: dict, since: date,
                      n: int, keys: dict) -> list[dict]:
    r = client.post(
        "https://api.perplexity.ai/search",
        headers={"Authorization": f"Bearer {keys['PERPLEXITY_API_KEY']}"},
        json={"query": query["question"], "max_results": n,
              "search_after_date_filter": since.strftime("%m/%d/%Y")},
    )
    r.raise_for_status()
    return [_result(x.get("title"), x["url"], x.get("date"))
            for x in r.json()["results"]]


def search_exa(client: httpx.Client, query: dict, since: date,
               n: int, keys: dict) -> list[dict]:
    r = client.post(
        "https://api.exa.ai/search",
        headers={"x-api-key": keys["EXA_API_KEY"]},
        json={"query": query["question"], "type": "auto", "numResults": n,
              "startPublishedDate": f"{since.isoformat()}T00:00:00.000Z"},
    )
    r.raise_for_status()
    return [_result(x.get("title"), x["url"], x.get("publishedDate"))
            for x in r.json()["results"]]


def search_hn(client: httpx.Client, query: dict, since: date,
              n: int, keys: dict) -> list[dict]:
    # Not content_finder.fetch_hn: that returns [] on an error, which here
    # would be scored as "found nothing".
    start = datetime(since.year, since.month, since.day, tzinfo=timezone.utc)
    r = client.get(
        "https://hn.algolia.com/api/v1/search",
        params={"query": query["keywords"], "tags": "story", "hitsPerPage": n,
                "numericFilters": f"created_at_i>{int(start.timestamp())},"
                                  f"points>={HN_MIN_POINTS}"},
    )
    r.raise_for_status()
    return [
        _result(
            hit.get("title"),
            hit.get("url")
            or f"https://news.ycombinator.com/item?id={hit['objectID']}",
            datetime.fromtimestamp(hit["created_at_i"], timezone.utc).isoformat(),
        )
        for hit in r.json()["hits"]
    ]


ENGINES = {
    "perplexity": search_perplexity,
    "exa": search_exa,
    "hackernews": search_hn,
}


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #
def _without_tracking(url: str) -> str:
    """Drop tracking tags, which can name the service, but keep the rest of the
    query so the link still opens the right page."""
    parsed = urlparse(url)
    kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in ("ref", "source")]
    return parsed._replace(query=urlencode(kept), fragment="").geturl()


def _blind_candidates(results: list[dict], today: date) -> list[dict]:
    """One row per article, shuffled, with nothing that names the service.

    Snippets are left out on purpose: each service writes them differently, so
    they would give it away.
    """
    by_url: dict[str, dict] = {}
    for row in results:
        url = _without_tracking(row["url"])
        candidate = by_url.setdefault(canonical_url(url), {
            "date": today.isoformat(),
            "url": url,
            "title": row["title"],
            "source": urlparse(url).netloc.removeprefix("www."),
            "age_days": None,
        })
        if candidate["age_days"] is None and row["published"]:
            published = date.fromisoformat(row["published"])
            candidate["age_days"] = (today - published).days
    rows = list(by_url.values())
    random.Random(0).shuffle(rows)
    return rows


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                            for r in rows))


def fetch(directory: "Path | str", *, client: httpx.Client, keys: dict,
          today: date, days: int = 30, n: int = 3) -> int:
    """Ask every service every question. All or nothing: a partial run would
    look like a service that found nothing."""
    directory = Path(directory)
    out = directory / "results.jsonl"
    if out.exists():
        print(f"{out} already exists; not overwriting it.")
        return 1
    missing = [k for k in REQUIRED_KEYS if not keys.get(k)]
    if missing:
        print(f"Missing {', '.join(missing)}. Add to {ROOT / '.env'} as NAME=value.")
        return 1

    since = today - timedelta(days=days)
    results = []
    for query in load_queries(directory / "queries.yml"):
        for engine, search in ENGINES.items():
            try:
                found = search(client, query, since, n, keys)
            except httpx.HTTPStatusError as exc:
                print(f"{engine} failed: HTTP {exc.response.status_code}. "
                      "Nothing saved.")
                return 1
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                print(f"{engine} failed: {type(exc).__name__}. Nothing saved.")
                return 1
            results.extend(
                {"engine": engine, "query": query["question"], "rank": rank, **row}
                for rank, row in enumerate(found, 1))

    candidates = _blind_candidates(results, today)
    _write_jsonl(out, results)
    _write_jsonl(directory / "candidates.jsonl", candidates)
    print(f"{len(results)} results, {len(candidates)} different articles. "
          "Next: python bakeoff.py label")
    return 0


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def keeps_to_review(candidates: list[dict], labels: list[dict]) -> list[dict]:
    """The articles kept on the first pass, for the clip/digest second pass."""
    keeps = {r["url"] for r in labels if r["expected_verdict"] == "keep"}
    return [c for c in candidates if c["url"] in keeps]


def tally(results: list[dict], labels: list[dict]) -> dict[str, dict]:
    """Per service: distinct articles returned, verdicts, and keeps and clips
    that no other service found. A later label for an article replaces an
    earlier one."""
    verdicts = {canonical_url(r["url"]): OUTCOMES[r["expected_verdict"]]
                for r in labels}
    found: dict[str, set[str]] = {}
    for row in results:
        found.setdefault(row["engine"], set()).add(canonical_url(row["url"]))
    out = {}
    for engine, urls in found.items():
        others = set().union(*(u for e, u in found.items() if e != engine))

        def count(outcome: str, among: set[str]) -> int:
            return sum(outcome in verdicts.get(u, ()) for u in among)

        out[engine] = {
            "returned": len(urls),
            "labelled": sum(u in verdicts for u in urls),
            **{outcome: count(outcome, urls) for outcome in COUNTS},
            "unique_keeps": count("keep", urls - others),
            "unique_clips": count("clip", urls - others),
        }
    return out


def format_report(results: list[dict], labels: list[dict]) -> str:
    urls = {canonical_url(r["url"]) for r in results}
    done = len(urls & {canonical_url(r["url"]) for r in labels})
    lines = []
    if done < len(urls):
        lines.append(f"PARTIAL: {done} of {len(urls)} articles labelled.")
    lines.append(f"{'service':<12}{'returned':>9}{'clip':>6}{'keep':>6}"
                 f"{'drop':>6}{'unsure':>8}{'only here':>11}")
    # A service that returned nothing at all still belongs in the table.
    stats = tally(results, labels)
    blank = dict.fromkeys(("returned", *COUNTS, "unique_keeps"), 0)
    for engine in ENGINES:
        s = stats.get(engine, blank)
        lines.append(f"{engine:<12}{s['returned']:>9}{s['clip']:>6}{s['keep']:>6}"
                     f"{s['drop']:>6}{s['unsure']:>8}{s['unique_keeps']:>11}")
    lines.append("'keep' includes clips. 'only here' = keeps no other service found. Small sample: "
                 "trust big gaps only.")
    return "\n".join(lines)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Compare search services.")
    ap.add_argument("command", choices=["fetch", "label", "clips", "report"])
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    args = ap.parse_args(argv)

    if args.command == "fetch":
        with httpx.Client(timeout=30) as client:
            return fetch(args.dir, client=client, today=today_hkt(),
                         keys=load_keys(ROOT / ".env", os.environ))

    source = "results.jsonl" if args.command == "report" else "candidates.jsonl"
    rows = evals.read_jsonl(args.dir / source)
    if not rows:
        print("Nothing fetched yet. Run: python bakeoff.py fetch")
        return 1
    labels = args.dir / "labels.jsonl"
    clips = args.dir / "clips.jsonl"
    if args.command == "label":
        evals.label_candidates(rows, labels)
    elif args.command == "clips":
        evals.label_candidates(
            keeps_to_review(rows, evals.read_jsonl(labels)), clips)
    else:
        print(format_report(
            rows, evals.read_jsonl(labels) + evals.read_jsonl(clips)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
