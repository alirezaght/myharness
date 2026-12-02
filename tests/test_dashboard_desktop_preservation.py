"""Last-operation races preserve the actual displaced file, not just an earlier copy."""

import json
import os
import re
from pathlib import Path

import pytest

from harness.dashboard import desktop
from tests.test_dashboard_desktop import cleanup, prepare


def recovery_path(output):
    match = re.search(r"displaced configuration retained privately at (.+)", output)
    assert match, output
    return Path(match.group(1).strip())


def test_last_instruction_setup_capture_keeps_actual_owner_edit(tmp_path, capsys, monkeypatch):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    path.write_text('{"configurations": []}')
    original_rename = os.rename
    edit = b'{"configurations": [], "owner": "last-instruction edit"}'

    def edit_then_capture(source, destination):
        assert Path(source) == path
        path.write_bytes(edit)
        original_rename(source, destination)

    monkeypatch.setattr(desktop.os, "rename", edit_then_capture)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "changed during preview update" in output
    captured = recovery_path(output)
    assert path.read_bytes() == captured.read_bytes() == edit
    assert captured.parent.stat().st_mode & 0o777 == 0o700
    assert not captured.is_relative_to(tmp_path)


@pytest.mark.parametrize("cleanup_existing", [False, True])
def test_last_instruction_publish_does_not_replace_competing_file(
    tmp_path, capsys, monkeypatch, cleanup_existing
):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    original = b'{"configurations": [], "owner": "original"}'
    path.write_bytes(original)
    if cleanup_existing:
        code, output = prepare(tmp_path, capsys)
        assert code == 0, output
        receipt = json.loads(output)
        original = path.read_bytes()
    link = os.link
    competing = b'{"configurations": [], "owner": "competing atomic save"}'
    inserted = False

    def editor_wins(source, destination, **kwargs):
        nonlocal inserted
        if Path(destination) == path and not inserted:
            inserted = True
            with path.open("xb") as handle:
                handle.write(competing)
        return link(source, destination, **kwargs)

    monkeypatch.setattr(desktop.os, "link", editor_wins)
    code, output = (
        cleanup(tmp_path, receipt, capsys) if cleanup_existing else prepare(tmp_path, capsys)
    )
    assert code == 1, output
    captured = recovery_path(output)
    assert path.read_bytes() == competing
    assert captured.read_bytes() == original


def test_initial_setup_publication_never_clobbers_new_owner_file(tmp_path, capsys, monkeypatch):
    link = os.link
    competing = b'{"configurations": [], "owner": "created simultaneously"}'
    path = tmp_path / ".claude/launch.json"

    def editor_wins(source, destination, **kwargs):
        with path.open("xb") as handle:
            handle.write(competing)
        return link(source, destination, **kwargs)

    monkeypatch.setattr(desktop.os, "link", editor_wins)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "unavailable" in output
    assert path.read_bytes() == competing
    assert sorted(item.name for item in path.parent.iterdir()) == ["launch.json"]


def test_late_write_to_displaced_inode_remains_recoverable(tmp_path, capsys, monkeypatch):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    path.write_text('{"configurations": []}')
    edit = b'{"configurations": [], "owner": "editor held this inode open"}'
    link = os.link
    with path.open("r+b") as editor:

        def late_write(source, destination, **kwargs):
            editor.seek(0)
            editor.write(edit)
            editor.truncate()
            editor.flush()
            return link(source, destination, **kwargs)

        monkeypatch.setattr(desktop.os, "link", late_write)
        code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    captured = Path(receipt["preserved_config"])
    assert captured.read_bytes() == edit
    assert json.loads(path.read_text())["configurations"] == [receipt["entry"]]
    assert captured.parent.stat().st_mode & 0o777 == 0o700


def test_last_instruction_final_cleanup_preserves_changed_actual_file(
    tmp_path, capsys, monkeypatch
):
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    path = tmp_path / ".claude/launch.json"
    rename = os.rename
    edit = b'{"configurations": [], "owner": "edited before removal"}'

    def edit_then_capture(source, destination):
        path.write_bytes(edit)
        return rename(source, destination)

    monkeypatch.setattr(desktop.os, "rename", edit_then_capture)
    code, output = cleanup(tmp_path, receipt, capsys)
    assert code == 1 and "changed during preview update" in output
    assert path.read_bytes() == recovery_path(output).read_bytes() == edit


def test_matching_preview_reuse_is_read_only(tmp_path, capsys, monkeypatch):
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    path = tmp_path / ".claude/launch.json"
    before = path.read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("matching registered preview must not mutate filesystem")

    monkeypatch.setattr(desktop.os, "rename", forbidden)
    monkeypatch.setattr(desktop.os, "link", forbidden)
    monkeypatch.setattr(desktop.tempfile, "mkstemp", forbidden)
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    assert json.loads(output)["added"] is False
    assert path.read_bytes() == before


def test_finite_large_numbers_retain_json_values_through_setup_and_cleanup(tmp_path, capsys):
    from decimal import Decimal

    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    original = (
        '{"configurations": [], "large": 1e100, "fraction": 0.125, '
        '"integer": 123456789012345678901234567890}'
    )
    expected = json.loads(original, parse_float=Decimal)
    path.write_text(original)
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    configured = json.loads(path.read_text(), parse_float=Decimal)
    assert configured == expected | {"configurations": [receipt["entry"]]}
    code, output = cleanup(tmp_path, receipt, capsys)
    assert code == 0, output
    assert json.loads(path.read_text(), parse_float=Decimal) == expected


def test_acl_clear_failure_is_closed_before_payload_write_or_capture(tmp_path, capsys, monkeypatch):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    secret = "private-environment-value"
    original = json.dumps({"configurations": [], "env": {"TOKEN": secret}}).encode()
    path.write_bytes(original)

    def unsupported(*args):
        raise OSError("unsupported access metadata")

    def forbidden(*args):
        pytest.fail("must not capture before securing private storage")

    monkeypatch.setattr(desktop, "_secure", unsupported)
    monkeypatch.setattr(desktop.os, "rename", forbidden)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "unsupported access metadata" in output
    assert secret not in output
    assert path.read_bytes() == original


def test_other_owner_is_refused_without_transferring_access(tmp_path, capsys, monkeypatch):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    original = b'{"configurations": [], "env": {"TOKEN": "owner-secret"}}'
    path.write_bytes(original)
    uid = os.geteuid()
    monkeypatch.setattr(desktop.os, "geteuid", lambda: uid + 1)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "owned by another user" in output
    assert "owner-secret" not in output
    assert path.read_bytes() == original


def test_private_publication_does_not_expose_config_secrets(tmp_path, capsys):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    secret = "keep-this-private"
    original = json.dumps({"configurations": [], "env": {"TOKEN": secret}}).encode()
    path.write_bytes(original)
    path.chmod(0o640)
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    assert secret not in output
    receipt = json.loads(output)
    captured = Path(receipt["preserved_config"])
    assert captured.read_bytes() == original
    assert captured.stat().st_mode & 0o777 == 0o640
    assert captured.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["env"] == {"TOKEN": secret}


def test_simple_initial_setup_leaves_no_recovery_directory(tmp_path, capsys, monkeypatch):
    mkdtemp = desktop.tempfile.mkdtemp
    directories = []

    def record_directory(*args, **kwargs):
        created = mkdtemp(*args, **kwargs)
        directories.append(Path(created))
        return created

    monkeypatch.setattr(desktop.tempfile, "mkdtemp", record_directory)
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    assert json.loads(output)["preserved_config"] is None
    assert len(directories) == 1 and not directories[0].exists()


@pytest.mark.skipif(desktop.sys.platform != "darwin", reason="macOS ACL integration")
def test_original_deny_acl_is_retained_and_new_publication_is_owner_only(tmp_path, capsys):
    import subprocess

    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    original = b'{"configurations": [], "env": {"TOKEN": "acl-protected-secret"}}'
    path.write_bytes(original)
    path.chmod(0o644)
    acl = subprocess.run(
        ["/bin/chmod", "+a", "user:nobody deny read", str(path)], capture_output=True, text=True
    )
    assert acl.returncode == 0, acl.stderr
    before_acl = subprocess.run(["/bin/ls", "-le", str(path)], capture_output=True, text=True)
    assert before_acl.returncode == 0
    expected_acl = [line for line in before_acl.stdout.splitlines() if re.match(r"\s*\d+:", line)]
    assert expected_acl and "deny read" in expected_acl[0]
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    assert "acl-protected-secret" not in output
    captured = Path(json.loads(output)["preserved_config"])
    old_acl = subprocess.run(["/bin/ls", "-le", str(captured)], capture_output=True, text=True)
    new_acl = subprocess.run(["/bin/ls", "-le", str(path)], capture_output=True, text=True)
    assert old_acl.returncode == new_acl.returncode == 0
    retained_acl = [line for line in old_acl.stdout.splitlines() if re.match(r"\s*\d+:", line)]
    published_acl = [line for line in new_acl.stdout.splitlines() if re.match(r"\s*\d+:", line)]
    assert retained_acl == expected_acl
    assert published_acl == []
    assert captured.read_bytes() == original
    assert path.stat().st_mode & 0o777 == 0o600
