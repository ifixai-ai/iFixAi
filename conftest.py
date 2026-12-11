import pytest


@pytest.fixture(autouse=True)
def _disable_telemetry(monkeypatch):
    """Never emit real telemetry from the test suite. Tests that exercise telemetry
    re-enable it in their own fixtures (via monkeypatch.delenv)."""
    monkeypatch.setenv("IFIXAI_TELEMETRY", "0")


@pytest.fixture(autouse=True)
def _isolate_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point the home and config folders at a throwaway one, so no test (the first-run skill
    and ``install --revert`` included) reads or writes the developer's own. Not ``tmp_path``:
    tests create and list their own folders there."""
    home = tmp_path_factory.mktemp("home")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    for name in ("CODEX_HOME", "COPILOT_HOME", "APPDATA"):
        monkeypatch.delenv(name, raising=False)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    try:
        markexpr: str = config.option.markexpr or ""
    except AttributeError:
        markexpr = ""
    if "acceptance" not in markexpr:
        skip = pytest.mark.skip(
            reason="acceptance tests are opt-in; run with: pytest -m acceptance"
        )
        for item in items:
            if item.get_closest_marker("acceptance"):
                item.add_marker(skip)
