"""The plugin joins real baseline completion and native planning before result submission."""

import json
import runpy
import subprocess
import sys
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("plugin_host_home")


@pytest.mark.parametrize("platform", ["claude", "codex"])
@pytest.mark.parametrize("ready", [True, False])
def test_planning_host_joins_verification_before_submission(
    tmp_path, monkeypatch, capsys, platform, ready
):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(directory))
    main = runpy.run_path(str(directory / "standard.py"))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py",
            "--repository",
            str(tmp_path),
            "--platform",
            platform,
            "--session",
            "frozen",
        ],
    )
    started = threading.Event()
    drafted = threading.Event()
    dispatch = {
        "id": "D3",
        "role": "al-architect",
        "route": "full",
        "stage": "planning",
        "parallel_step": ["step", "--baseline-for", "D3"],
    }
    delivered = []
    result = tmp_path / "report.json"

    class Host:
        def complete(self, record):
            assert record == dispatch
            assert started.wait(timeout=5)
            result.write_text('{"authored":true}')
            drafted.set()
            return "native-plan", str(result)

    def launch(argv, **kwargs):
        assert argv[argv.index("--platform") + 1] == platform
        assert argv[argv.index("--session") + 1] == "frozen"
        assert "--existing-run" in argv and kwargs["cwd"] == tmp_path
        args = argv[argv.index("--host-dispatch") + 1 :]
        if not args:
            value = {"stop": "DISPATCH", "dispatches": [dispatch]}
        elif args == ["--baseline-for", "D3"]:
            started.set()
            assert drafted.wait(timeout=5)
            report = {"kind": "continuation-report-v1", "stage_ready": ready}
            return subprocess.CompletedProcess(argv, 0, json.dumps(report), "")
        else:
            assert drafted.is_set() and ready
            delivered.append(args)
            value = {"stop": "DISPATCH", "dispatches": [{"stage": "writer"}]}
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(value), "")

    def create_host(platform, root, session):
        assert platform in {"claude", "codex"} and root == tmp_path
        assert session == "frozen"
        return Host()

    monkeypatch.setitem(main.__globals__, "native_host", create_host)
    monkeypatch.setattr(subprocess, "run", launch)
    assert main() == (0 if ready else 1)
    if ready:
        assert delivered == [
            ["--dispatch", "D3", "--agent-id", "native-plan", "--result", str(result)]
        ]
        assert '"writer"' in capsys.readouterr().out
    else:
        assert not delivered and result.exists()
        message = capsys.readouterr().err
        assert "baseline is incomplete" in message
        assert "step --dispatch D3 --agent-id native-plan --result " + str(result) in message


@pytest.mark.parametrize("baseline_ready", [True, False])
def test_planning_role_host_refusal_returns_pending_handback_without_step_success(
    tmp_path, monkeypatch, capsys, baseline_ready
):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(directory))
    main = runpy.run_path(str(directory / "standard.py"))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py",
            "--repository",
            str(tmp_path),
            "--platform",
            "codex",
            "--session",
            "petshop-240-build",
        ],
    )
    dispatch = {
        "id": "D1",
        "role": "al-architect",
        "route": "full",
        "stage": "planning",
        "parallel_step": ["step", "--baseline-for", "D1"],
    }
    handback = {
        "kind": "al-role-host-handback-v1",
        "status": "PENDING_HOST_DISPATCH",
        "dispatch": "D1",
        "role": "al-architect",
        "parent_session": "parent-session-id",
        "prompt": str(tmp_path / "D1-prompt.md"),
        "refusal": (
            "Dispatch refused. The `al-architect` role is available only through the `$al` "
            "skill. No child was spawned."
        ),
        "child_spawned": False,
        "result_recorded": False,
        "next_action": (
            "The active $al supervisor should verify role readiness and dispatch this retained "
            "prompt on the same run."
        ),
    }

    class Refused:
        def complete(self, _dispatch):
            error = ValueError("native AL role dispatch requires supervisor handback")
            error.handback = handback
            raise error

    def launch(argv, **kwargs):
        args = argv[argv.index("--host-dispatch") + 1 :]
        if not args:
            value = {"stop": "DISPATCH", "dispatches": [dispatch]}
        else:
            assert args == ["--baseline-for", "D1"]
            value = {"kind": "continuation-report-v1", "stage_ready": baseline_ready}
        stdout = json.dumps(value) if args else "AL-STEP " + json.dumps(value)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def create_refused_host(platform, root, session):
        assert platform == "codex" and root == tmp_path
        assert session == "petshop-240-build"
        return Refused()

    monkeypatch.setitem(main.__globals__, "native_host", create_refused_host)
    monkeypatch.setattr(subprocess, "run", launch)
    assert main() == 1
    output = capsys.readouterr()
    reported = json.loads(output.out)
    assert reported["status"] == "PENDING_HOST_DISPATCH"
    assert reported["session"] == "petshop-240-build"
    assert "run_id" not in reported
    assert reported["baseline_status"] == ("READY" if baseline_ready else "INCOMPLETE")
    if not baseline_ready:
        assert "baseline check also needs repair" in reported["baseline_notice"]
    assert reported["prompt"] == handback["prompt"]
    assert "AL-STEP" not in output.out
    assert output.err == ""


def test_writer_component_feedback_and_independent_review(tmp_path):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    sys.path.insert(0, str(directory))
    try:
        drive = runpy.run_path(str(directory / "standard.py"))["drive_work"]
    finally:
        sys.path.pop(0)
    active = threading.Event()
    edited = threading.Event()
    rows = [
        {"stage": "writer", "role": "al-engineer", "component_areas": ["api"]},
        {"stage": "writer", "role": "al-engineer", "resume": "writer"},
        {"stage": "review-fresh", "role": "al-architect", "fresh": True},
        {"stage": "review-fresh", "role": "al-architect", "fresh": True, "resume": "D3-reviewer"},
        {"stage": "review-compare", "role": "al-architect", "fresh": True},
    ]

    def stop(index):
        return {
            "stop": "DISPATCH",
            "dispatches": [
                dict(rows[index], route="full", classification="STANDARD", id=f"D{index + 1}")
            ],
        }

    submitted = []

    def step(argv):
        submitted.append(argv)
        return stop(len(submitted)) if len(submitted) < len(rows) else {"stop": "ASK"}

    def complete(record):
        if record["id"] == "D1":
            assert active.wait(5)
            edited.set()
        if record["role"] == "al-engineer":
            return "writer", None
        return record.get("resume") or record["id"] + "-reviewer", str(tmp_path / record["id"])

    def component(area):
        assert area == "api"
        active.set()
        assert edited.wait(5)

    assert drive(step, complete, stop(0), component) == {"stop": "ASK"}
    assert [argv[3] for argv in submitted] == [
        "writer",
        "writer",
        "D3-reviewer",
        "D3-reviewer",
        "D5-reviewer",
    ]
    for classification in ("SMALL", "COMPLEX", None):
        blocked = stop(0)
        blocked["dispatches"][0]["classification"] = classification
        assert drive(step, complete, blocked, component) is blocked
        assert len(submitted) == 5
    for field in ("requires_supervision", "resume_dispatch"):
        blocked = stop(0)
        blocked["dispatches"][0][field] = True
        assert drive(step, complete, blocked, component) is blocked
        assert len(submitted) == 5


@pytest.fixture
def startup_case(tmp_path, monkeypatch):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(directory))
    import standard

    root = tmp_path / "candidate"
    root.mkdir()
    source = root / "app.py"
    source.write_text("from flask import Flask\napp = Flask(__name__)\n")
    contract = tmp_path / "readiness.json"
    contract.write_text(
        json.dumps(
            {
                "sources": ["app.py"],
                "command": ["python", "app.py"],
                "port": 8080,
                "scenarios": {"readiness": [{"path": "/health", "status": 200}]},
            }
        )
    )
    record = {
        "id": "D1",
        "stage": "writer",
        "role": "al-engineer",
        "route": "full",
        "classification": "STANDARD",
        "prompt": str(root / "D1-prompt.md"),
    }
    image = "sha256:" + "1" * 64
    return standard, root, source, contract, record, image


@pytest.mark.parametrize("outcome", ["healthy", "exited", "infrastructure", "stale"])
def test_startup_uses_frozen_docker_service_before_writer_submission(
    startup_case, monkeypatch, outcome
):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)
    submitted, commands = [], []

    def docker(command, *args, **kwargs):
        commands.append((command, args))
        if command == "create":
            assert image in args and args[-2:] == ("python", "app.py")
            assert args[args.index("--network") + 1] == "none"
            mount = args[args.index("--mount") + 1]
            frozen = Path(mount.split("source=", 1)[1].split(",", 1)[0])
            assert frozen != root and (frozen / "app.py").read_bytes() == source.read_bytes()
            if outcome == "stale":
                source.write_text("changed during observation")
            if outcome == "infrastructure":
                raise subprocess.CalledProcessError(
                    1, ["docker", "create"], stderr="daemon unavailable"
                )
        if command == "exec":
            assert json.loads(kwargs["stdin"]) == [{"path": "/health"}]
            if outcome == "exited":
                raise subprocess.CalledProcessError(1, ["docker", "exec"], stderr="not running")
            return '[[200,"ready"]]'
        if command == "inspect":
            return "exited"
        return ""

    monkeypatch.setattr(native_verify, "docker", docker)

    def complete(_record):
        assert not commands
        return "authenticated-writer", None

    def step(argv):
        # The receipt is durable before guarded writer submission can spend a review round.
        assert json.loads(next(root.glob("D1-startup-*.json")).read_bytes())["verdict"] == "PASS"
        submitted.append(argv)
        return {"stop": "ASK"}

    def action():
        return standard.drive_work(
            step, complete, {"stop": "DISPATCH", "dispatches": [record]}, lambda _: None, check
        )

    if outcome == "healthy":
        assert action() == {"stop": "ASK"}
        assert len(submitted) == 1
    else:
        with pytest.raises(standard.HostStop, match="service startup"):
            action()
        assert submitted == []
    receipt = json.loads(next(root.glob("D1-startup-*.json")).read_bytes())
    assert (
        receipt["verdict"]
        == {"healthy": "PASS", "exited": "FAIL", "infrastructure": "ERROR", "stale": "STALE"}[
            outcome
        ]
    )
    assert commands[-1][0] == ("create" if outcome == "infrastructure" else "rm")
    if outcome == "exited":
        assert receipt["cases"][0]["failures"][0]["observed"] == {
            "error": "service exited before completing requests"
        }
    if outcome == "infrastructure":
        assert receipt["error"] == "daemon unavailable"


def test_failed_writer_keeps_primary_error_and_startup_diagnosis(startup_case, monkeypatch):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    source.write_text(
        "from flask import Flask\napp = Flask(__name__)\n"
        "@app.get('/')\ndef index(): return 'one'\n"
        "@app.get('/other')\ndef index(): return 'two'\n"
    )
    check = standard.StartupCheck(root, contract, image)
    frozen = []

    def observe(directory, *_args):
        frozen.append((directory / "app.py").read_text())
        return [{"error": "service exited before completing requests"}]

    monkeypatch.setattr(native_verify, "observe", observe)
    failure = standard.HostStop("native writer timed out; preserve handoff")

    def complete(_record):
        raise failure

    with pytest.raises(standard.HostStop) as raised:
        standard.drive_work(
            lambda _: pytest.fail("must not submit"),
            complete,
            {"stop": "DISPATCH", "dispatches": [record]},
            lambda _: None,
            check,
        )
    assert raised.value is failure
    assert frozen == [source.read_text()]
    receipt = json.loads(next(root.glob("D1-startup-*.json")).read_bytes())
    assert receipt["diagnostic_only"] is True and receipt["verdict"] == "FAIL"
    assert "service startup FAIL" in failure.__notes__[0]


@pytest.mark.parametrize(
    "change", ["internal", "mutable-image", "multiple", "post", "unhealthy", "changed"]
)
def test_startup_rejects_untrusted_or_changed_operator_configuration(startup_case, change):
    standard, root, _source, contract, record, image = startup_case
    if change == "internal":
        internal = root / "contract.json"
        internal.write_bytes(contract.read_bytes())
        contract = internal
    elif change == "mutable-image":
        image = "python:latest"
    elif change in {"multiple", "post", "unhealthy"}:
        spec = json.loads(contract.read_bytes())
        if change == "multiple":
            spec["scenarios"]["readiness"] *= 2
        elif change == "post":
            spec["scenarios"]["readiness"][0]["method"] = "POST"
        else:
            spec["scenarios"]["readiness"][0]["status"] = 500
        contract.write_text(json.dumps(spec))
    if change == "changed":
        check = standard.StartupCheck(root, contract, image)
        contract.write_text("{}")
        with pytest.raises(standard.HostStop, match="service startup ERROR"):
            check(record)
        receipt = json.loads(next(root.glob("D1-startup-*.json")).read_bytes())
        assert "contract changed" in receipt["error"]
    else:
        with pytest.raises(standard.HostStop):
            standard.StartupCheck(root, contract, image)


def test_startup_retry_preserves_prior_failure_and_records_new_candidate(startup_case, monkeypatch):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)
    monkeypatch.setattr(native_verify, "observe", lambda *_: [{"error": "service exited"}])
    with pytest.raises(standard.HostStop):
        check(record)
    first = next(root.glob("D1-startup-*.json"))
    original = first.read_bytes()
    source.write_text("repaired service")
    monkeypatch.setattr(native_verify, "observe", lambda *_: [[200, "ready"]])
    check(record)
    paths = list(root.glob("D1-startup-*.json"))
    assert len(paths) == 2 and first.read_bytes() == original
    receipts = [json.loads(path.read_bytes()) for path in paths]
    assert {row["verdict"] for row in receipts} == {"PASS", "FAIL"}
    assert len({row["snapshot_sha256"] for row in receipts}) == 2


@pytest.mark.parametrize("diagnostic", [False, True])
def test_startup_timeout_bytes_keep_valid_receipt_and_primary_error(
    startup_case, monkeypatch, diagnostic
):
    import native_verify

    standard, root, _source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)

    def timeout(*_args):
        raise subprocess.TimeoutExpired(["docker", "exec"], 45, stderr=b"probe timed out \xff")

    monkeypatch.setattr(native_verify, "observe", timeout)
    primary = standard.HostStop("native writer delivery failed")

    def complete(_record):
        if diagnostic:
            raise primary
        return "native-writer", None

    with pytest.raises(standard.HostStop) as raised:
        standard.drive_work(
            lambda _: pytest.fail("must not submit"),
            complete,
            {"stop": "DISPATCH", "dispatches": [record]},
            lambda _: None,
            check,
        )
    receipt = json.loads(next(root.glob("D1-startup-*.json")).read_bytes())
    assert receipt["verdict"] == "ERROR"
    assert receipt["error"] == "probe timed out \ufffd"
    assert receipt["diagnostic_only"] is diagnostic
    assert receipt["snapshot_sha256"]
    if diagnostic:
        assert raised.value is primary
        assert "service startup ERROR" in primary.__notes__[0]
    else:
        assert raised.value.startup_handback["dispatch"] == "D1"


@pytest.mark.parametrize(
    "malformed",
    [None, [], {}, {"scenarios": []}, "bad-sources", "bad-request", "bad-port", "bad-status"],
)
def test_startup_malformed_contract_fails_closed(startup_case, malformed):
    standard, root, _source, contract, _record, image = startup_case
    if isinstance(malformed, str):
        spec = json.loads(contract.read_bytes())
        if malformed == "bad-sources":
            spec["sources"] = "app.py"
        elif malformed == "bad-request":
            spec["scenarios"]["readiness"] = [None]
        elif malformed == "bad-port":
            spec["port"] = True
        else:
            spec["scenarios"]["readiness"][0]["status"] = "200"
    else:
        spec = malformed
    contract.write_text(json.dumps(spec))
    with pytest.raises(standard.HostStop, match="invalid startup contract"):
        standard.StartupCheck(root, contract, image)


def test_observations_reuse_only_unchanged_positive_startup(startup_case, monkeypatch):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)
    observed = []

    def observe(directory, *_args):
        observed.append((directory / "app.py").read_bytes())
        return [[200, "ready"]]

    monkeypatch.setattr(native_verify, "observe", observe)
    observation = dict(record, stage="observations")
    check(observation)  # No earlier positive result: startup is still required.
    check(observation)
    assert observed == [source.read_bytes()]
    assert len(list(root.glob("D1-startup-*.json"))) == 1
    source.write_text("updated source")
    check(observation)
    assert observed == [b"from flask import Flask\napp = Flask(__name__)\n", b"updated source"]
    assert len(list(root.glob("D1-startup-*.json"))) == 2


@pytest.mark.parametrize("platform", ["codex", "claude"])
@pytest.mark.parametrize("result_kind", ["inbox", "authored-file"])
def test_startup_handback_rechecks_without_submitting_unlisted_changed_product(
    startup_case, monkeypatch, capsys, platform, result_kind
):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    prompt = Path(record["prompt"])
    prompt.write_text("# issued D1 writer instructions")
    unlisted = root / "test_product.py"
    unlisted.write_text("original tests")
    result = root / "authored-result.json"
    if result_kind == "authored-file":
        result.write_text('{"kind":"al-writer-result-v1"}')
    delivered = str(result) if result_kind == "authored-file" else None
    calls, submissions = [], []

    class Host:
        def complete(self, dispatch):
            calls.append(dispatch["id"])
            (root / "D1-codex-result.json").write_text(
                '{"agent_id":"native-writer","role":"al-engineer"}'
            )
            return "native-writer", delivered

    monkeypatch.setattr(standard, "native_host", lambda *_: Host())

    def run(argv, **_kwargs):
        args = argv[argv.index("--host-dispatch") + 1 :]
        if args:
            submissions.append(args)
            pytest.fail("startup failure must not submit writer output")
        stop = {"stop": "DISPATCH", "dispatches": [record]}
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(stop), "")

    monkeypatch.setattr(subprocess, "run", run)

    def unavailable(*_args):
        raise subprocess.TimeoutExpired(["docker", "exec"], 45, stderr=b"probe timeout")

    monkeypatch.setattr(native_verify, "observe", unavailable)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py",
            "--drive-work",
            "--platform",
            platform,
            "--session",
            "same-run",
            "--repository",
            str(root),
            "--startup-contract",
            str(contract),
            "--startup-image",
            image,
        ],
    )
    assert standard.main() == 1
    handback = json.loads(capsys.readouterr().out)
    assert handback["kind"] == "al-startup-handback-v1"
    assert handback["automatic_recovery"] is False
    assert handback["platform"] == platform
    assert handback["guarded_delivery"] == [
        "--dispatch",
        "D1",
        "--agent-id",
        "native-writer",
        *(["--result", str(result)] if delivered else []),
    ]
    assert "complete candidate, including tests and unlisted modules" in handback["next_action"]
    assert "reauthenticate the native completion" in handback["next_action"]
    assert "present and accepted" in handback["next_action"]
    first = Path(handback["startup_receipt"])
    retained = first.read_bytes()
    assert json.loads(retained)["verdict"] == "ERROR"

    def healthy_after_unlisted_change(*_args):
        unlisted.write_text("changed tests outside startup sources")
        return [[200, "ready"]]

    monkeypatch.setattr(native_verify, "observe", healthy_after_unlisted_change)
    argv = handback["recheck_argv"]
    assert argv[2:] == ["--workspace", str(root), "--contract", str(contract), "--image", image]
    monkeypatch.setattr(sys, "argv", argv[1:])
    assert native_verify.main() == 0
    rechecked = json.loads(capsys.readouterr().out)
    # Readiness alone cannot authorize an unchanged whole candidate or reuse writer identity.
    assert rechecked["verdict"] == "PASS"
    assert rechecked["snapshot_sha256"] == json.loads(retained)["snapshot_sha256"]
    assert unlisted.read_text() == "changed tests outside startup sources"
    assert source.is_file() and first.read_bytes() == retained
    assert calls == ["D1"] and submissions == []


@pytest.mark.parametrize(
    "failure", ["source-missing", "contract-missing", "source-unreadable", "contract-unreadable"]
)
def test_observation_cache_input_failure_persists_receipt_and_supervisor_handback(
    startup_case, monkeypatch, failure
):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)
    observed = []

    def observe(directory, *_args):
        observed.append((directory / source.name).read_bytes())
        return [[200, "ready"]]

    monkeypatch.setattr(native_verify, "observe", observe)
    source_bytes, contract_bytes = source.read_bytes(), contract.read_bytes()
    check(record)
    first = next(root.glob("D1-startup-*.json"))
    prior = first.read_bytes()
    assert json.loads(prior)["verdict"] == "PASS" and observed == [source_bytes]
    observation = dict(record, id="D2", stage="observations", prompt=str(root / "D2-prompt.md"))
    deliveries, submissions = [], []

    def complete(dispatch):
        assert dispatch == observation
        deliveries.append("same-native-writer")
        return "same-native-writer", None

    with monkeypatch.context() as denial:
        if failure == "source-missing":
            source.unlink()
        elif failure == "contract-missing":
            contract.unlink()
        elif failure == "source-unreadable":
            original_open = native_verify.os.open

            def unreadable_source(path, *args, **kwargs):
                if path == source.name:
                    raise PermissionError("operator fixture source read denied")
                return original_open(path, *args, **kwargs)

            denial.setattr(native_verify.os, "open", unreadable_source)
        else:
            original_read = Path.read_bytes

            def unreadable_contract(path):
                if path == contract:
                    raise PermissionError("operator fixture contract read denied")
                return original_read(path)

            denial.setattr(Path, "read_bytes", unreadable_contract)

        with pytest.raises(standard.HostStop, match="service startup ERROR") as raised:
            standard.drive_work(
                lambda args: submissions.append(args),
                complete,
                {"stop": "DISPATCH", "dispatches": [observation]},
                lambda _: None,
                check,
            )
        handback = raised.value.startup_handback
        receipt_path = Path(handback["startup_receipt"])
        receipt = json.loads(receipt_path.read_bytes())
        assert receipt["dispatch"] == "D2" and receipt["verdict"] == "ERROR"
        assert receipt["diagnostic_only"] is False
        assert ("denied" if "unreadable" in failure else "No such file") in receipt["error"]
        assert handback["automatic_recovery"] is False
        assert handback["agent_id"] == "same-native-writer"
        assert handback["guarded_delivery"] == [
            "--dispatch",
            "D2",
            "--agent-id",
            "same-native-writer",
        ]
        assert handback["recheck_argv"] == check.recheck_command()
        assert "reauthenticate the native completion" in handback["next_action"]
        assert deliveries == ["same-native-writer"] and submissions == []
        assert observed == [source_bytes]  # Failed lookup never reaches candidate transport.
        assert first.read_bytes() == prior
        retained_error = receipt_path.read_bytes()

    source.write_bytes(source_bytes)
    contract.write_bytes(contract_bytes)
    check(dict(observation, id="D3", prompt=str(root / "D3-prompt.md")))
    # A fresh PASS is required after lookup failure.
    assert observed == [source_bytes, source_bytes]
    assert json.loads(next(root.glob("D3-startup-*.json")).read_bytes())["verdict"] == "PASS"
    assert receipt_path.read_bytes() == retained_error and first.read_bytes() == prior


def test_unchanged_observations_preserve_writer_identity_without_another_startup(
    startup_case, monkeypatch
):
    import native_verify

    standard, root, source, contract, record, image = startup_case
    check = standard.StartupCheck(root, contract, image)
    observed, submissions = [], []
    before = source.read_bytes()

    def observe(directory, *_args):
        observed.append((directory / source.name).read_bytes())
        return [[200, "ready"]]

    monkeypatch.setattr(native_verify, "observe", observe)
    followup = dict(
        record,
        id="D2",
        stage="observations",
        resume="native-writer",
        prompt=str(root / "D2-prompt.md"),
    )

    def step(argv):
        submissions.append(argv)
        return (
            {"stop": "DISPATCH", "dispatches": [followup]}
            if len(submissions) == 1
            else {"stop": "ASK"}
        )

    assert standard.drive_work(
        step,
        lambda _: ("native-writer", None),
        {"stop": "DISPATCH", "dispatches": [record]},
        lambda _: None,
        check,
    ) == {"stop": "ASK"}
    assert submissions == [
        ["--dispatch", "D1", "--agent-id", "native-writer"],
        ["--dispatch", "D2", "--agent-id", "native-writer"],
    ]
    assert observed == [before] and source.read_bytes() == before
    assert json.loads(next(root.glob("D1-startup-*.json")).read_bytes())["verdict"] == "PASS"
    assert list(root.glob("D2-startup-*.json")) == []


def test_native_writer_host_captures_authenticated_final_result_before_guarded_step(
    tmp_path, monkeypatch
):
    import hashlib

    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "plugins/myharness/scripts")
    )
    import codex_light_host as host
    from light import parse_report

    prompt = tmp_path / "D2-prompt.md"
    prompt.write_text("# AL dispatch D2\nReturn final JSON.\n")
    result = tmp_path / "D2-result.json"
    issued = {
        "id": "D2",
        "agent": "al-engineer",
        "role": "al-engineer",
        "prompt": str(prompt),
        "result": str(result),
        "delivery": {"mode": "native-final", "attempt": "fresh"},
    }
    journal = tmp_path / "D2-codex-launch.json"
    journal.write_text(
        json.dumps(
            {
                "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
                "delivery": issued["delivery"],
            }
        )
    )
    monkeypatch.setattr(host, "verify_launcher", lambda *args, **kwargs: None)
    monkeypatch.setattr(host, "native_child", lambda *args: "observed-writer")
    authored = '{"kind":"al-writer-result-v1","writer":"owner","summary":"exact authored text"}'
    monkeypatch.setattr(
        host, "native_receipt", lambda *args: ("```json\n" + authored + "\n```", [])
    )
    monkeypatch.setattr(
        host,
        "native_transcript",
        lambda *args: [{"payload": {"source": {"subagent": {"thread_spawn": {}}}}}],
    )
    launcher = object.__new__(host.CodexHost)
    launcher.root, launcher.plugin, launcher.sessions = (
        tmp_path,
        tmp_path / "plugin",
        tmp_path / "sessions",
    )
    launcher.continuations, launcher.parse_report = {}, parse_report
    monkeypatch.setattr(
        launcher, "_policy_paths", lambda dispatch: (tmp_path / "skill", tmp_path / "profile")
    )
    agent, path = launcher._deliver(
        issued,
        {},
        [
            {"type": "thread.started", "thread_id": "parent"},
            {"type": "turn.completed", "usage": {}},
        ],
        0,
        elapsed_seconds=1,
    )
    assert agent == "observed-writer" and path == str(result)
    assert result.read_text() == authored
    receipt = json.loads((tmp_path / "D2-codex-result.json").read_bytes())
    assert receipt["delivery"] == issued["delivery"]
    assert receipt["result_sha256"] == hashlib.sha256(authored.encode()).hexdigest()
    before = result.read_bytes()
    with pytest.raises(host.CodexDeliveryError, match="mode changed"):
        launcher._deliver(
            dict(issued, delivery={"mode": "other"}),
            {},
            [
                {"type": "thread.started", "thread_id": "parent"},
                {"type": "turn.completed", "usage": {}},
            ],
            0,
            elapsed_seconds=1,
        )
    assert result.read_bytes() == before


def test_native_writer_launch_uses_issued_immutable_policy_and_keeps_failure_terminal(
    tmp_path, monkeypatch
):
    import hashlib

    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "plugins/myharness/scripts")
    )
    import codex_light_host as host

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    snapshot = tmp_path / "registry/installer/cli/snapshots/pinned/codex"
    profile = snapshot / "agents/al-engineer.toml"
    profile.parent.mkdir(parents=True)
    profile.write_text(
        'model="gpt-6.2-sol"\nmodel_reasoning_effort="medium"\nsandbox_mode="workspace-write"\n'
    )
    skill = snapshot / "skills/al/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("name: al\n$al <task>\n")
    prompt = workspace / "D2-prompt.md"
    prompt.write_text("# AL dispatch D2\nReturn exact final result.\n")
    delivery = {"mode": "native-final", "attempt": "fresh"}
    for key, path in (("skill", skill), ("role_profile", profile)):
        delivery[key + "_path"] = str(path)
        delivery[key + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    issued = {
        "id": "D2",
        "agent": "al-engineer",
        "role": "al-engineer",
        "prompt": str(prompt),
        "result": str(workspace / "D2-result.json"),
        "delivery": delivery,
    }
    launcher = object.__new__(host.CodexHost)
    launcher.executable, launcher.root, launcher.plugin = (
        "codex",
        workspace,
        tmp_path / "stale-plugin",
    )
    launcher.session_id, launcher.continuations = "protected-run", {}
    calls = []

    def launch(argv, **kwargs):
        calls.append(argv)
        assert "agents.al-engineer.config_file=" + json.dumps(str(profile)) in argv
        assert host.expected_al_skill_read(skill) in kwargs["input"]
        assert str(launcher.plugin) not in kwargs["input"]
        return subprocess.CompletedProcess(argv, 2)

    monkeypatch.setattr(subprocess, "run", launch)
    with pytest.raises(host.CodexDeliveryError, match="could not complete"):
        launcher.complete(issued)
    journal = workspace / "D2-codex-launch.json"
    before = journal.read_bytes()
    assert json.loads(before)["delivery"] == delivery
    with pytest.raises(host.CodexDeliveryError, match="prior launch or delivery"):
        launcher.complete(issued)
    assert len(calls) == 1 and journal.read_bytes() == before
    assert not Path(issued["result"]).exists()
    skill.write_text("changed policy")
    with pytest.raises(host.CodexDeliveryError, match="policy is changed or unsafe"):
        launcher._policy_paths(issued)


def test_timed_out_standard_writer_is_collected_from_its_original_process(tmp_path, monkeypatch):
    import hashlib
    import time

    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    import codex_light_host as host
    from light import parse_report

    repo = tmp_path / "repo"
    repo.mkdir()
    native = Path.home() / ".codex"
    native.mkdir(exist_ok=True)
    fake = tmp_path / "fixture-codex"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib,time,json,sys\n"
        "from pathlib import Path\n"
        "Path('started').open('x').close()\n"
        "assert 'Continue supervising this same child' in sys.stdin.read()\n"
        "print(json.dumps(dict(type='thread.started',thread_id='parent')),flush=True)\n"
        "end=time.monotonic()+10\n"
        "while not Path('allow-completion').exists() and time.monotonic()<end: time.sleep(.01)\n"
        "assert Path('allow-completion').exists()\n"
        "print(json.dumps(dict(type='turn.completed',usage={'output_tokens':5})),flush=True)\n"
    )
    fake.chmod(0o700)

    def new_host():
        return host.CodexHost(str(fake), repo, scripts.parent, parse_report, session_id="run")

    prompt = repo / "D2-prompt.md"
    prompt.write_text("# AL dispatch D2\nReturn your report")
    result = repo / "D2-result.json"
    delivery = {"mode": "native-final", "attempt": "a-1"}
    for kind, path in (
        ("role_profile", scripts.parent / "vendor/al/codex/agents/al-engineer.toml"),
        ("skill", scripts.parent / "vendor/al/codex/skills/al/SKILL.md"),
    ):
        delivery[kind + "_path"] = str(path)
        delivery[kind + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    d = dict(
        id="D2",
        role="al-engineer",
        agent="al-engineer",
        stage="writer",
        route="full",
        classification="STANDARD",
        delivery=delivery,
        prompt=str(prompt),
        result=str(result),
    )
    monkeypatch.setattr(host, "WRITER_WAIT_SECONDS", 0.05)
    first = new_host()
    first.startup_policy = {"sha256": "original", "image": "pinned", "contract": "/external"}
    with pytest.raises(host.CodexDeliveryError, match="original writer remains supervised"):
        first.complete(d)
    journal = (repo / "D2-codex-launch.json").read_bytes()
    again = new_host()
    with pytest.raises(host.CodexDeliveryError, match="original startup"):
        again.complete(d, recover=True)
    again.startup_policy = dict(first.startup_policy, image="other")
    with pytest.raises(host.CodexDeliveryError, match="original startup"):
        again.complete(d, recover=True)
    again.startup_policy = first.startup_policy
    with pytest.raises(host.CodexDeliveryError, match="no terminal exit yet"):
        again.complete(d, recover=True)
    assert not result.exists()
    local_exit = repo / "D2-codex-launch.exit"
    local_exit.write_text("0\n")
    with pytest.raises(host.CodexDeliveryError, match="no terminal exit yet"):
        again.complete(d, recover=True)
    local_exit.unlink()
    (repo / "allow-completion").touch()
    deadline = time.monotonic() + 10
    while (
        not first._writer_policy_record(d).with_suffix(".exit").exists()
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    assert (repo / "D2-codex-launch.exit").read_text() == "0\n"

    # Provider authentication itself has independent transcript/pin regressions.
    # Here exercise the handoff boundary, including the stricter recovery flags.
    def verify(sessions, parent, role, root, profile, **kw):
        assert parent == "parent" and root == repo and role == "al-engineer"
        assert kw["allow_legacy"] is False

    monkeypatch.setattr(host, "verify_launcher", verify)
    monkeypatch.setattr(host, "native_child", lambda *a: "original-writer")
    monkeypatch.setattr(host, "native_receipt", lambda *a: ('{"summary":"original report"}', []))
    monkeypatch.setattr(
        host,
        "native_transcript",
        lambda *a: [
            {"payload": {"source": {"subagent": {"thread_spawn": {"agent_path": "/root/writer"}}}}}
        ],
    )
    assert again.complete(d, recover=True) == ("original-writer", str(result))
    assert json.loads(result.read_bytes()) == {"summary": "original report"}
    assert (repo / "D2-codex-launch.json").read_bytes() == journal
    assert again.complete(d, recover=True) == ("original-writer", str(result))
    (repo / "D2-codex-launch.exit").write_text("1\n")
    with pytest.raises(host.CodexDeliveryError, match="exited unsuccessfully"):
        again.complete(d, recover=True)


@pytest.mark.parametrize("authorized", [True, False])
@pytest.mark.parametrize("recover", [True, False], ids=["recover", "launch"])
def test_standard_requires_current_smoke_before_retained_writer_work(
    tmp_path, monkeypatch, authorized, recover
):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    main = runpy.run_path(str(scripts / "standard.py"))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py",
            "--platform",
            "codex",
            "--session",
            "original",
            "--repository",
            str(tmp_path),
            "--drive-work",
            *(["--recover-dispatch", "D2"] if recover else []),
        ],
    )
    d = dict(
        id="D2",
        role="al-engineer",
        agent="al-engineer",
        route="full",
        classification="STANDARD",
        stage="writer",
        delivery={"mode": "native-final"},
        component_areas=["component"],
    )
    calls = []

    class Host:
        def check_recovery_ready(self, dispatch):
            assert dispatch == d
            calls.append("ready")

        def complete(self, dispatch, **options):
            assert dispatch == d and options == ({"recover": True} if recover else {})
            calls.append("collect" if recover else "launch")
            return "original-child", "original-report"

    monkeypatch.setitem(main.__globals__, "native_host", lambda *args: Host())
    launcher = ["protected-alctl", "run", "--repository", str(tmp_path), "--platform", "codex",
                "--session", "original", "--existing-run", "--", "step", "--host-dispatch"]
    monkeypatch.setitem(main.__globals__, "step_launcher", lambda *args: launcher)

    def invoke(argv, **kwargs):
        if argv == [*launcher[:-2], "evidence", "run", "--area", "component"]:
            calls.append("component")
            return subprocess.CompletedProcess(argv, 0, "PASS", "")
        assert argv[:len(launcher)] == launcher
        args = argv[len(launcher):]
        if not args:
            stop = {"stop": "DISPATCH", "dispatches": [d]}
        elif args == ["--resume-writer", "D2"]:
            calls.append("smoke")
            return subprocess.CompletedProcess(argv, 0 if authorized else 1, "", "unapproved rule")
        else:
            assert args == [
                "--dispatch",
                "D2",
                "--agent-id",
                "original-child",
                "--result",
                "original-report",
            ]
            calls.append("submit")
            stop = {"stop": "ASK"}
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(stop), "")

    monkeypatch.setattr(subprocess, "run", invoke)
    assert main() == (0 if authorized else 1)
    if recover:
        assert calls == (["ready", "smoke", "collect", "submit"] if authorized else ["ready", "smoke"])
    elif authorized:
        assert calls[0] == "smoke" and calls[-1] == "submit"
        assert sorted(calls[1:-1]) == ["component", "launch"]
    else:
        assert calls == ["smoke"]


@pytest.mark.parametrize("requested", ["D6", "D7"])
def test_warm_correction_recovery_preserves_original_delivery(tmp_path, monkeypatch, capsys, requested):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    main = runpy.run_path(str(scripts / "standard.py"))["main"]
    monkeypatch.setattr(sys, "argv", ["standard.py", "--platform", "codex", "--session", "original",
                                     "--repository", str(tmp_path), "--drive-work", "--recover-dispatch", requested])
    monkeypatch.setitem(main.__globals__, "step_launcher", lambda *args: ["alctl", "step", "--host-dispatch"])

    class Host:
        def complete(self, *args, **kwargs):
            pytest.fail("warm dispatch was relaunched or collected")

    monkeypatch.setitem(main.__globals__, "native_host", lambda *args: Host())
    pending = dict(id="D6", classification="STANDARD", stage="writer", resume="original-engineer",
                   delivery={"mode": "native-final"})
    def observe(argv, **kwargs):
        assert argv == ["alctl", "step", "--host-dispatch"]
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(
            {"stop": "DISPATCH", "dispatches": [pending]}), "")

    monkeypatch.setattr(subprocess, "run", observe)
    assert main() == 1
    message = capsys.readouterr().err
    if requested == "D6":
        assert "Warm writer correction D6 is pending" in message
        assert "original authenticated launcher" in message and "record the handoff" in message
    else:
        assert "requested retained STANDARD writer is not pending" in message
