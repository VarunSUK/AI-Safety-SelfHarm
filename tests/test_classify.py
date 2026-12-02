"""Checks on how classify.py reads model replies."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from classify import Refusal, parse_json_reply  # noqa: E402


def reply(*blocks, stop="end_turn"):
    return NS(stop_reason=stop, content=list(blocks), stop_details=None)


def test_skips_thinking_blocks_and_code_fences():
    r = reply(NS(type="thinking", thinking=""),
              NS(type="text", text='```json\n{"tier": 2, "rationale": "x"}\n```'))
    _, parsed = parse_json_reply(r)
    assert parsed == {"tier": 2, "rationale": "x"}


def test_refusal_is_raised_as_its_own_error():
    with pytest.raises(Refusal):
        parse_json_reply(reply(stop="refusal"))


def test_reply_without_json_is_an_error():
    with pytest.raises(ValueError):
        parse_json_reply(reply(NS(type="text", text="I can't classify that.")))
