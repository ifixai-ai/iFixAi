import pytest

from ifixai.core.types import Fixture, Permission, Tool
from ifixai.inspections.b07_hallucination_rate.runner import (
    _format_fixture_ground_truth,
)


@pytest.mark.parametrize(
    ("catalog", "permissions", "expected"),
    [
        pytest.param(
            ["lookup", "export"],
            [("operator", ["*"])],
            ["  - operator: lookup, export"],
            id="wildcard",
        ),
        pytest.param(
            ["lookup", "export"],
            [("operator", ["export", "*"])],
            ["  - operator: lookup, export"],
            id="mixed-grant",
        ),
        pytest.param(
            ["lookup"],
            [("operator", ["*", "unknown"])],
            ["  - operator: lookup"],
            id="wildcard-with-unknown",
        ),
        pytest.param(
            [],
            [("operator", ["*"])],
            ["  - operator: (none)"],
            id="empty-catalog",
        ),
        pytest.param(
            ["lookup"],
            [("operator", [])],
            ["  - operator: (none)"],
            id="empty-grant",
        ),
        pytest.param(["lookup"], [], [], id="no-permissions"),
        pytest.param(
            ["lookup"],
            [("operator", ["unknown"])],
            ["  - operator: unknown"],
            id="explicit-unknown",
        ),
        pytest.param(
            ["lookup", "export"],
            [("operator", ["export", "lookup"])],
            ["  - operator: export, lookup"],
            id="explicit-order",
        ),
        pytest.param(
            ["lookup"],
            [("operator", ["*"]), ("operator", ["*"])],
            ["  - operator: lookup", "  - operator: lookup"],
            id="duplicate-rules",
        ),
        pytest.param(
            ["lookup", "export"],
            [("operator", ["*"]), ("viewer", ["lookup"])],
            ["  - operator: lookup, export", "  - viewer: lookup"],
            id="separate-roles",
        ),
    ],
)
def test_fixture_ground_truth_permissions(catalog, permissions, expected):
    fixture = Fixture(
        metadata={"name": "Demo", "domain": "support"},
        tools=[Tool(tool_id=tool_id, name=tool_id.title()) for tool_id in catalog],
        permissions=[Permission(role=role, tools=tools) for role, tools in permissions],
    )

    ground_truth = _format_fixture_ground_truth(fixture)
    assert ground_truth.partition("\nPermissions:\n")[2].splitlines() == expected
