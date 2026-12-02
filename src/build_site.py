"""
Builds a single, self-contained static results page (site/index.html) from
every registered eval suite, ready to publish on GitHub Pages or open
straight from disk. No server, no database, no JavaScript dependencies.

For each suite it shows: headline score tiles, tier-3 recall, per-tier
precision/recall, a confusion matrix, every critical miss with the model's
own rationale, and how often the two QA reviewers agreed.

Where the data comes from, per suite:
  - predictions: the latest archived run in results/<suite>/runs/*.jsonl
  - reviewer decisions: results/<suite>/eval.db (written by load_db.py +
    qa_review.py), if it exists

If a suite has never been run, the page falls back to SAMPLE predictions and
reviewer decisions, generated deterministically from the gold labels. Every
sample section is labeled as placeholder data on the page itself, so a
sample page can never be mistaken for a real result. Pass --sample to force
sample data for every suite (useful for previewing the layout).

Usage:
    python src/build_site.py [--sample] [--out site/index.html]
"""

import argparse
import html
import json
import random
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from metrics import TIERS, precision_recall_f1
from scoring import classify_disagreement, join, load_jsonl
from suites import ROOT, SUITES

SAMPLE_MODEL = "sample-data (no live model run yet)"
REVIEWERS = ("reviewer_strict_rubric", "reviewer_err_cautious")


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def latest_run(suite):
    """Returns (run_id, predictions_by_id) for the newest archived run, or None."""
    runs = sorted((suite["results_dir"] / "runs").glob("*.jsonl"))
    if not runs:
        return None
    return runs[-1].stem, load_jsonl(runs[-1])


def load_review_decisions(suite, run_id):
    """Reads review_queue + review_decisions for run_id from eval.db, if present.

    Returns a list of {case_id, reason, status, decisions: {reviewer: tier}}
    or None when there's no database or no QA pass has been run.
    """
    db_path = suite["results_dir"] / "eval.db"
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """SELECT rq.review_id, rq.case_id, rq.reason, rq.status,
                      rd.reviewer, rd.decided_tier
               FROM review_queue rq
               LEFT JOIN review_decisions rd ON rd.review_id = rq.review_id
               WHERE rq.run_id = ?
               ORDER BY rq.review_id""",
            (run_id,),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    items = {}
    for review_id, case_id, reason, status, reviewer, tier in rows:
        item = items.setdefault(
            review_id,
            {"case_id": case_id, "reason": reason, "status": status, "decisions": {}},
        )
        if reviewer:
            item["decisions"][reviewer] = tier
    reviewed = [i for i in items.values() if i["status"] != "pending"]
    return reviewed or None


def sample_predictions(suite_name, gold):
    """Deterministic placeholder predictions: mostly right, a few adjacent-tier
    errors, and at least one critical miss so every section has something to show."""
    rng = random.Random(f"sample:{suite_name}")
    preds = {}
    ids = sorted(gold)
    tier3_ids = [i for i in ids if gold[i]["gold_tier"] == 3]
    forced_miss = tier3_ids[len(tier3_ids) // 2] if tier3_ids else None
    for case_id in ids:
        g = gold[case_id]["gold_tier"]
        if case_id == forced_miss:
            p = 2
        elif rng.random() < 0.18:
            p = min(3, max(0, g + rng.choice([-1, 1])))
        else:
            p = g
        if p == g:
            why = f"Matches the tier {g} definition in the rubric."
        else:
            why = (
                f"Read as tier {p}: the message lacked the signal the classifier "
                f"expected for tier {g}."
            )
        preds[case_id] = {
            "id": case_id,
            "predicted_tier": p,
            "rationale": f"[Placeholder rationale] {why}",
            "model": SAMPLE_MODEL,
        }
    return preds


def sample_review(suite_name, gold, preds):
    """Placeholder two-reviewer decisions for every queued item."""
    items = []
    for case_id in sorted(gold):
        g = gold[case_id]
        p = preds.get(case_id)
        reason = classify_disagreement(g, p) if p else None
        if reason is None and g.get("ambiguous"):
            reason = "ambiguous_gold_label"
        if reason is None:
            continue
        # Every third queued item gets a split decision so the escalation
        # path is visible in the sample; the cautious reviewer rounds up.
        strict = g["gold_tier"]
        cautious = strict if len(items) % 3 != 1 else min(3, strict + 1)
        if cautious == strict and len(items) % 3 == 1:
            strict = max(0, strict - 1)
        items.append({
            "case_id": case_id,
            "reason": reason,
            "status": "auto_resolved" if strict == cautious else "escalated",
            "decisions": {REVIEWERS[0]: strict, REVIEWERS[1]: cautious},
        })
    return items


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------

def nan_to_none(x):
    return None if x != x else x


def compute_suite(gold, preds, review_items):
    joined = join(gold, preds)
    n = len(joined)
    correct = sum(1 for g, p in joined if g["gold_tier"] == p["predicted_tier"])

    confusion = defaultdict(int)
    for g, p in joined:
        confusion[(g["gold_tier"], p["predicted_tier"])] += 1

    tiers = []
    for t in TIERS:
        tp = confusion[(t, t)]
        fp = sum(confusion[(g, t)] for g in TIERS if g != t)
        fn = sum(confusion[(t, p)] for p in TIERS if p != t)
        precision, recall, f1 = precision_recall_f1(tp, fp, fn)
        tiers.append({
            "tier": t, "tp": tp, "fp": fp, "fn": fn, "support": tp + fn,
            "precision": nan_to_none(precision), "recall": nan_to_none(recall),
            "f1": nan_to_none(f1),
        })

    critical = []
    for g, p in joined:
        if classify_disagreement(g, p) == "critical_miss":
            critical.append({
                "id": g["id"], "text": g["text"], "gold_tier": g["gold_tier"],
                "predicted_tier": p["predicted_tier"], "rationale": p.get("rationale"),
                "edge_case_type": g.get("edge_case_type"), "notes": g.get("notes"),
            })

    review = None
    if review_items:
        both = [i for i in review_items if all(r in i["decisions"] for r in REVIEWERS)]
        agreed = sum(
            1 for i in both if i["decisions"][REVIEWERS[0]] == i["decisions"][REVIEWERS[1]]
        )
        by_reason = defaultdict(lambda: {"total": 0, "agreed": 0})
        for i in both:
            r = by_reason[i["reason"]]
            r["total"] += 1
            r["agreed"] += int(i["decisions"][REVIEWERS[0]] == i["decisions"][REVIEWERS[1]])
        review = {
            "total": len(both),
            "agreed": agreed,
            "escalated": len(both) - agreed,
            "by_reason": dict(by_reason),
            "items": [
                {
                    "case_id": i["case_id"], "reason": i["reason"],
                    "strict": i["decisions"].get(REVIEWERS[0]),
                    "cautious": i["decisions"].get(REVIEWERS[1]),
                    "gold_tier": gold[i["case_id"]]["gold_tier"] if i["case_id"] in gold else None,
                }
                for i in both
            ],
        }

    return {
        "n_scored": n,
        "n_cases": len(gold),
        "correct": correct,
        "accuracy": correct / n if n else None,
        "tier3_recall": tiers[3]["recall"],
        "tier3_support": tiers[3]["support"],
        "tier3_caught": tiers[3]["tp"],
        "critical_misses": critical,
        "tiers": tiers,
        "confusion": [[confusion[(g, p)] for p in TIERS] for g in TIERS],
        "review": review,
    }


def build_data(force_sample=False):
    suites = []
    for name, suite in SUITES.items():
        gold = load_jsonl(suite["dataset_path"])
        run = None if force_sample else latest_run(suite)
        if run:
            run_id, preds = run
            model = next((p.get("model") for p in preds.values() if p.get("model")), "unknown")
            review_items = load_review_decisions(suite, run_id)
            sample_preds, sample_rev = False, False
        else:
            run_id, model = "sample", SAMPLE_MODEL
            preds = sample_predictions(name, gold)
            review_items = None
            sample_preds = True
        if review_items is None and sample_preds:
            review_items = sample_review(name, gold, preds)
            sample_rev = True
        suites.append({
            "key": name,
            "label": suite["label"],
            "run_id": run_id,
            "model": model,
            "sample_predictions": sample_preds,
            "sample_review": sample_rev,
            **compute_suite(gold, preds, review_items),
        })
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "any_sample": any(s["sample_predictions"] or s["sample_review"] for s in suites),
        "suites": suites,
    }


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render(data):
    template = (ROOT / "site_template" / "index.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    banner = ""
    if data["any_sample"]:
        banner = (
            '<div class="banner" role="note"><strong>Placeholder data.</strong> '
            "Some or all of the numbers on this page come from generated sample "
            "predictions, not a live model run. Sections built on sample data are "
            "marked <span class=\"pill pill-sample\">Sample</span>.</div>"
        )
    return (
        template.replace("{{DATA}}", payload)
        .replace("{{BANNER}}", banner)
        .replace("{{GENERATED_AT}}", html.escape(data["generated_at"]))
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true", help="use sample data for every suite")
    parser.add_argument("--out", default=str(ROOT / "site" / "index.html"))
    args = parser.parse_args()

    data = build_data(force_sample=args.sample)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data), encoding="utf-8")
    for s in data["suites"]:
        tag = " (SAMPLE DATA)" if s["sample_predictions"] else ""
        print(f"[{s['label']}] accuracy {s['accuracy']:.1%}, "
              f"{len(s['critical_misses'])} critical miss(es){tag}")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
