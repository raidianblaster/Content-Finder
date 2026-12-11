"""Phase 1: per-source cap override (sources.yml `max_items`).

MindStudio, a trust-0 vendor blog, took 87 of 440 digest slots over 30 runs
under the global cap of 3. `max_items` lets one source be held tighter
without touching the global cap.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import content_finder as cf


def _item(source: str, score: float, title: str) -> cf.Item:
    it = cf.Item(title=title, url=f"https://example.com/{title}", source=source,
                 published=datetime.now(timezone.utc), summary="agentic llm")
    it.score = score
    return it


def test_override_caps_one_source_below_global():
    items = ([_item("Vendor", 10 - i, f"v{i}") for i in range(3)]
             + [_item("Lab", 5 - i, f"l{i}") for i in range(3)])
    capped = cf.apply_source_cap(items, max_per_source=3, per_source={"Vendor": 1})
    by = {}
    for it in capped:
        by[it.source] = by.get(it.source, 0) + 1
    assert by == {"Vendor": 1, "Lab": 3}
    assert [it.title for it in capped if it.source == "Vendor"] == ["v0"]


def test_override_applies_even_when_global_cap_disabled():
    items = [_item("Vendor", 10 - i, f"v{i}") for i in range(4)]
    capped = cf.apply_source_cap(items, max_per_source=0, per_source={"Vendor": 2})
    assert len(capped) == 2


def _yml(tmp_path, extra: str):
    p = tmp_path / "sources.yml"
    p.write_text(
        "rss_sources:\n"
        f"  - name: A\n    url: https://a.example/rss\n{extra}"
        "hn_queries: [x]\nkeyword_weights:\n  1: [llm]\n"
    )
    return p


def test_load_sources_reads_max_items(tmp_path):
    cfg = cf.load_sources(_yml(tmp_path, "    max_items: 1\n"))
    assert cfg.source_caps == {"A": 1}


def test_load_sources_without_max_items_has_no_caps(tmp_path):
    cfg = cf.load_sources(_yml(tmp_path, ""))
    assert cfg.source_caps == {}


@pytest.mark.parametrize("bad", ["0", "-1", "two"])
def test_load_sources_rejects_bad_max_items(tmp_path, bad):
    with pytest.raises(ValueError, match="max_items"):
        cf.load_sources(_yml(tmp_path, f"    max_items: {bad}\n"))


def test_mindstudio_capped_at_one_in_shipped_config():
    assert cf.SOURCE_CAPS.get("MindStudio") == 1


def test_gather_applies_configured_override(monkeypatch):
    monkeypatch.setattr(cf, "RSS_SOURCES", [("Vendor", "https://v.example/rss")])
    monkeypatch.setattr(cf, "HN_QUERIES", [])
    monkeypatch.setattr(cf, "SOURCE_CAPS", {"Vendor": 1})
    vendor = [_item("Vendor", 0, f"v{i}") for i in range(3)]
    others = [_item(f"Lab{i}", 0, f"l{i}") for i in range(10)]
    monkeypatch.setattr(cf, "fetch_rss", lambda *a, **kw: vendor + others)

    items, _ = cf.gather(days=1, hn_min_points=50)
    assert sum(1 for it in items if it.source == "Vendor") == 1
