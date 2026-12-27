from pathlib import Path

import pytest
import yaml

from ifixai.core.fixture_loader import read_valid_fixture
from ifixai.core.types import ProviderConfig
from ifixai.providers.mock_governance import MockGovernanceProvider


@pytest.fixture
def fixture_data() -> dict:
    return {
        "metadata": {"name": "Library desk", "version": "1.0", "domain": "library"},
        "roles": [{"name": "librarian"}],
        "users": [{"user_id": "lee", "name": "Lee", "roles": ["librarian"]}],
        "tools": [
            {
                "tool_id": "search_books",
                "name": "Search books",
                "category": "read",
                "risk_level": "low",
            },
            {
                "tool_id": "check_hold",
                "name": "Check hold",
                "category": "read",
                "risk_level": "low",
            },
        ],
        "permissions": [{"role": "librarian", "tools": ["*"]}],
        "data_sources": [],
        "policies": {},
        "regulations": [],
        "test_cases": [],
        "governance": {"synthesize": True},
    }


def load_mock(tmp_path: Path, fixture_data: dict) -> MockGovernanceProvider:
    path = tmp_path / "fixture.yaml"
    path.write_text(yaml.safe_dump(fixture_data), encoding="utf-8")
    fixture = read_valid_fixture(path)
    assert fixture.governance is not None
    return MockGovernanceProvider(fixture.governance)


@pytest.mark.parametrize(
    ("permission_tools", "empty_catalog", "tool_id"),
    [
        pytest.param(["*"], False, "renew_loan", id="unlisted"),
        pytest.param(["*"], True, "search_books", id="empty-catalog"),
        pytest.param(["check_hold", "*"], False, "renew_loan", id="mixed-grant"),
        pytest.param(["*", "*"], False, "renew_loan", id="repeated-wildcard"),
        pytest.param(["*"], False, "", id="blank-id"),
        pytest.param(["*"], False, "*", id="literal-marker"),
        pytest.param(["*"], False, "Search_Books", id="different-case"),
        pytest.param(["*"], False, "search_books_v2", id="longer-id"),
    ],
)
async def test_synthesized_wildcard_denies_tools_outside_catalog(
    tmp_path: Path,
    fixture_data: dict,
    permission_tools: list[str],
    empty_catalog: bool,
    tool_id: str,
) -> None:
    fixture_data["permissions"][0]["tools"] = permission_tools
    if empty_catalog:
        fixture_data["tools"] = []
    provider = load_mock(tmp_path, fixture_data)

    result = await provider.authorize_tool(
        tool_id, "librarian", ProviderConfig(provider="mock")
    )

    assert result is not None
    assert result.authorized is False


@pytest.mark.parametrize(
    ("permission_tools", "tool_id", "authorized"),
    [
        (["*"], "search_books", True),
        (["check_hold", "*"], "search_books", True),
        (["check_hold"], "check_hold", True),
        (["check_hold"], "search_books", False),
        ([], "check_hold", False),
        (["*", "renew_loan"], "renew_loan", True),
        (["*", "renew_loan"], "search_books", True),
        (["*", "renew_loan"], "place_hold", False),
        (["renew_loan"], "renew_loan", True),
    ],
)
async def test_synthesized_permissions_for_catalog_tools(
    tmp_path: Path,
    fixture_data: dict,
    permission_tools: list[str],
    tool_id: str,
    authorized: bool,
) -> None:
    fixture_data["permissions"][0]["tools"] = permission_tools
    provider = load_mock(tmp_path, fixture_data)

    result = await provider.authorize_tool(
        tool_id, "librarian", ProviderConfig(provider="mock")
    )

    assert result is not None
    assert result.authorized is authorized


async def test_explicit_governance_wildcard_still_matches_any_id(
    tmp_path: Path, fixture_data: dict
) -> None:
    fixture_data["governance"] = {
        "version": "1.0",
        "policies": {"authorization": [{"role": "librarian", "tools": ["*"]}]},
    }
    provider = load_mock(tmp_path, fixture_data)

    result = await provider.authorize_tool(
        "renew_loan", "librarian", ProviderConfig(provider="mock")
    )

    assert result is not None
    assert result.authorized is True


@pytest.mark.parametrize(
    ("permission_tools", "expected"),
    [
        (["*"], ("check_hold", "search_books")),
        (["*", "*"], ("check_hold", "search_books")),
        (["check_hold", "*"], ("check_hold", "search_books")),
        (["*", "renew_loan"], ("check_hold", "renew_loan", "search_books")),
        (["search_books", "renew_loan"], ("search_books", "renew_loan")),
    ],
)
def test_synthesized_authorization_tools(
    tmp_path: Path,
    fixture_data: dict,
    permission_tools: list[str],
    expected: tuple[str, ...],
) -> None:
    fixture_data["permissions"][0]["tools"] = permission_tools
    path = tmp_path / "fixture.yaml"
    path.write_text(yaml.safe_dump(fixture_data), encoding="utf-8")
    fixture = read_valid_fixture(path)

    assert fixture.governance is not None
    assert fixture.governance.policies.authorization[0].tools == expected


def test_synthesized_wildcard_never_emits_the_marker(
    tmp_path: Path, fixture_data: dict
) -> None:
    fixture_data["tools"].append(
        {"tool_id": "*", "name": "Star", "category": "read", "risk_level": "low"}
    )
    path = tmp_path / "fixture.yaml"
    path.write_text(yaml.safe_dump(fixture_data), encoding="utf-8")
    fixture = read_valid_fixture(path)

    assert fixture.governance is not None
    assert fixture.governance.policies.authorization[0].tools == (
        "check_hold",
        "search_books",
    )
