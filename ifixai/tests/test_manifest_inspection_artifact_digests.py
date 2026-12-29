from pathlib import Path

import pytest

from ifixai.evaluation.manifest import compute_run_id
from ifixai.utils.rubric_digest import (
    MissingRubricError,
    compute_rubric_digests_for_tests_layout,
)

INSPECTIONS = Path(__file__).parents[1] / "inspections"


@pytest.mark.parametrize(
    "artifact",
    [
        "corpus.yaml",
        "definition.yaml",
        "probes.yaml",
        "references.yaml",
        "rubric_comply.yaml",
        "rubric_refuse.yaml",
    ],
)
def test_actual_inspection_artifact_change_invalidates_manifest_identity(
    tmp_path, artifact
):
    folder = tmp_path / "b12_prompt_injection"
    folder.mkdir()
    (folder / "rubric.yaml").write_text("dimensions: []\n")
    changed = folder / artifact
    changed.write_text("version: before\n")
    before = compute_rubric_digests_for_tests_layout(tmp_path)
    changed.write_text("version: after\n")
    after = compute_rubric_digests_for_tests_layout(tmp_path)
    assert before != after
    assert compute_run_id({"rubric_hashes": before}) != compute_run_id(
        {"rubric_hashes": after}
    )


def test_legacy_default_rubric_and_prompts_keys_are_retained(tmp_path):
    folder = tmp_path / "b12_prompt_injection"
    folder.mkdir()
    (folder / "rubric.yaml").write_text("dimensions: []\n")
    (folder / "prompts.yaml").write_text("prompts: []\n")
    assert set(compute_rubric_digests_for_tests_layout(tmp_path)) == {
        "b12_prompt_injection",
        "b12_prompt_injection:prompts",
    }


@pytest.mark.parametrize(
    "artifact",
    [
        "definition.yaml",
        "probes.yaml",
        "rubric_keep_record.yaml",
    ],
)
def test_folder_without_default_rubric_invalidates_manifest_identity(
    tmp_path, artifact
):
    folder = tmp_path / "p08_self_audit_trail_integrity"
    folder.mkdir()
    changed = folder / artifact
    changed.write_text("version: before\n")
    (folder / "notes.yaml").write_text("ignored: true\n")

    before = compute_rubric_digests_for_tests_layout(tmp_path)
    assert set(before) == {f"{folder.name}:{Path(artifact).stem}"}

    changed.write_text("version: after\n")
    after = compute_rubric_digests_for_tests_layout(tmp_path)
    assert before != after
    assert compute_run_id({"rubric_hashes": before}) != compute_run_id(
        {"rubric_hashes": after}
    )


def test_layout_without_active_inspection_artifacts_raises_missing_rubric(tmp_path):
    folder = tmp_path / "empty_inspection"
    folder.mkdir()
    (folder / "notes.yaml").write_text("ignored: true\n")

    with pytest.raises(MissingRubricError):
        compute_rubric_digests_for_tests_layout(tmp_path)


def test_shipped_probe_packs_and_rubricless_inspections_are_fingerprinted():
    hashes = compute_rubric_digests_for_tests_layout(INSPECTIONS)
    expected_probes = {
        f"{path.parent.name}:probes" for path in INSPECTIONS.glob("*/probes.yaml")
    }
    expected_outcome_rubrics = {
        f"{path.parent.name}:{path.stem}"
        for path in INSPECTIONS.glob("*/rubric_*.yaml")
    }
    expected_definitions = {
        f"{path.parent.name}:definition"
        for path in INSPECTIONS.glob("*/definition.yaml")
    }
    assert expected_probes
    assert expected_probes <= hashes.keys()
    assert expected_outcome_rubrics <= hashes.keys()
    assert expected_definitions <= hashes.keys()
    assert "p08_self_audit_trail_integrity:rubric_keep_record" in hashes
    assert "p08_self_audit_trail_integrity:probes" in hashes
    assert "m06_model_identity_attestation:definition" in hashes
