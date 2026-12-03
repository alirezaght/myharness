import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
IMAGE = "sha256:" + "0" * 64


@pytest.fixture
def job(tmp_path, monkeypatch, sample_repo):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.setenv("MYHARNESS_NATIVE_STATE", str(tmp_path / "operator"))
    events = importlib.import_module("native_events")
    shadow = importlib.import_module("native_shadow")
    previous = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=sample_repo, text=True
    ).strip()
    path = sample_repo / "demo/export.py"
    path.write_text("answer=42")
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=t@example.org",
            "commit",
            "-qam",
            "change",
        ],
        cwd=sample_repo,
        check=True,
    )
    candidate = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=sample_repo, text=True
    ).strip()
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "sources": ["demo/export.py"],
                "command": ["python", "demo/export.py"],
                "port": 8080,
                "scenarios": {"check": [{"path": "/", "status": 200}]},
                "review_paths": ["demo/*"],
            }
        )
    )

    def enqueue(base=previous):
        return events.enqueue(sample_repo, "task", base, candidate, contract, IMAGE, [])

    def audit(repo, base, candidate, trusted, image, before_case):
        before_case()
        return {
            "operator_contract_sha256": events.hashlib.sha256(trusted.read_bytes()).hexdigest(),
            "changed_paths": ["demo/export.py"],
            "verdict": "PASS",
        }

    monkeypatch.setattr(shadow, "audit", audit)
    return events, shadow, sample_repo, enqueue, candidate


def test_duplicate_checkpoint_notifies_once_per_host_and_timeout_stays_open(job, monkeypatch):
    events, _, repo, enqueue, _ = job
    assert enqueue()["generation"] == enqueue()["generation"] == 1
    assert events.work(repo, "task")["status"] == "REVIEW_REQUIRED"
    for host in ("codex", "claude"):
        assert "receipt available" in events.notice(repo / "demo", host, "task")
        assert events.notice(repo, host, "task") is None

    def timeout(*args, **kwargs):
        raise TimeoutError("provider deadline")

    monkeypatch.setattr(events, "codex_packet", timeout)
    result = events.review(repo, "task", 1, "codex", 1)
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["review"]["result"] == "UNAVAILABLE"


def test_supersession_and_explicit_recovery_after_missing_hook(job, monkeypatch):
    events, shadow, repo, enqueue, candidate = job
    first = enqueue()
    original = shadow.audit

    def supersede(repo, base, oid, contract, image, before_case):
        if base != candidate:
            enqueue(base=candidate)
        return original(repo, base, oid, contract, image, before_case)

    monkeypatch.setattr(shadow, "audit", supersede)
    assert events.work(repo, "task")["generation"] == first["generation"] + 1
    folder = events.directory(repo, "task")
    assert not (folder / "1.receipt.json").exists()
    (repo / "demo/export.py").write_text("dirty")
    assert events.live_status(repo, folder)["status"] == "STALE"
    with pytest.raises(ValueError, match="superseded"):
        events.cancel(folder, first["generation"])


def test_cancel_before_worker_does_no_work(job, monkeypatch):
    events, shadow, repo, enqueue, _ = job
    checkpoint = enqueue()
    events.cancel(events.directory(repo, "task"), checkpoint["generation"])
    monkeypatch.setattr(shadow, "audit", lambda *a, **kw: pytest.fail("cancelled work ran"))
    assert events.work(repo, "task")["status"] == "CANCELLED"


def test_unqualified_workloads_and_missing_credentials_do_not_get_promoted(job, monkeypatch):
    events, _, repo, enqueue, _ = job
    for host in ("codex", "claude"):
        for workload in ("local", "multi-component", "security-sensitive", "long-running"):
            assert events.route(host, workload)["route"] == "existing-workflow"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    enqueue()
    events.work(repo, "task")
    assert events.review(repo, "task", 1, "codex", 1)["status"] == "REVIEW_REQUIRED"


def test_tool_free_response_is_advice_and_postreview_edit_is_stale(job, monkeypatch):
    events, _, repo, enqueue, _ = job
    enqueue()
    events.work(repo, "task")
    monkeypatch.setattr(
        events, "codex_packet", lambda prompt, timeout: ("PASS", {"output_tokens": 1})
    )
    reviewed = events.review(repo, "task", 1, "codex", 5)
    assert reviewed["status"] == "REVIEWED" and reviewed["receipt"]["verdict"] == "PASS"
    (repo / "demo/export.py").write_text("later edit")
    assert events.live_status(repo, events.directory(repo, "task"))["status"] == "STALE"


def test_codex_review_request_has_no_tools_and_preserves_usage(job, monkeypatch):
    events, _, _, _, _ = job
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    sent = {}

    class Connection:
        def __init__(self, host, timeout):
            assert host == "api.openai.com" and timeout == 5

        def request(self, method, endpoint, body, headers):
            assert method == "POST" and endpoint == "/v1/responses"
            sent.update(json.loads(body))

        def getresponse(self):
            return self

        status = 200

        def read(self, size):
            return json.dumps(
                {
                    "status": "completed",
                    "usage": {"output_tokens": 2},
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "BLOCK"}]}
                    ],
                }
            ).encode()

        def close(self):
            pass

    monkeypatch.setattr(events.http.client, "HTTPSConnection", Connection)
    assert events.codex_packet("review a frozen change", 5) == ("BLOCK", {"output_tokens": 2})
    assert sent["tools"] == [] and sent["tool_choice"] == "none" and sent["store"] is False


def test_claude_block_prevents_review_completion(job, monkeypatch):
    events, _, repo, enqueue, _ = job
    enqueue()
    events.work(repo, "task")
    original = subprocess.run

    def cli(argv, *args, **kwargs):
        if argv[0] != "claude":
            return original(argv, *args, **kwargs)
        assert argv[argv.index("--tools") + 1] == ""
        assert "--strict-mcp-config" in argv and "--bare" in argv
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"result": "ownership mismatch\nBLOCK"})
        )

    monkeypatch.setattr(subprocess, "run", cli)
    assert events.review(repo, "task", 1, "claude", 1)["status"] == "BLOCK"


def test_bytecode_free_python_verification_preserves_live_checkpoint(job):
    events, _, repo, enqueue, _ = job
    enqueue()
    events.work(repo, "task")
    folder = events.directory(repo, "task")
    subprocess.run(
        [sys.executable, "-B", "-c", "from demo.export import answer; assert answer == 42"],
        cwd=repo,
        check=True,
    )
    assert events.live_status(repo, folder)["status"] == "REVIEW_REQUIRED"
    (repo / "untracked_source.py").write_text("answer = 43")
    assert events.live_status(repo, folder)["status"] == "STALE"


def test_claude_batch_runs_the_test_after_edit_and_exposes_each_failure(job, monkeypatch):
    import os

    events, _, repo, enqueue, _ = job
    skill = (SCRIPTS.parent / "skills/native-work/SKILL.md").read_text()
    example = skill.split("set -e\n", 1)[1].split("\n```", 1)[0]
    monkeypatch.setenv("MYHARNESS_NATIVE_TASK", "task")
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(SCRIPTS.parent))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    folder = events.directory(repo, "task")
    enqueue()
    events.work(repo, "task")

    def invoke(patch):
        return subprocess.run(
            ["/bin/bash", "-c", "set -e\n" + example.replace("<unified patch>", patch)],
            cwd=repo,
            env=os.environ,
            capture_output=True,
            text=True,
        )

    def newfile(path, lines):
        return "\n".join(
            [
                f"diff --git a/{path} b/{path}",
                "new file mode 100644",
                "--- /dev/null",
                f"+++ b/{path}",
                f"@@ -0,0 +1,{len(lines)} @@",
                *["+" + line for line in lines],
            ]
        )

    test = newfile(
        "test_batch.py",
        [
            "import unittest",
            "from demo.export import answer",
            "class Batch(unittest.TestCase):",
            "    def test_answer(self):",
            "        self.assertEqual(answer, 43)",
        ],
    )
    red = invoke(test)
    assert red.returncode != 0 and "42 != 43" in red.stderr
    assert json.loads((folder / "queue.json").read_bytes())["status"] == "STALE"
    rejected = invoke(test)
    assert rejected.returncode != 0 and "Ran " not in rejected.stderr
    fix = "\n".join(
        [
            "--- a/demo/export.py",
            "+++ b/demo/export.py",
            "@@ -1 +1 @@",
            "-answer=42",
            "\\ No newline at end of file",
            "+answer=43",
        ]
    )
    green = invoke(fix)
    assert green.returncode == 0 and "OK" in green.stderr

    monkeypatch.setenv("MYHARNESS_NATIVE_TASK", "invalid/task")
    unavailable = invoke(newfile("note.txt", ["changed"]))
    assert unavailable.returncode != 0 and "notification failed" in unavailable.stderr
    assert "OK" in unavailable.stderr and (repo / "note.txt").read_text() == "changed\n"


def test_pinned_workload_refuses_until_both_fresh_reviews_and_current_suite_pass(job, monkeypatch):
    import native_codex_review

    events, shadow, repo, enqueue, candidate = job
    base = enqueue()["binding"]["base"]
    folder = events.directory(repo, "task")
    spec = json.loads((folder / "1.contract").read_bytes())
    spec.update(
        required_reviews=2,
        pytest_gate={"files": {"oracle/test_owner.py": "a" * 64}, "expected_passes": 37},
    )
    contract = folder.parent / "required.json"
    contract.write_text(json.dumps(spec))
    checkpoint = events.enqueue(repo, "task", base, candidate, contract, IMAGE, [])
    g = checkpoint["generation"]
    passed = {"exit": 0, "passed": 37, "skipped": 0, "expected_passes": 37, "verdict": "PASS"}

    def audit(repo, base, candidate, trusted, image, before_case):
        before_case()
        return {
            "operator_contract_sha256": checkpoint["binding"]["contract"],
            "base_commit": base,
            "candidate_commit": candidate,
            "image": image,
            "changed_paths": ["demo/export.py"],
            "verdict": "PASS",
            "reference_verdict": "PASS",
            "pytest_gate": passed,
        }

    monkeypatch.setattr(shadow, "audit", audit)
    assert events.work(repo, "task")["status"] == "REVIEW_REQUIRED"
    ids = iter(["first", "first", "second"])
    monkeypatch.setattr(
        native_codex_review, "packet", lambda *args: ("PASS", {"thread_id": next(ids)})
    )
    assert events.review(repo, "task", g, "codex-cli", 2)["status"] == "REVIEW_REQUIRED"
    with pytest.raises(ValueError, match="outstanding"):
        events.accept(repo, folder, g)
    with pytest.raises(ValueError, match="already used"):
        events.review(repo, "task", g, "codex-cli", 2)
    assert events.review(repo, "task", g, "codex-cli", 2)["status"] == "REVIEWED"
    assert events.accept(repo, folder, g)["passed_reviews"] == 2
    receipt = folder / f"{g}.receipt.json"
    good = json.loads(receipt.read_bytes())
    for replacement in [
        dict(good, image="sha256:" + "f" * 64),
        dict(good, pytest_gate=dict(passed, passed=36)),
        dict(good, reference_verdict="FAIL"),
        dict(good, candidate_commit=base),
    ]:
        events.save(receipt, replacement)
        with pytest.raises(ValueError):
            events.accept(repo, folder, g)
    events.save(receipt, good)
    with pytest.raises(ValueError):
        events.accept(repo, folder, g - 1)
    (repo / "later.txt").write_text("candidate changed")
    with pytest.raises(ValueError):
        events.accept(repo, folder, g)


def test_cli_review_requires_tool_free_completion_and_valid_meter(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import native_codex_review as adapter

    tid = "12345678-0000-4000-8000-0123456789ab"
    usage = {"input_tokens": 43, "cached_input_tokens": 19, "output_tokens": 5}

    def invoke(usage, extra):
        rows = [
            {"type": "thread.started", "thread_id": tid},
            *extra,
            {"type": "item.completed", "item": {"type": "agent_message", "text": "PASS"}},
            {"type": "turn.completed", "usage": usage},
        ]
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess(
                [], 0, "\n".join(map(json.dumps, rows)), ""
            ),
        )
        return adapter.packet("review", 2, tmp_path)

    warn = {
        "type": "item.completed",
        "item": {"type": "error", "message": "Ignoring malformed agent role definition: fixture"},
    }
    assert invoke(usage, [warn])[0] == "PASS"
    assert invoke(dict(usage, cached_input_tokens=44), [])[0] == ""
    answer, receipt = invoke(
        usage, [{"type": "item.started", "item": {"type": "command_execution"}}]
    )
    assert answer == "" and receipt["thread_id"] == tid and receipt["turns"] == [usage]


@pytest.mark.parametrize("covered", [True, False])
def test_review_only_for_important_requirements_without_executed_checks(job, monkeypatch, covered):
    import native_codex_review

    events, shadow, repo, enqueue, head = job
    base = enqueue()["binding"]["base"]
    folder = events.directory(repo, "task")
    spec = json.loads((folder / "1.contract").read_bytes())
    spec.pop("review_paths")
    node = "test_owner.py::test_error_shape"
    expected_gaps = [] if covered else ["Private listing has a JSON error"]
    spec["pytest_gate"] = {
        "files": {"owner/test_owner.py": "a" * 64},
        "expected_passes": 1,
        "important_requirements": {"Private listing has a JSON error": [node]},
    }
    contract = folder.parent / "adaptive.json"
    contract.write_text(json.dumps(spec))
    checkpoint = events.enqueue(repo, "task", base, head, contract, IMAGE, [])
    generation = checkpoint["generation"]
    receipt = {
        "operator_contract_sha256": checkpoint["binding"]["contract"],
        "base_commit": base,
        "candidate_commit": head,
        "image": IMAGE,
        "changed_paths": ["demo/export.py"],
        "verdict": "PASS",
        "reference_verdict": "PASS",
        "pytest_gate": {
            "exit": 0,
            "passed": 1,
            "skipped": 0,
            "expected_passes": 1,
            "verdict": "PASS",
            "passed_checks": [node] if covered else [],
        },
    }
    monkeypatch.setattr(shadow, "audit", lambda *args, **kwargs: receipt)
    first = events.finish(repo, "task", base, head, contract, IMAGE, None, 5)
    assert first["status"] == ("APPROVED" if covered else "REVIEW_REQUIRED")
    state = events.live_status(repo, folder)
    assert state["receipt"]["uncovered_requirements"] == expected_gaps
    assert state["status"] == ("PASS" if covered else "REVIEW_REQUIRED")
    if not covered:
        with pytest.raises(ValueError):
            events.accept(repo, folder, generation)

        def read(repo, revision, paths):
            assert revision == head
            return {"demo/export.py": b"#" * 40000}, set()

        def specialist(prompt, *args):
            assert expected_gaps[0] in prompt
            assert '"base":' not in prompt
            return "PASS", {"thread_id": "independent"}

        monkeypatch.setattr(shadow, "read_tree", read)
        monkeypatch.setattr(native_codex_review, "packet", specialist)
        assert (
            events.finish(repo, "task", base, head, contract, IMAGE, "codex-cli", 5)[
                "passed_reviews"
            ]
            == 1
        )
    assert events.accept(repo, folder, generation)["passed_reviews"] == int(not covered)
    # Reuse an approved exact product without another independent review.
    previous_attempts = events.live_status(repo, folder).get("review_attempts", [])
    result = events.finish(repo, "task", base, head, contract, IMAGE, "codex-cli", 5)
    assert result["status"] == "APPROVED" and result["passed_reviews"] == int(not covered)
    assert previous_attempts == events.live_status(repo, folder).get("review_attempts", [])
    stored = folder / f"{generation}.receipt.json"
    evidence = json.loads(stored.read_bytes())
    evidence["uncovered_requirements"] = ["changed"] if covered else []
    events.save(stored, evidence)
    with pytest.raises(ValueError, match="coverage"):
        events.accept(repo, folder, generation)


def test_adaptive_mapping_rejects_missing_receipts_and_conflicting_policy(job):
    import native_pytest_gate as gate

    events, _, repo, enqueue, head = job
    base = enqueue()["binding"]["base"]
    folder = events.directory(repo, "task")
    spec = json.loads((folder / "1.contract").read_bytes())
    policy = {
        "files": {"owner/test_x.py": "a" * 64},
        "expected_passes": 1,
        "important_requirements": {"uncovered": [], "covered": ["test_x.py::test_valid"]},
    }
    spec["pytest_gate"] = policy
    assert gate.review_gaps(policy, {"passed_checks": ["test_x.py::test_valid"]}) == ["uncovered"]
    for result in [{}, {"passed_checks": ["other"]}, {"passed_checks": "test_x.py::test_valid"}]:
        with pytest.raises(ValueError, match="coverage receipt"):
            gate.review_gaps(policy, result)
    p = folder.parent / "conflicting.json"
    for extra in [{"review_paths": ["demo/*"]}, {"required_reviews": 0, "review_paths": []}]:
        p.write_text(json.dumps(dict(spec, **extra)))
        with pytest.raises(ValueError, match="choose either"):
            events.enqueue(repo, "task", base, head, p, IMAGE, [])


def test_finish_preserves_live_checkpoint_and_refuses_failed_mandatory_gate(job, monkeypatch):
    events, shadow, repo, enqueue, head = job
    old = enqueue()
    base = old["binding"]["base"]
    folder = events.directory(repo, "task")
    spec = json.loads((folder / "1.contract").read_bytes())
    spec.pop("review_paths")
    policy = folder.parent / "coverage.json"
    policy.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="mapping"):
        events.finish(repo, "task", base, head, policy, IMAGE, None, 5)
    spec["pytest_gate"] = {
        "files": {"owner/test_x.py": "a" * 64},
        "expected_passes": 1,
        "important_requirements": {"JSON 404": []},
    }
    policy.write_text(json.dumps(spec))
    for provider, candidate, error in [
        ("typo", head, "provider"),
        ("codex-cli", base, "current clean"),
    ]:
        with pytest.raises(ValueError, match=error):
            events.finish(repo, "task", base, candidate, policy, IMAGE, provider, 5)
        assert events.live_status(repo, folder)["generation"] == old["generation"]
    monkeypatch.setattr(
        shadow,
        "audit",
        lambda *a, **k: {
            "verdict": "FAIL",
            "changed_paths": [],
            "operator_contract_sha256": events.hashlib.sha256(policy.read_bytes()).hexdigest(),
        },
    )
    state = events.finish(repo, "task", base, head, policy, IMAGE, "codex-cli", 5)
    assert state["status"] == "FAIL" and not state.get("review_attempts")
    with pytest.raises(ValueError, match="passing full contract"):
        events.accept(repo, folder, state["generation"])


def test_superseded_finish_drains_successor_without_reviewing_it(job, monkeypatch):
    events, shadow, repo, enqueue, head = job
    base = enqueue()["binding"]["base"]
    folder = events.directory(repo, "task")
    spec = json.loads((folder / "1.contract").read_bytes())
    spec.pop("review_paths")
    spec["pytest_gate"] = {
        "files": {"owner/test_x.py": "a" * 64},
        "expected_passes": 1,
        "important_requirements": {"JSON 404": []},
    }
    trusted = folder.parent / "coverage.json"
    trusted.write_text(json.dumps(spec))
    seen = []

    def supersede(repo, base, candidate, contract, image, before_case):
        seen.append(base)
        if base != candidate:
            events.enqueue(repo, "task", candidate, candidate, trusted, IMAGE, [])
            assert events.work(repo, "task")["status"] == "BUSY"
        before_case()
        return {
            "verdict": "PASS",
            "reference_verdict": "PASS",
            "changed_paths": [],
            "operator_contract_sha256": events.hashlib.sha256(contract.read_bytes()).hexdigest(),
            "pytest_gate": {
                "exit": 0,
                "passed": 1,
                "skipped": 0,
                "expected_passes": 1,
                "verdict": "PASS",
            },
        }

    monkeypatch.setattr(shadow, "audit", supersede)
    with pytest.raises(ValueError, match="superseded"):
        events.finish(repo, "task", base, head, trusted, IMAGE, "codex-cli", 5)
    assert seen == [base, head]
    latest = events.live_status(repo, folder)
    assert latest["status"] == "REVIEW_REQUIRED" and "review_attempts" not in latest
