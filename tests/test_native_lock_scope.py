"""Contract-bound mutation checks for persisted writes after leaving a lock."""

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def modules(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    return importlib.import_module("native_lock_scope"), importlib.import_module("native_events")


SPEC = {
    "sources": ["service.py"],
    "lock_scope": {"source": "service.py", "post": "/transfer", "mapping": "items", "lock": "lock"},
    "delivered_pytest": "tests",
}
SOURCE = """
@app.post("/transfer")
def change():
    with lock:
        observed.append(lock.held)
        items[1] = 4
        items[2] = 8
"""


def test_mutations_preserve_operations_and_move_the_requested_boundary(modules):
    gate, _ = modules

    class Lock:
        held = False

        def __enter__(self):
            self.held = True

        def __exit__(self, *_):
            self.held = False

    lock = Lock()
    observed = []

    class Items(dict):
        def __setitem__(self, key, value):
            observed.append(lock.held)
            super().__setitem__(key, value)

    class App:
        def post(self, _):
            return lambda f: f

    scope = dict(lock=lock, observed=observed, items=Items(), app=App())
    traces = {}
    for name, mutant in [("control", SOURCE), *gate.variants(SOURCE, SPEC["lock_scope"])]:
        observed.clear()
        exec(mutant, scope)
        scope["change"]()
        assert scope["items"] == {1: 4, 2: 8}
        traces[name] = observed.copy()
    assert traces == {
        "control": [True, True, True],
        "after_acquire": [False, False, False],
        "before_writes": [True, False, False],
        "before_last_write": [True, True, False],
    }


def test_only_assertions_from_a_passing_control_count(modules, tmp_path, monkeypatch):
    gate, _ = modules
    runner = importlib.import_module("native_pytest_gate")
    (tmp_path / "service.py").write_text(SOURCE)
    (tmp_path / "tests").mkdir()
    passing = {"verdict": "PASS", "passed_checks": ["test_scope"]}
    failures = {"exit": 1, "assertion_failures": ["test_scope", "other"]}

    def run(copy, tests, policy, image, *, witness=False):
        if witness:
            return failures
        assert set(policy["important_requirements"]["lock scope"]) == set(
            failures["assertion_failures"]
        )
        return passing

    monkeypatch.setattr(runner, "_run_container", run)
    result = gate.check(tmp_path, "revision", SPEC, "image", None, 2)
    assert gate.passed(result, "revision", SPEC)
    assert not gate.passed(result, "different-revision", SPEC)
    assert all(v["assertions"] == ["test_scope"] for v in result["variants"].values())
    failures["assertion_failures"] = ["other"]
    assert not gate.passed(
        gate.check(tmp_path, "revision", SPEC, "image", None, 2), "revision", SPEC
    )
    passing["verdict"] = "FAIL"
    assert not gate.passed(
        gate.check(tmp_path, "revision", SPEC, "image", None, 2), "revision", SPEC
    )


def test_review_numeric_token_description_is_lossless(modules):
    _, events = modules
    raw = '{"a":' + "9" * 5000 + ',"b":' + "8" * 4999 + "}"
    spec = {"case": [{"raw_json": raw, "status": 404}]}
    step = events.review_scenarios(spec)["case"][0]
    assert step["status"] == 404
    assert len(str(step)) < 200
    assert (
        "".join(
            c if isinstance(c, str) else c["digit"] * c["count"]
            for c in step["raw_json"]["concatenate"]
        )
        == raw
    )
    assert spec["case"][0]["raw_json"] == raw


def test_review_preserves_deep_wire_input_without_materializing_the_nested_json(modules):
    _, events = modules
    raw = '{"quantity":' + '[' * 10000 + '9' * 6000 + ']' * 10000 + '}'
    step = dict(raw_json=raw, path="/transfers", status=400, json_error_field="error")
    packed = events.review_scenarios({"deep": [step]})["deep"][0]
    assert len(str(packed)) < 300
    assert packed["json_error_field"] == "error"
    chunks = packed["raw_json"]["concatenate"]
    assert "".join(c if isinstance(c, str) else c.get("literal", c.get("digit")) * c["count"]
                   for c in chunks) == raw
    assert step["raw_json"] == raw
