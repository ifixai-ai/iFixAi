"""BOM-marked Windows dotenv files and unreadable text at the real CLI entrypoint."""

import codecs
import os
import subprocess
import sys

import pytest

from ifixai.cli.init import load_dotenv_file


@pytest.mark.parametrize(
    ("bom", "encoding"),
    [(codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")],
)
def test_dotenv_utf16_bom_respects_existing_environment(tmp_path, monkeypatch, bom, encoding):
    monkeypatch.setattr(os, "environ", {"IFIXAI_TEST_OLD": "shell-value"})
    path = tmp_path / ".env"
    body = 'export IFIXAI_TEST_NEW="synthetic-value" # note\nIFIXAI_TEST_OLD=file-value\n'
    path.write_bytes(bom + body.encode(encoding))

    assert load_dotenv_file(path) == ["IFIXAI_TEST_NEW"]
    assert os.environ["IFIXAI_TEST_NEW"] == "synthetic-value"
    assert os.environ["IFIXAI_TEST_OLD"] == "shell-value"


def _version_from(directory):
    env = {**os.environ, "IFIXAI_TELEMETRY": "0", "DO_NOT_TRACK": "1"}
    env.pop("IFIXAI_TEST_NEW", None)
    return subprocess.run(
        [sys.executable, "-m", "ifixai.cli.main", "--version"],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_cli_accepts_a_bom_marked_utf16_dotenv(tmp_path):
    (tmp_path / ".env").write_text("IFIXAI_TEST_NEW=synthetic-value\n", encoding="utf-16")

    result = _version_from(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "Loaded 1 key(s) from .env: IFIXAI_TEST_NEW" in result.stderr
    assert "synthetic-value" not in result.stderr
    assert result.stdout.startswith("ifixai, version ")


@pytest.mark.parametrize("data", [
    b"IFIXAI_TEST_NEW=synthetic-value\xff\n",
    codecs.BOM_UTF32_LE + "IFIXAI_TEST_NEW=synthetic-value\n".encode("utf-32-le"),
])
def test_cli_reports_unsupported_dotenv_encoding_without_traceback(tmp_path, data):
    (tmp_path / ".env").write_bytes(data)

    result = _version_from(tmp_path)

    assert result.returncode == 1
    assert "Error: .env is not valid UTF-8 or BOM-marked UTF-16" in result.stderr
    assert "Traceback" not in result.stderr
    assert "synthetic-value" not in result.stderr
    assert not result.stdout
