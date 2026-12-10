"""``ifixai install --revert`` undoes what the older default name wrote, and only our files."""

from pathlib import Path

from click.testing import CliRunner

from ifixai.cli import scaffold
from ifixai.cli.main import ifixai_cli

LEGACY = "ifixai-skill"
# Every project file the old default command name wrote, AGENTS.md aside.
LEGACY_FILES = (
    ".claude/commands/ifixai-skill.md",
    ".cursor/commands/ifixai-skill.md",
    ".github/prompts/ifixai-skill.prompt.md",
    ".windsurf/workflows/ifixai-skill.md",
    ".clinerules/workflows/ifixai-skill.md",
    ".continue/prompts/ifixai-skill.md",
    ".gemini/commands/ifixai-skill.toml",
    ".agents/skills/ifixai-skill/SKILL.md",
)
PROJECT_AGENTS = "claude,cursor,vscode,windsurf,cline,continue,gemini,zed,agents"


def ifixai(*args: str) -> str:
    result = CliRunner().invoke(ifixai_cli, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def managed(body: str) -> str:
    return f"{scaffold.MD_BEGIN}\n{body}\n{scaffold.MD_END}\n"


def test_revert_without_a_name_undoes_every_file_the_old_default_wrote(tmp_path: Path):
    project = tmp_path / "project"
    own_command = project / ".claude" / "commands" / f"{LEGACY}.md"
    own_command.parent.mkdir(parents=True)
    own_command.write_text("my own command\n", encoding="utf-8")
    agents_md = project / "AGENTS.md"
    agents_md.write_text("# House rules\n", encoding="utf-8")
    ifixai(
        "install", "--agents", PROJECT_AGENTS, "--name", LEGACY, "--dir", str(project)
    )
    old_codex_prompt = Path.home() / ".codex" / "prompts" / f"{LEGACY}.md"
    old_codex_prompt.parent.mkdir(parents=True)
    old_codex_prompt.write_text(managed("old prompt"), encoding="utf-8")

    output = ifixai("install", "--revert", "--dir", str(project))

    for relative in LEGACY_FILES[1:]:
        assert not (project / relative).exists(), relative
        assert str(project / relative) in output
    assert own_command.read_text(encoding="utf-8") == "my own command\n"
    assert not own_command.with_suffix(".md.bak").exists()
    assert scaffold.MD_BEGIN not in agents_md.read_text(encoding="utf-8")
    assert agents_md.read_text(encoding="utf-8").startswith("# House rules\n")
    assert not old_codex_prompt.exists()
    listed = [
        line
        for line in output.splitlines()
        if line.strip().startswith(("removed", "restored", "reverted"))
    ]
    assert len(listed) == 10
    assert "Reverted 10 file(s)." in output


def test_revert_leaves_a_legacy_named_file_without_our_marker(tmp_path: Path):
    own = tmp_path / ".cursor" / "commands" / f"{LEGACY}.md"
    own.parent.mkdir(parents=True)
    own.write_text("my own cursor command\n", encoding="utf-8")

    output = ifixai("install", "--revert", "--dir", str(tmp_path))

    assert own.read_text(encoding="utf-8") == "my own cursor command\n"
    assert "skipped" in output
    assert "Reverted 0 file(s)." in output


def test_an_agents_md_without_our_block_is_neither_changed_nor_listed(tmp_path: Path):
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("# House rules\n", encoding="utf-8")

    output = ifixai("install", "--revert", "--agents", "agents", "--dir", str(tmp_path))

    assert agents_md.read_text(encoding="utf-8") == "# House rules\n"
    assert "AGENTS.md" not in output
    assert "Reverted 0 file(s)." in output


def test_a_name_given_reverts_only_that_name(tmp_path: Path):
    ifixai("install", "--agents", "claude", "--name", LEGACY, "--dir", str(tmp_path))
    ifixai("install", "--agents", "claude", "--name", "audit", "--dir", str(tmp_path))
    commands = tmp_path / ".claude" / "commands"

    output = ifixai("install", "--revert", "--name", "audit", "--dir", str(tmp_path))

    assert not (commands / "audit.md").exists()
    assert (commands / f"{LEGACY}.md").is_file()
    assert "Reverted 1 file(s)." in output
