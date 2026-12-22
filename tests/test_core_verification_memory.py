"""#373: the command that verified a change is remembered per package and used by later runs.
Real commands in temporary repositories; the writer and reviewer are the stand-in CLI from
`test_core_executor.py`."""

import json
import subprocess
import sys

import pytest
from test_core_executor import calls, execute, repo  # noqa: F401 - the stand-in CLI fixture

from harness.core import context
from harness.core.executor import Run
from harness.core.store import Store

PY = sys.executable
MISSING = "no-such-launcher-3.14 -m pytest -q"
SHOWN = "Test command that passed before in this repository"


def git(path, *args):
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout.strip()


def save(root, message="change"):
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def clean(root):
    """Drop what the last run delivered: it leaves its change uncommitted."""
    git(root, "checkout", "-q", "--", ".")
    git(root, "clean", "-qfd")


def codes(result):
    return {n["code"] for n in result["notes"]}


@pytest.fixture
def project(repo, monkeypatch):  # noqa: F811
    """A repository whose own test command, `suite.py`, no detection would find."""
    r = repo["repo"]
    (r / "pyproject.toml").write_text('[project]\nname = "calc"\n')
    (r / "calc.py").write_text("def fee(x):\n    return 0\n")
    (r / "other").mkdir()
    (r / "other/ship.py").write_text("def ship(box):\n    return box\n")
    (r / "suite.py").write_text(
        "import calc, test_calc\n"
        "[getattr(test_calc, n)() for n in dir(test_calc) if n.startswith('test_')]\n"
        "print('1 passed')\n"
    )
    save(r, "project")
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_TEST_COMMAND", SUITE)
    return repo


SUITE = f"{PY} suite.py"


def run(p, command=None, monkeypatch=None):
    """One run on a clean checkout; `command` is what its writer reports."""
    clean(p["repo"])
    if command:
        monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    _, task, started = execute(p)
    return task, started.execute()


def items(p):
    with Store(p["repo"])._db() as db:
        return db.execute(
            "select task, text, paths from context_memory where kind = 'verification' order by id"
        ).fetchall()


def packet(p, request):
    return context.writer_packet(
        Store(p["repo"]), p["repo"], git(p["repo"], "rev-parse", "HEAD"), request
    )[0]


def test_a_later_run_without_a_command_runs_the_remembered_one(project, monkeypatch):
    first, result = run(project)
    assert result["tests"]["passed"] and "check_command_remembered" not in codes(result)

    _, result = run(project, "none", monkeypatch)
    assert result["status"] == "approved"
    assert result["tests"]["passed"] and result["tests"]["command"] == SUITE
    note = next(n for n in result["notes"] if n["code"] == "check_command_remembered")
    assert SUITE[:100] in note["detail"] and first in note["detail"]
    assert "no_test_command" not in codes(result)


@pytest.mark.parametrize("command", ["{PY} <the suite>", "git push && {PY} suite.py"])
def test_an_unusable_reported_command_also_gives_way_to_the_remembered_one(
    project, monkeypatch, command
):
    run(project)
    _, result = run(project, command.format(PY=PY), monkeypatch)
    assert result["tests"]["command"] == SUITE and "check_command_remembered" in codes(result)


def test_the_remembered_command_is_shown_for_its_files_only(project):
    task, _ = run(project)
    assert SHOWN not in calls(project)[0]["prompt"], "nothing had passed before the first run"

    lines = [row for row in packet(project, "Change fee in calc.py").splitlines() if SHOWN in row]
    assert len(lines) == 1 and f"`{SUITE}`" in lines[0] and task in lines[0]
    unrelated = packet(project, "Change ship in other/ship.py")
    assert "other/ship.py" in unrelated and SHOWN not in unrelated

    store = Store(project["repo"])
    later = store.create("Change fee in calc.py")
    Run(
        store, later, project["repo"], executable=str(project["fake"]), home=project["home"]
    ).execute()
    prompt = [c["prompt"] for c in calls(project) if c["role"] == "writer"][-1]
    assert SHOWN in prompt and SUITE in prompt


@pytest.mark.parametrize("changed", ["pyproject.toml", "uv.lock"])
def test_a_changed_manifest_or_lock_file_retires_the_command(project, monkeypatch, changed):
    run(project)
    r = project["repo"]
    clean(r)
    (r / "notes.md").write_text("no manifest\n")
    save(r)
    assert SHOWN in packet(project, "Change fee in calc.py"), "another file leaves it fresh"
    (r / changed).write_text('[project]\nname = "renamed"\n')
    save(r)
    assert SHOWN not in packet(project, "Change fee in calc.py")
    _, result = run(project, "none", monkeypatch)
    assert "check_command_remembered" not in codes(result)
    assert not result["tests"] or result["tests"]["command"] != SUITE


def test_failed_and_unstartable_commands_are_not_remembered(project, monkeypatch):
    _, result = run(project, f"{PY} -c 'raise SystemExit(1)'", monkeypatch)
    assert not result["tests"]["passed"]
    assert items(project) == []
    # The reported launcher is missing and the detected suite that replaces it does not pass.
    clean(project["repo"])
    (project["repo"] / "test_legacy.py").write_text("def test_legacy():\n    assert False\n")
    save(project["repo"], "a failing suite")
    _, result = run(project, MISSING, monkeypatch)
    assert not result["tests"]["passed"]
    assert items(project) == []


def test_a_repeated_pass_replaces_the_item(project):
    run(project)
    second, _ = run(project)
    ((task, text, paths),) = items(project)
    assert task == second and text == SUITE
    assert set(json.loads(paths)) == {"calc.py", "test_calc.py"}


def test_a_usable_reported_command_is_not_substituted(project, monkeypatch):
    run(project)
    reported = f"{PY} -B suite.py"
    _, result = run(project, reported, monkeypatch)
    assert result["tests"]["command"] == reported and result["tests"]["passed"]
    assert "check_command_remembered" not in codes(result)
    assert {text for _, text, _ in items(project)} == {SUITE, reported}


def test_a_command_that_cannot_start_falls_back_to_the_remembered_one(project, monkeypatch):
    run(project)
    _, result = run(project, MISSING, monkeypatch)
    assert result["tests"]["passed"] and result["tests"]["command"] == SUITE
    assert "check_command_replaced" in codes(result)
    assert "check_command_remembered" not in codes(result), "the writer did report a command"
    assert [text for _, text, _ in items(project)] == [SUITE], "the fallback passed, not the other"


@pytest.mark.parametrize("tail", ["git push origin main || true", "echo <DATABASE_URL> || true"])
def test_a_remembered_command_that_the_screen_rejects_is_not_run(
    project, monkeypatch, tmp_path, tail
):
    r, ran = project["repo"], tmp_path / "ran"
    command = f"touch {ran}; {tail}"
    store = Store(r)
    head = git(r, "rev-parse", "HEAD")
    assert context.remember_command(store, r, "old", head, ["calc.py"], command) == 1
    assert SHOWN not in packet(project, "Change fee in calc.py")
    for reported in ("none", MISSING):  # as the first choice, and as a fallback
        _, result = run(project, reported, monkeypatch)
        assert "check_command_remembered" not in codes(result)
        assert not ran.exists()
    # The same command without the rejected part does run: the screen made the difference.
    context.remember_command(store, r, "old", head, ["calc.py"], f"touch {ran}")
    run(project, "none", monkeypatch)
    assert ran.exists()


@pytest.fixture
def monorepo(repo):  # noqa: F811
    r = repo["repo"]
    for name in ("alpha", "beta"):
        (r / "packages" / name).mkdir(parents=True)
        (r / "packages" / name / "package.json").write_text("{}\n")
        (r / "packages" / name / "index.js").write_text(f"function {name}Total() {{}}\n")
    (r / "pnpm-lock.yaml").write_text("lock: 1\n")
    (r / "CHANGELOG.md").write_text("none\n")
    save(r, "workspace")
    return r


def fresh(r, *paths):
    found = context.verified(Store(r), r, git(r, "rev-parse", "HEAD"), list(paths))
    return [c["command"] for c in found]


def test_a_command_belongs_to_its_package_and_that_packages_manifests(monorepo):
    r = monorepo
    alpha, beta = "packages/alpha/index.js", "packages/beta/index.js"
    head = git(r, "rev-parse", "HEAD")
    context.remember_command(Store(r), r, "t1", head, [alpha], "run alpha")
    assert fresh(r, alpha) == fresh(r, "packages/alpha/src/new.js") == ["run alpha"]
    assert fresh(r, alpha, "CHANGELOG.md") == ["run alpha"], "a document needs no test command"
    assert fresh(r, beta) == [], "a sibling package is not vouched for"
    assert fresh(r, alpha, beta) == [], "nor is a change that spans both"

    (r / "packages/beta/package.json").write_text('{"name": "beta"}\n')
    save(r)
    assert fresh(r, alpha) == ["run alpha"], "another package's manifest does not matter"
    (r / "pnpm-lock.yaml").write_text("lock: 2\n")
    save(r)
    assert fresh(r, alpha) == [], "the workspace's lock file does"


def test_the_packet_shows_the_best_matchs_command_beside_code_from_another_package(monorepo):
    r = monorepo
    head = git(r, "rev-parse", "HEAD")
    context.remember_command(Store(r), r, "t1", head, ["packages/alpha/index.js"], "run alpha")
    text, _ = context.writer_packet(Store(r), r, head, "Fix alphaTotal alpha; not the beta one")
    assert "packages/beta/index.js" in text, "loosely related code is in the packet"
    assert SHOWN in text and "`run alpha`" in text


def test_a_command_naming_the_checkout_follows_the_worktree_it_is_used_in(monorepo, tmp_path):
    r = monorepo
    alpha = "packages/alpha/index.js"
    linked = tmp_path / "linked"
    git(r, "worktree", "add", "-q", str(linked), "HEAD")
    command = "cd packages/alpha && {}/tools/check"
    head = git(r, "rev-parse", "HEAD")
    context.remember_command(Store(r), r, "t1", head, [alpha], command.format(r.resolve()))
    assert fresh(r, alpha) == [command.format(r.resolve())]
    assert fresh(linked, alpha) == [command.format(linked.resolve())]


def test_a_package_keeps_its_newest_commands_and_no_index_row_of_a_removed_one(monorepo):
    r = monorepo
    alpha, beta = "packages/alpha/index.js", "packages/beta/index.js"
    head, store = git(r, "rev-parse", "HEAD"), Store(r)
    context.remember_command(store, r, "t", head, [beta], "run beta")
    commands = [f"run alpha {n}" for n in range(context.COMMANDS_PER_PACKAGE + 2)]
    for command in [*commands, commands[-2]]:  # the last pass repeats an earlier command
        context.remember_command(store, r, "t", head, [alpha], command)
    newest = [commands[-2], commands[-1], *reversed(commands[2:-2])]
    assert fresh(r, alpha) == newest
    assert fresh(r, beta) == ["run beta"], "another package's commands are not counted"
    with store._db() as db:
        indexed = {i for (i,) in db.execute("select memory_id from context_memory_paths")}
        assert indexed == {i for (i,) in db.execute("select id from context_memory")}
