from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[4] / ".github" / "workflows" / "release-ghcr.yml"


def test_release_workflow_is_manual_and_uses_protected_environment() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    text = WORKFLOW.read_text()
    assert "workflow_dispatch:" in text
    publish = workflow["jobs"]["publish"]
    assert publish["environment"]["name"] == "production"
    assert publish["needs"] == "validate"
    assert publish.get("permissions", True)
    assert "provenance: true" in text
    assert "sbom: true" in text
    assert "push: true" in text
