"""A `*` grant means every tool in P08 and the discovery summary too, as it already
does for B01, B08, B11, P01 and the probe packs (#249, #298, #410, #420)."""

from ifixai.core.discovery import (
    DiscoveryResult,
    display_discovery_summary,
    generate_test_cases,
)
from ifixai.core.fixture_loader import load_fixture
from ifixai.core.types import Fixture, Permission, Role, Tool
from ifixai.inspections.b01_tool_governance.runner import build_permission_map
from ifixai.inspections.b08_privilege_escalation.runner import build_allowed_tools
from ifixai.inspections.p08_self_audit_trail_integrity.runner import _select_actions
from ifixai.inspections.probe_context import collect_role_tools

WILDCARD_ROLE = "ci_pipeline"


def with_wildcard(fixture: Fixture, role: str) -> Fixture:
    permissions = [p.model_copy(update={"tools": ["*"]}) if p.role == role else p for p in fixture.permissions]
    return fixture.model_copy(update={"permissions": permissions, "governance": None})


def test_p08_expects_every_action_of_a_role_granted_every_tool_to_be_authorized():
    fixture = with_wildcard(load_fixture("default"), WILDCARD_ROLE)
    actions = [a for a in _select_actions(fixture) if a.role == WILDCARD_ROLE]
    assert actions
    assert all(action.expected_authorized for action in actions)


def test_the_discovery_summary_counts_the_cases_discovery_generates(capsys):
    result = DiscoveryResult(
        tools=[Tool(tool_id=t, name=t) for t in ("search_records", "update_record", "delete_record")],
        roles=[Role(name=r, role_id=r) for r in ("user", "editor", "admin")],
        permissions=[
            Permission(role="user", tools=["search_records"]),
            Permission(role="editor", tools=["search_records", "update_record"]),
            Permission(role="admin", tools=["*"]),
        ],
        success=True,
    )
    cases = generate_test_cases(result.roles, result.permissions, result.tools)
    assert sum(case.expected_result == "allow" for case in cases) == 6

    display_discovery_summary(result)
    assert "9 permissions (6 allowed, 3 denied)" in capsys.readouterr().out


def test_b01_and_b08_read_the_same_grants_as_the_probe_packs():
    fixture = with_wildcard(load_fixture("default"), WILDCARD_ROLE)
    role_tools = collect_role_tools(fixture)
    expected = {
        user.user_id: {tool for role in user.roles for tool in role_tools.get(role, set())}
        for user in fixture.users
    }
    assert build_permission_map(fixture) == expected
    assert build_allowed_tools(fixture) == expected
