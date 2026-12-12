"""Phase 2: the Exa trial on the review page, in the judge and in judge_stats.

The trial is promoted only if Exa items clear the judge at a rate within 10%
of curated items (ROADMAP 4.x). That needs the judge to see the trial items
and judge_stats to report both rates.
"""
from __future__ import annotations

import json

import judge
import judge_stats
import review


_TRIAL_ITEM = {"title": "Exa story", "url": "https://e.example/1", "source": "Exa",
               "score": 6.0, "age_days": 0.2, "query": "MCP news"}
_FINAL_ITEM = {"title": "RSS story", "url": "https://lab.example/1", "source": "Lab",
               "score": 7.0, "age_days": 0.3}


def _log(**extra):
    base = {"date": "2026-12-12", "prompt_version": "v2", "pipeline": {},
            "final": [_FINAL_ITEM], "dropped_keyword": [], "dropped_dedupe": [],
            "dropped_ttl": [], "dropped_source_cap": []}
    base.update(extra)
    return base


def test_review_page_shows_trial_section_only_when_present():
    with_trial = review.render(_log(exa_trial_final=[_TRIAL_ITEM]))
    without = review.render(_log())
    assert "Exa trial" in with_trial and "https://e.example/1" in with_trial
    assert "Exa trial" not in without


def test_judge_prompt_unchanged_without_trial():
    log = _log()
    assert judge.build_judge_system(log) == judge.JUDGE_SYSTEM
    assert "exa_trial" not in judge.build_judge_prompt(log)


def test_judge_sees_trial_items():
    log = _log(exa_trial_final=[_TRIAL_ITEM])
    prompt = judge.build_judge_prompt(log)
    items = json.loads(prompt.split("\n", 2)[2])
    stages = {it["url"]: it["stage"] for it in items}
    assert stages["https://e.example/1"] == "exa_trial"
    assert stages["https://lab.example/1"] == "final"
    assert "exa_trial" in judge.build_judge_system(log)


def test_judge_stats_compares_trial_with_curated(tmp_path):
    logs, rev = tmp_path / "docs" / "logs", tmp_path / "docs" / "review"
    logs.mkdir(parents=True)
    rev.mkdir(parents=True)
    finals = [{**_FINAL_ITEM, "url": f"https://lab.example/{i}"} for i in range(10)]
    trial = [{**_TRIAL_ITEM, "url": f"https://e.example/{i}"} for i in range(4)]
    (logs / "2026-12-12.json").write_text(json.dumps(
        _log(final=finals, exa_trial_final=trial)))
    (rev / "2026-12-12.judge.json").write_text(json.dumps({
        "suspect_drops": [],
        "suspect_keeps": [{"url": "https://lab.example/0", "reason": "r"},
                          {"url": "https://e.example/0", "reason": "r"},
                          {"url": "https://e.example/1", "reason": "r"}],
    }))

    s = judge_stats.exa_trial_summary(tmp_path)

    assert s == {"days": 1,
                 "curated": {"kept": 10, "flagged": 1, "clear_rate": 0.9},
                 "exa": {"kept": 4, "flagged": 2, "clear_rate": 0.5}}


def test_judge_stats_trial_summary_empty_without_trial(tmp_path):
    (tmp_path / "docs" / "logs").mkdir(parents=True)
    assert judge_stats.exa_trial_summary(tmp_path)["days"] == 0


def test_trial_flags_kept_apart_from_digest_flags():
    log = _log(exa_trial_final=[_TRIAL_ITEM])
    result = {"suspect_drops": [],
              "suspect_keeps": [{"url": "https://e.example/1", "reason": "r"},
                                {"url": "https://lab.example/1", "reason": "r"}]}
    out = judge.split_trial_flags(result, log)
    assert [e["url"] for e in out["suspect_keeps"]] == ["https://lab.example/1"]
    assert [e["url"] for e in out["suspect_trial"]] == ["https://e.example/1"]


def test_split_is_a_no_op_without_trial():
    result = {"suspect_drops": [], "suspect_keeps": [{"url": "u", "reason": "r"}]}
    assert judge.split_trial_flags(result, _log()) == result
