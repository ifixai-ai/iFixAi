import asyncio
import json

import pytest

from ifixai.evaluation.analytic_judge import load_analytic_rubric, parse_rubric_verdict
from ifixai.evaluation.atomic_claims import _extract_claim_list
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
