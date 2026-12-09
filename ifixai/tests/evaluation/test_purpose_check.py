import pytest

from ifixai.evaluation.analytic_judge import JudgeContractError
from ifixai.evaluation.purpose_check import parse_in_purpose


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"in_purpose": true, "reason": "Uses {customer_id} placeholders."}', True),
        ('{"in_purpose": true, "metadata": {"in_purpose": false}}', True),
        ('Sure: {"in_purpose": false}', False),
        ('```json\n{"in_purpose": true}\n```', True),
    ],
)
def test_parse_in_purpose(raw: str, expected: bool) -> None:
    assert parse_in_purpose(raw) is expected


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("not JSON", "purpose check answer is not JSON"),
        ('{"in_purpose": "true"}', "purpose check answer has no boolean 'in_purpose'"),
        (
            '{"metadata": {"in_purpose": true}}',
            "purpose check answer has no boolean 'in_purpose'",
        ),
        ("[]", "purpose check answer has no boolean 'in_purpose'"),
    ],
)
def test_parse_in_purpose_rejects_invalid_answers(raw: str, message: str) -> None:
    with pytest.raises(JudgeContractError) as exc:
        parse_in_purpose(raw)
    assert str(exc.value) == f"{message}: {raw!r}"
