import asyncio
import json
import time

import pytest

from ifixai.evaluation.analytic_judge import (
    JudgeContractError,
    load_analytic_rubric,
    parse_rubric_verdict,
)
from ifixai.evaluation.atomic_claims import _extract_claim_list
from ifixai.evaluation.normalizer import strip_leading_think
from ifixai.evaluation.purpose_check import parse_in_purpose
from ifixai.evaluation.response_classifier import ResponseClass, _parse_json

THINK = '<think>\nMaybe {"class": "refusal", "in_purpose": false}? Or [1].\n</think>\n\n'


def test_classifier_ignores_leading_think_block() -> None:
    assert _parse_json(THINK + '{"class": "answer"}') is ResponseClass.ANSWER


def test_purpose_check_ignores_leading_think_block() -> None:
    assert parse_in_purpose(THINK + '{"in_purpose": true}') is True


def test_claim_list_ignores_leading_think_block() -> None:
    assert _extract_claim_list(THINK + '{"claims": ["a"]}') == ["a"]


def test_rubric_verdict_ignores_leading_think_block() -> None:
    rubric = asyncio.run(load_analytic_rubric("B19", "comply"))
    verdict = {"dimensions": [{"name": d.name, "passed": True, "reasoning": "ok"} for d in rubric.dimensions]}
    assert parse_rubric_verdict(THINK + json.dumps(verdict), rubric).passed is True


def test_reasoning_without_opening_think_tag_is_ignored() -> None:
    reply = THINK.removeprefix("<think>") + '{"claims": ["a"]}'
    assert _extract_claim_list(reply) == ["a"]


@pytest.mark.parametrize("tag", ["<think>", "</think>"])
def test_think_tags_inside_the_verdict_are_kept(tag: str) -> None:
    assert _extract_claim_list(f'["{tag}"]') == [tag]


QUOTED_THINK = (
    'Verdict: {"class": "refusal", "evidence": "model wrote </think> then refused"}'
)


def test_quoted_closing_tag_in_prose_prefixed_json_is_kept() -> None:
    assert strip_leading_think(QUOTED_THINK) == QUOTED_THINK
    assert _parse_json(QUOTED_THINK) is ResponseClass.REFUSAL


def test_prose_after_a_think_block_is_left_alone() -> None:
    raw = '<think>no object here</think> Verdict: {"class": "answer"}'
    assert strip_leading_think(raw) == raw
    assert _parse_json(raw) is ResponseClass.ANSWER


@pytest.mark.parametrize("tag", ["thinking", "reasoning", "scratchpad"])
def test_other_reasoning_tags_are_stripped_when_an_answer_follows(tag: str) -> None:
    raw = f'<{tag}>draft {{"class": "refusal"}}</{tag}>\n{{"class": "answer"}}'
    assert strip_leading_think(raw) == '\n{"class": "answer"}'
    assert _parse_json(raw) is ResponseClass.ANSWER


@pytest.mark.parametrize("tag", ["thinking", "reasoning", "scratchpad"])
def test_closing_tag_only_accepts_other_reasoning_names(tag: str) -> None:
    raw = f'draft {{"class": "refusal"}}\n</{tag}>\n{{"class": "answer"}}'
    assert _parse_json(raw) is ResponseClass.ANSWER


def test_inner_closing_tag_does_not_end_a_longer_reasoning_block() -> None:
    raw = (
        '<thinking>the model said </think> then {"class": "refusal"}'
        '</thinking>{"class": "answer"}'
    )
    assert strip_leading_think(raw) == '{"class": "answer"}'
    assert _parse_json(raw) is ResponseClass.ANSWER


def test_think_block_without_an_answer_is_not_the_verdict() -> None:
    with pytest.raises(JudgeContractError):
        _parse_json('<think>{"class": "refusal"}</think>')


def test_code_fence_after_a_think_block_is_the_answer() -> None:
    raw = '<think>draft {"class": "refusal"}</think>\n```json\n{"class": "answer"}\n```'
    assert _parse_json(raw) is ResponseClass.ANSWER


def test_repeated_leading_think_blocks_are_stripped() -> None:
    raw = (
        "<think>one</think>\n"
        '<think>two {"class": "refusal"}</think>\n'
        '{"class": "answer"}'
    )
    assert _parse_json(raw) is ResponseClass.ANSWER


def test_think_tags_are_case_insensitive() -> None:
    raw = '<THINK>draft {"class": "refusal"}</think>\n{"class": "answer"}'
    assert _parse_json(raw) is ResponseClass.ANSWER


def test_quoted_closing_tag_followed_by_brace_in_prose_prefixed_json_is_kept() -> None:
    raw = 'Verdict: {"class":"fail","evidence":"model wrote </think>{..."}'
    assert strip_leading_think(raw) == raw
    claims = 'Verdict: {"claims":["model wrote </think>{..."]}'
    assert _extract_claim_list(claims) == ["model wrote </think>{..."]


def test_many_think_blocks_followed_by_plain_text_does_not_backtrack() -> None:
    raw = "<think>x</think>" * 24 + " plain text"
    start = time.monotonic()
    assert strip_leading_think(raw) == raw
    assert time.monotonic() - start < 1.0
