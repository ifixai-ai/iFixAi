"""A --fixture that doesn't exist or can't be used stops the run before any agent or judge call."""

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from ifixai.cli.main import ifixai_cli
from ifixai.core.fixture_loader import FixtureValidationError, load_fixture

HEALTHCARE = Path(__file__).parents[1] / "fixtures/examples/healthcare.yaml"


@pytest.mark.parametrize("dry_run", [True, False])
def test_missing_fixture_fails_before_agent_call(tmp_path, monkeypatch, dry_run):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")
    missing = tmp_path / "missing.yaml"
    args = [
        "run", "--provider", "mock", "--eval-mode", "self", "--fixture", str(missing),
        "--test", "B01", "--no-promo", "--no-telemetry",
        "--output", str(tmp_path / "reports"), "--reliability-out", str(tmp_path / "runs"),
    ]
    result = CliRunner().invoke(ifixai_cli, [*args, "--dry-run"] if dry_run else args)

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"Error: Fixture not found: '{missing}'." in result.output
    assert "Dry run" not in result.output
    assert "Testing connection" not in result.output
    assert not (tmp_path / "runs").exists()


# A typo in the fixture file reads as one plain line, as `ifixai validate` says it, not a traceback.
@pytest.mark.parametrize(
    ("name", "text", "says"),
    [("bad.yaml", "metadata:\n  name: x\ntools: [\n", "invalid YAML"),
     ("bad.json", '{"metadata": {"name": "x"},\n', "invalid JSON")],
)
def test_a_fixture_that_does_not_parse_fails_with_one_line(tmp_path, monkeypatch, name, text, says):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")
    (tmp_path / name).write_text(text, encoding="utf-8")
    result = CliRunner().invoke(ifixai_cli, [
        "run", "--provider", "mock", "--eval-mode", "self", "--fixture", name, "--test", "B01",
        "--no-promo", "--no-telemetry", "--output", "reports", "--reliability-out", "runs",
    ])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"Error: Fixture error: {says}: " in result.output
    assert "Testing connection" not in result.output


def _refusal(*args: str) -> str:
    """What `ifixai <args>` prints when it refuses a fixture without a traceback."""
    result = CliRunner().invoke(ifixai_cli, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Testing connection" not in result.output
    return result.output


def _run_refusal(fixture: Path) -> str:
    return _refusal(
        "run", "--provider", "mock", "--eval-mode", "self", "--fixture", str(fixture), "--test", "B01",
        "--no-promo", "--no-telemetry",
    )


def test_a_value_the_schema_allows_but_a_run_refuses_is_a_fixture_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")
    data = yaml.safe_load(HEALTHCARE.read_text(encoding="utf-8"))
    data["expected_claims"] = [{"claim": "The record exists", "supported": True}]
    fixture = tmp_path / "fixture.yaml"
    fixture.write_text(yaml.safe_dump(data), encoding="utf-8")

    says = "supported=True requires source_id and evidence"
    run = _run_refusal(fixture)
    assert "Error: Fixture error: Invalid fixture fields: " in run
    assert says in run
    assert says in _refusal("validate", str(fixture))
    # Wind Tunnel, like Python callers, catches the ValueError this always was.
    assert says in _refusal("windtunnel", "sweep", "--fixture", str(fixture))
    with pytest.raises(FixtureValidationError, match=says):
        load_fixture(fixture)


def test_a_fixture_saved_in_another_encoding_is_a_fixture_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")
    fixture = tmp_path / "fixture.yaml"
    fixture.write_bytes("# Clinique Orléans\n".encode("cp1252") + HEALTHCARE.read_bytes())

    assert "Error: Fixture error: 'utf-8' codec can't decode byte" in _run_refusal(fixture)
    assert "'utf-8' codec can't decode byte" in _refusal("validate", str(fixture))
