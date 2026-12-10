"""The suite runs every command against a throwaway home, never the developer's own."""

import os
from pathlib import Path

import pytest

from ifixai.cli import user_skill


def test_every_folder_the_skill_touches_is_under_pytests_temp(
    tmp_path_factory: pytest.TempPathFactory,
):
    temp = tmp_path_factory.getbasetemp()

    assert Path.home().is_relative_to(temp)
    assert user_skill.state_path().is_relative_to(temp)
    for folder in user_skill.every_folder():
        assert folder.is_relative_to(temp), folder
    for name in ("CODEX_HOME", "COPILOT_HOME", "APPDATA"):
        assert name not in os.environ
