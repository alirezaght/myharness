"""The Codex progress widget's MCP server (#318): what Codex sees over stdio, and the step list it
returns, which must be the one `harness watch` draws."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.core import cli, progress, widget
from harness.core.progress import Progress

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "plugins/myharness/scripts/harness"
TASK = "t20261208-110821-1761c2"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path


def task_folder_path(root, task=TASK):
    return root / "repo/.git/myharness/tasks" / task


def task_folder(root, task=TASK):
    folder = task_folder_path(root, task)
    folder.mkdir(parents=True)
    return folder


class Server:
    """The server as Codex starts it: the plugin's launcher, `-m harness.core.widget`, stdio."""

    def __init__(self, env):
        self.process = subprocess.Popen(
            [sys.executable, str(LAUNCHER), "-m", "harness.core.widget"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
            cwd=ROOT / "plugins/myharness",
        )
        self.id = 0

    def ask(self, method, **params):
        self.id += 1
        request = dict(jsonrpc="2.0", id=self.id, method=method, params=params)
        self.process.stdin.write(json.dumps(request) + "\n")
        self.process.stdin.flush()
        answer = json.loads(self.process.stdout.readline())
        assert answer["id"] == self.id
        return answer

    def tell(self, method):
        self.process.stdin.write(json.dumps(dict(jsonrpc="2.0", method=method)) + "\n")
        self.process.stdin.flush()

    def close(self):
        self.process.stdin.close()
        return self.process.wait(10)


def test_codex_lists_reads_and_calls_the_widget_and_each_refresh_shows_the_run_further(state):
    env = dict(os.environ, XDG_STATE_HOME=os.environ["XDG_STATE_HOME"])
    server = Server(env)
    try:
        init = server.ask("initialize", protocolVersion="2025-06-18", capabilities={})
        assert "io.modelcontextprotocol/ui" in init["result"]["capabilities"]["extensions"]
        server.tell("notifications/initialized")  # gets no answer, and no answer is read

        tools = {t["name"]: t for t in server.ask("tools/list")["result"]["tools"]}
        shown, refresh = tools["harness_progress"], tools["harness_progress_view"]
        assert shown["_meta"]["ui"]["resourceUri"] == widget.URI
        assert shown["_meta"]["openai/outputTemplate"] == widget.URI
        ui = shown["_meta"]["openai/ui"]
        assert ui["preferredModelDisplayMode"] == "fullscreen"
        assert {"type": "thread"} in ui["entrypoints"]
        # the widget calls it through the host: the app must see it (as the Codex spike did)
        assert "app" in refresh["_meta"]["ui"]["visibility"]

        (resource,) = server.ask("resources/list")["result"]["resources"]
        assert (resource["uri"], resource["mimeType"]) == (widget.URI, "text/html;profile=mcp-app")
        (page,) = server.ask("resources/read", uri=widget.URI)["result"]["contents"]
        assert page["mimeType"] == "text/html;profile=mcp-app"
        modes = page["_meta"]["openai/ui"]
        assert modes["preferredDisplayMode"] == ui["preferredModelDisplayMode"]
        assert set(modes["availableDisplayModes"]) == {"fullscreen", "inline"}
        assert "harness_progress_view" in page["text"] and "setInterval" in page["text"]

        # the widget opens before the run starts: it waits
        opened = server.ask("tools/call", name="harness_progress", arguments={})["result"]
        since = opened["structuredContent"]["since"]
        assert opened["structuredContent"]["waiting"] is True

        def refresh_now():
            arguments = {"since": since}
            answer = server.ask("tools/call", name="harness_progress_view", arguments=arguments)
            return answer["result"]["structuredContent"]

        assert refresh_now()["waiting"] is True
        # the run starts: `harness run` leaves its note, the run writes its progress
        folder = task_folder(state)
        run = Progress(folder)
        cli.announce(TASK, folder)
        run.stage("writer, round 1", writer=True)
        first = refresh_now()
        assert (first["task"], first["waiting"], first["final"]) == (TASK, False, False)
        assert first["lines"][0].startswith(f"harness {TASK} · ")
        assert first["lines"][-1].startswith("  → writer, round 1 · ")
        run.emit("tests", "tests: 1 failed, 1 passed — test_edges: assert 5 == 0")
        run.outcome("writer, round 1: done (0:40)")
        second = refresh_now()
        assert "  ✓ writer, round 1: done (0:40)" in second["lines"]
        assert "  tests: 1 failed, 1 passed — test_edges: assert 5 == 0" in second["lines"]
        run.emit("final", "APPROVED · 1 round(s) · 2,220 tokens")
        last = refresh_now()
        assert last["final"] is True
        assert last["lines"][0].endswith("· APPROVED · 1 round(s) · 2,220 tokens")

        unknown = server.ask("tools/call", name="rm_rf", arguments={})
        assert unknown["error"]["code"] == -32602
        # a broken record is the server's error, not an unknown tool; the server goes on
        with (folder / progress.LOG).open("a") as log:
            log.write(json.dumps({"kind": "stage"}) + "\n")
        broken = server.ask("tools/call", name="harness_progress_view", arguments={"task": TASK})
        assert broken["error"]["code"] == -32603
        assert server.ask("ping")["result"] == {}  # still serving after an error
    finally:
        assert server.close() == 0


def test_the_step_list_is_the_one_harness_watch_draws(state):
    folder = task_folder(state)
    clock = [1000.0]
    run = Progress(folder, clock=lambda: clock[0])
    cli.announce(TASK, folder)
    clock[0] += 10
    run.stage("writer, round 1", writer=True)
    run.emit("edit", "edit calc.py")
    clock[0] += 30
    run.outcome("writer, round 1: done (0:40)")
    run.stage("checks and review (fable)")
    shot = widget.snapshot(TASK, since=1000.0, now=1070.0)
    records = progress.read(folder)[0]
    assert shot["lines"] == progress.render(TASK, records, 70.0)
    assert shot["lines"][0] == f"harness {TASK} · 1:10"
    assert "  → checks and review (fable) · 0:30" in shot["lines"]


def test_the_widget_carries_the_solution_the_diagram_tab_draws(state):
    folder = task_folder(state)
    clock = [1000.0]
    run = Progress(folder, clock=lambda: clock[0])
    cli.announce(TASK, folder)
    run.stage("writer, round 1", writer=True)
    (folder / "progress.diagram.json").write_text(
        json.dumps(
            dict(
                change=dict(CAUSE="no cap", CHANGE="cap at 100"),
                nodes=[dict(layer="changed", label="calc.py", added=3, removed=1)],
            )
        )
    )
    shot = widget.snapshot(TASK, since=1000.0, now=1005.0)
    assert shot["solution"]["cause"] == "no cap" and shot["solution"]["fix"] == "cap at 100"
    assert shot["solution"]["files"] == [dict(name="calc.py", added=3, removed=1)]
    assert shot["solution"]["proof"][1]["text"] == "Review pending"


def test_a_widget_with_no_task_follows_the_run_started_after_it_not_an_earlier_result(state):
    folder = task_folder(state)
    run = Progress(folder)
    run.stage("writer, round 1", writer=True)
    cli.announce(TASK, folder)
    at = json.loads((state / "state/myharness/live/latest.json").read_text())["at"]
    # one opened just before (or a moment after) the run started follows it, and keeps to it
    fresh = widget.snapshot(None, since=at + 3, now=at + 4)
    assert (fresh["task"], fresh["earlier"]) == (TASK, False)
    run.emit("final", "APPROVED · 1 round(s) · 10 tokens")
    done = json.loads((folder / progress.VIEW).read_text())
    ended = done["started"] + done["t"]
    # a widget opened a minute after that run ended waits for the next one
    assert widget.snapshot(None, since=ended + 60, now=ended + 61)["waiting"] is True


def test_a_widget_opened_during_a_run_shows_that_run_until_the_next_one_starts(state):
    # #335: opened with no task six minutes into a run, the widget stayed empty
    folder = task_folder(state)
    run = Progress(folder)  # this process is the worker: it is still there
    run.stage("writer, round 1", writer=True)
    cli.announce(TASK, folder)
    at = json.loads((state / "state/myharness/live/latest.json").read_text())["at"]
    shot = widget.snapshot(None, since=at + 360, now=at + 361)
    assert (shot["task"], shot["waiting"], shot["final"]) == (TASK, False, False)
    assert shot["lines"][-1].startswith("  → writer, round 1 · ")
    # marked as found, not asked for: the widget does not lock onto it, so the run it was opened
    # for takes over when it starts
    assert shot["earlier"] is True
    other = "t20261208-120000-aaaaaa"
    later = Progress(task_folder(state, other))
    later.stage("writer, round 1", writer=True)
    cli.announce(other, task_folder_path(state, other))
    note = state / "state/myharness/live/latest.json"
    note.write_text(json.dumps(dict(json.loads(note.read_text()), at=at + 400)))
    assert widget.snapshot(None, since=at + 360, now=at + 401)["task"] == other
    # the run it found ends while the widget is open: its result is shown, not hidden
    cli.announce(TASK, folder)
    note.write_text(json.dumps(dict(json.loads(note.read_text()), at=at)))
    run.emit("final", "APPROVED · 1 round(s) · 10 tokens")
    started = json.loads((folder / progress.VIEW).read_text())["started"]
    assert widget.snapshot(None, since=started - 100, now=started + 1)["final"] is True


def test_a_run_whose_worker_is_gone_is_not_shown_as_the_run_in_progress(state):
    folder = task_folder(state)
    Progress(folder).stage("writer, round 1", writer=True)
    cli.announce(TASK, folder)
    at = json.loads((state / "state/myharness/live/latest.json").read_text())["at"]
    view = folder / progress.VIEW
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    for pid in (gone.pid, 0, 1, -1, "x", None):
        view.write_text(json.dumps(dict(json.loads(view.read_text()), pid=pid)))
        assert widget.snapshot(None, since=at + 360, now=at + 361)["waiting"] is True, pid


def test_a_rerun_of_a_task_does_not_show_its_earlier_result(state):
    folder = task_folder(state)
    clock = [1000.0]
    run = Progress(folder, clock=lambda: clock[0])
    cli.announce(TASK, folder)
    clock[0] += 20
    run.emit("final", "STOPPED: writer_failed")
    assert widget.snapshot(TASK, since=1200.0, now=1201.0) == dict(
        task=TASK, lines=[], final=False, waiting=True
    )
    assert widget.snapshot(TASK, since=1010.0, now=1201.0)["final"] is True


def test_the_server_reads_only_harness_task_folders(state, tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / progress.VIEW).write_text(json.dumps(dict(final=False, started=0, t=0)))
    (secret / progress.LOG).write_text(json.dumps(dict(t=0, kind="stage", text="SECRET")) + "\n")
    live = state / "state/myharness/live"
    live.mkdir(parents=True)
    note = dict(task=TASK, view=str(secret / progress.VIEW), at=0)
    (live / f"{TASK}.json").write_text(json.dumps(note))
    shot = widget.snapshot(TASK, since=0, now=1)
    assert shot["waiting"] is True and "SECRET" not in json.dumps(shot)
    # a task id is a task id: never a path
    escaped = widget.snapshot("../../secret/x", since=0, now=1)
    assert (
        escaped["waiting"] is True
        and escaped["task"] is None
        and "not a task id" in escaped["error"]
    )


def test_a_task_id_with_anything_around_it_is_not_one(state):
    folder = task_folder(state)
    Progress(folder).stage("writer, round 1", writer=True)
    cli.announce(TASK, folder)
    assert widget.snapshot(TASK, since=0, now=1)["waiting"] is False
    for bad in (TASK + "\n", " " + TASK, TASK + "/../x"):
        shot = widget.snapshot(bad, since=0, now=1)
        assert shot["waiting"] is True and "not a task id" in shot["error"]


def test_a_symlinked_progress_file_is_not_read(state, tmp_path):
    folder = task_folder(state)
    elsewhere = tmp_path / "elsewhere.log"
    elsewhere.write_text(json.dumps(dict(t=0, kind="stage", text="ELSEWHERE")) + "\n")
    run = Progress(folder)
    run.stage("writer, round 1", writer=True)
    cli.announce(TASK, folder)
    (folder / progress.LOG).unlink()
    (folder / progress.LOG).symlink_to(elsewhere)
    shot = widget.snapshot(TASK, since=0, now=1)
    assert shot["waiting"] is True and "ELSEWHERE" not in json.dumps(shot)


def test_widget_snapshot_exposes_spec_plan_and_summary_and_rejects_symlinked_spec(state, tmp_path):
    folder = task_folder(state)
    (folder / "spec.md").write_text(
        "Cap charge at 100.\n\nClarified with the developer:\nClamp negatives to 0.\n"
    )
    run = Progress(folder)
    cli.announce(TASK, folder)
    run.stage("writer, round 1", writer=True)
    run.emit("plan", "plan: 2 steps", steps=["Inspect billing", "Cap charge at 100"])
    run.outcome("writer, round 1: done (0:10)")
    run.emit("final", "NEEDS_ATTENTION · 1 round(s) · 500 tokens")
    (folder / "result.json").write_text(
        json.dumps(
            {
                "status": "needs_attention",
                "rounds": 1,
                "size": {"added": 6, "removed": 1},
                "files": ["billing.py"],
                "open_findings": ["billing.py: handle None input"],
                "removal_candidates": ["unused helper foo"],
                "root_cause": "CAUSE: missing cap\nOWNER: billing.py\nCHANGE: cap at 100",
                "usage": {"tokens": 500, "breakdown": {"input": 400, "output": 100}},
            }
        )
    )
    shot = widget.snapshot(TASK, since=0)
    assert "Cap charge at 100." in shot["spec"]
    assert "Clarified with the developer:" in shot["spec"]
    assert shot["plan"] == ["Inspect billing", "Cap charge at 100"]
    assert shot["summary"]["added"] == 6 and shot["summary"]["removed"] == 1
    assert shot["summary"]["files"] == ["billing.py"]
    assert shot["summary"]["findings"] == ["billing.py: handle None input"]
    assert shot["summary"]["change"] == {
        "CAUSE": "missing cap",
        "OWNER": "billing.py",
        "CHANGE": "cap at 100",
    }

    secret = tmp_path / "secret.md"
    secret.write_text("TOP SECRET")
    (folder / "spec.md").unlink()
    (folder / "spec.md").symlink_to(secret)
    safe = widget.snapshot(TASK, since=0)
    assert safe["spec"] is None and "TOP SECRET" not in json.dumps(safe)


OLD_PYTHON = Path("/usr/bin/python3")  # the system's own, older than Harness needs (macOS: 3.9)


def _too_old(python):
    probe = [str(python), "-c", "import sys;print(sys.version_info[:2] < (3, 13))"]
    try:
        return subprocess.run(probe, capture_output=True, text=True).stdout.strip() == "True"
    except OSError:
        return False


@pytest.mark.skipif(not _too_old(OLD_PYTHON), reason="needs a system python3 older than 3.13")
def test_the_server_starts_when_the_client_gives_it_a_minimal_path(tmp_path):
    # A GUI client may start the server with PATH=/usr/bin:/bin, where python3 can be too old:
    # the launcher still finds Python 3.13 in the usual install folders (here ~/.local/bin).
    home = tmp_path / "home"
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/python3.13").symlink_to(sys.executable)
    old = tmp_path / "old"
    old.mkdir()
    (old / "python3").write_text("#!/bin/sh\necho False\n")  # an interpreter too old for Harness
    (old / "python3").chmod(0o755)
    env = dict(HOME=str(home), PATH=f"{old}:/usr/bin:/bin", MYHARNESS_HARNESS_CHECK_ONLY="1")
    found = subprocess.run(  # started by the old interpreter, as `python3` on that PATH is
        [str(OLD_PYTHON), str(LAUNCHER)], env=env, capture_output=True, text=True, timeout=60
    )
    assert found.returncode == 0, found.stderr
    assert Path(found.stdout.strip()).resolve() == Path(sys.executable).resolve()


def test_final_requires_matching_receipt_and_drops_previous_diagram(state):
    folder = task_folder(state)
    run = Progress(folder, clock=lambda: 1000, meta=dict(attempt="new", revision=2))
    cli.announce(TASK, folder)
    run.emit("final", "NEEDS_ATTENTION")
    (folder / "progress.diagram.json").write_text(
        json.dumps(dict(attempt="old", change={"CHANGE": "stale"}))
    )

    def snap():
        return widget.snapshot(TASK, since=1000, now=1001)

    for partial in (
        "{",
        json.dumps(dict(status="approved", attempt="old")),
        json.dumps(dict(status="approved", attempt="new", revision=1)),
        json.dumps(dict(status="approved", attempt="new", task="other")),
    ):
        (folder / "result.json").write_text(partial)
        assert not snap()["final"] and snap()["waiting"]
    (folder / "result.json").write_text(json.dumps(dict(status="needs_attention", attempt="new")))
    assert snap()["final"] and snap()["diagram"] is None
    assert snap()["summary"]["status"] == "needs_attention"


def test_panel_follows_retry_and_recovers_after_losing_progress():
    import shutil

    if not shutil.which("node"):
        pytest.skip("needs node to run the widget")
    subprocess.run(["node", str(ROOT / "tests/widget_retry.mjs")], check=True, timeout=15)


def test_stale_is_measured_from_the_last_worker_event_and_clears_on_progress(state):
    folder = task_folder(state)
    now = [1000.0]
    run = Progress(folder, clock=lambda: now[0])
    cli.announce(TASK, folder)
    run.stage("writer")
    now[0] += 121
    assert widget.snapshot(TASK, since=0, now=now[0])["stale"]
    run.emit("edit", "file.py")
    assert not widget.snapshot(TASK, since=0, now=now[0])["stale"]
    run.emit("final", "STOPPED")
    assert not widget.snapshot(TASK, since=0, now=now[0] + 500)["stale"]
