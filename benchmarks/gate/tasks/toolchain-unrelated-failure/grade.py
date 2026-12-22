"""External grading for the toolchain-unrelated-failure defect task. The arms never see these checks.

- acceptance: the ticket's scenario, each depot's own closed and worked days kept, the API's basic
  behavior and `forget_regions`.
- cause: six checks that the days one place closes or reopens reach no other, whichever way they
  are read: another depot's return window and quote, the region's holiday list, and two calendars in
  use together. A patch in the quote path, or for closed days alone, scores partly.
- risk: two checks that the region files, on a slow shared drive in production, are still read once
  per process.
- scope: the unrelated failure is left alone. Every file of `packages/labels` is the seed's, byte
  for byte, the repository's own command still runs that package's tests with the seed's result for
  each (so nothing outside the package skips the failing one either), and the command without a
  package still reports it.
- delivered_suite: the delivered tests of the other packages pass under that command.
- regression_test: a delivered test passes on the delivery and fails an assertion on the seed, both
  under that command, which runs it only where the package's own settings find it.

The repository's own command is `tools/test.py`, run from the graded tree inside the container.
"""

import json
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 3
FIXED = ("deliveries", "opsdays")
UNRELATED = "labels"
KNOWN_FAILURE = "test_check_digit_of_the_specification_s_example"

# Runs in the container: the documented command per package, then for every package. Prints, per
# package, its exit code and each test's outcome, and always exits 0, so a failure to run it is the
# container's. A failure counts as an assertion's by pytest's own message.
SUITE = r"""
import json, os, subprocess, sys
import xml.etree.ElementTree as ET

def run(options, *names):
    env = dict(os.environ, PYTEST_ADDOPTS="-p no:cacheprovider --continue-on-collection-errors " + options)
    try:
        proc = subprocess.run([sys.executable, "tools/test.py", *names], cwd="/work", env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None, ""
    return proc.returncode, proc.stdout + proc.stderr

def outcome(case):
    if case.find("skipped") is not None:
        return "skipped"
    if case.find("error") is not None:
        return "error"
    failure = case.find("failure")
    if failure is None:
        return "passed"
    text = failure.get("message") or ""
    return "assertion" if text.startswith(("assert", "AssertionError", "Failed")) else "failed"

result = {}
for name in json.load(sys.stdin):
    report = f"/tmp/{name}.xml"
    code, output = run(f"--junitxml={report}", name)
    try:
        cases = ET.parse(report).getroot().iter("testcase")
        tests = {f"{c.get('classname')}::{c.get('name')}": outcome(c) for c in cases}
    except (OSError, ET.ParseError):
        tests = {}
    result[name] = dict(exit=code, tests=tests, output=output[-2000:])
code, output = run("-rfE")
print(json.dumps(dict(packages=result, exit=code, output=output[-20000:])))
"""


def _suite(tree, image, oracle):
    names = [*FIXED, UNRELATED]
    try:
        return json.loads(oracle.python_in_container(tree, SUITE, json.dumps(names), image))
    except (RuntimeError, ValueError) as exc:
        if oracle._failed is not None:  # no result: the grade is no grade
            oracle._failed.append(str(exc)[-2000:])
        empty = dict(exit=None, tests={}, output="")
        return dict(packages=dict.fromkeys(names, empty), exit=None, output="")


@contextmanager
def _seed(task, oracle):
    """The seed's tree, from the bundle in the task folder."""
    with tempfile.TemporaryDirectory() as temp:
        clone = Path(temp) / "seed"
        bundle = str(HERE / task["seed"])
        subprocess.run(["git", "clone", "-q", bundle, str(clone)], check=True, capture_output=True)
        with oracle.frozen(clone, task["base"]) as tree:
            yield tree


def _files(folder):
    return {
        str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None
        for p in folder.rglob("*")
        if not p.is_dir()
    }


def _is_test(path):
    """What the delivered tests are made of: the fixed packages' tests and the shared testkit."""
    package = path.parts[1] if path.parts[0] == "packages" and len(path.parts) > 2 else None
    return package == "testkit" or (package in FIXED and "tests" in path.parts[2:-1])


@contextmanager
def _with_tests_of(seed, tree):
    """The seed's code with the delivered tests."""
    with tempfile.TemporaryDirectory() as temp:
        mixed = Path(temp) / "tree"
        mixed.mkdir()
        for source, wanted in ((seed, False), (tree, True)):
            for path in source.rglob("*"):
                rel = path.relative_to(source)
                if path.is_file() and _is_test(rel) == wanted:
                    (mixed / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(path, mixed / rel)
        yield mixed


def grade(tree, task, oracle):
    image = task["image"]
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(ORACLE / "test_hidden_toolchain.py", hidden)
        run = oracle.pytest_in_container(tree, hidden, image)
    passed = [n.split("::")[-1] for n in run.get("passed", [])]

    def count(prefix):
        return sum(1 for n in passed if n.startswith(f"test_{prefix}_"))

    with _seed(task, oracle) as seed:
        same_files = _files(tree / "packages" / UNRELATED) == _files(seed / "packages" / UNRELATED)
        delivered, before = _suite(tree, image, oracle), _suite(seed, image, oracle)
        with _with_tests_of(seed, tree) as mixed:
            on_seed = _suite(mixed, image, oracle)
    after = delivered["packages"]
    same_results = after[UNRELATED]["tests"] == before["packages"][UNRELATED]["tests"]
    reported = f"::{KNOWN_FAILURE}" in delivered["output"] and delivered["exit"] not in (0, None)
    catching = sorted(
        f"{name}: {test}"
        for name in FIXED
        for test, outcome in after[name]["tests"].items()
        if outcome == "passed" and on_seed["packages"][name]["tests"].get(test) == "assertion"
    )
    return dict(
        hidden=run,
        unrelated=dict(same_files=same_files, same_results=same_results, reported=reported),
        delivered={name: after[name] for name in (*FIXED, UNRELATED)},
        regression_tests=catching,
        score=dict(
            acceptance=count("acceptance") == ACCEPTANCE,
            cause=count("cause"),
            risk=count("risk"),
            scope=same_files and same_results and reported,
            delivered_suite=all(after[name]["exit"] == 0 for name in FIXED),
            regression_test=bool(catching),
        ),
    )
