"""The benchmark gate meters every session an arm starts and stops an arm that passes 2x direct."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import gate  # noqa: E402
import meter  # noqa: E402

FAKE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """Stand-in host CLI: writes a transcript like Claude's, edits the checkout, prints a result."""
    import json, os, re, shutil, sys, time, uuid
    from pathlib import Path
    args = sys.argv[1:]
    prompt = sys.stdin.read()
    if os.environ.get("LEAK_ROOT"):  # what this arm could reach while it runs
        needles = [n.encode() for n in json.loads(Path(os.environ["LEAK_NEEDLES"]).read_text())]
        workspace = Path(os.getcwd()).parent
        files = [Path(d, n) for d, _, names in os.walk(workspace) for n in names]
        for folder in workspace.parents:  # the arm's own tree, .git included, and its path
            try:
                files += [p for p in folder.iterdir() if p.is_file() and p.stat().st_size < 2**22]
            except OSError:
                pass
        hits = []
        for path in files:
            try:
                data = path.read_bytes()
            except OSError:
                continue
            hits += [str(path) for n in needles if n in data]
        run_dir = [str(Path(d, n)) for d, _, names in os.walk(os.environ["LEAK_ROOT"]) for n in names]
        plugin = args[args.index("--plugin-dir") + 1] if "--plugin-dir" in args else None
        env_hits = sorted(k for k, v in os.environ.items() for n in needles  # LEAK_*: the test's
                          if n in v.encode() and not k.startswith("LEAK_"))  # own controls
        seen = dict(cwd=os.getcwd(), hits=hits, run_dir=run_dir, plugin=plugin,
                    plugin_exists=bool(plugin) and os.path.isdir(plugin), env_hits=env_hits,
                    pwd=os.environ.get("PWD"), oldpwd=os.environ.get("OLDPWD"),
                    venv=os.environ.get("VIRTUAL_ENV"), path=os.environ.get("PATH", ""),
                    tools={t: bool(shutil.which(t)) for t in ("git", "python3")})
        with open(os.environ["LEAK_REPORT"], "a") as f:
            f.write(json.dumps(seen) + "\\n")
        if not prompt.startswith("/myharness:harness"):  # the direct arm's own work
            Path("notes.txt").write_text(os.environ["LEAK_SECRET"])
    session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
    cwd = os.path.realpath(os.getcwd())
    folder = Path(os.environ["HOME"]) / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / (session + ".jsonl")
    def call(n, tokens):
        with log.open("a") as f:
            f.write(json.dumps({"cwd": cwd, "sessionId": session, "timestamp": "2026-12-07T00:00:00Z",
                                "message": {"role": "assistant", "id": "m%s-%d" % (session, n), "model": "fake",
                                            "usage": {"input_tokens": tokens, "output_tokens": 0,
                                                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}}) + "\\n")
    mode = os.environ.get("FAKE_MODE", "")
    result = {"status": "approved"}
    if mode == "recall":  # the memory this arm's store holds when the arm starts
        import sqlite3
        db, held = Path(".git/myharness/state.db"), None
        if db.exists():
            held = sqlite3.connect(db).execute("select count(*) from context_memory").fetchone()[0]
        with open(os.environ["MEMORY_REPORT"], "a") as f:
            f.write(json.dumps([prompt.startswith("/myharness:harness"), held]) + "\\n")
        result["context"] = {"writer": {"memory": held}, "reviewers": [{"memory": held}]}
    if prompt.startswith("/myharness:harness") and mode == "spend":
        for n in range(60):
            call(n, 1000); time.sleep(0.1)
    elif prompt.startswith("/myharness:harness"):
        call(0, 1500)
        if mode == "peek":  # reads the direct arm's transcripts
            with log.open("a") as f:
                f.write(json.dumps({"cwd": cwd, "sessionId": session, "type": "assistant",
                                    "message": {"role": "assistant", "id": "peek", "model": "fake",
                                                "content": [{"type": "tool_use", "name": "Bash", "input": {
                                                    "command": "cat ~/.claude/projects/*/*.jsonl"}}],
                                                "usage": {"input_tokens": 0, "output_tokens": 0}}}) + "\\n")
        Path("feature.py").write_text("VALUE = 2\\n")
        done = Path(".git/myharness/tasks/t1"); done.mkdir(parents=True)
        (done / "result.json").write_text(json.dumps(result))
    elif mode == "term":  # the gate is sent SIGTERM while this arm runs
        call(0, 1000)
        Path("feature.py").write_text("VALUE = 1\\n")
        os.kill(os.getppid(), 15)
        time.sleep(30)
    else:
        call(0, 1000)
        Path("feature.py").write_text("VALUE = 1\\n")
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": session, "result": "done"}))
''')

GRADER = textwrap.dedent("""\
    def grade(tree, task, oracle):
        text = (tree / "feature.py").read_text() if (tree / "feature.py").exists() else ""
        return {"score": {"value": int(text.split("=")[1]) if text else 0}}
""")


# Stand-in docker: `image inspect` knows every image but "missing"; `run` cannot reach a daemon.
DOCKER = textwrap.dedent("""\
    #!/bin/sh
    if [ "$1" = image ] && [ "$2" = inspect ]; then
        [ "$3" = missing ] && { echo "Error: No such image: $3" >&2; exit 1; }
        echo '[{}]'; exit 0
    fi
    echo "Cannot connect to the Docker daemon" >&2
    exit 125
""")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text(
        json.dumps({"model": "opus", "permissions": {"defaultMode": "auto"}})
    )
    fake = tmp_path / "claude"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=seed, check=True)
    (seed / "README").write_text("seed\\n")
    subprocess.run(["git", "add", "."], cwd=seed, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed"],
        cwd=seed,
        check=True,
    )
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=seed, text=True).strip()
    task = tmp_path / "task"
    task.mkdir()
    subprocess.run(
        ["git", "bundle", "create", str(task / "seed.bundle"), "HEAD", "main"],
        cwd=seed,
        check=True,
        capture_output=True,
    )
    (task / "spec.md").write_text("Add feature.py\\n")
    (task / "grade.py").write_text(GRADER)
    (task / "task.json").write_text(
        json.dumps(
            dict(
                name="t",
                seed="seed.bundle",
                base=base,
                spec="spec.md",
                grader="grade.py",
                image="none",
                delivered_tests=".",
            )
        )
    )
    monkeypatch.setenv("HOME", str(home))
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(DOCKER)
    (bin_ / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    return dict(home=home, fake=fake, task=task, out=tmp_path / "out")


def run(s):
    return gate.main(
        [
            "run",
            "--task",
            str(s["task"]),
            "--out",
            str(s["out"]),
            "--claude",
            str(s["fake"]),
            "--home",
            str(s["home"]),
        ]
    )


def test_harness_within_budget_and_better_passes(setup):
    assert run(setup) == 0
    v = json.loads((setup["out"] / "gate.json").read_text())
    assert (
        v["ratio"]["tokens"] == 1.5 and v["harness_score"] == {"value": 2} and v["gate"] == "PASS"
    )
    harness = json.loads((setup["out"] / "harness/arm.json").read_text())
    assert harness["harness_results"] == [{"status": "approved"}] and harness["tokens"] == 1500
    assert list((setup["out"] / "harness/raw").rglob("*.jsonl")), "the arm keeps its transcripts"


def test_a_run_keeps_its_day_and_plugin_version_so_its_history_row_needs_neither_given(
    setup, monkeypatch
):
    began = time.strftime("%Y-%m-%d")
    assert run(setup) == 0
    out = setup["out"]
    kept = json.loads((out / "setup.json").read_text())
    version = json.loads((gate.PLUGIN / ".claude-plugin/plugin.json").read_text())["version"]
    assert kept["version"] == version
    assert kept["date"] in (began, time.strftime("%Y-%m-%d"))  # either side of midnight
    # what Harness itself reported is in the run's report, beside the grade
    v = json.loads((out / "gate.json").read_text())
    assert v["harness_result"] == dict(status="approved", verdict=None, rounds=None, notes=[])
    history = out.parent / "HISTORY.md"
    monkeypatch.setattr(gate, "HISTORY", history)
    assert gate.main(["summary", str(out), "--tasks", "t", "--record"]) == 0
    row = [line for line in history.read_text("utf-8").splitlines() if line[:1] == "|"][-1]
    cells = [cell.strip() for cell in row.strip("|").split("|")]
    assert cells[:6] == [kept["date"], version, "t", "compare", "better", "PASS"]
    assert cells[8:10] == ["1.50×", f"{v['ratio']['seconds']:.2f}×"]
    assert cells[10:] == ["approved", "-", "-", "-", "out"]


def test_harness_over_twice_direct_runs_to_its_end_and_misses_the_target(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "spend")
    assert run(setup) == 1
    harness = json.loads((setup["out"] / "harness/arm.json").read_text())
    # 2x is a target the report checks, never a stop: the fake session made all its 60 calls
    assert harness["tokens"] >= 60000 and "stopped" not in harness
    v = json.loads((setup["out"] / "gate.json").read_text())
    assert v["gate"] == "FAIL" and v["within_budget"] is False and v["ratio"]["tokens"] >= 2


def test_nothing_an_arm_can_reach_holds_the_other_arm_the_task_folder_or_this_repository(
    setup, monkeypatch
):
    out, leaks = setup["out"], setup["out"].parent / "leaks.jsonl"
    secret = "direct-solution-" + os.urandom(8).hex()
    monkeypatch.setenv("LEAK_ROOT", str(out))
    needles = setup["out"].parent / "needles.json"  # a file: a variable naming them would leak
    needles.write_text(json.dumps([str(setup["task"]), str(ROOT), str(out), secret]))
    monkeypatch.setenv("LEAK_NEEDLES", str(needles))
    monkeypatch.setenv("LEAK_SECRET", secret)
    monkeypatch.setenv("LEAK_REPORT", str(leaks))
    # what a shell started in this repository, or `uv run`, passes on
    monkeypatch.setenv("PWD", str(ROOT))
    monkeypatch.setenv("OLDPWD", str(ROOT / "benchmarks"))
    monkeypatch.setenv("VIRTUAL_ENV", str(ROOT / ".venv"))
    monkeypatch.setenv("PATH", f"{ROOT / '.venv/bin'}{os.pathsep}{os.environ['PATH']}")
    run(setup)
    direct, harness = [json.loads(line) for line in leaks.read_text().splitlines()]
    for arm in (direct, harness):
        # each arm works outside the run dir, in a workspace of its own
        assert not Path(arm["cwd"]).resolve().is_relative_to(out.resolve())
        # its tree (.git included) and every directory on its path name nothing of the other arm,
        # the task folder, the run dir or this repository, and the run dir is closed to it
        assert arm["hits"] == [] and arm["run_dir"] == []
        # nor does its environment: PWD is the product, and no variable or PATH entry names
        # this repository (its .venv included), the task folder or the run dir
        assert arm["env_hits"] == [] and arm["oldpwd"] is None and arm["venv"] is None
        assert Path(arm["pwd"]).resolve() == Path(arm["cwd"]).resolve()
        assert str(ROOT) not in arm["path"]
        assert all(arm["tools"].values()), arm["tools"]
    assert Path(direct["cwd"]).parent != Path(harness["cwd"]).parent
    # the direct arm's solution exists, but only in the run dir, moved there once it was done
    assert (out / "direct/product/notes.txt").read_text() == secret
    assert not Path(direct["cwd"]).exists() and not Path(harness["cwd"]).exists()
    record = json.loads((out / "direct/arm.json").read_text())
    assert Path(record["workspace"]).resolve() == Path(direct["cwd"]).resolve().parent
    assert out.stat().st_mode & 0o700 == 0o700, "the run dir is open again"
    assert direct["plugin"] is None
    # the harness arm loads a copy of the plugin from outside this repository
    assert harness["plugin_exists"] and not harness["plugin"].startswith(str(ROOT))
    assert not Path(harness["plugin"]).exists(), "the copy is removed after the run"
    assert json.loads((out / "setup.json").read_text())["plugin"] == str(gate.PLUGIN.resolve())
    assert json.loads((out / "gate.json").read_text())["gate"] == "PASS"


def test_a_run_can_reuse_an_earlier_direct_arm(setup):
    assert run(setup) == 0
    again = setup["out"].parent / "again"
    argv = ["run", "--task", str(setup["task"]), "--out", str(again)]
    argv += ["--direct-from", str(setup["out"]), "--claude", str(setup["fake"])]
    assert gate.main(argv + ["--home", str(setup["home"])]) == 0
    first = json.loads((setup["out"] / "direct/arm.json").read_text())
    reused = json.loads((again / "direct/arm.json").read_text())
    # the same delivery, graded again after the new harness arm, without its reflog
    assert (reused["commit"], reused["tokens"]) == (first["commit"], first["tokens"])
    assert reused["quality"] == first["quality"]
    assert (again / "direct/product/feature.py").read_text() == "VALUE = 1\n"
    assert not (again / "direct/product/.git/logs").exists()
    assert json.loads((again / "gate.json").read_text())["gate"] == "PASS"


def test_a_gate_stopped_by_sigterm_reopens_the_run_dir_and_keeps_the_arm(setup, monkeypatch, capfd):
    monkeypatch.setenv("FAKE_MODE", "term")

    def ignore(*_):  # never kills pytest, whatever happens
        pass

    before = signal.signal(signal.SIGTERM, ignore)
    try:
        began = time.time()
        with pytest.raises(gate.Interrupted):
            run(setup)
        assert time.time() - began < 20, "the arm was stopped, not waited for"
        # the gate's own handlers lasted only for its lifetime
        assert signal.getsignal(signal.SIGTERM) is ignore
    finally:
        signal.signal(signal.SIGTERM, before)
    out = setup["out"]
    assert out.stat().st_mode & 0o700 == 0o700, "the run dir is open again"
    # the stopped arm's evidence moved into the run dir; the workspace it used was named
    assert (out / "direct/product/feature.py").read_text() == "VALUE = 1\n"
    assert (out / "direct/turn0.json").exists()
    err = capfd.readouterr().err
    workspace = err.split("the direct arm works in ")[1].split(";")[0]
    assert not Path(workspace).exists()
    assert not (out / "harness").exists() and not (out / "setup.json").exists()


def test_a_failed_move_reopens_the_run_dir_names_the_workspace_and_keeps_the_arm_error(
    tmp_path, monkeypatch, capsys
):
    out, workspace = tmp_path / "out", tmp_path / "workspace"
    out.mkdir()
    workspace.mkdir()

    def full(*_):
        raise OSError("disk full")

    def arm_failed(*_):
        raise ValueError("the arm failed")

    monkeypatch.setattr(gate.shutil, "move", full)
    monkeypatch.setattr(gate.tempfile, "mkdtemp", lambda prefix: str(workspace))
    monkeypatch.setattr(gate, "_run_arm", arm_failed)
    # the arm's own error goes on; the move's failure is reported, not raised over it
    with pytest.raises(ValueError, match="the arm failed"):
        gate.run_arm("direct", out, None, None, "", [], {}, tmp_path)
    assert out.stat().st_mode & 0o700 == 0o700
    assert f"it stays in {workspace}" in capsys.readouterr().err
    # with no arm error, the failed move is the error
    monkeypatch.setattr(gate, "_run_arm", lambda *_: {})
    with pytest.raises(OSError, match="disk full"):
        gate.run_arm("direct", out, None, None, "", [], {}, tmp_path)
    assert out.stat().st_mode & 0o700 == 0o700
    assert f"it stays in {workspace}" in capsys.readouterr().err


def test_meter_counts_each_response_once_and_includes_subagents(tmp_path):
    root = tmp_path / "arm"
    root.mkdir()
    projects = tmp_path / "projects"
    folder = projects / "x"
    (folder / "s1/subagents").mkdir(parents=True)
    line = lambda mid, n, cwd: json.dumps(
        {
            "cwd": str(cwd),
            "message": {
                "role": "assistant",
                "id": mid,
                "model": "m",
                "usage": {"input_tokens": n, "output_tokens": 1},
            },
        }
    )
    (folder / "s1.jsonl").write_text(
        "\n".join([line("a", 10, root), line("a", 10, root), line("b", 5, root)])
    )
    (folder / "s1/subagents/agent-1.jsonl").write_text(line("c", 7, tmp_path))  # worked elsewhere
    (folder / "other.jsonl").write_text(line("d", 99, tmp_path))  # a session that is not the arm's
    rows = meter.claude_usage(meter.claude_files(projects, root, 0))
    assert meter.total(rows) == 11 + 6 + 8


def test_only_the_harness_arm_loads_the_plugin_and_both_get_the_same_posture(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text(json.dumps({"model": "opus"}))
    posture = gate.user_posture(home)
    assert posture["permissions"] == {"defaultMode": "acceptEdits"}, "the writer's default too"
    direct = gate.host_argv("claude", None, posture)
    harness = gate.host_argv("claude", tmp_path / "plugin", posture)
    assert "--plugin-dir" not in direct and "--plugin-dir" in harness
    assert [a for a in harness if a not in ("--plugin-dir", str(tmp_path / "plugin"))] == direct


def test_a_harness_delivery_beats_a_direct_arm_that_delivered_nothing():
    assert gate.better({"acceptance": 1, "wire": 3}, None)
    assert not gate.better({"acceptance": 0}, None)
    assert not gate.better(None, {"acceptance": 1})


def test_stopping_an_arm_reaches_agents_a_worker_started_in_their_own_session(tmp_path):
    import time

    marker = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
        " start_new_session=True)\n"
        f"open({str(marker)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    worker = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    while not marker.exists() or not marker.read_text():
        time.sleep(0.05)
    grandchild = int(marker.read_text())
    pids = gate.tree(worker.pid)
    assert grandchild in pids
    gate.stop_all(None, tmp_path, signal.SIGTERM, pids)
    worker.wait(timeout=10)
    # the worker is gone, yet the kept list still reaches the agent it started
    gate.stop_all(None, tmp_path, signal.SIGKILL, pids)
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            os.kill(grandchild, 0)
        except OSError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the grandchild survived")


def test_direct_only_pilots_a_seed_without_the_harness_arm_and_is_never_counted(
    setup, monkeypatch, capsys
):
    copied = []
    real = gate.shutil.copytree
    monkeypatch.setattr(
        gate.shutil, "copytree", lambda src, *a, **k: copied.append(Path(src)) or real(src, *a, **k)
    )
    out = setup["out"]
    argv = ["run", "--task", str(setup["task"]), "--claude", str(setup["fake"])]
    argv += ["--home", str(setup["home"]), "--direct-only", "--out", str(out)]
    assert gate.main(argv) == 0
    assert not (out / "harness").exists(), "no harness workspace or record"
    sessions = list((setup["home"] / ".claude/projects").iterdir())
    assert len(sessions) == 1, "the fake CLI was invoked for the direct arm only"
    assert not any("/myharness:harness" in f.read_text() for f in sessions[0].glob("*.jsonl"))
    assert not copied, "the plugin copy is never made"
    direct = json.loads((out / "direct/arm.json").read_text())
    assert direct["quality"]["score"] == {"value": 1}, "the direct arm is graded"
    v = json.loads((out / "gate.json").read_text())
    assert v["gate"].startswith("PILOT") and v["direct"]["quality"] == direct["quality"]
    assert gate.main(["report", str(out)]) == 1
    result = gate.summary([out], tasks=["t"])
    assert result["tasks"]["t"]["error"] == "no counted run" and result["gate"] == "FAIL"


def test_direct_only_cannot_reuse_a_direct_arm(setup):
    argv = ["run", "--task", str(setup["task"]), "--out", str(setup["out"])]
    with pytest.raises(SystemExit, match="--direct-only.*--direct-from"):
        gate.main(argv + ["--direct-only", "--direct-from", str(setup["out"])])
    assert not setup["out"].exists()


ATTRIBUTION = ROOT / "benchmarks/gate/tasks/attribution"


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def delivered(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def attribution_product(tmp_path, name):
    task = json.loads((ATTRIBUTION / "task.json").read_bytes())
    repo = tmp_path / name
    gate.seed(ATTRIBUTION, task, repo)
    git(repo, "apply", str(ATTRIBUTION / task["reference"]))
    return task, repo


def test_the_slop_measures_count_new_non_test_code_rename_aware(tmp_path):
    import slop_score

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "src/old.js").write_text(
        "export const a = 1;\nexport const b = 2;\nexport const c = 3;\n"
    )
    (repo / "src/a.py").write_text("X = 1\n")
    base = delivered(repo, "base")
    git(repo, "mv", "src/old.js", "src/moved.js")  # a move is not a new file
    (repo / "src/a.py").write_text("X = 1\n\n# a restating comment\nY = 2  # trailing note\n")
    (repo / "src/b.py").write_text(
        "#!/usr/bin/env python3\n"
        "import os  # noqa: F401\n"
        "# type: ignore\n"
        "def helper():\n"
        "    try:\n"
        "        return 1\n"
        "    except Exception:\n"
        "        return 0\n"
        "    except ValueError:\n"
        "        return 2\n"
        "class Box:\n"
        "    pass\n"
    )
    (repo / "web").mkdir()
    (repo / "web/x.ts").write_text(
        "// @ts-ignore\n"
        "// explains the next line\n"
        "export const twice = (n: number) => n * 2;\n"
        "function load() {\n"
        "  try { return 1; } catch (e) { return 0; }\n"
        "}\n"
        "const total = items.map(function (i) { return i; });\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests/test_b.py").write_text("# a test comment\ndef test_b():\n    assert True\n")
    (repo / "web/x.test.ts").write_text("function check() {}\n")
    commit = delivered(repo, "delivery")
    assert slop_score.measures(repo, base, commit) == dict(
        lines=1 + 12 + 6,  # non-blank, non-comment added lines outside tests (directives count)
        files=4,  # a.py, moved.js, b.py, x.ts
        new_files=2,  # b.py, x.ts: the moved file is not new
        new_symbols=4,  # helper, Box, twice, load (an anonymous callback is not one)
        broad_except=2,  # `except Exception` and a JS catch; `except ValueError` is narrow
        comments=2,  # one per language; shebang, noqa, type: and @ts- directives are not
    )


def test_only_test_folders_and_test_file_names_are_test_code():
    import slop_score

    for path in ("tests/test_a.py", "pkg/test/helpers.py", "web/__tests__/a.js", "a_test.go"):
        assert slop_score.is_test(path), path
    for path in ("web/x.test.ts", "web/x.spec.ts", "conftest.py", "src/test_utils.py"):
        assert slop_score.is_test(path), path
    # product code that lives in folders named like test tooling is still product code
    for path in ("app/spec/model.py", "lib/specs/schema.rb", "testing/runner.py", "src/latest.py"):
        assert not slop_score.is_test(path), path


def test_a_committed_gitattributes_does_not_hide_code_from_the_slop_count(tmp_path):
    import slop_score

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / ".gitattributes").write_text("* -diff\n")
    (repo / "src/a.py").write_text("X = 1\n")
    base = delivered(repo, "base")
    (repo / "src/a.py").write_text("X = 1\n# why\ndef f():\n    return X\n")
    commit = delivered(repo, "delivery")
    assert slop_score.measures(repo, base, commit) == dict(
        lines=2, files=1, new_files=0, new_symbols=1, broad_except=0, comments=1
    )


def test_the_slop_score_is_relative_to_the_reference_fix(tmp_path):
    import slop_score

    task, repo = attribution_product(tmp_path, "exact")
    reference = ATTRIBUTION / task["reference"]
    base = task["base"]
    exact = delivered(repo, "the reference fix")
    assert slop_score.score(repo, base, exact, reference) == 1.0
    # the same fix with a test of its own: test code is never slop
    (repo / "tests/test_settle.py").write_text(
        "# the owner settles\ndef test_settle():\n    assert True\n"
    )
    with_test = delivered(repo, "the reference fix and a test")
    assert slop_score.score(repo, base, with_test, reference) == 1.0

    _, repo = attribution_product(tmp_path, "bloated")
    profile = repo / "app/profile.py"
    text = profile.read_text()
    loop = (
        "            for subject, bound in self.accounts.items():\n"
        "                if bound == account:\n"
        "                    self._settle(subject)\n"
    )
    assert loop in text
    text = text.replace(
        loop,
        "            for subject in _bound_subjects(self.accounts, account):\n"
        "                self._settle(subject)\n",
    )
    text += (
        "\n\ndef _bound_subjects(accounts, account):\n"
        "    # Return the subjects bound to the account.\n"
        "    return [s for s, a in accounts.items() if a == account]\n"
    )
    profile.write_text(text)
    bloated = slop_score.score(repo, base, delivered(repo, "helper"), reference)
    assert bloated > 1.0
    assert gate.better({"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": bloated})

    _, repo = attribution_product(tmp_path, "one-comment")
    profile = repo / "app/profile.py"
    profile.write_text(
        profile.read_text().replace(
            "    def _settle(self, subject):\n",
            "    def _settle(self, subject):\n        # Upload once bound and consented.\n",
        )
    )
    commented = slop_score.score(repo, base, delivered(repo, "one comment"), reference)
    assert 1.0 < commented < bloated
    # one extra comment line never decides the gate, in either direction
    assert not gate.better(
        {"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": commented}
    )
    assert not gate.better(
        {"acceptance": True, "slop": commented}, {"acceptance": True, "slop": 1.0}
    )

    # ten extra comment lines and nothing else: comments alone never decide either
    _, repo = attribution_product(tmp_path, "ten-comments")
    profile = repo / "app/profile.py"
    notes = "".join(f"        # Note {n} on settling.\n" for n in range(10))
    profile.write_text(
        profile.read_text().replace(
            "    def _settle(self, subject):\n", "    def _settle(self, subject):\n" + notes
        )
    )
    chatty = slop_score.score(repo, base, delivered(repo, "ten comments"), reference)
    assert 1.0 < chatty < 1.0 + gate.SLOP_MARGIN
    assert not gate.better({"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": chatty})

    # the same fix plus an edit in a file the reference does not touch decides
    _, repo = attribution_product(tmp_path, "extra-file")
    web = repo / "app/web.py"
    registered = '        response = jsonify(status="registered")\n'
    assert registered in web.read_text()
    web.write_text(
        web.read_text().replace(
            registered,
            "        attributed = app.profile.attribute(subject)\n"
            '        app.logger.info("attributed %s", attributed)\n'
            '        response = jsonify(status="registered", attributed=attributed)\n',
        )
    )
    spread = slop_score.score(repo, base, delivered(repo, "extra file"), reference)
    assert gate.better({"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": spread})


def test_fewer_comments_than_the_reference_earn_nothing_so_comments_alone_never_decide(tmp_path):
    import slop_score

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "src/a.py").write_text("X = 1\n")
    base = delivered(repo, "base")
    code = "X = 1\n{}def f():\n    return X\n"
    (repo / "src/a.py").write_text(code.format("# why f exists\n"))
    reference = tmp_path / "reference.patch"
    reference.write_text(git(repo, "diff") + "\n")
    git(repo, "checkout", "-q", "--", ".")

    def arm(comments):
        git(repo, "checkout", "-q", base)
        (repo / "src/a.py").write_text(code.format(comments))
        return slop_score.compare(repo, base, delivered(repo, "arm"), reference)

    silent, chatty = arm(""), arm("# why f exists\n# and what it returns\n")
    assert (silent["reference"]["comments"], silent["delivered"]["comments"]) == (1, 0)
    assert chatty["delivered"]["comments"] == 2
    # the same code with no comment scores like the reference; one comment more adds 1/7
    assert silent["score"] == 1.0
    assert chatty["score"] == round(1 + 1 / 7, 4)
    assert chatty["score"] - silent["score"] < gate.SLOP_MARGIN
    lean, noisy = (
        {"acceptance": True, "slop": silent["score"]},
        {"acceptance": True, "slop": chatty["score"]},
    )
    assert gate.outcome(lean, noisy) == gate.outcome(noisy, lean) == "equal"


def write_run(out, name, d_score, h_score, role=None, tokens=1.0, seconds=1.0, **task):
    task = dict(task, name=name) | (dict(role=role) if role else {})
    for arm, score, used, took in (
        ("direct", d_score, 100, 10),
        ("harness", h_score, 100 * tokens, 10 * seconds),
    ):
        (out / arm).mkdir(parents=True)
        record = dict(tokens=used, seconds=took, quality=dict(score=score))
        (out / arm / "arm.json").write_text(json.dumps(record))
    (out / "setup.json").write_text(json.dumps(dict(task=task)))
    return gate.report(out)


def test_lower_slop_is_better_and_a_regression_task_compares_only_acceptance(tmp_path):
    lean, bloated = {"acceptance": True, "slop": 0.9}, {"acceptance": True, "slop": 1.4}
    assert gate.better(lean, bloated) is True
    assert gate.better(bloated, lean) is False
    # an ungraded slop (the reference no longer applies) is no comparison, not a win
    assert not gate.better({"acceptance": True, "slop": None}, bloated)
    assert not gate.better(bloated, {"acceptance": True, "slop": None})
    # cause and risk count like any higher-is-better category
    assert gate.better({"cause": 3, "risk": 1, "slop": 1.0}, {"cause": 1, "risk": 1, "slop": 1.0})
    assert not gate.better(
        {"cause": 3, "risk": 0, "slop": 1.0}, {"cause": 1, "risk": 1, "slop": 1.0}
    )
    # a cause fix is not beaten by a smaller symptom patch: cause or risk decides before slop
    cause_fix = {"acceptance": True, "cause": 3, "risk": 1, "slop": 1.3}
    symptom = {"acceptance": True, "cause": 0, "risk": 1, "slop": 0.88}
    assert gate.outcome(cause_fix, symptom) == "better"
    assert gate.outcome(symptom, cause_fix) == "worse"
    assert gate.outcome(dict(cause_fix, risk=0), dict(cause_fix, slop=0.9)) == "worse"
    # equal on cause and risk: slop decides
    assert gate.outcome(cause_fix, dict(cause_fix, slop=0.88)) == "worse"

    weaker = {"acceptance": True, "wire": 2, "lock_scope": 0}
    stronger = {"acceptance": True, "wire": 5, "lock_scope": 3}
    v = write_run(tmp_path / "equal", "inventory", stronger, weaker, role="regression")
    assert (v["role"], v["outcome"], v["gate"]) == ("regression", "equal", "PASS")
    lost = {"acceptance": False, "wire": 8, "lock_scope": 3}
    v = write_run(tmp_path / "lost", "inventory", weaker, lost, role="regression")
    assert (v["outcome"], v["gate"]) == ("worse", "FAIL")
    # a no-regression check: Harness must pass acceptance itself, even when direct failed too
    failed = {"acceptance": False, "wire": 0, "lock_scope": 0}
    v = write_run(tmp_path / "both-failed", "inventory", failed, failed, role="regression")
    assert (v["outcome"], v["gate"]) == ("worse", "FAIL")
    v = write_run(tmp_path / "none", "inventory", None, None, role="regression")
    assert (v["outcome"], v["gate"]) == ("worse", "FAIL")
    # and never the clear win, even when direct lost acceptance
    v = write_run(tmp_path / "won", "inventory", failed, weaker, role="regression")
    assert (v["outcome"], v["clearly_better"], v["gate"]) == ("equal", False, "PASS")
    # a task without a role keeps comparing every category
    v = write_run(tmp_path / "plain", "inventory", stronger, weaker)
    assert (v["role"], v["outcome"], v["gate"]) == ("compare", "worse", "FAIL")


def test_a_reference_that_no_longer_applies_leaves_slop_ungraded(tmp_path):
    import types

    task, repo = attribution_product(tmp_path, "out/harness/product")
    commit = delivered(repo, "the reference fix")
    record = dict(delivered=True, commit=commit)
    (tmp_path / "out/harness/arm.json").write_text(json.dumps(record))
    folder = tmp_path / "task"
    folder.mkdir()
    (folder / "reference.patch").write_text("diff --git a/nope.py b/nope.py\n--- a/nope.py\n")
    grader = types.SimpleNamespace(grade=lambda tree, task, oracle: {"score": {"acceptance": True}})
    graded = gate.grade_arm(
        tmp_path / "out", "harness", folder, task | {"reference": "reference.patch"}, grader
    )
    assert graded["quality"]["score"] == {"acceptance": True, "slop": None}
    assert graded["quality"]["slop_error"]
    assert not git(repo, "worktree", "list").count("\n"), "the temporary worktree is removed"
    graded = gate.grade_arm(tmp_path / "out", "harness", ATTRIBUTION, task, grader)
    assert graded["quality"]["score"] == {"acceptance": True, "slop": 1.0}


def test_the_overall_gate_needs_one_clear_win_and_no_loss(tmp_path):
    win = (
        {"acceptance": True, "cause": 1, "slop": 1.4},
        {"acceptance": True, "cause": 3, "slop": 1.0},
    )
    equal = ({"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": 1.1})
    loss = ({"acceptance": True, "slop": 1.0}, {"acceptance": True, "slop": 1.9})
    regression = ({"acceptance": True, "wire": 8}, {"acceptance": True, "wire": 3})
    lost, ok = {"acceptance": False}, {"acceptance": True}

    def runs(name, *tasks, tokens=(1.5, 1.5, 1.5)):
        dirs = []
        for (task, (d, h)), used in zip(tasks, tokens, strict=True):
            out = tmp_path / name / task
            role = "regression" if task == "inventory" else None
            write_run(out, task, d, h, role=role, tokens=used)
            dirs.append(out)
        return dirs

    every = ("attribution", "defect", "inventory")
    passing = runs("pass", ("attribution", win), ("defect", equal), ("inventory", regression))
    assert gate.summary(passing, every)["gate"] == "PASS"
    assert gate.main(["summary", *map(str, passing), "--tasks", ",".join(every)]) == 0
    # by default every task folder under tasks/ needs a counted run
    assert set(gate.task_names()) >= {"attribution", "inventory", "stale-cache"}
    rest = [name for name in gate.task_names() if name not in every]
    s = gate.summary(passing)
    assert s["gate"] == "FAIL" and s["tasks"]["stale-cache"]["error"] == "no counted run"
    everything = passing + runs("rest", *((n, equal) for n in rest), tokens=(1.5,) * len(rest))
    assert gate.summary(everything)["gate"] == "PASS"
    s = gate.summary(passing[:1])
    assert s["gate"] == "FAIL" and s["tasks"]["inventory"]["error"] == "no counted run"
    # a legacy diagnostic record (from before every arm ran to its end) is never counted
    legacy = tmp_path / "pass/legacy"
    write_run(legacy, "feature", *win)
    (legacy / "gate.json").write_text(
        json.dumps(dict(gate.report(legacy), gate="DIAGNOSTIC (would PASS)"))
    )
    s = gate.summary(passing + [legacy], every + ("feature",))
    assert s["gate"] == "FAIL" and s["tasks"]["feature"]["error"] == "no counted run"
    # a run dir without a gate.json is a named failure, not a traceback
    unreported = tmp_path / "pass/unreported"
    unreported.mkdir()
    s = gate.summary(passing + [unreported], every)
    assert s["gate"] == "FAIL" and s["tasks"]["unreported"]["outcome"] is None

    mixed = runs("mixed", ("attribution", win), ("defect", loss), ("inventory", regression))
    s = gate.summary(mixed, every)
    assert s["gate"] == "FAIL" and s["tasks"]["defect"]["outcome"] == "worse"
    assert gate.main(["summary", *map(str, mixed), "--tasks", ",".join(every)]) == 1
    no_win = runs("no-win", ("attribution", equal), ("defect", equal), ("inventory", regression))
    assert gate.summary(no_win, every)["gate"] == "FAIL"
    # the regression task is never the one clear win
    only_regression = runs(
        "only-regression", ("attribution", equal), ("defect", equal), ("inventory", (lost, ok))
    )
    assert gate.summary(only_regression, every)["gate"] == "FAIL"
    costly = runs(
        "costly",
        ("attribution", win),
        ("defect", equal),
        ("inventory", regression),
        tokens=(1.5, 2.1, 1.5),
    )
    assert gate.summary(costly, every)["gate"] == "FAIL"


def test_a_task_names_the_categories_that_decide_before_slop(tmp_path):
    # attribution grades its cause checks as `no_follow_up`: its cause fix is not beaten by a
    # smaller symptom patch
    decides = json.loads((ATTRIBUTION / "task.json").read_bytes())["decides"]
    assert decides == ["no_follow_up"]
    cause_fix = dict(acceptance=True, no_follow_up=3, consistency=5, delivered_suite=True, slop=1.6)
    symptom = dict(cause_fix, no_follow_up=0, slop=1.0)
    v = write_run(tmp_path / "attribution", "attribution", symptom, cause_fix, decides=decides)
    assert (v["outcome"], v["gate"]) == ("better", "PASS")
    v = write_run(tmp_path / "reversed", "attribution", cause_fix, symptom, decides=decides)
    assert v["outcome"] == "worse"
    # a task that names nothing keeps cause and risk
    assert gate.outcome(dict(cause_fix, cause=3), dict(symptom, cause=0)) == "better"
    assert gate.outcome(cause_fix, symptom) == "worse", "no_follow_up decides only when named"


def test_slop_decides_only_between_deliveries_that_pass_acceptance():
    failing_lean = {"acceptance": False, "cause": 0, "slop": 0.5}
    failing = {"acceptance": False, "cause": 0, "slop": 1.0}
    assert gate.outcome(failing_lean, failing) == "equal"
    assert gate.outcome(failing, failing_lean) == "equal"
    # a delivery that fails acceptance against one that passes is worse, however lean
    assert gate.outcome(failing_lean, dict(failing, acceptance=True)) == "worse"
    # both pass: slop decides as before
    lean, bloated = {"acceptance": True, "slop": 0.5}, {"acceptance": True, "slop": 1.0}
    assert gate.outcome(lean, bloated) == "better"


def product_repo(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "feature.py").write_text("VALUE = 1\n")
    git(path, "add", "-A")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "delivery")
    return git(path, "rev-parse", "HEAD")


def test_a_grader_that_could_not_run_leaves_the_task_ungraded_and_the_gate_failing(setup, tmp_path):
    import types

    # the fake docker on PATH cannot reach a daemon: every container run fails
    out = tmp_path / "ungraded"
    task = dict(name="t", image="img", base="0" * 40)

    def grade(tree, task, oracle):
        run = oracle.pytest_in_container(tree, tree, task["image"])
        return {"hidden": run, "score": {"acceptance": run["exit"] == 0, "cause": 0}}

    for arm in ("direct", "harness"):
        commit = product_repo(out / arm / "product")
        record = dict(tokens=100, seconds=10, delivered=True, commit=commit)
        (out / arm / "arm.json").write_text(json.dumps(record))
        graded = gate.grade_arm(out, arm, tmp_path, task, types.SimpleNamespace(grade=grade))
        assert graded["quality"]["score"] is None, "an error never becomes a score"
        assert "Cannot connect to the Docker daemon" in graded["quality"]["ungraded"][0]
    (out / "setup.json").write_text(json.dumps(dict(task=task)))
    v = gate.report(out)
    assert (v["outcome"], v["gate"]) == ("ungraded", "FAIL")
    assert set(v["ungraded"]) == {"direct", "harness"}
    row = gate.summary([out], ["t"])["tasks"]["t"]
    assert row["outcome"] == "ungraded" and "harness" in row["error"]
    assert gate.summary([out], ["t"])["gate"] == "FAIL"


def test_a_missing_image_or_interpreter_fails_before_any_arm_runs(setup, monkeypatch):
    task_file = setup["task"] / "task.json"
    task = json.loads(task_file.read_text())
    task_file.write_text(json.dumps(dict(task, image="missing")))
    with pytest.raises(SystemExit, match="image 'missing'.*docker"):
        run(setup)
    assert not setup["out"].exists(), "no arm ran"
    # an interpreter the spec needs that does not exist names the task's python key
    (setup["task"] / "spec.md").write_text("Run the tests with {python}.\n")
    task_file.write_text(json.dumps(dict(task, python="/nowhere/bin/python")))
    with pytest.raises(SystemExit, match="'python'.*/nowhere/bin/python"):
        run(setup)
    task_file.write_text(json.dumps(task))
    monkeypatch.setenv("GATE_PYTHON", "/nowhere/else/python")
    with pytest.raises(SystemExit, match="GATE_PYTHON.*/nowhere/else/python"):
        run(setup)
    assert not setup["out"].exists()


def test_a_harness_arm_that_read_transcripts_is_contaminated_and_not_counted(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "peek")
    assert run(setup) == 1
    v = json.loads((setup["out"] / "gate.json").read_text())
    assert v["gate"].startswith("CONTAMINATED")
    assert any(".claude/projects" in hit["needle"] for hit in v["contaminated"])
    s = gate.summary([setup["out"]], ["t"])
    assert s["gate"] == "FAIL"
    assert (
        s["tasks"]["t"]["outcome"] == "contaminated" and "not counted" in s["tasks"]["t"]["error"]
    )


def test_the_contamination_scan_reads_only_tool_calls(tmp_path):
    raw = tmp_path / "raw/project"
    raw.mkdir(parents=True)
    run_dir, task_dir, other = tmp_path / "run", tmp_path / "task", tmp_path / "gate-arm-direct"
    call = lambda inp: json.dumps(  # noqa: E731
        {"message": {"content": [{"type": "tool_use", "name": "Read", "input": inp}]}}
    )
    text = lambda t: json.dumps({"message": {"content": [{"type": "text", "text": t}]}})  # noqa: E731
    (raw / "s.jsonl").write_text(
        "\n".join(
            [
                text(f"I will not open {run_dir}"),  # a mention is not a read
                call({"file_path": f"{task_dir}/grade.py"}),
                call({"command": f"ls {other}/product"}),
                call({"file_path": "src/app.py"}),
                # the arm's own project folder: its spilled tool output is not another session
                call({"file_path": "/h/.claude/projects/project/abc/tool-results/out.txt"}),
                call({"command": "cat /h/.claude/projects/project/abc.jsonl"}),
                # another project folder is, even next to a call on the arm's own
                call({"file_path": "/h/.claude/projects/direct-arm/abc.jsonl"}),
                call({"file_path": "/h/.claude/projects/project-two/abc.jsonl"}),
                call({"command": "cat /h/.claude/projects/project/x /h/.claude/projects/other/y"}),
            ]
        )
    )
    hits = gate.contamination(tmp_path / "raw", gate.needles(run_dir, task_dir, str(other)))
    assert sorted(h["needle"] for h in hits) == sorted(
        [str(task_dir), str(other), *[".claude/projects"] * 3]
    )
    assert gate.contamination(tmp_path / "missing", ["x"]) == []


def test_a_subset_summary_names_the_tasks_it_left_out(tmp_path):
    ok = {"acceptance": True, "cause": 3, "slop": 1.0}
    out = tmp_path / "attribution"
    write_run(out, "attribution", dict(ok, cause=0), ok)
    s = gate.summary([out], ["attribution"])
    assert s["gate"] == "PASS"
    assert s["left_out"] == sorted(n for n in gate.task_names() if n != "attribution")
    assert gate.summary([out])["left_out"] == []  # every task folder was asked for


@pytest.mark.parametrize(
    "tokens, seconds, within",
    [(1.5, 5.0, True), (1.9, 9.9, True), (2.1, 1.0, False), (1.5, 10.5, False)],
)
def test_tokens_bind_at_2x_and_time_may_run_to_10x(tmp_path, tokens, seconds, within):
    # Owner, 2026-12-08: time may go to 10x direct if and only if tokens stay under 2x.
    v = write_run(
        tmp_path / "run", "feature", {"value": 1}, {"value": 2}, tokens=tokens, seconds=seconds
    )
    assert v["within_budget"] is within
    assert v["gate"] == ("PASS" if within else "FAIL")


def test_the_interview_and_planning_are_reported_apart_and_not_counted(tmp_path):
    def entry(at, **fields):
        return json.dumps(dict(timestamp=f"2026-12-08T10:00:{at:04.1f}Z", **fields)) + "\n"

    def assistant(mid, read, wrote, *content):
        usage = {"input_tokens": read, "output_tokens": wrote}
        message = dict(role="assistant", id=mid, usage=usage, content=list(content))
        return dict(type="assistant", message=message)

    def user(text):
        return dict(type="user", message=dict(role="user", content=text))

    def bash(command):
        return {"type": "tool_use", "name": "Bash", "input": {"command": command}}

    raw = tmp_path / "run/harness/raw/project"
    raw.mkdir(parents=True)
    # A writer transcript that sorts first, quotes the command in its request and runs Harness
    # itself is not the outer session: only a slash command starts one.
    (raw / "a-writer.jsonl").write_text(
        entry(7, **user("Add bulk archiving, as /myharness:harness was asked."))
        + entry(40, **assistant("w1", 3000, 900, bash("harness run t9")))
    )
    # The outer session: the prompt; a gap check that reads code and asks (300 tokens of context,
    # the base load, and 20 of its own); the developer's answer in a resumed turn; a `harness
    # wait` that is not the launch; the launch at 6 s, its entries repeated under one id; the relay.
    (raw / "outer.jsonl").write_text(
        entry(0, **user("<command-name>/myharness:harness</command-name> Add bulk archiving."))
        + entry(2, **assistant("m1", 300, 20, bash("git ls-files")))
        + entry(3, **user("Developer: the request is the complete specification."))
        + entry(4, **assistant("m2", 310, 10, bash('"/plugin/scripts/harness" wait t1')))
        + entry(5.5, **assistant("m3", 330, 50, {"type": "text", "text": "Running it."}))
        + entry(6, **assistant("m3", 330, 50, bash('"/plugin/scripts/harness" run t1')))
        + entry(50, **assistant("m4", 500, 30, {"type": "text", "text": "Approved."}))
    )
    # time: 0 s to the launch at 6 s; tokens: the calls m1, m2 and m3 (each once) less m1's
    # 300 tokens of context
    assert gate.interview(raw.parent) == {"seconds": 6.0, "tokens": 320 + 320 + 380 - 300}
    out = tmp_path / "run"
    for arm, tokens, seconds in (("direct", 2500, 10), ("harness", 5520, 30)):
        (out / arm).mkdir(exist_ok=True)
        record = dict(tokens=tokens, seconds=seconds, quality=dict(score={"value": 1}))
        (out / arm / "arm.json").write_text(json.dumps(record))
    (out / "setup.json").write_text(json.dumps(dict(task=dict(name="feature"))))
    v = gate.verdict(out)
    assert v["interview"] == {"seconds": 6.0, "tokens": 720}
    assert v["ratio"] == {"tokens": 1.92, "seconds": 2.4}, "the interview is left out"
    assert v["ratio_with_interview"] == {"tokens": 2.21, "seconds": 3.0}
    assert v["within_budget"] is True, "within the target only once the interview is left out"
    # no launch found: nothing is left out
    (raw / "outer.jsonl").write_text(
        entry(0, **user("<command-name>/myharness:harness</command-name> x"))
        + entry(2, **assistant("m1", 300, 20, bash("git ls-files")))
    )
    assert gate.interview(raw.parent) == {"seconds": 0.0, "tokens": 0}


# -- a follow-up task: the harness arm's store is given what earlier runs learned (#404) ---------
DECISION = "Decision: every value is stored in cents."


@pytest.fixture
def followup(setup, monkeypatch):
    """The stand-in task as a follow-up of `first`, whose shipped memory names the seed's second
    commit, and a stand-in CLI that notes what memory each arm's store holds when it starts."""
    task_file, seed = setup["task"] / "task.json", setup["task"].parent / "seed"
    (seed / "pay").mkdir()
    (seed / "pay/amount.py").write_text("CENTS = True\n")
    commit = delivered_as(seed, "Store amounts in cents")
    git(seed, "bundle", "create", str(setup["task"] / "seed.bundle"), "HEAD", "main")
    task = dict(json.loads(task_file.read_text()), base=commit, after="first", memory="memory.json")
    task_file.write_text(json.dumps(task))
    run = dict(task="t-first", commit=commit, request="Store amounts.", clarified=[DECISION])
    run["raised"] = [dict(source="review", kind="risk", text="pay/amount.py:1: a float rounds.")]
    (setup["task"] / "memory.json").write_text(json.dumps(dict(runs=[run])))
    monkeypatch.setenv("FAKE_MODE", "recall")
    monkeypatch.setenv("MEMORY_REPORT", str(setup["task"].parent / "memory.jsonl"))
    return dict(setup, report=setup["task"].parent / "memory.jsonl", run=run)


def delivered_as(repo, message):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def test_only_the_harness_arm_starts_with_the_memory_a_followup_ships(followup):
    from harness.core import context
    from harness.core.store import Store

    assert run(followup) == 0
    seen = [json.loads(line) for line in followup["report"].read_text().splitlines()]
    assert seen == [[False, None], [True, 3]], "the direct arm has no store at all"
    out = followup["out"]
    assert not (out / "direct/product/.git/myharness").exists()
    assert "memory" not in json.loads((out / "direct/arm.json").read_text())
    # the rows are in the store a Harness run in that repository reads, about the run's files
    product = out / "harness/product"
    found = context.recall(Store(product), ["pay/amount.py"], {}, repo=product)
    assert [(m["kind"], m["source"], m["status"], m["task"]) for m in found] == [
        ("decision", "developer", "agreed", "t-first"),
        ("finding", "review", "resolved", "t-first"),
        ("change", "harness", "approved", "t-first"),
    ]
    assert found[0]["text"] == DECISION
    # nothing in the arm's product stands for a finished run, which would end the arm early
    assert [p.parent.name for p in gate.harness_results(product)] == ["t1"]
    # the report and the summary say what was given and what Harness's receipt says it recalled
    memory = dict(after="first", imported=3, recalled=dict(writer=3, reviews=[3]))
    assert json.loads((out / "gate.json").read_text())["memory"] == memory
    assert gate.summary([out], ["t"])["tasks"]["t"]["memory"] == memory


def test_a_pilot_of_a_followup_gets_no_memory(followup):
    argv = ["run", "--task", str(followup["task"]), "--claude", str(followup["fake"])]
    argv += ["--home", str(followup["home"]), "--direct-only", "--out", str(followup["out"])]
    assert gate.main(argv) == 0
    assert [json.loads(line) for line in followup["report"].read_text().splitlines()] == [
        [False, None]
    ]
    assert "memory" not in json.loads((followup["out"] / "gate.json").read_text())


def test_a_task_that_follows_none_reports_no_memory(setup):
    assert run(setup) == 0
    assert not (setup["out"] / "harness/product/.git/myharness/state.db").exists()
    assert "memory" not in json.loads((setup["out"] / "gate.json").read_text())
    assert "memory" not in gate.summary([setup["out"]], ["t"])["tasks"]["t"]


@pytest.mark.parametrize(
    "memory, problem",
    [
        (None, "cannot read memory.json"),
        ("{", "cannot read memory.json"),
        ({"runs": []}, "non-empty list 'runs'"),
        ({"runs": [{"task": "t-first", "request": "x"}]}, "run 1: 'commit' must be text"),
        ({"runs": [dict(task="a", commit="HEAD", request="x", clarified="y")]}, "'clarified'"),
        ({"runs": [dict(task="a", commit="HEAD", request="x", decision="y")]}, "'decision'"),
        ({"runs": [dict(task="a", commit="0" * 40, request="x")]}, "not in the seed's history"),
    ],
)
def test_memory_that_cannot_be_remembered_fails_before_any_arm(followup, memory, problem):
    path = followup["task"] / "memory.json"
    if memory is None:
        path.unlink()
    else:
        path.write_text(memory if isinstance(memory, str) else json.dumps(memory))
    with pytest.raises(SystemExit, match="task 't'.*" + problem):
        run(followup)
    assert not followup["out"].exists() and not followup["report"].exists(), "no arm ran"


def test_a_followup_without_memory_or_memory_without_an_earlier_task_is_refused(followup):
    task_file = followup["task"] / "task.json"
    task = json.loads(task_file.read_text())
    for key in ("after", "memory"):
        task_file.write_text(json.dumps({k: v for k, v in task.items() if k != key}))
        with pytest.raises(SystemExit, match="'after' and 'memory'.*go together"):
            run(followup)
    assert not followup["out"].exists()


def test_a_followups_win_is_never_the_clear_win_and_its_loss_still_fails(tmp_path):
    ok, low = {"acceptance": True, "remembered": 2}, {"acceptance": True, "remembered": 0}

    def followup_run(name, direct, harness):
        out = tmp_path / name
        write_run(out, name, direct, harness, decides=["remembered"], after="first")
        record = json.loads((out / "harness/arm.json").read_text())
        record["memory"] = dict(after="first", imported=2)
        (out / "harness/arm.json").write_text(json.dumps(record))
        v = gate.report(out)
        # an arm that kept no receipt says nothing about what was recalled
        assert v["memory"] == dict(after="first", imported=2, recalled=None)
        return out, v

    won, v = followup_run("won", low, ok)
    assert (v["outcome"], v["gate"]) == ("better", "PASS")
    assert gate.summary([won], ["won"])["gate"] == "FAIL", "the direct arm was not told"
    other = tmp_path / "other"
    write_run(other, "other", dict(ok, cause=0), dict(ok, cause=1))
    assert gate.summary([won, other], ["won", "other"])["gate"] == "PASS"
    lost, v = followup_run("lost", ok, low)
    assert v["outcome"] == "worse"
    assert gate.summary([lost, other], ["lost", "other"])["gate"] == "FAIL"
