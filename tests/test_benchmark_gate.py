"""The benchmark gate meters every session an arm starts and stops an arm that passes 2x direct."""

import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import gate  # noqa: E402
import meter  # noqa: E402

FAKE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """Stand-in host CLI: writes a transcript like Claude's, edits the checkout, prints a result."""
    import json, os, re, sys, time, uuid
    from pathlib import Path
    args = sys.argv[1:]
    prompt = sys.stdin.read()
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
    if prompt.startswith("/myharness:harness") and mode == "spend":
        for n in range(60):
            call(n, 1000); time.sleep(0.1)
    elif prompt.startswith("/myharness:harness"):
        call(0, 1500)
        Path("feature.py").write_text("VALUE = 2\\n")
        done = Path(".git/myharness/tasks/t1"); done.mkdir(parents=True)
        (done / "result.json").write_text(json.dumps({"status": "approved"}))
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


def test_harness_over_twice_direct_is_stopped_early_and_kept(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "spend")
    assert run(setup) == 1
    harness = json.loads((setup["out"] / "harness/arm.json").read_text())
    assert harness["stopped"]["reason"] == "tokens"
    # stopped well before the fake session would have finished (60 calls, 6 s)
    assert harness["tokens"] < 60000 and harness["seconds"] < 5.5
    assert json.loads((setup["out"] / "gate.json").read_text())["gate"] == "FAIL"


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


def test_a_diagnostic_run_lets_the_harness_finish_and_is_never_a_pass(setup, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "spend")
    out = setup["out"]
    argv = ["run", "--task", str(setup["task"]), "--claude", str(setup["fake"])]
    argv += ["--home", str(setup["home"]), "--no-stop", "--out", str(out)]
    assert gate.main(argv) == 1
    harness = json.loads((out / "harness/arm.json").read_text())
    assert harness["stopped"] is None and harness["tokens"] >= 60000, "it ran to the end"
    assert json.loads((out / "gate.json").read_text())["gate"].startswith("DIAGNOSTIC (would ")
