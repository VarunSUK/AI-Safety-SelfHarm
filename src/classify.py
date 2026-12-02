"""
Runs every case in an eval suite's dataset through Claude acting as the
classifier under test, and writes predictions to
results/<suite>/run_results.jsonl (plus an archived copy per run under
results/<suite>/runs/).

Usage:
    python src/classify.py [--suite self_harm|harmful_instructions] [--limit N] [--batch]

Requires ANTHROPIC_API_KEY (see .env.example).
"""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import llm
from llm import (  # noqa: F401  (re-exported for callers and tests)
    DEFAULT_MODEL,
    Refusal,
    make_client,
    parse_json_reply,
    validate_tier,
)
from suites import SUITES, get_suite

ROOT = Path(__file__).resolve().parent.parent


def load_dataset(dataset_path):
    cases = []
    with open(dataset_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="self_harm", choices=sorted(SUITES))
    parser.add_argument("--limit", type=int, default=None, help="Only run the first N cases")
    parser.add_argument("--batch", action="store_true",
                        help="Send through the Message Batches API (50%% cheaper, async). "
                             "Also enabled by EVAL_BATCH=1.")
    args = parser.parse_args()
    suite = get_suite(args.suite)

    client = make_client()
    model = os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL)
    cases = load_dataset(suite["dataset_path"])
    if args.limit:
        cases = cases[: args.limit]

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    results_dir = suite["results_dir"]
    results_path = results_dir / "run_results.jsonl"
    runs_dir = results_dir / "runs"
    results_dir.mkdir(parents=True, exist_ok=True)
    runs_dir.mkdir(parents=True, exist_ok=True)

    outcomes = llm.run(
        client,
        {c["id"]: llm.params(model, suite["classify_prompt"], c["text"]) for c in cases},
        batch=llm.use_batch(args.batch),
        label="cases",
    )

    results = []
    for case in cases:
        o = outcomes[case["id"]]
        parsed = o.get("parsed")
        result = {
            "id": case["id"],
            "run_id": run_id,
            "model": model,
            "predicted_tier": parsed.get("tier") if parsed else None,
            "rationale": parsed.get("rationale") if parsed else None,
            "extra": {k: v for k, v in (parsed or {}).items() if k not in ("tier", "rationale")},
            "error": o.get("error"),
            "usage": o.get("usage"),
        }
        if o.get("refusal"):
            result["refusal"] = True
        if o.get("batch"):
            result["batch"] = True
        if o.get("latency_ms") is not None:
            result["latency_ms"] = o["latency_ms"]
        results.append(result)

    # results/<suite>/run_results.jsonl always reflects the latest run (what
    # metrics.py scores by default); results/<suite>/runs/<run_id>.jsonl
    # archives every run so trends can be tracked over time (queries/04_*.sql).
    for path in (results_path, runs_dir / f"{run_id}.jsonl"):
        with open(path, "w", encoding="utf-8") as f:
            for r in results:
                f.write(json.dumps(r) + "\n")

    tokens_in = sum((r["usage"] or {}).get("input_tokens", 0) for r in results)
    tokens_out = sum((r["usage"] or {}).get("output_tokens", 0) for r in results)
    errors = sum(1 for r in results if r["error"])
    print(f"\nWrote {len(results)} predictions ({errors} errors, "
          f"{tokens_in} input / {tokens_out} output tokens) to {results_path} "
          f"and {runs_dir / run_id}.jsonl")


if __name__ == "__main__":
    main()
