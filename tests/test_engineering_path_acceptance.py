import hashlib
import json
import subprocess

import pytest

from scripts.knowledge_evaluation.engineering_path_acceptance import (
    AcceptanceError,
    cite_lines,
    verify_lifecycle,
)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "app.js").write_bytes(b'listen("failure");\n')
    git(repo, "add", "app.js")
    git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "commit",
        "-qm",
        "initial source",
    )
    return repo


def citation(blob, *, locator="app.js", start=0, end=None):
    end = len(blob) if end is None else end
    return {
        "assertion_id": "consumer",
        "locator": locator,
        "observation_json": json.dumps({"mode": "working-tree"}),
        "content_sha256": hashlib.sha256(blob).hexdigest(),
        "span_sha256": hashlib.sha256(blob[start:end]).hexdigest(),
        "start_byte": start,
        "end_byte": end,
    }


def test_deleted_listener_resolves_from_own_git_history(repository, capsys):
    blob = (repository / "app.js").read_bytes()
    (repository / "app.js").unlink()
    cite_lines(repository, [citation(blob, start=7, end=14)], [])
    assert "1 historical whole/span hashes verified; 0 superseded" in capsys.readouterr().out


@pytest.mark.parametrize("capture", ["assertion", "file"])
def test_superseded_version_requires_complete_blob_and_span(repository, tmp_path, capsys, capture):
    blob = b'listen("dashboardfailure");\n'
    (repository / "app.js").unlink()
    retained = tmp_path / "superseded-source"
    retained.mkdir()
    rows = []
    if capture == "assertion":
        rows = [{"assertion_id": "consumer", "text": blob.decode()}]
    else:
        (retained / "app.js").write_bytes(blob)
    item = citation(blob, start=7, end=23)
    cite_lines(repository, [item], rows, superseded=retained)
    assert "1 historical whole/span hashes verified" in capsys.readouterr().out
    item["span_sha256"] = "0" * 64
    with pytest.raises(AcceptanceError, match="span hash mismatch"):
        cite_lines(repository, [item], rows, superseded=retained)


def test_missing_superseded_bytes_are_reported_but_corrupt_capture_rejected(
    repository, tmp_path, capsys
):
    initial = (repository / "app.js").read_bytes()
    changed = b'listen("dashboardfailure");\n'
    (repository / "app.js").unlink()
    cite_lines(
        repository,
        [citation(initial), citation(changed)],
        [],
        deleted_locators=frozenset({"app.js"}),
    )
    assert "1 superseded citations lack captured full bytes" in capsys.readouterr().out
    capture = tmp_path / "superseded-source"
    capture.mkdir()
    (capture / "app.js").write_bytes(b"corrupt capture")
    with pytest.raises(AcceptanceError, match="whole-source hash mismatch"):
        cite_lines(
            repository,
            [citation(changed)],
            [],
            superseded=capture,
            deleted_locators=frozenset({"app.js"}),
        )


def test_unrelated_or_corrupt_present_source_is_not_silently_unavailable(repository):
    (repository / "app.js").write_bytes(b"tampered")
    with pytest.raises(AcceptanceError, match="whole-source hash mismatch"):
        cite_lines(
            repository,
            [citation(b'listen("dashboardfailure");\n')],
            [],
            deleted_locators=frozenset({"app.js"}),
        )


def test_lifecycle_rejects_checkout_from_another_corpus_before_reading_receipts(
    repository, tmp_path
):
    root = tmp_path / "58-engineering-lifecycle"
    (root / "install").mkdir(parents=True)
    (root / "install/repo").symlink_to(repository, target_is_directory=True)
    (root / "summary.json").write_text(json.dumps({"corpus_sha": "0" * 40}))
    with pytest.raises(AcceptanceError, match="retained corpus identity"):
        verify_lifecycle(tmp_path)


@pytest.mark.parametrize("locator", ["../app.js", "/etc/passwd"])
def test_citation_cannot_read_outside_lifecycle_checkout(repository, locator):
    with pytest.raises(AcceptanceError, match="safe source locator"):
        cite_lines(repository, [citation(b"secret", locator=locator)], [])
