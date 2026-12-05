"""LIGHT owns the native identities, candidate snapshots, and review lineage."""

import importlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.fixture
def job(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    monkeypatch.setenv("MYHARNESS_NATIVE_STATE", str(tmp_path / "private"))
    lw = importlib.import_module("light_work")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@localhost", *args],
            cwd=repo,
            text=True,
        ).strip()

    git("init", "-q")
    (repo / "service.py").write_text("answer=0\n")
    (repo / "peer.py").write_text("other=0\n")
    git("add", ".")
    git("commit", "-qm", "seed")
    task = tmp_path / "task"
    task.write_text("Set answer to 2 while preserving the other value.")
    contract = tmp_path / "contract"
    contract.write_text(
        json.dumps(
            dict(
                sources=["service.py", "peer.py"],
                command=["python", "service.py"],
                port=8080,
                required_reviews=1,
                scenarios={"healthy": [{"path": "/", "status": 200}]},
            )
        )
    )
    args = SimpleNamespace(
        repository=repo,
        spec=task,
        contract=contract,
        base=git("rev-parse", "HEAD"),
        writer_path=["service.py"],
        image="sha256:" + "0" * 64,
        session="trial",
        platform="codex",
    )
    return lw, args, git


def test_only_successful_unfiltered_native_pytest_is_reported(job):
    lw, _, _ = job
    cmd = "PYTHONDONTWRITEBYTECODE=1 /project/venv/bin/python -m pytest -p no:cacheprovider -q"

    def event(command, exit_code=0):
        return {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "status": "completed",
                "exit_code": exit_code,
                "command": "/bin/zsh -lc '" + command + "'",
            },
        }

    records = [event(cmd, 1), event(cmd + " -k subset"), event(cmd + "; true")]
    assert lw.light_writer.pytest_invocations(records) == []
    assert lw.light_writer.pytest_invocations([*records, event(cmd)]) == [
        ["/project/venv/bin/python", "-m", "pytest", "-p", "no:cacheprovider", "-q"]
    ]


def test_writer_bytecode_flag_preserves_executor_evidence(job):
    lw, _, _ = job
    command = "/bin/zsh -lc '/bench/venv/bin/python -B -m pytest -p no:cacheprovider'"
    event = {
        "type": "item.completed",
        "item": {
            "type": "command_execution",
            "status": "completed",
            "exit_code": 0,
            "command": command,
        },
    }
    assert lw.light_writer.pytest_invocations([event]) == [
        ["/bench/venv/bin/python", "-B", "-m", "pytest", "-p", "no:cacheprovider"]
    ]


def test_resume_uses_only_helpers_from_the_captured_assigned_tests(job):
    lw, args, git = job
    repo = args.repository
    helper = "def make_item():\n    return 'captured'"
    tests = "test_service.py"
    (repo / tests).write_text(helper + "\n\ndef test_example():\n    assert make_item()\n")
    (repo / "test_peer.py").write_text("def private_helper():\n    return 17\n")
    (repo / "test_link.py").symlink_to("test_peer.py")
    git("add", ".")
    git("commit", "-qm", "capture tests")
    candidate = git("rev-parse", "HEAD")
    (repo / tests).write_text("def make_item():\n    return 'uncommitted'\n")
    assert lw.correction_helpers(repo, candidate, [tests, "test_link.py"]) == {tests: helper}
    assert lw.correction_helpers(repo, args.base, [tests]) == {}


def test_writer_preview_bounds_serialized_source(job):
    lw, _, _ = job
    assert lw.writer_preview({"ordinary": b"small"})
    assert not lw.writer_preview({"ordinary": b"x" * 12289})
    assert not lw.writer_preview({"escaped": b"\\" * 7000})
    assert not lw.writer_preview({"binary": b"\xff"})
    assert not lw.writer_preview({"ordinary": b"small", "binary": b"bytes\0"})


@pytest.mark.parametrize("switch_during_review", [False, True])
def test_correction_duplicate_and_interrupted_capture(job, monkeypatch, switch_during_review):
    lw, args, git = job
    policy = json.loads(args.contract.read_bytes())
    policy["delivered_pytest"] = "tests"
    args.contract.write_text(json.dumps(policy))
    identity = str(uuid4())
    prompts = []

    def writer(platform, repo, folder, prompt, previous):
        assert previous is None if not prompts else previous["thread"] == identity
        if not prompts:
            assert json.loads(
                prompt.split("(source data). Use this snapshot to avoid duplicate reads.\n")[1]
            ) == {"service.py": "answer=0\n"}
        else:
            assert "Current contents of your assigned files" not in prompt
        prompts.append(prompt)
        (repo / "service.py").write_text(f"answer={len(prompts)}\n")
        return {"thread": identity, "usage": {"input_tokens": 8, "output_tokens": 2}}

    monkeypatch.setattr(lw.light_writer, "launch", writer)

    def audit(repo, base, candidate, contract, image, **kwargs):
        return dict(
            base_commit=base,
            candidate_commit=candidate,
            image=image,
            verdict="PASS",
            reference_verdict="PASS",
            delivered_pytest=dict(exit=0, passed=1, skipped=0, verdict="PASS"),
            operator_contract_sha256=lw.hashlib.sha256(contract.read_bytes()).hexdigest(),
            changed_paths=["service.py"],
            cases=[dict(name="healthy", outcome="PASS")],
        )

    monkeypatch.setattr(lw.shadow, "audit", audit)
    reviews = []

    def reviewer(prompt, *_):
        assert args.spec.read_text() in prompt
        packet = json.loads(prompt.split("\n", 1)[1])
        assert packet["scenarios"] == policy["scenarios"]
        assert packet["checks"][0]["name"] == "healthy"
        assert packet["candidate"] == git("rev-parse", "HEAD")
        if reviews:
            assert "-answer=1" in packet["change"]
            original = packet["product_change_from_base"]
            assert "-answer=0" in original["service.py"] and "+answer=2" in original["service.py"]
            assert original["peer.py"] == ""
        else:
            assert "product_change_from_base" not in packet
        reviews.append(prompt)
        if len(reviews) == 2 and switch_during_review:
            git("switch", "-qc", "changed-during-review")
        answer = "The new value is 1 instead of 2.\nBLOCK" if len(reviews) == 1 else "PASS"
        return answer, {
            "thread_id": str(uuid4()),
            "turns": [{"input_tokens": 3, "output_tokens": 1}],
            "exit": 0,
        }

    monkeypatch.setattr(importlib.import_module("native_codex_review"), "packet", reviewer)
    capture = lw.snapshot_writer

    def interrupt(*args):
        capture(*args)
        raise RuntimeError("interrupted after publishing the candidate")

    monkeypatch.setattr(lw, "snapshot_writer", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        lw.drive(args)
    monkeypatch.setattr(lw, "snapshot_writer", capture)
    if switch_during_review:
        with pytest.raises(ValueError, match="approval differs"):
            lw.drive(args)
        return
    result = lw.drive(args)
    assert result == lw.drive(args)
    assert result["status"] == "APPROVED" and result["passed_reviews"] == 1
    assert (
        len(prompts) == len(reviews) == 2
        and "instead of 2" in prompts[1]
        and "instead of 2" in reviews[1]
    )
    folder = lw.events.directory(args.repository, args.session)
    assert json.loads((folder / "writer-1/checkpoint.json").read_text())["status"] == "BLOCK"
    assert (args.repository / "service.py").read_text() == "answer=2\n"

    with lw.events.locked(folder) as (state, path):
        receipt_path = folder / f"{state['generation']}.receipt.json"
        receipt = json.loads(receipt_path.read_bytes())
        del receipt["delivered_pytest"]
        lw.events.save(receipt_path, receipt)
    with pytest.raises(ValueError, match="passing delivered suite"):
        lw.drive(args)


def test_writer_refusal_preserved(job, monkeypatch):
    lw, args, _ = job

    def deny(*_):
        raise PermissionError("test authorization refused")

    monkeypatch.setattr(lw.light_writer, "launch", deny)
    with pytest.raises(PermissionError):
        lw.drive(args)
    with pytest.raises(ValueError, match="interrupted writer"):
        lw.drive(args)
    assert lw.head(args.repository) == args.base


def test_capture_respects_staging_and_branch(job, tmp_path):
    lw, args, git = job
    ref = lw.current_ref(args.repository)
    git("switch", "-qc", "other")
    with pytest.raises(ValueError, match="branch"):
        lw.snapshot_writer(args.repository, args.base, ref, args.writer_path, tmp_path / "intent")
    git("switch", "-q", ref.split("/")[-1])
    (args.repository / "peer.py").write_text("unrelated=1\n")
    git("add", "peer.py")
    with pytest.raises(ValueError, match="outside"):
        lw.snapshot_writer(args.repository, args.base, ref, args.writer_path, tmp_path / "intent")
    assert (
        git("diff", "--cached", "--name-only") == "peer.py"
        and lw.head(args.repository) == args.base
    )


@pytest.mark.parametrize("route", ["SMALL", "STANDARD", "COMPLEX"])
def test_reviewed_work_binds_route_and_prepares_exact_spec(job, monkeypatch, route):
    lw, args, git = job
    args.work_route = route
    args.hard_part = "coordinate two consumers" if route == "COMPLEX" else None
    raw = b"First line.\r\nSecond line."
    args.spec.write_bytes(raw)
    prompts = []

    def interrupted(platform, repo, folder, prompt, previous):
        prompts.append(prompt)
        raise RuntimeError("interrupted native writer")

    monkeypatch.setattr(lw.light_writer, "launch", interrupted)
    with pytest.raises(RuntimeError, match="interrupted native writer"):
        lw.drive(args)
    state_file = lw.events.directory(args.repository, args.session) / "light.json"
    state = json.loads(state_file.read_bytes())
    assert state["binding"]["spec"] == lw.hashlib.sha256(raw).hexdigest()
    assert state["binding"]["work_route"] == route
    assert raw.decode() in prompts[0]
    if route == "SMALL":
        assert "preparation" not in state
    else:
        packet = state["preparation"]
        assert packet["base"] == git("rev-parse", "HEAD")
        assert packet["accepted_spec"] == raw.decode()
        assert packet["tracked_path_sample"] == ["peer.py", "service.py"]
    if route == "COMPLEX":
        assert args.hard_part in prompts[0]
        args.hard_part = "different invariant"
    else:
        args.work_route = "STANDARD" if route == "SMALL" else "SMALL"
    with pytest.raises(ValueError, match="different binding"):
        lw.drive(args)
    assert len(prompts) == 1
