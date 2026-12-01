import json
import subprocess

import pytest

from harness.cli import main
from harness.context_import import import_context
from harness.review_package import accept, package
from tests.test_context_review_package import context


@pytest.fixture
def writer(controller, db_path, sample_repo, monkeypatch, capsys):
    monkeypatch.chdir(sample_repo)
    task = controller.create_task("Update only the selected item by ID", "trivial")

    def command(action, *extra, scope="inventory", auth="owner permits item fixes", code=0):
        argv = [
            "--db",
            str(db_path),
            "native",
            action,
            task.id,
            "--scope",
            scope,
            "--authorization",
            auth,
        ]
        if action == "open":
            argv += ["--example", "Only item 2 changes", "--next-action", "edit the handler"]
        result = main(argv + list(map(str, extra)))
        streams = capsys.readouterr()
        assert result == code, (streams.out, streams.err)
        return json.loads(streams.out) if streams.out else streams.err

    return task.id, command


def test_clear_request_resumes_without_an_interruption(writer):
    _, call = writer
    ready = call("open")
    assert ready["status"] == "READY" and ready["choices"] == []
    assert call("resume") == ready
    assert call("open", "--expect", ready["checkpoint"]) == ready


def test_owner_reply_survives_restart_and_a_stale_writer_cannot_answer(writer):
    _, call = writer
    question = "Which record changes when two display names match?"
    waiting = call("open", "--question", question)
    assert waiting["pending_question"] == question
    assert call("resume") == waiting
    assert "substantive" in call(
        "answer",
        "--expect",
        waiting["checkpoint"],
        "--answer",
        "not sure",
        "--source",
        "message 2",
        code=1,
    )
    args = (
        "--expect",
        waiting["checkpoint"],
        "--answer",
        "Only the selected ID",
        "--source",
        "message 3",
    )
    result = call("answer", *args)
    assert result["status"] == "READY" and result["pending_question"] is None
    assert call("resume")["choices"][0]["source"] == "message 3"
    assert "changed" in call("answer", *args, code=1)
    assert call("open", "--expect", result["checkpoint"], "--question", question) == result


def test_changed_permission_reopens_and_denial_blocks_work(writer):
    _, call = writer
    ready = call("open")
    auth = "owner has withdrawn edit access"
    assert call("resume", auth=auth, code=1)["status"] == "STALE"
    ask = call("open", "--expect", ready["checkpoint"], auth=auth)
    assert ask["status"] == "ASK" and ask["choices"][0]["kind"] == "authority"
    hold = call(
        "answer",
        "--expect",
        ask["checkpoint"],
        "--answer",
        "No edits allowed",
        "--source",
        "owner message",
        "--permission",
        "deny",
        auth=auth,
    )
    assert hold["status"] == "HOLD"
    assert call("open", "--expect", hold["checkpoint"], auth=auth)["status"] == "HOLD"
    assert "owner response" in call(
        "open",
        "--expect",
        hold["checkpoint"],
        "--kind",
        "authority",
        "--question",
        ask["pending_question"],
        "--decision",
        "DEC-0001",
        auth=auth,
        code=1,
    )
    assert call("resume", auth=auth)["status"] == "HOLD"


def test_resume_checks_working_files_and_git_revision(writer, sample_repo):
    _, call = writer
    path = sample_repo / "demo/export.py"
    ready = call("open", "--input", "demo/export.py")
    path.write_text("changed")
    assert call("resume", code=1)["status"] == "STALE"
    newer = call("open", "--expect", ready["checkpoint"], "--input", "demo/export.py")
    path.unlink()
    assert call("resume", code=1)["status"] == "STALE"
    path.write_text("changed")
    assert call("resume") == newer
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.org",
            "commit",
            "-qam",
            "new revision",
        ],
        cwd=sample_repo,
        check=True,
    )
    assert call("resume", code=1)["status"] == "STALE"


def test_imported_proposal_requires_acceptance_before_reuse(writer, controller):
    task, call = writer
    imported = context()
    question = imported["answers"][0]["question"]
    import_context(controller, task, imported)
    ask = call("open", "--question", question)
    assert ask["status"] == "ASK" and ask["choices"][0]["sources"] == []
    review = package(controller, task)
    accept(
        controller,
        task,
        review["sha256"],
        source="Owner reviewed and accepted this exact fixture package.",
    )
    assert call("resume", code=1)["status"] == "STALE"
    ready = call("open", "--expect", ask["checkpoint"])
    assert ready["status"] == "READY"
    assert ready["choices"][0]["answer"] == imported["answers"][0]["answer"]
    assert ready["choices"][0]["sources"][0]["proposal_id"]
    assert call("resume") == ready


def test_decision_reuse_checks_question_scope_and_approved_content(writer, controller, sample_repo):
    from harness.decision_workflow import DecisionWorkflow
    from harness.registry import DecisionRegistry

    task, call = writer
    question = "Which record changes?"
    decision = DecisionWorkflow(
        controller, task, DecisionRegistry(sample_repo / "docs/decisions")
    ).record(question, "Only the selected ID.", "Names need not be unique.", scope="inventory")
    args = ("--decision", decision.id, "--question", question)
    ready = call("open", *args)
    assert ready["status"] == "READY"
    assert ready["choices"][0]["answer"] == "Only the selected ID."
    unrelated = call(
        "open",
        "--expect",
        ready["checkpoint"],
        "--decision",
        decision.id,
        "--question",
        "What happens to deleted items?",
    )
    assert unrelated["status"] == "ASK"
    decision.path.write_text(
        decision.path.read_text().replace("Only the selected ID.", "All records.")
    )
    assert call("resume", code=1)["status"] == "STALE"
    reopened = call("open", "--expect", unrelated["checkpoint"], *args)
    assert reopened["status"] == "ASK"
    assert "answer" not in reopened["choices"][0]


def test_cross_scope_decision_cannot_resolve_behavior_question(writer, controller, sample_repo):
    from harness.decision_workflow import DecisionWorkflow
    from harness.registry import DecisionRegistry

    task, call = writer
    question = "What can a guest see?"
    decision = DecisionWorkflow(
        controller, task, DecisionRegistry(sample_repo / "docs/decisions")
    ).record(question, "Public entries.", "Guests have limited rights.", scope="public catalog")
    result = call("open", "--question", question, "--decision", decision.id, scope="admin catalog")
    assert result["pending_question"] == question
    assert "answer" not in result["choices"][0]


def test_replacement_cannot_move_a_checkpoint_to_another_repository(writer, tmp_path, monkeypatch):
    from tests.sample_repo import make_sample_repo

    _, call = writer
    ready = call("open")
    monkeypatch.chdir(make_sample_repo(tmp_path / "other"))
    result = call("open", "--expect", ready["checkpoint"], code=1)
    assert result["status"] == "STALE" and "repository" in result["reason"]


def test_conflicting_decisions_require_an_owner_answer(writer, controller, sample_repo):
    from harness.decision_workflow import DecisionWorkflow
    from harness.registry import DecisionRegistry

    task, call = writer
    question = "Which record changes?"
    workflow = DecisionWorkflow(controller, task, DecisionRegistry(sample_repo / "docs/decisions"))
    first = workflow.record(question, "Selected ID", "Old behavior", scope="inventory")
    second = workflow.record(question, "Selected pair", "Batch variant", scope="inventory")
    result = call("open", "--question", question, "--decision", first.id, "--decision", second.id)
    assert result["status"] == "ASK"
    assert {s["statement"] for s in result["choices"][0]["sources"]} == {
        "Selected ID",
        "Selected pair",
    }
    owner = call(
        "answer",
        "--expect",
        result["checkpoint"],
        "--answer",
        "Selected ID only",
        "--source",
        "owner resolves conflicting requirements",
    )
    assert call("resume") == owner and owner["status"] == "READY"


def test_changed_evidence_cannot_overwrite_a_firsthand_owner_answer(writer, controller):
    task, call = writer
    imported = context()
    question = imported["answers"][0]["question"]
    ask = call("open", "--question", question)
    owner = call(
        "answer",
        "--expect",
        ask["checkpoint"],
        "--answer",
        "Owner wants a new format",
        "--source",
        "message 2",
    )
    import_context(controller, task, imported)
    accept(
        controller,
        task,
        package(controller, task)["sha256"],
        source="Owner reviewed the separate imported requirements package.",
    )
    assert call("resume", code=1)["status"] == "STALE"
    reopened = call("open", "--expect", owner["checkpoint"])
    assert reopened["status"] == "ASK" and reopened["pending_question"] == question
