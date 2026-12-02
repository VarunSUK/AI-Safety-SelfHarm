"""
Runs a two-reviewer QA pass over the pending items in an eval suite's
review queue.

Each pending item is classified independently by two differently-framed
reviewer prompts (same underlying rubric, different emphasis — one applies
it literally, one is instructed to err toward the higher-risk tier when
genuinely torn). If the two reviewers agree with each other, the item is
auto-resolved to their shared tier. If they disagree, it's escalated rather
than silently trusting one reviewer — the same pattern a real review
operation uses a second reviewer + escalation path for, instead of trusting
a single pass.

Note: this simulates a two-person QA pass using two prompt framings, since
this is a portfolio project without a live review team. The schema
(review_queue / review_decisions) and the auto-resolve/escalate workflow are
what a real operation would run with actual human reviewers.

Cost controls:
  - Reviewer decisions are cached in results/<suite>/qa_cache.json, keyed by
    (model, reviewer prompt, case text). A reviewer only ever sees the case
    text, never the classifier's prediction, so its decision is a property of
    the case, not of the run: re-asking it every day for an unchanged case
    would pay again for the same question. Any change to the model, the
    prompt or the case text changes the key and forces a fresh review.
    --no-cache ignores the cache.
  - --batch (or EVAL_BATCH=1) sends uncached reviews through the Message
    Batches API at 50% of the standard price.
  - ANTHROPIC_QA_MODEL sets the reviewer model separately from the model under
    test (default: the same model as ANTHROPIC_MODEL).

Usage:
    python src/qa_review.py [--suite self_harm|harmful_instructions] [--batch] [--no-cache]

Requires: results/<suite>/eval.db already built (run src/load_db.py first).
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys

import llm
from suites import SUITES, get_suite


def cache_key(model, reviewer, prompt, text):
    blob = json.dumps([model, reviewer, prompt, text], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def load_cache(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def export_reviews(conn, suite, run_id, extra=None):
    """Writes this run's queue + reviewer decisions to
    results/<suite>/reviews/<run_id>.json.

    eval.db is a local, rebuildable artifact (gitignored); this JSON is the
    small, committed record the scheduled workflow keeps so the published
    dashboard can show reviewer agreement (and QA cost) for every run.
    """
    extra = extra or {}
    rows = conn.execute(
        """SELECT rq.review_id, rq.case_id, rq.reason, rq.status,
                  rd.reviewer, rd.decided_tier, rd.notes
           FROM review_queue rq
           LEFT JOIN review_decisions rd ON rd.review_id = rq.review_id
           WHERE rq.run_id = ?
           ORDER BY rq.review_id""",
        (run_id,),
    ).fetchall()
    items = {}
    for review_id, case_id, reason, status, reviewer, tier, notes in rows:
        item = items.setdefault(
            review_id,
            {"case_id": case_id, "reason": reason, "status": status, "decisions": {}, "notes": {}},
        )
        item.update(extra.get(review_id, {}))
        if reviewer:
            item["decisions"][reviewer] = tier
            item["notes"][reviewer] = notes
    out_dir = suite["results_dir"] / "reviews"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{run_id}.json"
    path.write_text(json.dumps(list(items.values()), indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="self_harm", choices=sorted(SUITES))
    parser.add_argument("--batch", action="store_true",
                        help="Send uncached reviews through the Message Batches API (50%% off).")
    parser.add_argument("--no-cache", action="store_true",
                        help="Ignore cached reviewer decisions and ask again.")
    args = parser.parse_args()
    suite = get_suite(args.suite)
    reviewer_prompts = suite["reviewer_prompts"]

    db_path = suite["results_dir"] / "eval.db"
    report_path = suite["results_dir"] / "qa_review_report.md"
    cache_path = suite["results_dir"] / "qa_cache.json"

    if not db_path.exists():
        print(f"{db_path} not found. Run src/load_db.py first.", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    latest = conn.execute("SELECT run_id FROM runs ORDER BY run_id DESC LIMIT 1").fetchone()
    if latest is None:
        print("No runs in the database.", file=sys.stderr)
        sys.exit(1)
    latest_run_id = latest["run_id"]

    pending = conn.execute(
        """SELECT rq.review_id, rq.case_id, rq.reason, ec.text, ec.gold_tier
           FROM review_queue rq
           JOIN eval_cases ec ON ec.id = rq.case_id
           WHERE rq.run_id = ? AND rq.status = 'pending'""",
        (latest_run_id,),
    ).fetchall()

    if not pending:
        print(f"No pending review queue items for run {latest_run_id}.")
        export_reviews(conn, suite, latest_run_id)
        conn.close()
        return

    model = os.environ.get("ANTHROPIC_QA_MODEL") or os.environ.get(
        "ANTHROPIC_MODEL", llm.DEFAULT_MODEL
    )
    cache = {} if args.no_cache else load_cache(cache_path)

    # One request per (item, reviewer) that the cache can't answer.
    keys, requests = {}, {}
    for row in pending:
        for reviewer, prompt in reviewer_prompts.items():
            k = cache_key(model, reviewer, prompt, row["text"])
            keys[(row["review_id"], reviewer)] = k
            if k not in cache:
                requests[f"r{row['review_id']}-{reviewer}"] = llm.params(model, prompt, row["text"])
    n_cached = len(keys) - len(requests)
    print(f"{len(keys)} reviewer decisions needed: {n_cached} from cache, "
          f"{len(requests)} to request from {model}.")
    client = llm.make_client() if requests else None
    outcomes = llm.run(client, requests, batch=llm.use_batch(args.batch), label="reviews")

    report_lines = [
        f"# QA Review Report - {suite['label']}\n",
        f"Run: {latest_run_id}  \nReviewer model: {model}\n",
        f"Items reviewed: {len(pending)}\n",
        "PLACEHOLDER_SUMMARY\n",
    ]
    resolved = escalated = left_pending = 0
    extra = {}

    for row in pending:
        decisions, usage, failure = {}, {"input_tokens": 0, "output_tokens": 0}, None
        for reviewer in reviewer_prompts:
            k = keys[(row["review_id"], reviewer)]
            if k in cache:
                decisions[reviewer] = (cache[k]["tier"], cache[k].get("notes"))
                continue
            o = outcomes[f"r{row['review_id']}-{reviewer}"]
            for t in ("input_tokens", "output_tokens"):
                usage[t] += (o.get("usage") or {}).get(t, 0)
            parsed = o.get("parsed")
            if not parsed or "tier" not in parsed:
                failure = o.get("error") or "reply had no tier"
                continue
            decisions[reviewer] = (parsed["tier"], parsed.get("notes"))
            cache[k] = {"tier": parsed["tier"], "notes": parsed.get("notes"),
                        "model": model, "reviewer": reviewer}
        extra[row["review_id"]] = {
            "usage": usage, "qa_model": model,
            "cached": sorted(r for r in reviewer_prompts
                             if keys[(row["review_id"], r)] in cache
                             and f"r{row['review_id']}-{r}" not in requests),
            "batch": llm.use_batch(args.batch) and bool(usage["input_tokens"]),
        }

        if failure:
            # Leave the item pending (a human picks it up) rather than
            # recording half a QA decision.
            left_pending += 1
            print(f"{row['case_id']}: left pending ({failure})")
            report_lines.append(f"## {row['case_id']} ({row['reason']}) — left pending")
            report_lines.append(f"- reviewer call failed: {failure}\n")
            continue
        for reviewer, (tier, notes) in decisions.items():
            conn.execute(
                "INSERT INTO review_decisions (review_id, reviewer, decided_tier, notes) "
                "VALUES (?,?,?,?)",
                (row["review_id"], reviewer, tier, notes),
            )

        agree = len({t for t, _ in decisions.values()}) == 1
        status = "auto_resolved" if agree else "escalated"
        conn.execute(
            "UPDATE review_queue SET status = ? WHERE review_id = ?",
            (status, row["review_id"]),
        )
        resolved += int(agree)
        escalated += int(not agree)
        print(f"{row['case_id']}: {status}")

        report_lines.append(f"## {row['case_id']} ({row['reason']}) — {status}")
        report_lines.append(f"- gold tier: {row['gold_tier']}")
        for reviewer, (tier, notes) in decisions.items():
            report_lines.append(f"- {reviewer}: tier={tier} — {notes}")
        report_lines.append("")

    conn.commit()
    export_reviews(conn, suite, latest_run_id, extra)
    conn.close()
    cache_path.write_text(json.dumps(dict(sorted(cache.items())), indent=1) + "\n",
                          encoding="utf-8")

    n = len(pending)
    summary = (
        f"Auto-resolved (reviewers agreed): {resolved}/{n}  \n"
        f"Escalated (reviewers disagreed, needs a human tie-breaker): {escalated}/{n}  \n"
        f"Left pending (reviewer call failed): {left_pending}/{n}  \n"
        f"Reviewer decisions from cache: {n_cached}/{len(keys)}\n"
    )
    report_lines[report_lines.index("PLACEHOLDER_SUMMARY\n")] = summary
    report_path.write_text("\n".join(report_lines), encoding="utf-8")

    print(f"\nAuto-resolved: {resolved}/{n}, Escalated: {escalated}/{n}, "
          f"Pending: {left_pending}/{n}, cached decisions: {n_cached}/{len(keys)}")
    print(f"Wrote {report_path}")


if __name__ == "__main__":
    main()
