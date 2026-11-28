"""Mandatory pending proof is an independently anchored new-run default."""

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from al.installer.runtime_harness_start import (
    _require_no_orphan_durable_origin,
    _require_unambiguous_origin,
)
from al.installer.runtime_pin_transaction import key
from al.tests.runtime_run_helpers import _LAUNCHED, _environment, invoke, launched, public_run, run_record
from al.tests.tree_templates import tree_digest

# Genuine launched prefixes (a real public start, or a real absence query) built once per process
# and restored at the same absolute path for every case whose subject comes after them (#182).
# The template is never handed out; every restore is verified byte-identical to what was built.
_PREFIXES = {}


def _prefixed(request, tmp_path_factory, name, build):
    base = tmp_path_factory.getbasetemp() / "launched"
    if name not in _PREFIXES:
        request.getfixturevalue("launched")
        # The build starts from a pristine launcher copy even when this test already used `launched`
        # (for example for another prefix), so no earlier work leaks into the template.
        shutil.rmtree(base)
        shutil.copytree(_LAUNCHED["template"], base, symlinks=True)
        if tree_digest(base) != _LAUNCHED["digest"]:
            raise AssertionError("proof prefix build did not start from a pristine launcher copy")
        home = base / "home"
        runtime = base / "source/al", home, base / "repo", home / "bin/alctl", _environment(home)
        build(runtime)
        template = tmp_path_factory.getbasetemp() / ("proof-prefix-" + name)
        shutil.copytree(base, template, symlinks=True)
        digest = tree_digest(base)
        if tree_digest(template) != digest:
            raise AssertionError("proof prefix template differs from the run it recorded")
        _PREFIXES[name] = (template, digest)
        return runtime
    template, digest = _PREFIXES[name]
    if base.exists():
        shutil.rmtree(base)
    shutil.copytree(template, base, symlinks=True)
    if tree_digest(base) != digest:
        raise AssertionError("proof prefix copy is not byte-identical to its template")
    home = base / "home"
    return base / "source/al", home, base / "repo", home / "bin/alctl", _environment(home)


def begin(launched, platform):
    result = public_run(
        launched, platform, "start", "--spec", "Establish observable proof before implementation."
    )
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])
    return state_file(launched, platform)


def state_file(launched, platform):
    return launched[2] / ("." + platform) / "al-runtime/pin-flow.json"


def started(request, tmp_path_factory, platform="codex"):
    """A launched repository after one genuine public `start` on platform."""
    runtime = _prefixed(
        request, tmp_path_factory, "started-" + platform, lambda value: begin(value, platform)
    )
    return runtime, state_file(runtime, platform)


@pytest.fixture
def codex_started(request, tmp_path_factory):
    return started(request, tmp_path_factory)


def origin_query(launched, platform="codex", *, allow_absent=False):
    return invoke(
        [
            launched[3],
            "runtime-successor",
            "origin",
            "--repository",
            launched[2],
            "--platform",
            platform,
            "--session",
            "pin-flow",
            *(["--allow-absent"] if allow_absent else []),
        ],
        launched[2],
        launched[4],
    )


def _absent(runtime):
    result = origin_query(runtime, allow_absent=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["state"] == "ABSENT"


@pytest.fixture
def absent(request, tmp_path_factory):
    """A launched repository whose absence query succeeded once (pin and run registry exist)."""
    return _prefixed(request, tmp_path_factory, "absent", _absent)


def refused(result, diagnostic):
    assert result.returncode != 0
    assert "ABSENT" not in result.stdout
    assert diagnostic in json.loads(result.stdout)["error"], result.stdout


@pytest.mark.parametrize("platform", ["codex", "claude"])
def test_every_public_new_start_has_independent_pending_initialization(
    request, tmp_path_factory, platform
):
    launched, state_path = started(request, tmp_path_factory, platform)
    state = json.loads(state_path.read_bytes())
    admission = state["proof_admission"]
    path, record = run_record(launched)
    reference = record["initialization"]
    assert admission["status"] == "pending"
    assert admission["initialization"] == state["runtime_origin"]["initialization"] == reference
    assert Path(reference["stored_path"]).is_relative_to(path.parent.parent / "initializations")
    initial = json.loads(Path(reference["stored_path"]).read_bytes())
    assert initial["original_task_package"] == state["task_package"]
    assert initial["runtime_pin"] == record["pin"]
    assert initial["run_id"] == state["run_id"]
    assert initial["planning_occurrence"] == admission["planning_occurrence"] == 0
    assert initial["verifier_policy"] == admission["verifier_policy"]
    assert admission["invalidation_generation"] == 0
    if platform == "codex":
        return  # Later Codex commands are the subject of the tests below.
    # A later public command through the Claude adapter admits the pending initialization unchanged.
    before = state_path.read_bytes()
    shown = public_run(launched, platform, "show", "--json")
    assert shown.returncode == 0, (shown.stdout[-2000:], shown.stderr[-2000:])
    assert json.loads(shown.stdout)["proof_admission"] == admission
    assert state_path.read_bytes() == before


def test_pending_proof_allows_scoped_implementation_but_never_verified_approval(codex_started):
    launched, state_path = codex_started
    platform = "codex"
    initial = json.loads(state_path.read_bytes())

    def succeeds(*args):
        result = public_run(launched, platform, *args)
        assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])

    def refuses(*args, diagnostic):
        before = state_path.read_bytes()
        result = public_run(launched, platform, *args)
        assert result.returncode != 0
        assert diagnostic in result.stdout + result.stderr
        assert state_path.read_bytes() == before

    writer = ("writer", "start", "--id", "scoped", "--role", "al-engineer", "--files", "app.py")
    degraded = (*writer, "--degraded", "--reason", "Explicit pending-proof tracking.")
    phase_guard = "writer admission requires a writing phase or explicit degraded planning tracking"
    # Before SPEC_READY/classification ordinary planning writers fail the phase guard,
    # which names the next supported command. The explicit degraded route separately
    # proves SPEC_READY and classification still apply.
    refuses(*writer, diagnostic=phase_guard)
    refuses(*writer, diagnostic="`spec-gate SPEC_READY`")
    refuses(*degraded, diagnostic="SPEC_READY and classification")
    succeeds("spec-gate", "SPEC_READY")
    refuses(*writer, diagnostic=phase_guard)
    refuses(*degraded, diagnostic="SPEC_READY and classification")
    succeeds("classify", "SMALL", "--designer", "no", "--reason", "Bounded observable repair.")
    # After classification the first ordinary writer records PLANNING -> IMPLEMENTATION.
    succeeds(*writer)
    admitted = json.loads(state_path.read_bytes())
    assert admitted["phase"] == "IMPLEMENTATION"
    scoped = admitted["writers"]["scoped"]
    assert scoped["state"] == "ACTIVE" and scoped["files"] == ["app.py"]
    assert scoped["role"] == "al-engineer" and "degraded" not in scoped
    assert admitted["proof_admission"]["status"] == "pending"
    assert (
        "Architect proof admission pending" in admitted["implementation_readiness"]["obligations"]
    )
    assert not admitted.get("gate_manifests") and not admitted["evidence"]["entries"]
    assert "repository gate manifest missing" in admitted["implementation_readiness"]["obligations"]

    refuses(
        "writer",
        "start",
        "--id",
        "overlap",
        "--role",
        "al-builder",
        "--files",
        "app.py",
        diagnostic="SMALL permits one writer",
    )
    refuses(
        "writer",
        "start",
        "--id",
        "escape",
        "--role",
        "al-engineer",
        "--files",
        "../outside.py",
        diagnostic="writer path must be a specific repository-relative path",
    )
    refuses(
        "writer",
        "start",
        "--id",
        "invalid-role",
        "--role",
        "al-architect",
        "--files",
        "app.py",
        diagnostic="invalid writer role",
    )
    (launched[2] / "app.py").write_text('def observable():\n    return "scoped implementation"\n')
    succeeds("writer", "finish", "--id", "scoped", "--outcome", "success")
    succeeds("phase", "VERIFICATION")
    refuses("review-start", diagnostic="proof admission pending")
    refuses(
        "phase",
        "FINAL_VERIFICATION",
        diagnostic="illegal phase edge VERIFICATION → FINAL_VERIFICATION",
    )
    refuses("approved", diagnostic="approved is not allowed from VERIFICATION")

    remaining = json.loads(state_path.read_bytes())
    assert remaining["status"] == "RUNNING" and remaining["phase"] == "VERIFICATION"
    assert remaining["writers"]["scoped"]["state"] == "FINISHED"
    assert remaining["proof_admission"]["status"] == "pending"
    assert (
        remaining["proof_admission"]["initialization"]
        == initial["proof_admission"]["initialization"]
    )
    assert remaining["runtime_origin"] == initial["runtime_origin"]
    assert not remaining.get("approval") and not remaining["evidence"]["entries"]
    assert set(admitted["implementation_readiness"]["obligations"]) <= set(
        remaining["implementation_readiness"]["obligations"]
    )


@pytest.mark.parametrize(
    "mutation", ["missing", "downgraded", "forged-admitted", "lineage", "initialization-reference"]
)
def test_state_cannot_disable_mandatory_proof(codex_started, mutation):
    launched, state_path = codex_started
    state = json.loads(state_path.read_bytes())
    if mutation == "missing":
        del state["proof_admission"]
    elif mutation == "downgraded":
        state["proof_admission"]["schema_version"] = 0
    elif mutation == "forged-admitted":
        state["proof_admission"]["status"] = "admitted"
    elif mutation == "lineage":
        state["proof_admission"]["requirement_lineage_hash"] = "0" * 64
    else:
        state["proof_admission"]["initialization"]["stored_path"] = str(
            state_path.parent / "forged"
        )
    state_path.write_text(json.dumps(state))
    before = state_path.read_bytes()
    result = public_run(launched, "codex", "show", "--json")
    assert result.returncode != 0
    # A removed record is refused as corrupt before admission is read; every other change is
    # refused by the admission check itself.
    diagnostic = "invalid mandatory proof admission"
    diagnostic = "'proof_admission'" if mutation == "missing" else diagnostic
    assert diagnostic in result.stdout + result.stderr
    assert state_path.read_bytes() == before


def test_unpinned_candidate_start_cannot_choose_legacy(launched):
    source, _, repo, _, environment = launched
    result = invoke(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            source / "codex/skills/al/scripts/al_state.py",
            "--session",
            "direct",
            "start",
            "--spec",
            "Do not manufacture legacy origin.",
        ],
        repo,
        environment,
    )
    assert result.returncode != 0
    assert "protected managed alctl run launcher" in result.stdout + result.stderr
    assert not (repo / ".codex/al-runtime/direct.json").exists()


def test_substantive_amendment_retains_origin_and_returns_current_pending(codex_started):
    launched, state_path = codex_started
    old = json.loads(state_path.read_bytes())
    request = launched[2] / "amendment.json"
    request.write_text(
        json.dumps(
            {
                "id": "additional-requirement",
                "text": "Also preserve every existing observable behavior.",
                "source": "explicit fixture user amendment",
            }
        )
    )
    result = public_run(launched, "codex", "task", "amend", "--file", str(request))
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])
    shown = public_run(launched, "codex", "show", "--json")
    assert shown.returncode == 0, (shown.stdout[-2000:], shown.stderr[-2000:])
    state = json.loads(shown.stdout)
    assert state["runtime_origin"] == old["runtime_origin"]
    assert state["proof_admission"]["initialization"] == old["proof_admission"]["initialization"]
    assert state["proof_admission"]["invalidation_generation"] == 1
    assert state["proof_admission"]["status"] == "pending"
    assert (
        state["proof_admission"]["requirement_lineage_hash"]
        != old["proof_admission"]["requirement_lineage_hash"]
    )


def test_origin_absence_is_explicit_and_default_contract_remains_strict(request, tmp_path_factory):
    # The `absent` prefix already ran one successful absence query on this repository, so this
    # second one also proves the query creates nothing that changes a later answer.
    launched = _prefixed(request, tmp_path_factory, "absent", _absent)
    assert origin_query(launched).returncode != 0
    observed = origin_query(launched, allow_absent=True)
    assert observed.returncode == 0, observed.stdout + observed.stderr
    expected = {
        "schema_version": 1,
        "kind": "runtime-origin-absence-v1",
        "state": "ABSENT",
        "repository": str(launched[2]),
        "platform": "codex",
        "session_id": "pin-flow",
    }
    assert json.loads(observed.stdout) == expected
    # The same repository after its genuine public start (the `started` prefix).
    launched, _ = started(request, tmp_path_factory)
    original = origin_query(launched)
    active = origin_query(launched, allow_absent=True)
    assert original.returncode == active.returncode == 0
    assert json.loads(original.stdout) == json.loads(active.stdout)
    assert set(json.loads(active.stdout)) == {"storage", "transaction", "source"}


@pytest.mark.parametrize(
    "mutation",
    [
        "permission",
        "malformed",
        "foreign",
        "reserved",
        "ambiguous",
        "symlink",
    ],
)
def test_origin_absence_never_reclassifies_refused_or_partial_runs(codex_started, mutation):
    # Runs whose binding is gone: test_absence_refuses_a_partial_run_without_its_binding.
    launched, source = codex_started
    path, record = run_record(launched)
    lock = path.with_suffix(".lock")
    original_mode = lock.stat().st_mode & 0o7777
    if mutation == "permission":
        lock.chmod(0)
    elif mutation == "malformed":
        path.write_text("{")
    elif mutation == "foreign":
        record["session_id"] = "foreign"
        path.write_text(json.dumps(record))
    elif mutation == "reserved":
        record["status"] = "RESERVED"
        path.write_text(json.dumps(record))
    elif mutation == "ambiguous":
        duplicate = path.parent / "ambiguous.json"
        duplicate.write_bytes(path.read_bytes())
        duplicate.chmod(0o600)
    else:
        original = path.with_suffix(".retained")
        path.rename(original)
        path.symlink_to(original)
    before = source.read_bytes()
    try:
        result = origin_query(launched, allow_absent=True)
        assert result.returncode != 0
        assert json.loads(result.stdout)["status"] == "failed"
        assert "ABSENT" not in result.stdout
        assert source.read_bytes() == before
    finally:
        if mutation == "permission":
            lock.chmod(original_mode)


def test_origin_absence_rejects_prebinding_and_orphaned_durable_metadata(absent):
    # The public absence query passes every partial-origin check (each proved directly by
    # test_absence_refuses_a_partial_run_without_its_binding) before it reaches the
    # durable-structure scan (proved by the durable-structure tests); a durable orphan proves
    # both are wired into the query.
    directory = absent[1] / "installer/al-run-pins"
    for part in ("harness-runtimes", "a" * 64, "exec-fixture", "legacy-0"):
        directory = directory / part
        directory.mkdir(mode=0o700)
    state = directory / "pin-flow.json"
    state.write_text("{}")
    state.chmod(0o600)
    refused(origin_query(absent, allow_absent=True), "orphaned durable runtime origin exists")


def private_directory(path):
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def registry(tmp_path):
    """The protected run registry with one valid lock and one correctly keyed record."""
    value = {
        "repository_identity": {"root": str(tmp_path / "repo")},
        "platform": "codex",
        "session_id": "pin-flow",
    }
    root = private_directory(tmp_path / "runs")
    (root / (key(value) + ".lock")).write_text("")
    record = root / (key(value) + ".json")
    record.write_text(json.dumps(dict(value, status="ACTIVE")))
    record.chmod(0o600)
    return value, root


PARTIAL = {
    "missing-binding": "partial runtime origin exists without protected binding",
    "initial-inputs": "partial runtime origin exists without protected binding",
    "orphan-initialization": "protected initialization exists without runtime binding",
    "corrupt-orphan-initialization": "protected initialization metadata changed",
}


@pytest.mark.parametrize("mutation", PARTIAL)
def test_absence_refuses_a_partial_run_without_its_binding(tmp_path, monkeypatch, mutation):
    """A run whose protected binding is gone leaves state or initialization that is never ABSENT.

    The public query reaches this scan (test_origin_absence_rejects_prebinding_...); here the
    launcher's storage context names a private registry."""
    from al.installer.runtime_harness_start import _require_no_partial_origin
    from al.installer.validator_origin import digest

    storage = private_directory(tmp_path / "al-run-pins")
    monkeypatch.setitem(sys.modules, "_al_run_pin_context", SimpleNamespace(storage=str(storage)))
    repo = tmp_path / "repo"
    repo.mkdir()
    value = {
        "repository_identity": {"root": str(repo), "git_dir": None, "common_dir": None},
        "platform": "codex",
        "session_id": "pin-flow",
    }
    initializations = private_directory(storage / "initializations")

    def initialization(session):
        raw = json.dumps(dict(value, session_id=session, run_id="fixture")).encode()
        path = initializations / digest(raw)
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    # Another session's initialization is not this session's partial origin.
    initialization("foreign")
    assert _require_no_partial_origin(value) is None
    if mutation == "missing-binding":
        state = repo / ".codex/al-runtime/pin-flow.json"
        state.parent.mkdir(parents=True)
        state.write_text("{}")
    elif mutation == "initial-inputs":
        # Harness start inputs recorded before the protected binding was published.
        private_directory(storage / "successors")
        private_directory(storage / "successors" / ("initial-" + key(value)))
    else:
        path = initialization("pin-flow")
        if mutation == "corrupt-orphan-initialization":
            changed = json.loads(path.read_bytes())
            changed["session_id"] = "foreign"
            path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match=PARTIAL[mutation]):
        _require_no_partial_origin(value)


REGISTRY = {
    "unknown-file": "unrecognized protected origin metadata member",
    "unknown-directory": "unexpected runtime origin metadata directory",
    "miskeyed-record": "ambiguous or corrupt protected runtime origin",
}


@pytest.mark.parametrize("member", REGISTRY)
def test_absence_query_refuses_unknown_registry_members(tmp_path, member):
    value, root = registry(tmp_path)
    assert _require_unambiguous_origin(value, root) is None
    path = root / member
    if member == "unknown-directory":
        private_directory(path)
    elif member == "unknown-file":
        path.write_text("unknown partial metadata")
        path.chmod(0o600)
    else:
        path = path.with_suffix(".json")
        path.write_text(json.dumps(dict(value, session_id="foreign")))
        path.chmod(0o600)
    with pytest.raises(ValueError, match=REGISTRY[member]):
        _require_unambiguous_origin(value, root)


def durable_epoch_fixture(storage):
    directory = storage / "harness-runtimes"
    for part in ("a" * 64, "exec-old-fixture", "epoch-deadbeef"):
        directory.mkdir(mode=0o700, exist_ok=True)
        directory = directory / part
    directory.mkdir(mode=0o700)
    return directory


def test_absence_ignores_large_unrelated_epoch_artifact_payload(tmp_path):
    epoch = durable_epoch_fixture(private_directory(tmp_path / "al-run-pins"))
    artifacts = epoch / "unrelated-old-session" / "artifacts"
    artifacts.mkdir(mode=0o700, parents=True)
    for index in range(10001):
        (artifacts / str(index)).touch()
    root = tmp_path / "al-run-pins/harness-runtimes"
    assert _require_no_orphan_durable_origin(root, "pin-flow") is None


STRUCTURE = {
    "orphan-directory": "orphaned durable runtime origin exists",
    "orphan-state": "orphaned durable runtime origin exists",
    "authority": "unrecognized durable runtime structural member",
    "execution": "unrecognized durable runtime structural member",
    "epoch": "unrecognized durable runtime structural member",
    "symlink": "symlink refused",
    "permissions": "runtime pin storage must be private and owned",
    "file": "unrecognized durable runtime structural member",
}


@pytest.mark.parametrize("mutation", STRUCTURE)
def test_absence_refuses_unknown_durable_structure(tmp_path, mutation):
    storage = private_directory(tmp_path / "al-run-pins")
    root = storage / "harness-runtimes"
    epoch = durable_epoch_fixture(storage)
    assert _require_no_orphan_durable_origin(root, "pin-flow") is None
    execution, authority = epoch.parent, epoch.parent.parent
    original_mode = authority.stat().st_mode & 0o7777
    if mutation == "orphan-directory":
        (epoch / "pin-flow").mkdir(mode=0o700)
    elif mutation == "orphan-state":
        (epoch / "pin-flow.json").write_text("{}")
    elif mutation == "authority":
        authority.rename(authority.with_name("unknown-authority"))
    elif mutation == "execution":
        execution.rename(execution.with_name("-invalid"))
    elif mutation == "epoch":
        epoch.rename(epoch.with_name("unknown-epoch"))
    elif mutation == "symlink":
        retained = storage / "retained-fixture-authority"
        authority.rename(retained)
        authority.symlink_to(retained, target_is_directory=True)
    elif mutation == "permissions":
        authority.chmod(0)
    else:
        (authority / "exec-file").write_text("{}")
    try:
        with pytest.raises(ValueError, match=STRUCTURE[mutation]):
            _require_no_orphan_durable_origin(root, "pin-flow")
    finally:
        if mutation == "permissions":
            authority.chmod(original_mode)
