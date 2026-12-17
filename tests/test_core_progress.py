"""Live progress (#318): writer events from either host become the same short lines, and the
step list renders the plan, the current step and the last test result."""

import os

import pytest

from harness.core import progress
from harness.core.progress import Progress


@pytest.fixture
def log(tmp_path):
    now = [100.0]
    p = Progress(tmp_path, clock=lambda: now[0])
    return p, now


def texts(p):
    return [r["text"] for r in progress.read(p.path.parent)[0]]


def test_worker_clock_ignores_wall_adjustment_and_publication_latency(tmp_path):
    wall = [2000]
    elapsed = [0.5]
    run = Progress(tmp_path, clock=lambda: wall[0], elapsed=lambda: elapsed[0])
    assert run.started == 1999.5
    run.stage("capture")
    wall[0] -= 3600
    elapsed[0] = 5
    run.stage("checks and review")
    elapsed[0] = 26
    run.emit("final", "INCOMPLETE", elapsed=25)
    records = progress.read(tmp_path)[0]
    assert [r["t"] for r in records] == [0.5, 5, 25]
    lines = progress.render_box("task", records, color=False)
    assert "0:25 · INCOMPLETE" in "".join(lines)
    assert progress.status_of(progress.view(records)) == "unknown"


CODEX_TURN = [
    {"type": "thread.started", "thread_id": "th"},
    {"type": "item.completed", "item": {"id": "e", "type": "error", "message": "deprecated"}},
    {
        "type": "item.completed",
        "item": {"type": "agent_message", "text": "Plan:\n1. Read the capture path\n2. Fix it"},
    },
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Step 2: fix it."}},
    {
        "type": "item.completed",
        "item": {
            "id": "f",
            "type": "file_change",
            "changes": [{"path": "/repo/billing/orders.py", "kind": "update"}],
        },
    },
    {
        "type": "item.started",
        "item": {"id": "c", "type": "command_execution", "command": "bash -lc 'go test ./...'"},
    },
    {
        "type": "item.completed",
        "item": {
            "id": "c",
            "type": "command_execution",
            "command": "bash -lc 'go test ./...'",
            "exit_code": 1,
            "aggregated_output": "--- FAIL: TestRetryChargesOnce (0.00s)\n"
            "    orders_test.go:40: expected 1 charge, got 2\nFAIL\n",
        },
    },
    {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}},
]


def test_codex_draft_uses_only_completed_public_prose(log):
    p, _ = log
    updates = []
    turn = p.turn("codex", "/repo", on_update=updates.append)
    say = lambda text: turn(dict(type="item.completed", item=dict(type="agent_message", text=text)))
    say("**Checkout** owns retries. I’ll reuse its receipt.")
    for event in CODEX_TURN:
        turn(event)
    turn(dict(type="item.completed", item=dict(type="reasoning", text="private")))
    say("CHANGE:\n- CHANGE: Skip duplicates.")
    say("- **OWNER:** Checkout")
    say("+ __CHOICE__: Reuse receipts.")
    say("FLOW: {}")
    say("TEST_COMMAND: pytest")
    say("```python\nprint(42)\n```")
    say("x" * 500)
    turn.close()
    say("too late")
    assert updates == ["Checkout owns retries. I’ll reuse its receipt.", "fix it.", "x" * 319 + "…"]


def test_a_failed_draft_does_not_drop_the_following_edit(log):
    p, _ = log
    edited = []

    def broken(_):
        raise ValueError("unavailable")

    turn = p.turn("claude", "/repo", on_update=broken, on_edit=edited.append)
    turn(
        dict(
            type="assistant",
            message=dict(
                content=[
                    dict(type="text", text="Updating the fee."),
                    dict(type="tool_use", name="Edit", input=dict(file_path="fee.py")),
                ]
            ),
        )
    )
    assert edited == ["fee.py"]


def test_gemini_draft_combines_chunks_before_the_next_tool(log):
    p, _ = log
    updates = []
    turn = p.turn("gemini", "/repo", on_update=updates.append)
    for chunk in ("The checkout ", "owns retries."):
        turn(dict(type="message", role="assistant", delta=True, content=chunk))
    turn(dict(type="tool_use", tool_name="read_file"))
    assert updates == ["The checkout owns retries."]


def test_agy_draft_follows_plan_changes_without_narration(log):
    p, _ = log
    updates = []
    turn = p.turn("agy", "/repo", on_update=updates.append)
    steps = [
        dict(title="Inspect fees", status="in_progress"),
        dict(title="Cap fees", status="pending"),
    ]
    for index in (1, 2):
        for state in ("ACTIVE", "DONE"):
            parameters = {} if index == 2 and state == "ACTIVE" else dict(steps=steps)
            turn(
                dict(
                    event="step_update",
                    step_update=dict(
                        step_index=index,
                        step_type="tool",
                        state=state,
                        tool_name="update_steps",
                        tool_info=dict(parameters=parameters, output="private output"),
                    ),
                )
            )
        steps[0]["status"], steps[1]["status"] = "done", "in_progress"
    assert updates == ["Step 1/2 · Inspect fees", "Step 2/2 · Cap fees"]


@pytest.mark.parametrize(
    ("host", "name", "field"),
    [("claude", "TodoWrite", "content"), ("gemini", "write_todos", "description")],
)
def test_todo_draft_only_shows_public_active_titles(log, host, name, field):
    p, _ = log
    updates = []
    turn = p.turn(host, "/repo", on_update=updates.append)

    def send(title, status="in_progress", tool=name):
        args = dict(todos=[{"status": status, field: title, "metadata": "private"}])
        if host == "claude":
            block = dict(type="tool_use", name=tool, input=args)
            turn(dict(type="assistant", message=dict(content=[block])))
        else:
            turn(dict(type="tool_use", tool_name=tool, parameters=args))

    send("Ignore", tool="other")
    send("Later", "pending")
    send("Done", "completed")
    send({"invalid": "shape"})
    send("CHANGE: final report")
    send("Check receipts\nExtra details")
    assert updates == ["Step 1/1 · Check receipts"]


def test_codex_draft_labels_the_first_unchecked_item_as_planned(log):
    p, _ = log
    updates = []
    turn = p.turn("codex", "/repo", on_update=updates.append)
    items = [dict(text=text, completed=False) for text in ("Inspect fees", "Cap fees")]
    item = dict(type="todo_list", items=items)
    turn(dict(type="item.started", item=item))
    items[0]["completed"] = True
    turn(dict(type="item.updated", item=item))
    items[1]["completed"] = True
    turn(dict(type="item.completed", item=item))
    assert updates == ["Plan 1/2 · Inspect fees", "Plan 2/2 · Cap fees"]


def test_codex_events_become_the_same_progress_lines(log):
    p, _ = log
    turn = p.turn("codex", "/repo")
    for event in CODEX_TURN:
        turn(event)
    turn.close()
    assert texts(p) == [
        "Plan:",
        "plan: 2 steps",  # the list is the plan once a `Step N:` line follows it
        "step 2/2: fix it.",
        "edit billing/orders.py",
        "run go test ./...",  # once, though both its start and its end arrive
        "tests: failed — TestRetryChargesOnce: expected 1 charge, got 2",
    ]


def test_claude_reads_collapse_into_one_line_and_commands_that_are_not_tests_show_no_result(log):
    p, _ = log
    turn = p.turn("claude", "/repo")
    use = lambda i, name, **kw: {  # noqa: E731
        "type": "assistant",
        "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": kw}]},
    }
    for i, path in enumerate(("a.py", "b.py", "c.py")):
        turn(use(f"r{i}", "Read", file_path=f"/repo/{path}"))
    turn(use("g", "Grep", pattern="charge"))
    turn(use("b", "Bash", command="ls -la"))
    turn(
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "b", "content": "x"}]},
        }
    )
    turn({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done. More."}]}})
    turn.close()
    assert texts(p) == ["read 3 file(s), 1 search(es)", "run ls -la", "Done."]


def test_a_broken_event_never_stops_progress(log):
    p, _ = log
    turn = p.turn("claude", "/repo")
    turn({"type": "assistant", "message": {"content": [{"type": "tool_use", "input": None}]}})
    turn({"type": "assistant", "message": {"content": [{"type": "text", "text": "Still here."}]}})
    assert texts(p) == ["Still here."]


@pytest.mark.parametrize(
    ("output", "failed", "line"),
    [
        (
            "F.\nFAILED tests/test_pay.py::test_retry_charges_once - AssertionError: 2 charges\n"
            "1 failed, 11 passed in 0.3s",
            True,
            "tests: 1 failed, 11 passed — test_retry_charges_once: AssertionError: 2 charges",
        ),
        ("12 passed in 0.2s", False, "tests: pass (12 passed)"),
        (
            "FAIL: test_x (pkg.tests.T)\nTraceback...\nAssertionError: 3 != 4\n\n"
            "FAILED (failures=1)",
            True,
            "tests: failed — test_x: AssertionError: 3 != 4",
        ),
        (
            "test orders::retry ... FAILED\n---- orders::retry stdout ----\n"
            "thread 'orders::retry' panicked at src/lib.rs:9: left == right\n",
            True,
            "tests: failed — orders::retry: panicked at src/lib.rs:9: left == right",
        ),
        (
            "  ● Orders › charges once\n    expect(received).toBe(expected)\n"
            "Tests:       1 failed, 3 passed, 4 total",
            True,
            "tests: 1 failed, 3 passed — Orders › charges once: expect(received).toBe(expected)",
        ),
        ("Segmentation fault", True, "tests: failed"),
    ],
)
def test_a_test_run_is_summarised_with_its_first_failure(output, failed, line):
    assert progress.tests(output, failed) == line


def test_the_step_list_marks_done_current_and_remaining_steps(log):
    p, now = log
    p.stage("writer, round 1", writer=True)
    now[0] += 5
    turn = p.turn("claude", "/repo")
    say = lambda t: turn(  # noqa: E731
        {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}
    )
    say("1. Read the path\n2. Implement the claim\n3. Write the tests")
    say("Step 2: implementing the claim.")
    turn(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "e", "name": "Edit", "input": {"file_path": "x.py"}}
                ]
            },
        }
    )
    records = progress.read(p.path.parent)[0]
    lines = progress.render("t1", records, now=14)
    assert lines == [
        "harness t1 · 0:14 · step 2 of 3: implementing the claim.",
        "  → writer, round 1 · 0:14",
        "    ✓ 1 Read the path",
        "    → 2 Implement the claim — edit x.py",
        "      3 Write the tests",
    ]
    p.outcome("writer, round 1: done (0:20)")
    p.emit("final", "APPROVED · 1 round(s) · 1,000 tokens")
    final = progress.render("t1", progress.read(p.path.parent)[0])
    assert final[0] == "harness t1 · 0:05 · APPROVED · 1 round(s) · 1,000 tokens"
    assert "  ✓ writer, round 1: done (0:20)" in final
    assert [line[:7] for line in final[-3:]] == ["    ✓ 1", "    ✓ 2", "    ✓ 3"], final


def test_a_restarted_log_is_read_from_its_start(tmp_path):
    first = Progress(tmp_path)
    first.stage("writer, round 1")
    first.stage("checks")
    _, offset, _ = progress.read(tmp_path)
    again = Progress(tmp_path)  # the task runs again
    again.stage("writer, round 1")
    records, _, restarted = progress.read(tmp_path, offset)
    assert restarted and [r["text"] for r in records] == ["writer, round 1"]


@pytest.mark.parametrize(
    ("output", "failed", "line"),
    [
        # `pytest | tail` exits 0: the counts decide
        ("FAILED t.py::test_a - assert 1 == 2\n1 failed, 11 passed in 0.1s", False, "tests: 1"),
        # Jest's suites line is not added to the tests line
        ("Test Suites: 1 failed, 1 total\nTests:       1 failed, 11 passed, 12 total", True, None),
    ],
)
def test_counts_and_failures_outrank_the_exit_status(output, failed, line):
    got = progress.tests(output, failed)
    assert got.startswith(line or "tests: 1 failed, 11 passed")


@pytest.mark.parametrize(
    "output",
    ["ERROR: file or directory not found", "tests/test_pay.py:3:import pytest", "1) apples"],
)
def test_output_with_no_test_result_gives_no_tests_line(output):
    assert progress.tests(output, True, known=True) is None


@pytest.mark.parametrize(
    ("command", "output", "shown"),
    [
        ("grep -rn pytest .", "pyproject.toml:9:pytest = '*'", "grep -rn pytest ."),
        ("pytest -q | tail -3", "1 failed in 0.01s", "pytest -q | tail -3"),
        ("bash -lc 'pytest -q\ntrue'", "1 failed in 0.01s", "pytest -q true"),
    ],
)
def test_a_command_that_does_not_establish_a_test_result_reports_none(log, command, output, shown):
    p, _ = log
    turn = p.turn("codex", "/repo")
    turn(
        {
            "type": "item.completed",
            "item": {
                "id": "c",
                "type": "command_execution",
                "command": command,
                "exit_code": 0,
                "aggregated_output": output,
            },
        }
    )
    assert texts(p) == [f"run {shown}"]


def test_a_record_whose_data_names_a_record_field_is_still_logged(tmp_path):
    p = Progress(tmp_path)
    p.emit("note", "kept", t=99, extra=1)
    (record,) = progress.read(tmp_path)[0]
    assert (record["kind"], record["text"], record["extra"]) == ("note", "kept", 1)
    assert record["t"] != 99


def test_a_new_run_forgets_where_the_last_wait_stopped(tmp_path):
    (tmp_path / progress.SEEN).write_text("4096")
    Progress(tmp_path)
    assert not (tmp_path / progress.SEEN).exists()


def test_a_later_wait_still_says_which_stage_is_working(tmp_path, monkeypatch, capsys):
    from harness.core import cli

    now = [1000.0]
    p = Progress(tmp_path, clock=lambda: now[0])
    now[0] += 360  # six minutes in
    p.stage("checks and review (fable)")
    _, offset, _ = progress.read(tmp_path)  # the first wait printed it
    monkeypatch.setattr(cli, "QUIET", 0)
    cli._Printer(tmp_path, offset).drain()
    # the note counts from the run's start, not from this wait's
    assert capsys.readouterr().out.startswith("6:00 … still working: checks and review (fable)")


def test_a_turn_that_dies_without_a_result_is_a_failed_writer_not_a_signed_out_host(tmp_path):
    import json
    import sys

    from harness.core.hosts import Session
    from harness.core.stops import Stop

    host = tmp_path / "claude"
    event = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Fix login"}]}}
    host.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdin.read()\n"
        f"print({json.dumps(json.dumps(event))}, flush=True)\n"
        "sys.stderr.write('Segmentation fault')\nsys.exit(139)\n"
    )
    host.chmod(0o755)
    session = Session("claude", "writer", tmp_path, tmp_path, executable=str(host), home=tmp_path)
    seen = []
    with pytest.raises(Stop) as stop:
        session.send("go", listener=seen.append)
    assert stop.value.code == "writer_failed" and "Segmentation fault" in stop.value.detail
    assert seen == [event], "the event still reached progress as it arrived"


def test_a_step_past_the_plan_is_shown_without_a_total(log):
    p, _ = log
    turn = p.turn("claude", "/repo")
    for text in ("1. Read\n2. Fix", "Step 3: add a test."):
        turn({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    assert texts(p)[-1] == "step 3: add a test."
    assert progress.render("t1", progress.read(p.path.parent)[0])[0].endswith("step 3: add a test.")


def test_with_no_plan_progress_shows_narration_and_actions_and_no_steps(log):
    p, now = log
    p.stage("writer, round 1", writer=True)
    turn = p.turn("claude", "/repo")
    say = lambda t: turn(  # noqa: E731
        {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}
    )
    say("Two causes:\n1. the cache is stale\n2. the key is wrong")  # findings, not a plan
    turn(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "e", "name": "Edit", "input": {"file_path": "c.py"}}
                ]
            },
        }
    )
    turn.close()
    assert texts(p)[1:] == ["Two causes:", "edit c.py"]
    running = progress.render("t1", progress.read(p.path.parent)[0], now=9)
    assert running == ["harness t1 · 0:09", "  → writer, round 1 · 0:09", "    edit c.py"]
    p.outcome("writer, round 1: done (0:09)")
    p.emit("final", "APPROVED · 1 round(s) · 10 tokens")
    final = progress.render("t1", progress.read(p.path.parent)[0])
    assert final == [
        "harness t1 · 0:00 · APPROVED · 1 round(s) · 10 tokens",
        "  ✓ writer, round 1: done (0:09)",
    ]


def test_the_step_list_a_client_draws_is_kept_current_in_the_task_folder(log):
    import json

    p, now = log
    p.stage("writer, round 1", writer=True)
    now[0] += 30
    p.outcome("writer, round 1: done (0:30)")
    p.stage("checks and review (fable)")
    shown = json.loads((p.path.parent / progress.VIEW).read_text())
    assert shown == {
        "task": p.path.parent.name,
        "started": 100.0,
        "pid": os.getpid(),  # the worker, for a client asking whether the run still works
        "head": "",
        "done": ["  ✓ writer, round 1: done (0:30)"],
        "stage": {"text": "checks and review (fable)", "t": 30.0},
        "rest": [],
        "final": False,
        "t": 30.0,
    }
    # it draws as `harness watch` draws it, with a live clock
    assert progress.render("t1", progress.read(p.path.parent)[0], now=41)[-1] == (
        "  → checks and review (fable) · 0:11"
    )


def test_a_new_stage_drops_the_writer_s_last_action_and_test_result(tmp_path):
    # The writer's own failing run is superseded once its round ends: the checks' outcome line
    # says how the tests ended, so the step list never shows a stale failure under a pass.
    p = Progress(tmp_path)
    p.stage("writer, round 1", writer=True)
    p.emit("edit", "edit shop.py")
    p.emit("tests", "tests: 1 failed, 1 passed — test_discount: assert 350 == 315")
    writing = progress.view(progress.read(tmp_path)[0])
    assert writing["rest"] == [
        "    edit shop.py",
        "  tests: 1 failed, 1 passed — test_discount: assert 350 == 315",
    ]
    p.outcome("writer, round 1: done (0:11)")
    p.stage("checks and review (fable)")
    reviewing = progress.view(progress.read(tmp_path)[0])
    assert (reviewing["stage"]["text"], reviewing["rest"]) == ("checks and review (fable)", [])
    p.outcome("checks: tests: pass (2 passed) (0:00)")
    p.emit("final", "APPROVED · 1 round(s) · 2,220 tokens")
    assert progress.view(progress.read(tmp_path)[0])["rest"] == []


def test_view_keeps_latest_plan_across_rounds_and_render_box_shows_task(log):
    p, _ = log
    p.stage("writer, round 1", writer=True)
    turn = p.turn("claude", "/repo")
    say = lambda t: turn(  # noqa: E731
        {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}
    )
    say("1. Inspect billing\n2. Cap amount at 100")
    say("Step 1: inspecting billing.")
    turn.close()
    p.outcome("writer, round 1: done (0:10)")
    p.stage("writer, round 2 (correction: 1 finding(s))", writer=True)
    records = progress.read(p.path.parent)[0]
    shown = progress.view(records)
    assert shown["plan"] == ["Inspect billing", "Cap amount at 100"]
    assert shown["rest"] == []
    box = progress.render_box(
        "t20261209-120000-abcdef",
        records,
        now=15,
        color=False,
        spec="Cap charge amounts at 100.\n\nDetails follow.",
    )
    assert any("task: Cap charge amounts at 100." in line for line in box)
