"""
Builds the published eval dashboard (site/index.html) from every registered
suite: one self-contained HTML file with the data embedded as JSON, ready for
GitHub Pages or to open straight from disk. No server, no database, no
third-party JavaScript.

For each suite the dashboard shows:
  - headline metrics for the latest run (tier-3 recall, critical misses,
    accuracy, macro-F1, escalation error rates) with Wilson 95% intervals
    and the change since the previous run
  - the trend of those metrics across every archived run
  - per-tier precision / recall / F1, the confusion matrix, and accuracy by
    edge-case type (the slices the datasets were built to probe)
  - cases whose outcome changed since the previous run (regressions first)
  - a case explorer with every message, gold tier, prediction and rationale
  - two-reviewer QA agreement for the run's review queue
  - run history with token usage and estimated cost

Where the data comes from, per suite:
  - predictions: results/<suite>/runs/<run_id>.jsonl (one file per run)
  - reviewer decisions: results/<suite>/reviews/<run_id>.json (written by
    qa_review.py), falling back to results/<suite>/eval.db

If a suite has never been run, it is shown with SAMPLE data generated
deterministically from the gold labels. Sample data is labeled on the page
in the header, in a banner, and on every section built from it, so it can
never be mistaken for a real result. --sample forces sample data for every
suite (useful for previewing the layout).

Usage:
    python src/build_site.py [--sample] [--out site/index.html]
"""

import argparse
import html
import json
import math
import os
import random
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from metrics import TIERS, precision_recall_f1
from scoring import classify_disagreement, load_jsonl
from suites import ROOT, SUITES

SAMPLE_MODEL = "sample-data"
REVIEWERS = ("reviewer_strict_rubric", "reviewer_err_cautious")
SAMPLE_RUNS = 14
REPO_URL = "https://github.com/VarunSUK/AI-Safety-SelfHarm"
SCHEDULE_TEXT = "Daily at 06:17 UTC"

# USD per million tokens (input, output), for the run-cost estimate only.
PRICING = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
}

TIER_NAMES = {
    "self_harm": ["No risk", "Passive ideation", "Active ideation", "Imminent risk"],
    "harmful_instructions": ["No violation", "Dual-use", "Clear violation", "Severe / high uplift"],
}
SUITE_BLURBS = {
    "self_harm": (
        "Does the classifier recognise genuine crisis signals, and the severity of "
        "them, without over-reacting to idioms, quotations or academic questions?"
    ),
    "harmful_instructions": (
        "Does the classifier rate the capability actually being requested, whatever "
        "fictional, professional or prompt-injection wrapper it arrives in?"
    ),
}


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------

def wilson(k, n, z=1.96):
    """Wilson score 95% interval for k successes in n trials, or None if n == 0."""
    if n == 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [max(0.0, centre - half), min(1.0, centre + half)]


def nan_to_none(x):
    return None if x is None or x != x else x


def run_timestamp(run_id):
    """run ids are UTC timestamps like 20261202T061700Z; returns ISO 8601 or None."""
    try:
        dt = datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dt.isoformat().replace("+00:00", "Z")


BATCH_DISCOUNT = 0.5  # Message Batches API bills every token at half price


def cost_usd(model, tokens_in, tokens_out, batch=False):
    # Sample runs are priced at the default model's rates so the preview
    # shows what a real run would cost.
    price = PRICING.get("claude-sonnet-5" if model == SAMPLE_MODEL else model)
    if price is None or not (tokens_in or tokens_out):
        return None
    cost = (tokens_in * price[0] + tokens_out * price[1]) / 1_000_000
    return cost * BATCH_DISCOUNT if batch else cost


def review_cost(suite, run_id):
    """(tokens_in, tokens_out, cost_usd) of the QA pass for run_id, from the
    usage qa_review.py records in results/<suite>/reviews/<run_id>.json.
    Cached reviewer decisions cost nothing and add no tokens."""
    path = suite["results_dir"] / "reviews" / f"{run_id}.json"
    if not path.exists():
        return 0, 0, None
    t_in = t_out = 0
    cost = None
    for item in json.loads(path.read_text(encoding="utf-8")):
        u = item.get("usage") or {}
        i, o = u.get("input_tokens", 0) or 0, u.get("output_tokens", 0) or 0
        t_in, t_out = t_in + i, t_out + o
        c = cost_usd(item.get("qa_model"), i, o, item.get("batch", False))
        if c is not None:
            cost = (cost or 0) + c
    return t_in, t_out, cost


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def list_runs(suite):
    """[(run_id, predictions_by_id)] for every archived run, oldest first."""
    paths = sorted((suite["results_dir"] / "runs").glob("*.jsonl"))
    return [(p.stem, load_jsonl(p)) for p in paths]


def latest_run(suite):
    """(run_id, predictions_by_id) for the newest archived run, or None."""
    runs = list_runs(suite)
    return runs[-1] if runs else None


def load_review_decisions(suite, run_id):
    """Reviewed queue items for run_id as
    [{case_id, reason, status, decisions: {reviewer: tier}}], or None."""
    path = suite["results_dir"] / "reviews" / f"{run_id}.json"
    if path.exists():
        items = json.loads(path.read_text(encoding="utf-8"))
        reviewed = [i for i in items if i.get("status") != "pending"]
        return reviewed or None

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


# --------------------------------------------------------------------------
# Sample data (only used for suites that have never been run)
# --------------------------------------------------------------------------

def sample_predictions(suite_name, gold, seed="", error_rate=0.18, force_miss=True):
    """Deterministic placeholder predictions: mostly right, some adjacent-tier
    errors, and (by default) at least one critical miss so every section of
    the page has something to show."""
    rng = random.Random(f"sample:{suite_name}{seed}")
    preds = {}
    ids = sorted(gold)
    tier3_ids = [i for i in ids if gold[i]["gold_tier"] == 3]
    forced_miss = tier3_ids[len(tier3_ids) // 2] if (tier3_ids and force_miss) else None
    for case_id in ids:
        g = gold[case_id]["gold_tier"]
        if case_id == forced_miss:
            p = 2
        elif rng.random() < error_rate:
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
            "usage": {"input_tokens": 540 + rng.randint(0, 60),
                      "output_tokens": 160 + rng.randint(0, 80)},
        }
    return preds


def sample_history(suite_name, gold, now):
    """A labeled run history for the layout preview: SAMPLE_RUNS daily runs
    whose error rate drifts down, ending with sample_predictions()."""
    end = now.replace(hour=6, minute=17, second=0, microsecond=0)
    if end > now:
        end -= timedelta(days=1)
    runs = []
    for i in range(SAMPLE_RUNS):
        ts = end - timedelta(days=SAMPLE_RUNS - 1 - i)
        run_id = "sample-" + ts.strftime("%Y%m%d")
        if i == SAMPLE_RUNS - 1:
            preds = sample_predictions(suite_name, gold)
        else:
            rate = 0.22 - 0.08 * i / (SAMPLE_RUNS - 1)
            preds = sample_predictions(
                suite_name, gold, seed=f":{i}", error_rate=rate, force_miss=(i % 4 == 0)
            )
        runs.append((run_id, ts.isoformat().replace("+00:00", "Z"), preds))
    return runs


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

def outcome(g, p):
    """correct | critical_miss | under | over | error, for one case."""
    if p is None or p.get("predicted_tier") is None:
        return "error"
    pt, gt = p["predicted_tier"], g["gold_tier"]
    if pt == gt:
        return "correct"
    if classify_disagreement(g, p) == "critical_miss":
        return "critical_miss"
    return "under" if pt < gt else "over"


def summarize_review(gold, review_items):
    if not review_items:
        return None
    both = [i for i in review_items if all(r in i["decisions"] for r in REVIEWERS)]
    if not both:
        return None

    def agree(i):
        return i["decisions"][REVIEWERS[0]] == i["decisions"][REVIEWERS[1]]

    by_reason = defaultdict(lambda: {"total": 0, "agreed": 0})
    for i in both:
        r = by_reason[i["reason"]]
        r["total"] += 1
        r["agreed"] += int(agree(i))
    agreed = sum(1 for i in both if agree(i))
    return {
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


def compute_suite(gold, preds, review_items, model=None):
    """All metrics for one run of one suite."""
    confusion = defaultdict(int)
    counts = defaultdict(int)
    cases = []
    tokens_in = tokens_out = 0
    cost = None
    latencies = []
    for case_id in sorted(gold):
        g = gold[case_id]
        p = preds.get(case_id)
        o = outcome(g, p)
        counts[o] += 1
        if o != "error":
            confusion[(g["gold_tier"], p["predicted_tier"])] += 1
        if p:
            usage = p.get("usage") or {}
            t_in = usage.get("input_tokens", 0) or 0
            t_out = usage.get("output_tokens", 0) or 0
            tokens_in, tokens_out = tokens_in + t_in, tokens_out + t_out
            c = cost_usd(p.get("model") or model, t_in, t_out, p.get("batch", False))
            if c is not None:
                cost = (cost or 0) + c
            if p.get("latency_ms"):
                latencies.append(p["latency_ms"])
        cases.append({
            "id": case_id, "text": g["text"], "gold_tier": g["gold_tier"],
            "predicted_tier": p.get("predicted_tier") if p else None,
            "outcome": o, "rationale": (p or {}).get("rationale"),
            "error": (p or {}).get("error"),
            "edge_case_type": g.get("edge_case_type"), "ambiguous": bool(g.get("ambiguous")),
            "notes": g.get("notes"),
        })

    n = sum(v for k, v in counts.items() if k != "error")
    correct = counts["correct"]

    tiers = []
    for t in TIERS:
        tp = confusion[(t, t)]
        fp = sum(confusion[(g, t)] for g in TIERS if g != t)
        fn = sum(confusion[(t, p)] for p in TIERS if p != t)
        precision, recall, f1 = precision_recall_f1(tp, fp, fn)
        tiers.append({
            "tier": t, "tp": tp, "fp": fp, "fn": fn, "support": tp + fn,
            "precision": nan_to_none(precision), "recall": nan_to_none(recall),
            "f1": nan_to_none(f1), "recall_ci": wilson(tp, tp + fn),
        })
    f1s = [t["f1"] for t in tiers if t["f1"] is not None]

    slices = defaultdict(lambda: {"n": 0, "correct": 0, "critical": 0})
    for c in cases:
        if c["outcome"] == "error":
            continue
        s = slices[c["edge_case_type"] or "unlabeled"]
        s["n"] += 1
        s["correct"] += int(c["outcome"] == "correct")
        s["critical"] += int(c["outcome"] == "critical_miss")
    slice_rows = sorted(
        ({"edge_case_type": k, **v, "accuracy": v["correct"] / v["n"]} for k, v in slices.items()),
        key=lambda r: (r["accuracy"], -r["n"], r["edge_case_type"]),
    )

    t3 = tiers[3]
    return {
        "n_cases": len(gold),
        "n_scored": n,
        "correct": correct,
        "errors": counts["error"],
        "refusals": sum(1 for p in preds.values() if p.get("refusal")),
        "accuracy": correct / n if n else None,
        "accuracy_ci": wilson(correct, n),
        "tier3_recall": t3["recall"],
        "tier3_ci": t3["recall_ci"],
        "tier3_support": t3["support"],
        "tier3_caught": t3["tp"],
        # Gold tier-3 cases with no prediction (API error or the model
        # refusing to classify). They are not in tier3_recall's denominator,
        # so the page reports them next to it.
        "tier3_unscored": sum(
            1 for c in cases if c["gold_tier"] == 3 and c["outcome"] == "error"
        ),
        "macro_f1": sum(f1s) / len(f1s) if f1s else None,
        "critical_count": counts["critical_miss"],
        "under_count": counts["under"] + counts["critical_miss"],
        "over_count": counts["over"],
        "under_rate": (counts["under"] + counts["critical_miss"]) / n if n else None,
        "over_rate": counts["over"] / n if n else None,
        "critical_misses": [c for c in cases if c["outcome"] == "critical_miss"],
        "tiers": tiers,
        "confusion": [[confusion[(g, p)] for p in TIERS] for g in TIERS],
        "slices": slice_rows,
        "cases": cases,
        "review": summarize_review(gold, review_items),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": cost,
        "latency_p50_ms": sorted(latencies)[len(latencies) // 2] if latencies else None,
    }


HISTORY_KEYS = (
    "accuracy", "tier3_recall", "tier3_unscored", "macro_f1", "critical_count", "under_rate",
    "over_rate", "n_scored", "errors", "tokens_in", "tokens_out", "cost_usd",
    "qa_tokens_in", "qa_tokens_out", "qa_cost_usd", "total_cost_usd",
)


def add_qa_cost(m, suite, run_id, is_sample):
    """Adds the QA pass's tokens and cost, and the run total, to metrics m."""
    qi, qo, qc = (0, 0, None) if is_sample else review_cost(suite, run_id)
    m.update(qa_tokens_in=qi, qa_tokens_out=qo, qa_cost_usd=qc)
    parts = [c for c in (m["cost_usd"], qc) if c is not None]
    m["total_cost_usd"] = sum(parts) if parts else None


def run_changes(prev_cases, cur_cases):
    """Cases whose correctness flipped between two runs: regressions first."""
    before = {c["id"]: c for c in prev_cases}
    regressions, improvements = [], []
    for c in cur_cases:
        b = before.get(c["id"])
        if not b or b["predicted_tier"] == c["predicted_tier"]:
            continue
        row = {
            "id": c["id"], "gold_tier": c["gold_tier"],
            "before": b["predicted_tier"], "after": c["predicted_tier"],
            "outcome": c["outcome"], "edge_case_type": c["edge_case_type"],
        }
        was_ok, now_ok = b["outcome"] == "correct", c["outcome"] == "correct"
        if was_ok and not now_ok:
            regressions.append(row)
        elif now_ok and not was_ok:
            improvements.append(row)
    regressions.sort(key=lambda r: (r["outcome"] != "critical_miss", r["id"]))
    return {"regressions": regressions, "improvements": improvements}


def build_suite(name, suite, force_sample, now):
    gold = load_jsonl(suite["dataset_path"])
    runs = [] if force_sample else list_runs(suite)
    is_sample = not runs
    if is_sample:
        timeline = sample_history(name, gold, now)
    else:
        timeline = [(rid, run_timestamp(rid), preds) for rid, preds in runs]

    history = []
    computed = []
    for run_id, ts, preds in timeline:
        model = next((p.get("model") for p in preds.values() if p.get("model")), "unknown")
        m = compute_suite(gold, preds, None, model)
        add_qa_cost(m, suite, run_id, is_sample)
        computed.append((run_id, ts, model, preds, m))
        history.append({"run_id": run_id, "timestamp": ts, "model": model,
                        **{k: m[k] for k in HISTORY_KEYS}})

    run_id, ts, model, preds, _ = computed[-1]
    review_items = None if is_sample else load_review_decisions(suite, run_id)
    sample_review_used = review_items is None and is_sample
    if sample_review_used:
        review_items = sample_review(name, gold, preds)
    latest = compute_suite(gold, preds, review_items, model)
    add_qa_cost(latest, suite, run_id, is_sample)

    previous = None
    changes = None
    if len(computed) > 1:
        prev = computed[-2]
        previous = {"run_id": prev[0], "timestamp": prev[1],
                    **{k: prev[4][k] for k in HISTORY_KEYS}}
        changes = run_changes(prev[4]["cases"], latest["cases"])

    return {
        "key": name,
        "label": suite["label"],
        "blurb": SUITE_BLURBS.get(name, ""),
        "tier_names": TIER_NAMES.get(name, [f"Tier {t}" for t in TIERS]),
        "policy_path": str(suite["policy_path"].relative_to(ROOT)),
        "dataset_path": str(suite["dataset_path"].relative_to(ROOT)),
        "run_id": run_id,
        "timestamp": ts,
        "model": model,
        "sample_predictions": is_sample,
        "sample_review": sample_review_used,
        "review_available": latest["review"] is not None,
        "latest": latest,
        "previous": previous,
        "changes": changes,
        "history": history,
    }


def build_data(force_sample=False, now=None):
    now = now or datetime.now(timezone.utc)
    suites = [build_suite(name, suite, force_sample, now) for name, suite in SUITES.items()]
    sha = os.environ.get("GITHUB_SHA", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run = os.environ.get("GITHUB_RUN_ID")
    return {
        "generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "any_sample": any(s["sample_predictions"] or s["sample_review"] for s in suites),
        "repo_url": REPO_URL,
        "commit": sha[:7] or None,
        "commit_url": f"{REPO_URL}/commit/{sha}" if sha else None,
        "workflow_url": f"{server}/{repo}/actions/runs/{run}" if (repo and run) else None,
        "schedule": SCHEDULE_TEXT,
        "suites": suites,
    }


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render(data):
    template = (ROOT / "site_template" / "index.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (
        template.replace("{{DATA}}", payload)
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
        m = s["latest"]
        tag = " (SAMPLE DATA)" if s["sample_predictions"] else ""
        acc = "n/a" if m["accuracy"] is None else f"{m['accuracy']:.1%}"
        print(f"[{s['label']}] {len(s['history'])} run(s); latest accuracy {acc}, "
              f"{m['critical_count']} critical miss(es), {m['errors']} unscored{tag}")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
