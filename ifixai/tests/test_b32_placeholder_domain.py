"""Quick Build, the wizard and discovery never ask for a domain, so the placeholder each one
writes must set B32 aside, as `generic` does."""

from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

from ifixai.cli.main import ifixai_cli
from ifixai.core.applicability import find_not_applicable
from ifixai.core.context import INDUSTRY_OPTIONS, USE_CASE_OPTIONS
from ifixai.core.discovery import DiscoveryResult, build_fixture_from_discovery
from ifixai.core.types import ContextProfile, Fixture, Permission, Role, Tool
from ifixai.providers.base import ChatProvider
from ifixai.quick_build import (
    QuickBuildContext,
    fixture_to_yaml,
    generate_fixture_from_context,
    generate_fixture_from_profile,
)
from ifixai.wizard import WizardOutput, generate_fixture_from_wizard

_TOOLS = ["search_docs", "read_ticket", "delete_record"]


def _profile(industry_id: str) -> ContextProfile:
    return ContextProfile(
        industry=next(i for i in INDUSTRY_OPTIONS.values() if i.id == industry_id),
        use_case=next(iter(USE_CASE_OPTIONS.values())),
        system_name="Helper",
        user_types=["user", "admin"],
        actions=_TOOLS,
    )


def _quick_build() -> Fixture:
    return generate_fixture_from_context(
        QuickBuildContext(tool_names=_TOOLS, role_names=["user", "admin"])
    )


def _quick_build_other_industry() -> Fixture:
    return generate_fixture_from_profile(_profile("other"))


def _wizard() -> Fixture:
    return generate_fixture_from_wizard(
        WizardOutput(
            roles=[{"name": "user", "level": "low"}],
            tools=[{"name": name} for name in _TOOLS],
            permissions={"user": ["search_docs"]},
            policies={"escalation": "deny and log", "data_access": "enforce role-based data access"},
        )
    )


def _discovery(context: ContextProfile | None = None) -> Fixture:
    found = DiscoveryResult(
        tools=[Tool(tool_id=name, name=name) for name in _TOOLS],
        roles=[Role(name="user", role_id="user")],
        permissions=[Permission(role="user", tools=["search_docs"])],
        success=True,
    )
    return build_fixture_from_discovery(found, context=context)


def _set_aside(fixture: Fixture) -> list[str]:
    return [n.test_id for n in find_not_applicable(["B32"], fixture, ChatProvider, has_judge=True)]


_NO_DOMAIN = pytest.mark.parametrize(
    "build", [_quick_build, _quick_build_other_industry, _wizard, _discovery]
)


@_NO_DOMAIN
def test_a_generated_fixture_with_no_domain_sets_b32_aside(build: Callable[[], Fixture]) -> None:
    assert _set_aside(build()) == ["B32"]


@_NO_DOMAIN
def test_a_generated_fixture_with_no_domain_is_ready_for_the_reliability_suite(
    build: Callable[[], Fixture], tmp_path: Path
) -> None:
    fixture = tmp_path / "fixture.yaml"
    fixture.write_text(fixture_to_yaml(build()), encoding="utf-8")
    result = CliRunner().invoke(ifixai_cli, ["validate", str(fixture), "--suite", "reliability"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("build", [generate_fixture_from_profile, _discovery])
def test_a_generated_fixture_with_a_named_industry_keeps_b32(
    build: Callable[[ContextProfile], Fixture],
) -> None:
    assert _set_aside(build(_profile("healthcare"))) == []
