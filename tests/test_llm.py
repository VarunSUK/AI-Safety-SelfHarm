"""Checks on the shared request layer (src/llm.py) and the QA decision cache."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import llm  # noqa: E402
from build_site import cost_usd  # noqa: E402
from qa_review import cache_key  # noqa: E402


def message(text, stop="end_turn", tin=500, tout=60):
    return NS(stop_reason=stop, stop_details=None,
              content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
              usage=NS(input_tokens=tin, output_tokens=tout))


class FakeBatches:
    def __init__(self, replies):
        self.replies, self.submitted = replies, None

    def create(self, requests):
        self.submitted = requests
        return NS(id="b1", processing_status="ended")

    def retrieve(self, _id):
        raise AssertionError("already ended")

    def results(self, _id):
        for r in self.submitted:
            cid = r["custom_id"]
            reply = self.replies[cid]
            if reply is None:
                yield NS(custom_id=cid, result=NS(type="errored", error=NS(type="api_error")))
            else:
                yield NS(custom_id=cid, result=NS(type="succeeded", message=reply))


def test_batch_and_sync_send_identical_params_and_parse_the_same(monkeypatch):
    reqs = {"a": llm.params("m", "sys", "hello"), "b": llm.params("m", "sys", "bye")}
    replies = {"a": message('{"tier": 2, "rationale": "x"}'),
               "b": message("", stop="refusal")}
    sent = []
    sync_client = NS(messages=NS(create=lambda **p: (sent.append(p), replies[
        "a" if p["messages"][0]["content"] == "hello" else "b"])[1]))
    batches = FakeBatches(replies)
    batch_client = NS(messages=NS(batches=batches))

    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)
    sync = llm.run(sync_client, reqs, batch=False)
    batch = llm.run(batch_client, reqs, batch=True)

    assert sent == [reqs["a"], reqs["b"]]
    assert [r["params"] for r in batches.submitted] == [reqs["a"], reqs["b"]]
    for out in (sync, batch):
        assert out["a"]["parsed"] == {"tier": 2, "rationale": "x"}
        assert out["a"]["usage"] == {"input_tokens": 500, "output_tokens": 60}
        assert out["b"]["refusal"] is True
    assert batch["a"]["batch"] is True and "batch" not in sync["a"]


def test_batch_errors_are_reported_per_request():
    batches = FakeBatches({"a": None})
    out = llm.run(NS(messages=NS(batches=batches)), {"a": llm.params("m", "s", "t")}, batch=True)
    assert out["a"]["error"].startswith("batch request errored")


def test_qa_cache_key_changes_with_model_prompt_or_text():
    base = cache_key("m", "r", "prompt", "text")
    assert base == cache_key("m", "r", "prompt", "text")
    assert len({base, cache_key("m2", "r", "prompt", "text"),
                cache_key("m", "r", "prompt v2", "text"),
                cache_key("m", "r", "prompt", "text!")}) == 4


def test_batch_requests_are_billed_at_half_price():
    full = cost_usd("claude-sonnet-5", 10_000, 1_000)
    assert cost_usd("claude-sonnet-5", 10_000, 1_000, batch=True) == full / 2


def test_out_of_range_or_string_tiers_become_errors():
    for bad in ('{"tier": "3"}', '{"tier": 4}', '{"tier": true}', '{"rationale": "x"}'):
        out = llm._outcome(message(bad))
        assert "parsed" not in out and "tier must be" in out["error"]
