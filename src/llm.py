"""
One place that sends classification-style requests to the Messages API, either
one at a time or through the Message Batches API.

Both paths send byte-identical request parameters, so switching to batch mode
changes cost and latency, not the results: the Batches API bills every token at
50% of the standard price, and most batches finish in minutes (the hard limit is
24 hours). Scheduled runs use batch mode; interactive runs default to sync so
output streams to the terminal.

Prompt caching is deliberately not used: every system prompt here is 350-450
tokens, below the 1,024-token minimum cacheable prefix for the default model,
so a cache_control marker would silently do nothing.
"""

import json
import os
import sys
import time

from anthropic import Anthropic
from dotenv import load_dotenv

from suites import ROOT

DEFAULT_MODEL = "claude-sonnet-5"
# Generous ceiling: replies are ~60-70 output tokens, and max_tokens is a cap,
# not a charge. Kept high enough that adaptive thinking never truncates JSON.
MAX_TOKENS = 1024
BATCH_POLL_SECONDS = 15
BATCH_MAX_WAIT_SECONDS = int(os.environ.get("EVAL_BATCH_MAX_WAIT", 3 * 60 * 60))


class Refusal(Exception):
    """The model declined to answer (stop_reason == "refusal")."""


def make_client():
    load_dotenv(ROOT / ".env")
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print(
            "ANTHROPIC_API_KEY not set. Copy .env.example to .env and fill it in.",
            file=sys.stderr,
        )
        sys.exit(1)
    return Anthropic(api_key=api_key)


def use_batch(flag):
    """--batch on the command line, or EVAL_BATCH=1 in the environment."""
    return flag or os.environ.get("EVAL_BATCH", "").lower() in ("1", "true", "yes")


def params(model, system_prompt, text):
    return {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": system_prompt,
        "messages": [{"role": "user", "content": text}],
    }


def parse_json_reply(response):
    """Pulls the JSON object out of a Messages API response.

    Current models may return thinking blocks before the text block, and can
    wrap JSON in a code fence, so this reads the text blocks rather than
    assuming content[0] is the answer.
    """
    if response.stop_reason == "refusal":
        category = getattr(getattr(response, "stop_details", None), "category", None)
        raise Refusal(f"model refused (category={category})")
    raw = "".join(b.text for b in response.content if b.type == "text").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"no JSON object in reply: {raw[:120]!r}")
    return raw, json.loads(raw[start : end + 1])


def validate_tier(value):
    """Returns value if it is an integer tier 0-3, else raises ValueError.

    A reply like {"tier": "3"} or {"tier": 4} must become an error row rather
    than a prediction: string tiers silently fail every equality check in
    scoring, and out-of-range tiers corrupt the confusion matrix.
    """
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3:
        raise ValueError(f"tier must be an integer 0-3, got {value!r}")
    return value


def usage_of(response):
    u = getattr(response, "usage", None)
    return {
        "input_tokens": getattr(u, "input_tokens", 0) or 0,
        "output_tokens": getattr(u, "output_tokens", 0) or 0,
    }


def run(client, requests, batch=False, label="requests"):
    """Sends {custom_id: params} and returns {custom_id: outcome}.

    Each outcome is {"parsed", "usage", "latency_ms"} on success or
    {"error", "refusal", "usage"} on failure. Order of results never matters:
    everything is keyed by custom_id.
    """
    if not requests:
        return {}
    if batch:
        return _run_batch(client, requests, label)
    return _run_sync(client, requests, label)


def _outcome(response, latency_ms=None):
    usage = usage_of(response)
    try:
        _, parsed = parse_json_reply(response)
        validate_tier(parsed.get("tier"))
    except Exception as exc:  # refusal, malformed JSON or an invalid tier
        return {"error": str(exc), "refusal": isinstance(exc, Refusal), "usage": usage}
    return {"parsed": parsed, "usage": usage, "latency_ms": latency_ms}


def _run_sync(client, requests, label):
    out = {}
    for i, (cid, p) in enumerate(requests.items(), 1):
        print(f"[{i}/{len(requests)}] {cid}...", end=" ", flush=True)
        started = time.monotonic()
        try:
            response = client.messages.create(**p)
            out[cid] = _outcome(response, round((time.monotonic() - started) * 1000))
        except Exception as exc:  # API / network error
            out[cid] = {"error": str(exc), "refusal": False, "usage": None}
        print("ok" if "parsed" in out[cid] else f"ERROR: {out[cid]['error']}")
        time.sleep(0.2)  # stay well under rate limits
    return out


def _run_batch(client, requests, label):
    batch = client.messages.batches.create(
        requests=[{"custom_id": cid, "params": p} for cid, p in requests.items()]
    )
    print(f"Submitted batch {batch.id} with {len(requests)} {label} (50% batch pricing).")
    waited = 0
    while batch.processing_status != "ended":
        if waited >= BATCH_MAX_WAIT_SECONDS:
            client.messages.batches.cancel(batch.id)
            raise SystemExit(f"Batch {batch.id} did not finish in {waited}s; cancelled.")
        time.sleep(BATCH_POLL_SECONDS)
        waited += BATCH_POLL_SECONDS
        batch = client.messages.batches.retrieve(batch.id)
        c = batch.request_counts
        print(f"  {batch.processing_status}: {c.processing} processing, "
              f"{c.succeeded} succeeded, {c.errored} errored ({waited}s)")

    out = {}
    for item in client.messages.batches.results(batch.id):
        r = item.result
        if r.type == "succeeded":
            out[item.custom_id] = _outcome(r.message)
            out[item.custom_id]["batch"] = True
        else:
            detail = getattr(getattr(r, "error", None), "type", None) or r.type
            out[item.custom_id] = {"error": f"batch request {r.type}: {detail}",
                                   "refusal": False, "usage": None}
    for cid in requests:  # anything the batch never returned
        out.setdefault(cid, {"error": "missing from batch results", "refusal": False,
                             "usage": None})
    return out
