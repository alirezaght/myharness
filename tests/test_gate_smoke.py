"""The host smoke test (#376): its checks read a receipt and the task's kept logs, and the tool
runs each installed host through `harness run`. Every host here is a stand-in CLI."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest
from test_core_executor import PY, calls, execute, repo  # noqa: F401 - the stand-in CLI fixture
from test_core_hosts_and_eval import make_fake_host

from harness.core import hosts

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import smoke  # noqa: E402

MENDED = smoke.FILES["ranges.py"].replace(
    "> high:\n        return low", "> high:\n        return high"
)
APPROVE = json.dumps(dict(verdict="APPROVE", findings=[]))
# A host CLI that never answers: it notes its process id, waits for its peers to start
# (STUB_PEERS) or just for STUB_SECONDS, and fails like an overloaded service.
STUB = f"#!{PY}" + textwrap.dedent("""
    import os, sys, time
    from pathlib import Path
    marks, name = Path(os.environ["STUB_MARKS"]), Path(sys.argv[0]).name
    (marks / name).write_text(str(os.getpid()))
    peers = os.environ.get("STUB_PEERS")
    until = time.time() + float(os.environ["STUB_SECONDS"])
    while time.time() < until:
        if peers and all((marks / peer).exists() for peer in peers.split(",")):
            (marks / (name + ".met")).write_text("")
            break
        time.sleep(0.05)
    sys.exit("overloaded")
    """)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No test here can reach a real host CLI or the developer's own Harness state. PATH keeps
    only folders without a host CLI, behind the test's own folder, where it puts its stand-ins
    under the hosts' names: the tool then starts them as it starts the real ones."""
    folders = [
        folder
        for folder in os.get_exec_path()
        if not any(shutil.which(host, path=folder) for host in hosts.SUPPORTED_HOSTS)
    ]
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path), *folders]))
    assert not any(shutil.which(host) for host in hosts.SUPPORTED_HOSTS)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # These tests compare whole note lists; a machine without a sandbox would add a note.
    monkeypatch.setenv("MYHARNESS_TEST_SANDBOX", "0")


def mending(monkeypatch):
    """The stand-in writer mends the seeded defect and names the standard-library test run."""
    monkeypatch.setenv("FAKE_SCENARIO", "repair")
    monkeypatch.setenv("FAKE_REPAIR", json.dumps({"ranges.py": MENDED}))
    monkeypatch.setenv("FAKE_TEST_COMMAND", f"{PY} -m unittest")


def finished(r, monkeypatch, **options):
    """A stand-in run made in this process: its receipt and its task folder."""
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(r, **options)
    run.execute()
    folder = store.folder(task)
    return json.loads((folder / "result.json").read_text()), folder


def stub(tmp_path, monkeypatch, *names, seconds, peers=None):
    marks = tmp_path / "marks"
    marks.mkdir()
    for name in names:
        (tmp_path / name).write_text(STUB)
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("STUB_MARKS", str(marks))
    monkeypatch.setenv("STUB_SECONDS", str(seconds))
    if peers:
        monkeypatch.setenv("STUB_PEERS", peers)
    return marks


def gone(pid, within=10):
    """Whether the process ends within `within` seconds."""
    until = time.time() + within
    while time.time() < until:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_the_seeded_test_fails_on_the_defect_with_the_standard_library_alone(tmp_path):
    seeded = tmp_path / "seeded"
    smoke.seed(seeded)
    bare = [PY, "-I", "-S", "-m", "unittest"]  # no site-packages: only the standard library
    failing = subprocess.run(bare, cwd=seeded, capture_output=True, text=True)
    assert failing.returncode == 1 and "FAILED (failures=1)" in failing.stderr
    assert "FAIL: test_a_value_above_the_range_becomes_the_upper_bound" in failing.stderr
    # committed, and a test run leaves nothing for Harness to capture as the writer's change
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=seeded, text=True)
    assert status == "" and (seeded / "__pycache__").is_dir()
    assert MENDED != smoke.FILES["ranges.py"]
    (seeded / "ranges.py").write_text(MENDED)
    assert subprocess.run(bare, cwd=seeded, capture_output=True).returncode == 0


def test_a_healthy_run_passes_every_check_and_keeps_its_receipt_and_logs(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
    capsys,
):
    mending(monkeypatch)
    out = tmp_path / "kept"
    assert smoke.main(["--out", str(out)]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert rows[0].startswith(
        "claude: pass · approved · writer opus, reviewer fable · 2,220 tokens · "
    )
    # every other supported host is asked for too; without a CLI it is skipped, and the exit
    # code stays zero
    assert rows[1:] == [
        f"{host}: skipped · {host} is not installed" for host in ("codex", "gemini", "agy")
    ]
    assert sorted(path.name for path in out.iterdir()) == ["claude"]
    # the fixed request went through Harness to the host's writer, then to a reviewer
    made = calls(repo)
    assert [c["role"] for c in made] == ["writer", "reviewer"]
    assert smoke.REQUEST in made[0]["prompt"]
    # kept: the receipt of that run, both sessions' logs and what `harness run` printed
    receipt = json.loads((out / "claude/result.json").read_text())
    assert receipt["status"] == "approved" and receipt["files"] == ["ranges.py"]
    assert receipt["tests"]["command"] == f"{PY} -m unittest" and receipt["tests"]["exit"] == 0
    assert '"type": "result"' in (out / "claude/writer-1.log").read_text()
    assert "APPROVE" in (out / "claude/reviewer1-1.log").read_text()
    printed = (out / "claude/run.log").read_text()
    assert "Harness recorded this request as task" in printed and "APPROVED" in printed
    # the repository was a throwaway: it is gone, with the task folder Harness kept in it
    assert not Path(re.search(r"details: (.+)/\.git/", printed)[1]).exists()


def test_a_run_without_a_review_fails_review_happened_and_the_tool_exits_non_zero(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
    capsys,
):
    mending(monkeypatch)
    monkeypatch.setenv("FAKE_REVIEW", "fail")
    monkeypatch.setattr(smoke, "RUNS", tmp_path / "runs")
    assert smoke.main(["--hosts", "claude", "--json"]) == 1
    [row] = json.loads(capsys.readouterr().out)
    assert row["result"] == "fail" and row["status"] == "needs_attention"
    # the reviewer's turn failed: no verdict, and no reviewer usage in the receipt
    assert row["failed"] == ["review_happened", "receipt_complete", "outcome"]
    assert row["checks"]["review_happened"] == "the review returned no verdict"
    assert row["checks"]["receipt_complete"] == "missing: reviewer usage"
    assert row["notes"] == ["reviewer_failed"]
    assert (row["writer_model"], row["reviewer_model"], row["tokens"]) == ("opus", "fable", 1110)
    # without --out, the run is kept in a dated folder under the tool's own runs folder
    [dated] = (tmp_path / "runs").iterdir()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d-\d{6}", dated.name)
    assert row["out"] == str((dated / "claude").resolve())
    assert json.loads((dated / "claude/result.json").read_text())["status"] == "needs_attention"


def test_the_default_output_folder_is_ignored_by_git():
    ignored = subprocess.run(["git", "check-ignore", "-q", str(smoke.RUNS / "x")], cwd=ROOT)
    assert ignored.returncode == 0


def test_a_review_skipped_as_unavailable_fails_like_the_release_that_skipped_reviews(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    receipt, folder = finished(
        repo, monkeypatch, reviewer_executable=str(tmp_path / "missing-reviewer")
    )
    row = smoke.judge("claude", receipt, folder)
    assert row["result"] == "fail" and row["notes"] == ["reviewer_failed"]
    assert row["failed"] == ["review_happened", "reviewer_tool_free", "receipt_complete", "outcome"]
    assert row["checks"]["review_happened"] == "the review was skipped"
    assert row["checks"]["reviewer_tool_free"] == "no reviewer log to read"
    assert row["checks"]["receipt_complete"] == "missing: reviewer_model, reviewer usage"
    assert row["checks"]["outcome"] == "status needs_attention"


def test_a_reviewer_turn_with_a_tool_call_fails_reviewer_tool_free(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_REVIEW", "tool-used")
    receipt, folder = finished(repo, monkeypatch)
    row = smoke.judge("claude", receipt, folder)
    assert {"review_happened", "reviewer_tool_free", "outcome"} <= set(row["failed"])
    assert row["checks"]["reviewer_tool_free"] == (
        f"Claude reported tool activity (log {folder / 'reviewer1-1.log'})"
    )


def test_a_tool_call_is_read_from_the_reviewers_log_even_when_the_receipt_notes_none(
    repo,  # noqa: F811
    monkeypatch,
):
    receipt, folder = finished(repo, monkeypatch)
    assert smoke.judge("claude", receipt, folder)["result"] == "pass" and receipt["notes"] == []
    log = folder / "reviewer1-1.log"
    clean = log.read_text()
    used = dict(type="tool_use", id="t1", name="Read", input={})
    log.write_text(clean + json.dumps(dict(type="assistant", message=dict(content=[used]))) + "\n")
    row = smoke.judge("claude", receipt, folder)
    assert row["failed"] == ["reviewer_tool_free"]
    assert "Claude reported tool activity" in row["checks"]["reviewer_tool_free"]
    # what Harness noted itself counts as well, and a review whose log is gone proves nothing
    log.write_text(clean)
    noted = dict(code="reviewer_isolation_failed", kind="advisory", detail="tools were exposed")
    assert smoke.reviewer_tool_free({**receipt, "notes": [noted]}, folder) == "tools were exposed"
    log.unlink()
    assert smoke.judge("claude", receipt, folder)["failed"] == ["reviewer_tool_free"]


@pytest.mark.parametrize(
    "host,clean,tool",
    [
        (
            "claude",
            [
                dict(type="system", subtype="init", tools=[], mcp_servers=[]),
                dict(type="result", subtype="success", is_error=False, result=APPROVE),
            ],
            dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="t")])),
        ),
        (
            "codex",
            [dict(type="item.completed", item=dict(type="agent_message", text=APPROVE))],
            dict(type="item.started", item=dict(type="command_execution")),
        ),
        (
            "gemini",
            [dict(type="init"), dict(type="result", status="success", response=APPROVE)],
            dict(type="tool_use", tool_name="read_file"),
        ),
        (
            "agy",
            [
                dict(event="init", init=dict(agent="myharness-review", permission_mode="strict")),
                dict(event="result", result=dict(status="SUCCESS", response=APPROVE)),
            ],
            dict(event="step_update", step_update=dict(step_type="tool", state="DONE")),
        ),
    ],
)
def test_each_hosts_reviewer_log_is_read_in_that_hosts_event_format(tmp_path, host, clean, tool):
    log = tmp_path / "reviewer1-1.log"
    receipt = dict(reviewer_host=host)
    log.write_text("\n".join(map(json.dumps, clean)))
    assert smoke.reviewer_tool_free(receipt, tmp_path) is None
    log.write_text("\n".join(map(json.dumps, [clean[0], tool, *clean[1:]])))
    assert f"(log {log})" in smoke.reviewer_tool_free(receipt, tmp_path)
    # the same events mean nothing to another host's adapter: the receipt names whose log it is
    other = "codex" if host == "gemini" else "gemini"
    assert smoke.reviewer_tool_free(dict(reviewer_host=other), tmp_path) != (
        smoke.reviewer_tool_free(receipt, tmp_path)
    )
    assert "no adapter" in smoke.reviewer_tool_free(dict(reviewer_host="other"), tmp_path)


def tool_call(host, command=None, path=None):
    """One tool call of a writer, as that host reports it."""
    if host == "claude":
        name, args = ("Bash", dict(command=command)) if command else ("Read", dict(file_path=path))
        content = [dict(type="tool_use", id="t", name=name, input=args)]
        return dict(type="assistant", message=dict(content=content))
    if host == "codex":
        if command:
            item = dict(type="command_execution", command=f"/bin/sh -lc '{command}'")
        else:
            item = dict(type="file_change", changes=[dict(path=path)])
        return dict(type="item.completed", item=item)
    if host == "gemini":
        args = dict(command=command) if command else dict(absolute_path=path)
        return dict(type="tool_use", tool_name="t", parameters=args)
    args = dict(CommandLine=command) if command else dict(Path=path)
    info = dict(name="t", parameters=args)
    return dict(event="step_update", step_update=dict(step_type="tool", tool_info=info))


@pytest.mark.parametrize("host", hosts.SUPPORTED_HOSTS)
def test_a_writer_that_leaves_its_repository_or_starts_harness_fails(tmp_path, host):
    def reason(**call):
        (tmp_path / "writer-1.log").write_text(json.dumps(tool_call(host, **call)) + "\n")
        return smoke.writer_on_task({}, tmp_path)

    inside = str(Path(tempfile.gettempdir()) / "harness-smoke-x/repo/ranges.py")
    assert reason(path=inside) is None
    for path in ("~/.agents/skills/debug/SKILL.md", "/etc/hosts"):
        assert reason(path=path) == f"read outside the repository: {path}"
    for command in (
        "cat ranges.py test_ranges.py",
        "/usr/bin/python3 -m unittest 2>/dev/null",
        "PYTHONPATH=. /usr/bin/python3 -m unittest && git diff",
        f"cat {inside}",
        'sed -n "/def clamp/,/return/p" ranges.py',
        'grep -rn "harness" . ; ls harness',
    ):
        assert reason(command=command) is None, command
    for command, path in (
        ("cat ~/.agents/skills/debug/SKILL.md", "~/.agents/skills/debug/SKILL.md"),
        ("git status && ls $HOME/.codex", "$HOME/.codex"),
        ("ls ${CODEX_HOME}/skills", "${CODEX_HOME}/skills"),
        ("cat /etc/hosts | head -1", "/etc/hosts"),
        (f"cat {tempfile.gettempdir()}/../../../../../../etc/hosts", "/etc/hosts"),
    ):
        assert reason(command=command) == f"read outside the repository: {path}"
    for command in (
        "harness --help",
        "git status; myharness run t1",
        "XDG_STATE_HOME=state plugin/scripts/harness record",
        "python3 -m harness.core run",
    ):
        assert reason(command=command).startswith("started Harness: "), command


def test_an_off_task_writer_fails_an_otherwise_healthy_run(repo, monkeypatch):  # noqa: F811
    receipt, folder = finished(repo, monkeypatch)
    log = folder / "writer-1.log"
    # what the host loaded at its start is not something the writer read
    started = dict(type="system", subtype="init", memory_path="~/.claude/memory")
    log.write_text(json.dumps(started) + "\n" + log.read_text())
    assert smoke.judge("claude", receipt, folder)["result"] == "pass"
    log.write_text(log.read_text() + json.dumps(tool_call("claude", "harness run")) + "\n")
    row = smoke.judge("claude", receipt, folder)
    assert row["failed"] == ["writer_on_task"]
    assert "  writer_on_task: started Harness: harness" in smoke.text(row).splitlines()


def test_a_reviewer_that_fell_back_to_the_default_does_not_fail_distinct_reviewer(
    repo,  # noqa: F811
    monkeypatch,
):
    # the writer is on the CLI's default too, so only the reported fallback tells them apart
    receipt, folder = finished(
        repo, monkeypatch, writer_model="default", reviewer_model="unavailable"
    )
    assert (receipt["writer_model"], receipt["reviewer_model"]) == ("default", "default")
    row = smoke.judge("claude", receipt, folder)
    assert row["result"] == "pass" and row["notes"] == ["reviewer_fallback"]
    assert " · notes: reviewer_fallback" in smoke.text(row)
    unreported = {**receipt, "notes": []}
    assert smoke.judge("claude", unreported, folder)["failed"] == ["distinct_reviewer"]


def test_a_reviewer_on_the_writers_own_choice_fails_distinct_reviewer(repo, monkeypatch):  # noqa: F811
    receipt, folder = finished(repo, monkeypatch, writer_model="same", reviewer_model="same")
    row = smoke.judge("claude", receipt, folder)
    assert row["status"] == "approved" and row["failed"] == ["distinct_reviewer"]
    assert row["checks"]["distinct_reviewer"] == "the writer and the reviewer both ran on same"
    assert smoke.text(row).splitlines() == [
        f"claude: fail (distinct_reviewer) · approved · writer same, reviewer same · "
        f"2,220 tokens · {receipt['seconds']:.1f} s",
        "  distinct_reviewer: the writer and the reviewer both ran on same",
    ]


def test_each_check_fails_on_its_own_evidence_and_on_nothing_else(repo, monkeypatch):  # noqa: F811
    receipt, folder = finished(repo, monkeypatch)
    assert smoke.judge("claude", receipt, folder)["result"] == "pass"

    def failed(change):
        altered = json.loads(json.dumps(receipt))
        change(altered)
        return smoke.judge("claude", altered, folder)["failed"]

    def without(stage):
        return lambda r: r.update(stages=[s for s in r["stages"] if s["stage"] != stage])

    def unanswered(r):
        next(s for s in r["stages"] if s["stage"] == "review")["verdict"] = None

    # a status other than approved is a failure of the outcome only
    assert failed(lambda r: r.update(status="needs_attention")) == ["outcome"]
    assert failed(unanswered) == ["review_happened"]
    assert failed(lambda r: r.update(tests=None)) == ["checks_ran"]
    assert failed(lambda r: r["tests"].update(exit=None)) == ["checks_ran"]
    assert failed(lambda r: r["tests"].pop("seconds")) == ["checks_ran"]
    assert failed(lambda r: r["tests"].update(env_error=True, exit=127)) == ["checks_ran"]
    assert failed(without("checks")) == ["checks_ran", "receipt_complete"]
    assert failed(without("finalize")) == ["receipt_complete"]
    assert failed(lambda r: r.pop("harness_version")) == ["receipt_complete"]
    assert failed(lambda r: r.update(reviewer_host=None)) == [
        "reviewer_tool_free",
        "receipt_complete",
    ]
    assert failed(lambda r: r["usage"]["sessions"]["writer"].update(tokens=0)) == [
        "receipt_complete"
    ]
    assert failed(lambda r: r["usage"]["sessions"].pop("reviewer1")) == ["receipt_complete"]
    # no receipt at all: nothing is shown to hold but what the writer's own log shows
    assert smoke.judge("claude", {}, folder)["failed"] == [
        c.__name__ for c in smoke.CHECKS if c is not smoke.writer_on_task
    ]
    (folder / "writer-1.log").unlink()
    assert smoke.judge("claude", receipt, folder)["failed"] == ["writer_on_task"]


def test_a_host_that_is_not_signed_in_is_skipped_with_the_reason_harness_gave(
    monkeypatch, tmp_path, capsys
):
    make_fake_host(tmp_path / "gemini", "gemini")
    monkeypatch.setenv("FAKE_CALLS", str(tmp_path / "calls.json"))
    monkeypatch.setenv("FAKE_AUTH_ERR", "1")
    out = tmp_path / "kept"
    assert smoke.main(["--hosts", "gemini", "--out", str(out)]) == 0
    assert capsys.readouterr().out.startswith(
        "gemini: skipped · writer: Please login to authenticate (log "
    )
    stopped = json.loads((out / "gemini/result.json").read_text())
    assert stopped["status"] == "stopped" and stopped["stop"]["code"] == "host_signed_out"


def test_jobs_runs_the_hosts_at_the_same_time_and_a_stopped_run_fails(
    monkeypatch, tmp_path, capsys
):
    # each stand-in ends as soon as it has seen the other one running, or after 20 seconds alone
    marks = stub(tmp_path, monkeypatch, "codex", "gemini", seconds=20, peers="codex,gemini")
    out = tmp_path / "kept"
    assert smoke.main(["--hosts", "codex,gemini", "--jobs", "2", "--out", str(out), "--json"]) == 1
    assert (marks / "codex.met").exists() and (marks / "gemini.met").exists()
    rows = json.loads(capsys.readouterr().out)
    assert [(row["host"], row["result"], row["status"]) for row in rows] == [
        ("codex", "fail", "stopped"),
        ("gemini", "fail", "stopped"),
    ]
    for row in rows:
        # a writer that failed for another reason than the sign-in is a failure, never a skip
        assert row["checks"]["outcome"].startswith("status stopped (writer_failed: writer: ")
        kept = json.loads((out / row["host"] / "result.json").read_text())
        assert kept["host"] == row["host"]
        assert (out / row["host"] / "writer-1.err").read_text().strip() == "overloaded"


def test_a_run_that_outlasts_the_wait_fails_without_a_receipt_and_is_stopped(
    monkeypatch, tmp_path, capsys
):
    marks = stub(tmp_path, monkeypatch, "codex", seconds=300)
    monkeypatch.setattr(smoke, "WAIT", 1)
    out = tmp_path / "kept"
    assert smoke.main(["--hosts", "codex", "--out", str(out)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "codex: fail (writer_on_task, review_happened, reviewer_tool_free, distinct_reviewer, checks_ran, "
        "receipt_complete, outcome) · no receipt · writer -, reviewer - · - tokens · - s"
    )
    assert "  outcome: no receipt" in lines
    assert "still running" in (out / "codex/run.log").read_text()
    assert not (out / "codex/result.json").exists()
    # nothing of the run stays behind: neither Harness's worker nor the host session it started
    assert gone(int((out / "codex/worker.pid").read_text()))
    assert gone(int((marks / "codex").read_text()))


def test_an_unknown_host_or_a_folder_that_holds_a_run_is_refused_before_any_run(
    repo,  # noqa: F811
    tmp_path,
    capsys,
):
    (tmp_path / "kept/claude").mkdir(parents=True)
    for argv in (
        ["--hosts", "claude,nope"],
        ["--hosts", "claude", "--out", str(tmp_path / "kept")],
    ):
        with pytest.raises(SystemExit) as refused:
            smoke.main(argv)
        assert refused.value.code == 2
    said = capsys.readouterr().err
    assert "unsupported host nope" in said and "already holds a run of claude" in said
    assert not repo["calls"].exists() and list((tmp_path / "kept/claude").iterdir()) == []
