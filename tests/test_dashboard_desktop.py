"""Public desktop helper boundaries; these tests do not establish native rendering."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from harness.cli import main
from tests.test_dashboard import _db_dump, api, serve, start_task

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:49123"


def prepare(project, capsys, origin=ORIGIN, task="task-one"):
    code = main(
        [
            "dashboard-desktop",
            "prepare-claude",
            "--project",
            str(project),
            "--task",
            task,
            "--origin",
            origin,
        ]
    )
    output = capsys.readouterr().out
    return code, output


def cleanup(project, receipt, capsys):
    receipt_path = project / "receipt.json"
    receipt_path.write_text(json.dumps(receipt))
    code = main(["dashboard-desktop", "cleanup-claude", "--receipt", str(receipt_path)])
    return code, capsys.readouterr().out


def test_preview_cleanup_preserves_settings_added_while_open(tmp_path, capsys):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    original = {
        "version": "0.0.1",
        "autoVerify": False,
        "configurations": [{"name": "user-app", "runtimeExecutable": "npm", "port": 3000}],
        "custom": {"keep": "✓"},
    }
    path.write_text(json.dumps(original))
    path.chmod(0o640)
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    configured = json.loads(path.read_text())
    assert configured == original | {
        "configurations": original["configurations"] + [receipt["entry"]]
    }
    assert receipt["entry"]["url"] == ORIGIN
    assert set(receipt["entry"]) == {"name", "url"}  # URL-only: no new process or authority.
    assert path.stat().st_mode & 0o777 == 0o600
    configured["configurations"].append({"name": "later-app", "port": 4000})
    configured["custom"]["later"] = "owner edit"
    path.write_text(json.dumps(configured))
    code, output = cleanup(tmp_path, receipt, capsys)
    assert code == 0 and output.startswith("preview entry removed\n")
    configured["configurations"].remove(receipt["entry"])
    assert json.loads(path.read_text()) == configured


def test_new_preview_is_removed_and_changed_owned_entry_is_preserved(tmp_path, capsys):
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    path = tmp_path / ".claude" / "launch.json"
    assert cleanup(tmp_path, receipt, capsys)[0] == 0
    assert not path.exists()
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    edited = json.loads(path.read_text())
    edited["configurations"][0]["url"] = "http://127.0.0.1:50000"
    path.write_text(json.dumps(edited))
    before = path.read_bytes()
    assert cleanup(tmp_path, receipt, capsys) == (0, "preview entry changed; left intact\n")
    assert path.read_bytes() == before
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "different configuration" in output
    assert path.read_bytes() == before


def test_reuse_does_not_acquire_an_existing_entry(tmp_path, capsys):
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    first = json.loads(output)
    path = tmp_path / ".claude" / "launch.json"
    before = path.read_bytes()
    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    second = json.loads(output)
    assert second["entry"] == first["entry"]
    assert cleanup(tmp_path, second, capsys) == (0, "preview entry changed; left intact\n")
    assert path.read_bytes() == before
    assert cleanup(tmp_path, first, capsys)[0] == 0
    assert not path.exists()


@pytest.mark.parametrize(
    "content",
    [
        b'{/* owner comment */ "configurations": []}',
        b'{"configurations":',
        b'{"configurations": {}}',
        b'{"configurations": [], "autoVerify":true,"autoVerify":false}',
        b'{"configurations": [], "custom": NaN}',
        b'{"configurations": [], "custom": Infinity}',
        b'{"configurations": [], "custom": -Infinity}',
        b'{"configurations": [], "custom": 1e400}',
        b'{"configurations": [], "custom": 1.234567890123456789}',
        b'{"configurations": [], "custom": 1e-400}',
    ],
)
def test_unsupported_configuration_remains_byte_identical(tmp_path, capsys, content):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    path.write_bytes(content)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "unavailable" in output
    assert path.read_bytes() == content
    assert sorted(p.name for p in directory.iterdir()) == ["launch.json"]


@pytest.mark.parametrize("symlink_directory", [False, True])
def test_symlinks_are_refused_without_touching_target(tmp_path, capsys, symlink_directory):
    target = tmp_path / "owner"
    target.mkdir()
    (target / "launch.json").write_text('{"configurations": []}')
    directory = tmp_path / ".claude"
    if symlink_directory:
        directory.symlink_to(target, target_is_directory=True)
    else:
        directory.mkdir()
        (directory / "launch.json").symlink_to(target / "launch.json")
    before = (target / "launch.json").read_bytes()
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "symlink" in output
    assert (target / "launch.json").read_bytes() == before
    assert (directory if symlink_directory else directory / "launch.json").is_symlink()


@pytest.mark.parametrize(
    "origin",
    [
        "https://127.0.0.1:3000",
        "http://localhost:3000",
        "http://example.com:3000",
        "http://127.0.0.1",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://user:secret@127.0.0.1:3000",
        "http://127.0.0.1:3000/?task=one",
        "http://127.0.0.1:3000/path",
        "http://127.0.0.1:3000/#fragment",
        "http://127.0.0.1:3000/?",
        "http://127.0.0.1:3000/#",
    ],
)
def test_invalid_origin_does_not_create_configuration(tmp_path, capsys, origin):
    code, output = prepare(tmp_path, capsys, origin)
    assert code == 1 and "dashboard URL" in output
    assert not (tmp_path / ".claude").exists()


def test_lock_conflict_leaves_settings_unchanged(tmp_path, capsys):
    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    path.write_text('{"configurations": []}')
    lock = directory / ".harness-preview.lock"
    lock.write_text("other helper owns this lock")
    before = path.read_bytes()
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "unavailable" in output
    assert path.read_bytes() == before
    assert lock.read_text() == "other helper owns this lock"


def test_external_fallback_uses_same_live_task_url_and_preserves_task(db_path, tmp_path, capsys):
    task = start_task(db_path, "desktop", "fallback")
    record = tmp_path / "opened.txt"
    script = tmp_path / "browser.py"
    script.write_text("import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.argv[2])\n")
    browser = " ".join(shlex.quote(str(item)) for item in [sys.executable, script, record]) + " %s"
    with serve(db_path, task) as server:
        assert api(server)["task"]["id"] == task
        before = _db_dump(db_path)
        # The host failed to attach. Only the external opener is simulated; the
        # same real dashboard and canonical task database remain in use.
        url = server.url + "?task=" + task
        result = subprocess.run(
            [sys.executable, "-m", "harness.cli", "dashboard-desktop", "external", url],
            env=os.environ | {"BROWSER": browser},
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert record.read_text() == url
        with urllib.request.urlopen(server.url + "api/dashboard?task=" + task) as response:
            assert json.load(response)["task"]["id"] == task
        assert _db_dump(db_path) == before


@pytest.mark.parametrize(
    "option, status, message",
    [
        ("--no-browser", 0, "browser opening disabled"),
        ("--remote", 1, "remote loopback is not accessible"),
    ],
)
def test_explicit_no_browser_and_remote_do_not_open(
    tmp_path, capsys, monkeypatch, option, status, message
):
    def forbidden(*args):
        pytest.fail("must not invoke any local browser opener")

    monkeypatch.setattr("harness.dashboard.desktop._open", forbidden)
    assert main(["dashboard-desktop", "external", ORIGIN + "/?task=t-1", option]) == status
    assert message in capsys.readouterr().out
    assert not (tmp_path / ".claude").exists()


def test_external_failure_reports_exact_task_url(capsys, monkeypatch):
    monkeypatch.setattr("harness.dashboard.desktop._open", lambda url: False)
    url = ORIGIN + "/?task=t-1"
    assert main(["dashboard-desktop", "external", url]) == 1
    assert capsys.readouterr().out == f"could not open a browser; open {url} yourself\n"


def test_owner_edit_during_setup_is_not_overwritten(tmp_path, capsys, monkeypatch):
    from harness.dashboard import desktop

    directory = tmp_path / ".claude"
    directory.mkdir()
    path = directory / "launch.json"
    path.write_text('{"configurations": []}')
    owner_edit = b'{"configurations": [], "autoVerify": false}'
    original_write = desktop._write

    def edit_before_write(path, before, data):
        path.write_bytes(owner_edit)
        return original_write(path, before, data)

    monkeypatch.setattr(desktop, "_write", edit_before_write)
    code, output = prepare(tmp_path, capsys)
    assert code == 1 and "changed during preview update" in output
    assert path.read_bytes() == owner_edit
    assert sorted(p.name for p in directory.iterdir()) == ["launch.json"]


def test_installed_desktop_reference_and_preview_helper_work_outside_repository(tmp_path):
    plugin_copy = tmp_path / "installed plugin"
    shutil.copytree(ROOT / "plugins/myharness", plugin_copy)
    skill = (plugin_copy / "skills/harness/SKILL.md").read_text()
    reference = (plugin_copy / "skills/harness/desktop.md").read_text()
    assert "[desktop opening reference](desktop.md)" in skill
    assert "${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard-desktop prepare-claude" in reference
    assert "${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard-desktop external" in reference
    assert "visible: true" in reference and "Opening it does not answer" in reference
    project = tmp_path / "project with spaces"
    (project / ".claude").mkdir(parents=True)
    path = project / ".claude/launch.json"
    original = {"autoVerify": False, "configurations": [{"name": "owner-app", "port": 3456}]}
    path.write_text(json.dumps(original))
    wrapper = plugin_copy / "scripts/harness"
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    prepared = subprocess.run(
        [
            sys.executable,
            str(wrapper),
            "dashboard-desktop",
            "prepare-claude",
            "--project",
            str(project),
            "--task",
            "installed-task",
            "--origin",
            "http://127.0.0.1:49123",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    receipt = json.loads(prepared.stdout)
    assert json.loads(path.read_text())["configurations"] == original["configurations"] + [
        receipt["entry"]
    ]
    receipt_path = tmp_path / "preview-receipt.json"
    receipt_path.write_text(prepared.stdout)
    cleaned = subprocess.run(
        [
            sys.executable,
            str(wrapper),
            "dashboard-desktop",
            "cleanup-claude",
            "--receipt",
            str(receipt_path),
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cleaned.returncode == 0, cleaned.stdout + cleaned.stderr
    assert json.loads(path.read_text()) == original


def test_owner_edit_during_cleanup_is_not_deleted(tmp_path, capsys, monkeypatch):
    from contextlib import contextmanager

    from harness.dashboard import desktop

    code, output = prepare(tmp_path, capsys)
    assert code == 0, output
    receipt = json.loads(output)
    path = tmp_path / ".claude/launch.json"
    owner_edit = b'{"configurations": [], "autoVerify": false}'
    original_configuration = desktop._configuration

    @contextmanager
    def edit_after_read(*args, **kwargs):
        with original_configuration(*args, **kwargs) as snapshot:
            path.write_bytes(owner_edit)
            yield snapshot

    monkeypatch.setattr(desktop, "_configuration", edit_after_read)
    code, output = cleanup(tmp_path, receipt, capsys)
    assert code == 1 and "changed during preview update" in output
    assert path.read_bytes() == owner_edit
