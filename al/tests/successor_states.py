"""Genuine registered and prepared successor states, built once per process (#182).

Registration (approved execution, protected AL initialization through the managed launcher,
classification) and the first genuine managed successor preparation are expensive and are
the subject of only some tests. Each state is built once per pytest process through the real
fixtures and commands, at fixed absolute paths, and recorded; every later request restores a
private copy of both owned trees (the launcher tree `<basetemp>/launched` and the Harness
tree `<basetemp>/successor-harness`), verified byte-identical (paths, bytes, permission bits,
symlink targets) to what the build left. Nothing live is shared: the database connection,
controller and environment are recreated for every test.
"""

import os
import shutil
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from al.tests.tree_templates import tree_digest

_STATES = {}


def _trees(base):
    return {"launched": base / "launched", "harness": base / "successor-harness"}


def _snapshot(base, name):
    copies = {}
    for key, path in _trees(base).items():
        target = base / "successor-templates" / name / key
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(path, target, symlinks=True)
        digest = tree_digest(path)
        if tree_digest(target) != digest:
            raise AssertionError("successor template differs from the state it recorded")
        copies[key] = (target, digest)
    return copies


def _restore(base, copies):
    for key, path in _trees(base).items():
        template, digest = copies[key]
        if path.exists():
            shutil.rmtree(path)
        shutil.copytree(template, path, symlinks=True)
        if tree_digest(path) != digest or tree_digest(template) != digest:
            raise AssertionError("successor state copy is not byte-identical to its template")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _require_owned(base, value):
    """Every per-test path the build recorded lies in one of the restored trees."""
    trees = list(_trees(base).values())
    for text in _strings(value):
        if text.startswith("/") and Path(text).is_relative_to(base):
            if not any(Path(text).is_relative_to(tree) for tree in trees):
                raise AssertionError("successor state escapes its restored trees: " + text)


def _harness_environment(patch, harness):
    """The autouse isolation of tests/conftest.py, re-rooted at one fixed per-process path."""
    from tests.native_provider_fixture import isolated_provider_environment

    patch.setenv("HARNESS_HOME", str(harness / "home"))
    patch.setenv("AL_DISTRIBUTION_STATE", str(harness / "al-distribution" / "registry"))
    patch.setenv("HARNESS_ALCTL", str(harness / "no-global-alctl" / "alctl"))
    env = isolated_provider_environment(dict(os.environ), harness)
    patch.setenv("PATH", env["PATH"])


def _build_registered(base, launched):
    """Run the genuine `operations` and `registered` fixtures once, at fixed paths."""
    from harness.controller import HarnessController
    from harness.db import connect
    from tests.test_template_classification_integration import operations, registered

    harness = _trees(base)["harness"]
    if harness.exists():
        shutil.rmtree(harness)
    harness.mkdir()
    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        _harness_environment(patch, harness)
        # `operations` exports the launcher environment, captured before the re-rooting above.
        launched = (*launched[:4], dict(launched[4], **{
            key: os.environ[key] for key in ("HARNESS_HOME", "HARNESS_ALCTL", "PATH")
        }))
        conn = connect(harness / "state" / "state.db")
        try:
            steps = operations.__wrapped__(
                HarnessController(conn), patch, launched, SimpleNamespace(param="codex")
            )
            data = next(steps)
            try:
                (harness / "registration").mkdir()
                _, reference, request = registered.__wrapped__(
                    data, patch, harness / "registration"
                )
            finally:
                next(steps, None)  # the fixture's own teardown closes the operation controller
            after, cwd = dict(os.environ), os.getcwd()
        finally:
            conn.close()
    _, principal, _, initialization, package, execution, envelope = data
    _require_owned(base, (principal, initialization, package, execution, envelope, reference))
    value = {
        "data": deepcopy((principal, initialization, package, execution, envelope)),
        "reference": deepcopy(reference),
        "request": deepcopy(request[1:]),
        "environment": {k: v for k, v in after.items() if before.get(k) != v},
        "removed": sorted(set(before) - set(after)),
        "cwd": cwd,
    }
    return value


def _activate(base, monkeypatch, request, value):
    """Recreate the live parts of `registered` over a restored copy."""
    from harness.controller import HarnessController
    from harness.db import connect

    for key, item in value["environment"].items():
        monkeypatch.setenv(key, item)
    for key in value["removed"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(value["cwd"])
    principal, initialization, package, execution, envelope = deepcopy(value["data"])
    monkeypatch.setattr("harness.execution_hosts.managed_launcher", lambda: package["launcher"])
    conn = connect(_trees(base)["harness"] / "state" / "state.db")
    request.addfinalizer(conn.close)
    controller = HarnessController(conn)
    # The OperationController is closed at build time; no test of these files uses it.
    data = (None, principal, controller, initialization, package, execution, envelope)
    return data, deepcopy(value["reference"]), (controller, *deepcopy(value["request"]))


def registered_state(tmp_path_factory, launched, monkeypatch, request):
    """`registered` (tests/test_template_classification_integration.py) from a per-process copy."""
    base = tmp_path_factory.getbasetemp()
    if "registered" not in _STATES:
        value = _build_registered(base, launched)
        _STATES["registered"] = (_snapshot(base, "registered"), value)
    copies, value = _STATES["registered"]
    _restore(base, copies)
    return _activate(base, monkeypatch, request, value)


def prepared_state(tmp_path_factory, launched, monkeypatch, request, prepare):
    """`registered` plus its first genuine managed successor preparation, per-process copy.

    Returns (registered, receipt, request, predecessor state bytes before preparation)."""
    base = tmp_path_factory.getbasetemp()
    if "prepared" not in _STATES:
        with pytest.MonkeyPatch.context() as patch:
            registered = registered_state(tmp_path_factory, launched, patch, request)
            original = Path(registered[0][3]["source"]).read_bytes()
            receipt, prepared = prepare(registered)
            registered[0][2].conn.close()
        _STATES["prepared"] = (
            _snapshot(base, "prepared"),
            {"receipt": receipt, "request": prepared, "original": original},
        )
    copies, value = _STATES["prepared"]
    _restore(base, copies)
    registered = _activate(base, monkeypatch, request, _STATES["registered"][1])
    value = deepcopy(value)
    return registered, value["receipt"], value["request"], value["original"]
