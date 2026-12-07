"""#294: `harness diagram` shows the design as Mermaid and takes comments in chat."""

import re

import pytest

from harness.cli import main
from harness.comments import CommentService
from harness.diagram_mermaid import mermaid
from harness.diagrams import DiagramService
from harness.state_comments import CommentStatus
from tests.test_comments import A, _state


@pytest.fixture
def run(db_path, capsys):
    def _run(*argv: str) -> tuple[int, str, str]:
        code = main(["--db", str(db_path), *argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


@pytest.fixture
def task(controller):
    task = controller.create_task("diagrams in chat")
    _state(controller, task.id, "component A\ncomponent B\nconnect A -> B: calls")
    return task.id


def test_show_records_the_design_once_and_prints_mermaid_and_commentable_ids(run, controller, task):
    code, out, err = run("diagram", "show", task)
    assert code == 0 and not err
    assert "diagram version 1 (current) (recorded now)" in out
    block = re.search(r"```mermaid\n(.*?)\n```", out, re.S).group(1)
    assert block.splitlines()[0] == "flowchart LR"
    assert '["A"]' in block and '["B"]' in block and '-->|"calls"|' in block
    assert re.search(rf"^  {re.escape(A)} · component · A$", out, re.M)
    code, again, _ = run("diagram", "show", task)
    assert code == 0 and "(recorded now)" not in again and "version 1 (current)" in again
    assert [v.version for v in DiagramService(controller, task).versions()] == [1]


def test_show_without_a_notation_says_so_and_records_nothing(run, controller):
    bare = controller.create_task("no design yet").id
    code, out, _ = run("diagram", "show", bare)
    assert code == 0 and "has no diagrams yet" in out
    assert DiagramService(controller, bare).versions() == []


def test_an_earlier_version_is_shown_read_only_as_not_current(run, controller, task):
    run("diagram", "show", task)
    _state(controller, task, "component A\ncomponent C\nconnect A -> C: sends")
    code, out, _ = run("diagram", "show", task, "--version", "1")
    assert code == 0 and "diagram version 1 (not current; the design changed since" in out
    assert '["B"]' in out and '["C"]' not in out
    assert [v.version for v in DiagramService(controller, task).versions()] == [1]


def test_comment_resolve_reopen_and_address_follow_the_comment_rules(run, controller, task):
    run("diagram", "show", task)
    code, out, _ = run("diagram", "comment", task, A, "--kind", "correction", "wrong", "arrow")
    assert code == 0 and re.match(r"#1 correction on component:a \(version 1\)", out)
    [comment] = controller.workspace(task).comments()
    assert comment.text == "wrong arrow" and comment.status == CommentStatus.OPEN
    code, out, _ = run("diagram", "comments", task)
    assert "#1 · correction · component A (component:a)" in out
    assert "address: harness diagram address" in out and "python -m" not in out
    code, _, err = run("diagram", "resolve", task, "1")
    assert code == 1 and err.startswith("harness diagram:")
    assert controller.workspace(task).comment(1).status == CommentStatus.OPEN
    _state(controller, task, "component A\ncomponent B\nconnect B -> A: calls")
    code, out, _ = run("diagram", "address", task, "1")
    assert code == 0 and "recorded diagram version 2" in out
    assert "#1 addressed in diagram version 2" in out
    code, out, _ = run("diagram", "comments", task)
    assert "addressed, waiting for the developer to resolve or re-open:" in out
    assert "#1 · correction · component A (component:a)\n    wrong arrow" in out
    assert run("diagram", "reopen", task, "1")[1].strip() == "#1 re-opened"
    CommentService(controller, task).address(1)
    assert run("diagram", "resolve", task, "1")[1].strip() == "#1 resolved"
    assert run("diagram", "resolve", task, "1")[1].strip() == "#1 already resolved"


def test_comment_refuses_unknown_elements_and_a_changed_design(run, controller, task):
    run("diagram", "show", task)
    code, _, err = run("diagram", "comment", task, "component:zz", "--kind", "redesign", "x")
    assert code == 1 and "not in diagram version 1" in err
    _state(controller, task, "component A\ncomponent D")
    code, _, err = run("diagram", "comment", task, A, "--kind", "clarification", "why")
    assert code == 1 and "design changed" in err
    assert controller.workspace(task).comments() == []


def test_comment_before_any_version_is_refused(run, controller, task):
    code, _, err = run("diagram", "comment", task, A, "--kind", "clarification", "why")
    assert code == 1 and "diagram version" in err


def test_mermaid_labels_cannot_break_out_of_their_quotes():
    data = {
        "components": [
            {"id": "c1", "name": 'Pay "gate" [x] | y', "declared": True},
            {"id": "c2", "name": "Ledger\nstore", "declared": True},
        ],
        "connections": [{"from": "c1", "to": "c2", "labels": ['a|b "c"']}],
        "messages": [{"from": "c1", "to": "c2", "text": "pay: now"}],
        "flows": [],
        "machines": [],
        "nodes": [],
        "deployments": [],
    }
    data["messages"].append({"from": "c2", "to": "c1", "text": "save; then ack #2"})
    data["connections"][0]["labels"].append("read #1; write")
    data["machines"] = [
        {
            "id": "m1",
            "name": "Order",
            "states": [{"id": "s1", "name": "new"}, {"id": "s2", "name": "paid"}],
            "transitions": [{"from": "s1", "to": "s2", "events": ["pay", "settle; now"]}],
        }
    ]
    (_, graph), (_, sequence), (_, state) = mermaid(data)
    for source in (graph, sequence, state):  # no statement end or comment start in any label
        assert ";" not in source and "#" not in source
    assert "n2->>n1: save, then ack \uff032" in sequence
    assert "participant n1 as Pay 'gate' (x) / y" in sequence
    assert "n2 --> n3: pay, settle, now" in state
    assert "[\"Pay 'gate' (x) / y\"]" in graph and '["Ledger store"]' in graph
    assert "-->|\"a/b 'c', read \uff031, write\"|" in graph
    assert "n1->>n2: pay - now" in sequence
