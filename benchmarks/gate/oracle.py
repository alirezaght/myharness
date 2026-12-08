"""Grading helpers that never trust the arm: frozen snapshots, a locked-down container, mutants.

The oracle grades the commit an arm delivered. It runs code from that commit only inside a
container with no network, a read-only root, no capabilities and bounded resources.
"""

import ast
import io
import json
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

RUNNER = r"""
import json, os, sys
import pytest
failed, passed = set(), set()
class Watch:
    def pytest_runtest_makereport(self, item, call):
        if call.when == 'call' and call.excinfo is not None and call.excinfo.errisinstance(AssertionError):
            failed.add(item.nodeid)
    def pytest_runtest_logreport(self, report):
        if report.when == 'call' and report.passed:
            passed.add(report.nodeid)
sys.path.insert(0, '/work')
out = os.dup(1)
with open('/tmp/log', 'w') as log:
    os.dup2(log.fileno(), 1); os.dup2(log.fileno(), 2)
    code = int(pytest.main(['-q', '-p', 'no:cacheprovider', '-c', '/dev/null', '--rootdir=/tests',
                            '--confcutdir', '/tests', '/tests'], plugins=[Watch()]))
with os.fdopen(out, 'w') as stream:
    print(json.dumps(dict(exit=code, passed=sorted(passed), assertion_failures=sorted(failed))), file=stream)
"""


_failed = None  # while recording(): the container runs that produced no result


@contextmanager
def recording():
    """Collect, as a list of error texts, every container run that produced no result (the
    container could not start, or died before reporting): a grade built on one is no grade."""
    global _failed
    previous, _failed = _failed, []
    try:
        yield _failed
    finally:
        _failed = previous


@contextmanager
def frozen(repo, commit):
    """A read-only copy of exactly the committed tree."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "tree"
        root.mkdir()
        data = subprocess.check_output(["git", "archive", commit], cwd=repo)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(root, filter="data")
        root.chmod(0o755)
        yield root


def _sandbox(work, tests, image):
    name = "gate-" + uuid.uuid4().hex
    return [
        "docker",
        "run",
        "--name",
        name,
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--user",
        "65534:65534",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--cpus",
        "1",
        "--memory",
        "256m",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=32m",
        "--mount",
        f"type=bind,source={work},target=/work,readonly",
        "--mount",
        f"type=bind,source={tests},target=/tests,readonly",
        "--env",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--workdir",
        "/work",
        "--entrypoint",
        "python",
        image,
        "-I",
        "-B",
    ]


def python_in_container(work, script, stdin="", image=None, timeout=300):
    """Run `script` with the snapshot importable; return its stdout."""
    argv = _sandbox(work, work, image) + [
        "-c",
        "import sys; sys.path.insert(0, '/work')\n" + script,
    ]
    proc = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-2000:])
    return proc.stdout


def pytest_in_container(work, tests, image, timeout=300):
    argv = _sandbox(work, tests, image) + ["-c", RUNNER]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        error = f"no result (docker exit {proc.returncode}): {proc.stderr[-2000:]}"
        if _failed is not None:
            _failed.append(error)
        return dict(exit=-1, passed=[], assertion_failures=[], error=error)


def lock_scope_mutants(source, post, mapping, lock):
    """Move the tail of the handler's locked section past the lock, at three boundaries.

    Yields (name, mutated source). Yields nothing when the handler does not have exactly one
    `with <lock>:` section holding every write to `<mapping>`.
    """
    tree = ast.parse(source)
    handlers = [
        f
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        and any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr == "post"
            and d.args
            and isinstance(d.args[0], ast.Constant)
            and d.args[0].value == post
            for d in f.decorator_list
        )
    ]
    if len(handlers) != 1:
        return
    handler = handlers[0]

    def writes(stmt):
        for n in ast.walk(stmt):
            if (
                isinstance(n, ast.Subscript)
                and isinstance(n.ctx, ast.Store)
                and isinstance(n.value, ast.Name)
                and n.value.id == mapping
            ):
                return True
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == mapping
                and n.func.attr == "update"
            ):
                return True
        return False

    sections = [
        n
        for n in handler.body
        if isinstance(n, ast.With)
        and len(n.items) == 1
        and isinstance(n.items[0].context_expr, ast.Name)
        and n.items[0].context_expr.id == lock
        and any(map(writes, n.body))
    ]
    if len(sections) != 1 or any(writes(s) for s in handler.body if s is not sections[0]):
        return
    section = sections[0]
    idx = handler.body.index(section)
    original = list(section.body)
    stores = [i for i, stmt in enumerate(original) if writes(stmt)]
    for name, start in (
        ("after_acquire", 0),
        ("before_writes", stores[0]),
        ("before_last_write", stores[-1]),
    ):
        tail = original[start:]
        section.body = original[:start] or [ast.Pass()]
        handler.body[idx + 1 : idx + 1] = tail
        yield name, ast.unparse(tree)
        del handler.body[idx + 1 : idx + 1 + len(tail)]
    section.body = original


def mutant_kills(tree, tests, source_rel, mutants, image, repeats=3):
    """Run the delivered tests against each mutant `repeats` times. A run kills the mutant when a test
    that passes on the unmutated control fails an assertion. Concurrency tests are probabilistic,
    so a mutant counts as killed only when a majority of runs kill it."""
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "tree"
        shutil.copytree(tree, copy)
        path = copy / source_rel
        original = path.read_text()
        path.write_text(ast.unparse(ast.parse(original)))  # same formatting as the mutants
        control = pytest_in_container(copy, copy / tests, image)
        results = {}
        for name, mutant in mutants:
            path.write_text(mutant)
            runs = []
            for _ in range(repeats):
                run = pytest_in_container(copy, copy / tests, image)
                runs.append(sorted(set(run["assertion_failures"]) & set(control["passed"])))
            kills = sum(bool(r) for r in runs)
            results[name] = dict(
                kills=kills,
                runs=repeats,
                killed=kills * 2 > repeats,
                killed_by=sorted({n for r in runs for n in r}),
            )
        path.write_text(original)
    return dict(
        control_exit=control["exit"], control_passed=len(control["passed"]), mutants=results
    )
