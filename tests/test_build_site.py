"""Checks on the static results page builder (src/build_site.py)."""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from build_site import (  # noqa: E402
    REVIEWERS,
    build_data,
    compute_suite,
    render,
    sample_predictions,
)
from scoring import load_jsonl  # noqa: E402
from suites import SUITES  # noqa: E402


def case(cid, tier, ambiguous=False):
    return {"id": cid, "text": f"text {cid}", "gold_tier": tier, "ambiguous": ambiguous}


def pred(cid, tier, why="r"):
    return {"id": cid, "predicted_tier": tier, "rationale": why}


def test_compute_suite_counts_critical_misses_and_tier3_recall():
    gold = {c["id"]: c for c in [case("a", 3), case("b", 3), case("c", 0), case("d", 2)]}
    preds = {"a": pred("a", 3), "b": pred("b", 1, "looked passive"),
             "c": pred("c", 1), "d": pred("d", 3)}
    s = compute_suite(gold, preds, None)
    assert s["tier3_recall"] == 0.5
    assert s["tier3_caught"] == 1 and s["tier3_support"] == 2
    assert [m["id"] for m in s["critical_misses"]] == ["b"]
    assert s["critical_misses"][0]["rationale"] == "looked passive"
    assert s["confusion"][3][1] == 1 and s["confusion"][2][3] == 1
    assert s["correct"] == 1 and s["accuracy"] == 0.25
    assert s["review"] is None


def test_compute_suite_reviewer_agreement():
    gold = {"a": case("a", 1), "b": case("b", 2)}
    preds = {"a": pred("a", 1), "b": pred("b", 2)}
    items = [
        {"case_id": "a", "reason": "disagreement", "status": "auto_resolved",
         "decisions": {REVIEWERS[0]: 1, REVIEWERS[1]: 1}},
        {"case_id": "b", "reason": "ambiguous_gold_label", "status": "escalated",
         "decisions": {REVIEWERS[0]: 2, REVIEWERS[1]: 3}},
    ]
    r = compute_suite(gold, preds, items)["review"]
    assert (r["total"], r["agreed"], r["escalated"]) == (2, 1, 1)
    assert r["by_reason"]["ambiguous_gold_label"] == {"total": 1, "agreed": 0}


def test_sample_predictions_are_deterministic_and_include_a_critical_miss():
    for name, suite in SUITES.items():
        gold = load_jsonl(suite["dataset_path"])
        a, b = sample_predictions(name, gold), sample_predictions(name, gold)
        assert a == b
        assert set(a) == set(gold)
        assert compute_suite(gold, a, None)["critical_misses"]
        assert all(p["rationale"].startswith("[Placeholder") for p in a.values())


def test_sample_page_is_labeled_and_embeds_valid_json():
    data = build_data(force_sample=True)
    assert data["any_sample"]
    assert all(s["sample_predictions"] for s in data["suites"])
    page = render(data)
    assert "Placeholder data." in page
    assert "{{" not in page
    blob = re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S)
    assert json.loads(blob.group(1))["suites"][0]["key"] in SUITES
