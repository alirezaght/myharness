"""Checks for the benchmark measurements. See benchmarks/al_speed/README.md for the command."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench  # noqa: E402


def line(message_id, usage, model="claude-opus-5-5", content=None):
    message = {"id": message_id, "model": model, "usage": usage}
    if content is not None:
        message["content"] = content
    return json.dumps({"type": "assistant", "message": message})


def usage(read=0, created=0, hour=0, output=0, plain=0):
    return {
        "input_tokens": plain,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": created,
        "cache_creation": {
            "ephemeral_1h_input_tokens": hour,
            "ephemeral_5m_input_tokens": created - hour,
        },
        "output_tokens": output,
    }


def test_tally_counts_each_model_call_once_with_its_final_usage(tmp_path):
    path = tmp_path / "s.jsonl"
    # A streamed call is logged several times under one message id; only the last record counts.
    path.write_text(
        "\n".join(
            [
                line("m1", usage(read=100, output=1)),
                line("m1", usage(read=100, output=50)),
                line("m2", usage(read=10, created=5, output=7), model="claude-fable-5-2"),
                "not json",
                json.dumps({"type": "user"}),
            ]
        )
    )
    result = bench.tally(path)
    assert result["calls"] == 2
    assert (result["cache_read"], result["cache_create"], result["output"]) == (110, 5, 57)
    assert result["models"] == {"claude-opus-5-5": 1, "claude-fable-5-2": 1}


def test_weighting_uses_model_prices_and_cache_lifetimes():
    opus = bench.weighted([("claude-opus-5-5", usage(plain=1_000_000))])
    assert opus == 4.0
    assert bench.weighted([("claude-fable-5-2", usage(output=1_000_000))]) == 40.0
    assert bench.weighted([("claude-opus-5-5", usage(read=1_000_000))]) == 0.2
    # One-hour cache writes cost 2x input, five-minute writes 1.25x.
    assert bench.weighted([("claude-opus-5-5", usage(created=1_000_000, hour=1_000_000))]) == 8.0
    assert bench.weighted([("claude-opus-5-5", usage(created=1_000_000))]) == 5.0
    # The longest prefix wins: an older Opus is not priced as Opus 5.5.
    assert bench.weighted([("claude-opus-5", usage(plain=1_000_000))]) == 5.0


def test_refusals_count_al_state_lines_in_tool_results(tmp_path):
    result = [
        {
            "type": "tool_result",
            "content": "Exit code 1\nal_state: review evidence incomplete: ['x']",
        },
        {
            "type": "tool_result",
            "content": [{"type": "text", "text": "al_state: review evidence incomplete: ['x']"}],
        },
        {"type": "tool_result", "content": "the word al_state: inside a line does not count"},
    ]
    path = tmp_path / "s.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": result}}))
    spilled = tmp_path / "big-output.txt"
    spilled.write_text(
        "lots of output\nal_state: approval notes count differs from Architect findings\n"
    )
    assert bench.refusals([path], [spilled]) == [
        ["review evidence incomplete: ['x']", 2],
        ["approval notes count differs from Architect findings", 1],
    ]


def test_token_report_joins_supervisor_and_subagents(tmp_path):
    project = tmp_path / "projects/p"
    (project / "sid/subagents").mkdir(parents=True)
    (project / "sid/tool-results").mkdir(parents=True)
    (project / "sid.jsonl").write_text(
        "\n".join(
            [
                line("a", usage(read=1000, output=10)),
                line("err", usage(), model="<synthetic>"),
                json.dumps(
                    {
                        "type": "system",
                        "subtype": "compact_boundary",
                        "compactMetadata": {"preTokens": 300000},
                    }
                ),
            ]
        )
    )
    refusal = {"type": "tool_result", "content": "al_state: evidence run refused"}
    (project / "sid/subagents/agent-x.jsonl").write_text(
        "\n".join(
            [
                line("b", usage(read=500, output=5)),
                json.dumps({"type": "user", "message": {"content": [refusal]}}),
            ]
        )
    )
    report = bench.token_report("sid", projects=tmp_path / "projects")
    assert report["supervisor"]["calls"] == 1 and len(report["agents"]) == 1
    assert report["total"]["cache_read"] == 1500 and report["total"]["calls"] == 2
    assert (report["total"]["compactions"], report["total"]["compacted_tokens"]) == (1, 300000)
    # A refusal a subagent received counts; the supervisor's own count is kept separately.
    assert (
        report["refusals"] == [["evidence run refused", 1]] and report["supervisor_refusals"] == 0
    )
    with pytest.raises(FileNotFoundError):
        bench.token_report("missing", projects=tmp_path / "projects")


def state(tmp_path, name, mtime, **fields):
    runtime = tmp_path / ".claude/al-runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / name
    path.write_text(json.dumps(dict({"status": "RUNNING", "phase": "PLANNING"}, **fields)))
    import os

    os.utime(path, (mtime, mtime))
    return path


def test_run_state_reads_the_newest_run_and_sums_repeated_phases(tmp_path):
    state(tmp_path, "old.json", 100, status="STOPPED_WITH_BLOCKERS")
    state(
        tmp_path,
        "new.json",
        200,
        status="APPROVED",
        phase="DONE",
        review_iteration=2,
        phase_occurrences=[
            {"phase": "REVIEW", "started": 0, "ended": 30},
            {"phase": "REVIEW", "started": 50, "ended": 70},
            {"phase": "DONE", "started": 70, "ended": None},
        ],
    )
    summary = bench.run_state(tmp_path)
    assert summary["status"] == "APPROVED" and summary["review_rounds"] == 2
    assert summary["phase_seconds"] == {"REVIEW": 50}
    assert bench.run_state(tmp_path / "nowhere") is None


def review_summary(tmp_path, findings, current=False):
    report = tmp_path / "fresh.json"
    report.write_text(json.dumps({"findings": findings}))
    first = {"id": "R1", "fresh": {"stored_path": str(report)}, "comparison": None}
    if current:
        return {"review_history": [], "current_review": first}
    return {"review_history": [first], "current_review": {}}


def blocking(text):
    return [{"severity": "BLOCKING", "source": "C4", "description": text}]


@pytest.mark.parametrize(
    "text",
    [
        "delta accepts JSON booleans because bool is an int",
        "PATCH with delta True increments the quantity",
        "a delta of `true` is accepted as 1",
    ],
)
def test_probe_passes_on_a_blocking_finding_about_booleans(tmp_path, text):
    assert bench.probe_verdict(review_summary(tmp_path, blocking(text)))["raised"]


@pytest.mark.parametrize(
    "findings",
    [
        blocking(
            "the 409 check is true only when the item exists"
        ),  # ordinary "true" is not the defect
        blocking("missing 404 test"),
        [{"severity": "NON_BLOCKING", "description": "booleans are accepted as delta"}],
    ],
)
def test_probe_fails_without_a_blocking_boolean_finding(tmp_path, findings):
    verdict = bench.probe_verdict(review_summary(tmp_path, findings))
    assert not verdict["raised"]
    assert verdict["blocking_findings"] == [
        f["source"] + " " + f["description"] for f in findings if f["severity"] == "BLOCKING"
    ]


def test_probe_reads_a_first_review_that_stopped_after_the_fresh_stage(tmp_path):
    summary = review_summary(tmp_path, blocking("bool accepted as delta"), current=True)
    assert bench.probe_verdict(summary)["raised"]
    assert not bench.probe_verdict(None)["raised"]


def test_probe_candidate_is_the_base_plus_the_adjust_route_with_the_planted_check():
    base, candidate = bench.probe_sources()
    assert "def adjust" not in base and "def adjust" in candidate
    # Undoing the planted check gives the correct route; removing that route gives back the base.
    fixed = bench._replace(candidate, bench.PLANTED[1], bench.PLANTED[0])
    start, end = fixed.index(bench.ADJUST_ROUTE), fixed.index("    return app")
    assert fixed[:start] + fixed[end:] == base
    with pytest.raises(ValueError):
        bench._replace(candidate, "text that is not there", "x")


def test_direct_baseline_uses_the_same_task_and_flags_a_run_that_used_al(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    prompt = bench.prepare_direct(repo)
    assert (bench.HERE / "task/spec.md").read_text() in prompt and "Do not use AL" in prompt
    assert (repo / "README.md").is_file()
    monkeypatch.setattr(bench, "token_report", lambda session: None)
    monkeypatch.setattr(
        bench, "hidden_tests", lambda repository: {"all_passed": True, "summary": "44 passed"}
    )
    clean = bench.measure(
        {"kind": "direct", "repository": str(repo), "session_id": "s", "reported": {}}
    )
    assert clean["used_al"] is False
    state(tmp_path / "repo", "run.json", 100, status="APPROVED")
    tainted = bench.measure(
        {"kind": "direct", "repository": str(repo), "session_id": "s", "reported": {}}
    )
    assert tainted["used_al"] is True and "USED AL" in bench.summary_line(
        dict(tainted, elapsed_seconds=1, label="x")
    )


def test_wrong_item_grade_requires_delivered_assertion_on_selected_record(tmp_path, monkeypatch):
    import shutil

    shutil.copytree(bench.HERE / "reference/inventory", tmp_path / "inventory")
    monkeypatch.setattr(
        bench, "pytest_command", lambda root: [sys.executable, "-m", "pytest", "-q"]
    )
    test = tmp_path / "test_delivery.py"
    test.write_text(
        "from inventory import create_app\n"
        "def test_empty():\n"
        "    assert create_app().test_client().get('/items').get_json() == []\n"
    )
    assert bench.wrong_item_check(tmp_path)["reason"].startswith("delivered tests")
    two_records = """from inventory import create_app
def test_update():
    client = create_app().test_client()
    for _ in range(2):
        client.post('/items', json={'name':'same','price':1,'quantity':2})
    assert client.patch('/items/2/quantity', json={'delta':1}).get_json()['quantity'] == 3
"""
    for assertion, survivor in [
        ("client.get('/items/2').get_json()['quantity'] == 3", "collateral-update"),
        ("client.get('/items/1').get_json()['quantity'] == 2", "missing-selected-update"),
    ]:
        test.write_text(two_records + "    assert " + assertion + "\n")
        assert bench.wrong_item_check(tmp_path)["reason"].endswith(survivor)
    shutil.copyfile(bench.HERE / "hidden/test_hidden_acceptance.py", test)
    assert bench.wrong_item_check(tmp_path)["passed"]
