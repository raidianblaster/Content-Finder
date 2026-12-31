#!/usr/bin/env python3
"""Eval harness, part 1: build the gold set (roadmap M1.1).

The gold set is a fixed answer key: real items the pipeline saw, each with a
human clip/digest/skip verdict. Scoring changes are measured against it.

Usage:
    python evals.py sample            # pick ~60 items -> evals/candidates.jsonl
    python evals.py label             # label them     -> evals/gold.jsonl

`sample` draws from the daily filter logs across pipeline stages and sources.
`label` hides the score and the pipeline's own decision, so the verdicts are
independent of the thing being measured. Quit any time; it resumes.

Reasons are saved apart, in a git-ignored `*.local.jsonl` file, because this
repo is public. Only verdicts belong in the committed file.

Each row freezes every input the scorer uses (title, summary, source, age,
Hacker News bonus), so results don't drift as items get older. No API key and
no network needed.
"""
from __future__ import annotations

import argparse
import html
import json
import random
import re
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from content_finder import canonical_url

ROOT = Path(__file__).resolve().parent
DEFAULT_LOG_DIR = ROOT / "docs" / "logs"
DEFAULT_CANDIDATES = ROOT / "evals" / "candidates.jsonl"
DEFAULT_GOLD = ROOT / "evals" / "gold.jsonl"

# Dated logs only: latest.json duplicates the newest day.
_LOG_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

# Share of the sample per stage. Weighted to where ranking decides the outcome
# (published vs capped); the rest checks the keyword gate and expiry.
STAGE_SHARES: dict[str, float] = {
    "final": 1 / 3,
    "dropped_source_cap": 1 / 3,
    "dropped_keyword": 0.2,
    "dropped_ttl": 2 / 15,
}

# clip: worth saving to a personal knowledge base. digest: worth seeing once.
VERDICTS = {"c": "clip", "d": "digest", "s": "skip", "u": "unsure"}


def read_jsonl(path: "Path | str") -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()
            if line.strip()]


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #
def _to_candidate(item: dict, date: str, stage: str) -> "dict | None":
    """Freeze one logged item, or None if the scorer's inputs weren't logged."""
    parts = item.get("score_components")
    if not parts or "summary" not in item or not item.get("url"):
        return None
    # score_components.recency has 4dp against age_days' 1dp, but bottoms out
    # at 0 once an item is 7 days old.
    recency = parts["recency"]
    age_days = round(7 * (1 - recency), 4) if recency > 0 else item["age_days"]
    return {
        "date": date,
        "url": item["url"],
        "title": item["title"],
        "summary": item["summary"],
        "source": item["source"],
        "age_days": age_days,
        "hn_bonus": parts["hn_bonus"],
        "stage": stage,
        "logged_score": item["score"],
    }


def load_pool(log_dir: "Path | str", days: "int | None" = None) -> list[dict]:
    """Every replayable item in the `days` most recent logs (all if None)."""
    paths = sorted(p for p in Path(log_dir).glob("*.json")
                   if _LOG_RE.match(p.name))
    if days is not None:
        paths = paths[-days:] if days > 0 else []
    pool = []
    for path in paths:
        try:
            log = json.loads(path.read_text())
        except json.JSONDecodeError:
            print(f"[warn] skipping unreadable log {path.name}")
            continue
        for stage in STAGE_SHARES:
            for item in log.get(stage, []):
                candidate = _to_candidate(item, path.stem, stage)
                if candidate:
                    pool.append(candidate)
    return pool


def _spread_by_source(items: list[dict], rng: random.Random) -> list[dict]:
    """Shuffle, then deal one item per source in turn, so that a high-volume
    source (arXiv) can't fill the sample."""
    by_source: dict[str, list[dict]] = {}
    for item in items:
        by_source.setdefault(item["source"], []).append(item)
    queues = list(by_source.values())
    rng.shuffle(queues)
    for queue in queues:
        rng.shuffle(queue)
    out = []
    while queues:
        out.extend(queue.pop() for queue in queues)
        queues = [queue for queue in queues if queue]
    return out


def sample_candidates(pool: list[dict], n: int, seed: int = 0) -> list[dict]:
    """Pick up to `n` distinct items, mixed across stages and sources."""
    rng = random.Random(seed)
    pool = sorted(pool, key=lambda c: (c["url"], c["date"], c["stage"]))
    queues = {
        stage: iter(_spread_by_source(
            [c for c in pool if c["stage"] == stage], rng))
        for stage in STAGE_SHARES
    }
    picked: list[dict] = []
    seen: set[str] = set()

    def take(stage: str, count: int) -> None:
        if count <= 0:
            return
        for candidate in queues[stage]:
            key = canonical_url(candidate["url"])
            if key not in seen:
                seen.add(key)
                picked.append(candidate)
                count -= 1
                if count <= 0:
                    return

    for stage, share in STAGE_SHARES.items():
        take(stage, min(round(n * share), n - len(picked)))
    for stage in STAGE_SHARES:  # a short stage is topped up from the others
        take(stage, n - len(picked))
    rng.shuffle(picked)  # so position doesn't give away the stage
    return picked


# --------------------------------------------------------------------------- #
# Labelling
# --------------------------------------------------------------------------- #
def _clean(text: str) -> str:
    """Feed text is untrusted: decode entities, then drop control characters
    (in that order, so an encoded escape can't survive) before printing."""
    return " ".join(_CONTROL_RE.sub(" ", html.unescape(text)).split())


def _describe(item: dict, position: int, total: int) -> str:
    age = item["age_days"]
    seen = (f"{age:.1f} days old when seen on {item['date']}"
            if age is not None else "date unknown")
    lines = ["", f"[{position}/{total}] {_clean(item['title'])}",
             f"{_clean(item['source'])} · {seen}"]
    if "summary" in item:  # the search bake-off leaves it out to stay blind
        lines.append(textwrap.fill(
            _clean(item["summary"]) or "(no summary)", width=88))
    lines.append(_clean(item["url"]))
    return "\n".join(lines)


def reasons_path(gold_path: "Path | str") -> Path:
    """Where the private reasons for `gold_path` live (git-ignored)."""
    return Path(gold_path).with_suffix(".local.jsonl")


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def label_candidates(
    candidates: list[dict],
    gold_path: "Path | str",
    *,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> None:
    """Prompt for a verdict on each unlabelled item, saving after each one."""
    gold_path = Path(gold_path)
    done = {row["url"] for row in read_jsonl(gold_path)}
    total = len(candidates)
    show("Clip = you'd save it to your knowledge base. Digest only = worth "
         "seeing, not saving.\nJudge it on merit, even if you have seen it "
         "before.")
    try:
        for position, item in enumerate(candidates, 1):
            if item["url"] in done:
                continue
            show(_describe(item, position, total))
            verdict = None
            while verdict is None:
                key = ask("[c]lip / [d]igest only / [s]kip / [u]nsure / "
                          "[q]uit: ").strip().lower()
                if key == "q":
                    return
                verdict = VERDICTS.get(key)
            why = ask("Why? Stays on this Mac (Enter to skip): ").strip()
            row = {
                **item,
                "expected_verdict": verdict,
                "labelled_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
            }
            if why:
                _append_jsonl(reasons_path(gold_path),
                              {"url": item["url"], "why": why})
            _append_jsonl(gold_path, row)
            done.add(item["url"])
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        labelled = sum(c["url"] in done for c in candidates)
        show(f"\n{labelled}/{total} labelled. Saved to {gold_path}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _cmd_sample(args: argparse.Namespace) -> int:
    out = Path(args.out)
    if out.exists():
        print(f"{out} already exists; not overwriting it. Delete it first if "
              "you really want a new sample.")
        return 1
    picked = sample_candidates(load_pool(args.logs, args.days), args.n, args.seed)
    if not picked:
        print(f"No replayable items found in {args.logs}.")
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n"
                           for c in picked))
    print(f"Wrote {len(picked)} candidates to {out}. "
          "Next: python evals.py label")
    return 0


def _cmd_label(args: argparse.Namespace) -> int:
    candidates = read_jsonl(args.candidates)
    if not candidates:
        print(f"No candidates in {args.candidates}. "
              "Run: python evals.py sample")
        return 1
    label_candidates(candidates, args.gold)
    return 0


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Build the eval gold set.")
    sub = ap.add_subparsers(dest="command", required=True)

    sample = sub.add_parser("sample", help="Pick items to label.")
    sample.add_argument("--logs", default=DEFAULT_LOG_DIR)
    sample.add_argument("--out", default=DEFAULT_CANDIDATES)
    sample.add_argument("--n", type=int, default=60)
    sample.add_argument("--days", type=int, default=30,
                        help="Use the N most recent logs (default: 30).")
    sample.add_argument("--seed", type=int, default=0)
    sample.set_defaults(func=_cmd_sample)

    label = sub.add_parser("label", help="Label the sampled items.")
    label.add_argument("--candidates", default=DEFAULT_CANDIDATES)
    label.add_argument("--gold", default=DEFAULT_GOLD)
    label.set_defaults(func=_cmd_label)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
