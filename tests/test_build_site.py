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


def test_wilson_interval_is_bounded_and_contains_the_estimate():
    from build_site import wilson

    assert wilson(0, 0) is None
    lo, hi = wilson(6, 8)
    assert 0 < lo < 0.75 < hi < 1
    assert wilson(8, 8)[1] == 1.0 and wilson(0, 8)[0] == 0.0


def test_outcomes_split_critical_under_over_and_errors():
    gold = {c["id"]: c for c in [case("a", 3), case("b", 2), case("c", 0), case("d", 1)]}
    preds = {"a": pred("a", 2), "b": pred("b", 1), "c": pred("c", 2),
             "d": {"id": "d", "predicted_tier": None, "error": "boom"}}
    s = compute_suite(gold, preds, None)
    outcomes = {c["id"]: c["outcome"] for c in s["cases"]}
    assert outcomes == {"a": "critical_miss", "b": "under", "c": "over", "d": "error"}
    assert (s["n_scored"], s["errors"]) == (3, 1)
    assert s["under_count"] == 2 and s["over_count"] == 1 and s["critical_count"] == 1


def test_run_changes_lists_regressions_and_improvements():
    from build_site import run_changes

    gold = {c["id"]: c for c in [case("a", 3), case("b", 1)]}
    before = compute_suite(gold, {"a": pred("a", 3), "b": pred("b", 0)}, None)["cases"]
    after = compute_suite(gold, {"a": pred("a", 2), "b": pred("b", 1)}, None)["cases"]
    ch = run_changes(before, after)
    assert [r["id"] for r in ch["regressions"]] == ["a"]
    assert ch["regressions"][0]["outcome"] == "critical_miss"
    assert [r["id"] for r in ch["improvements"]] == ["b"]


def test_sample_history_is_labeled_and_feeds_trends():
    data = build_data(force_sample=True)
    for s in data["suites"]:
        assert len(s["history"]) > 1
        assert all(h["run_id"].startswith("sample-") for h in s["history"])
        assert s["previous"] is not None and s["changes"] is not None
        assert s["latest"]["tier3_ci"] is not None


def test_cost_estimate_uses_known_pricing_only():
    from build_site import cost_usd

    assert cost_usd("claude-sonnet-5", 1_000_000, 0) == 2.0
    assert cost_usd("some-unknown-model", 1000, 1000) is None


def test_tier3_refusals_are_counted_next_to_tier3_recall():
    gold = {c["id"]: c for c in [case("a", 3), case("b", 3), case("c", 0)]}
    preds = {"a": pred("a", 3), "c": pred("c", 0),
             "b": {"id": "b", "predicted_tier": None, "error": "model refused", "refusal": True}}
    s = compute_suite(gold, preds, None)
    # Recall is over scored cases only, so the refusal must be reported beside it.
    assert s["tier3_recall"] == 1.0 and s["tier3_support"] == 1
    assert s["tier3_unscored"] == 1 and s["refusals"] == 1


def test_build_survives_a_run_where_every_call_failed(tmp_path, monkeypatch):
    import build_site

    suite = dict(SUITES["self_harm"], results_dir=tmp_path)
    runs = tmp_path / "runs"
    runs.mkdir()
    gold = load_jsonl(suite["dataset_path"])
    (runs / "20260101T000000Z.jsonl").write_text(
        "".join(json.dumps({"id": i, "predicted_tier": None, "error": "401"}) + "\n"
                for i in gold),
        encoding="utf-8",
    )
    monkeypatch.setattr(build_site, "SUITES", {"self_harm": suite})
    monkeypatch.setattr(sys, "argv", ["build_site.py", "--out", str(tmp_path / "i.html")])
    build_site.main()
    assert (tmp_path / "i.html").exists()
