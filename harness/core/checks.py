"""Run the delivered tests on a frozen copy of a captured commit, never in the developer's checkout.

The test command comes from the writer's report (`TEST_COMMAND: ...`), or is detected from the
repository. Ignored top-level folders the tests may need (a virtualenv, node_modules) are linked
into the copy read-only by reference; nothing is installed.
"""

import json
import re
import shlex
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .capture import materialize
from .hosts import agent_env

TAIL = 4000


def reported_command(reply):
    found = re.findall(r"^\s*TEST_COMMAND:\s*(.+?)\s*$", reply or "", re.MULTILINE)
    if not found:
        return None
    command = found[-1].strip().strip("`")
    return command if 0 < len(command) <= 500 else None


def detect_command(repo):
    repo = Path(repo)
    pyproject = repo / "pyproject.toml"
    pytest_config = any((repo / n).exists() for n in ("pytest.ini", "conftest.py", "tox.ini")) or (
        pyproject.exists() and "[tool.pytest" in pyproject.read_text(errors="replace")
    )
    if pytest_config or list(repo.glob("tests/test_*.py")) or list(repo.glob("test_*.py")):
        return "python3 -m pytest -q"
    package = repo / "package.json"
    if package.exists():
        try:
            if (json.loads(package.read_text()).get("scripts") or {}).get("test"):
                return "npm test --silent"
        except ValueError:
            pass
    if (repo / "go.mod").exists():
        return "go test ./..."
    if (repo / "Cargo.toml").exists():
        return "cargo test -q"
    return None


@contextmanager
def frozen_copy(repo, commit):
    """A temporary directory holding exactly `commit`, plus links to ignored top-level folders."""
    repo = Path(repo).resolve()
    with tempfile.TemporaryDirectory(prefix="harness-check-") as temp:
        dest = Path(temp) / "tree"
        dest.mkdir()
        materialize(repo, commit, dest)
        for entry in repo.iterdir():
            if entry.name != ".git" and not (dest / entry.name).exists() and entry.is_dir():
                (dest / entry.name).symlink_to(entry, target_is_directory=True)
        yield dest


def run_tests(command, tree, repo, timeout=900):
    """Run `command` in `tree`. Paths naming the original checkout are pointed at the copy."""
    command = command.replace(str(Path(repo).resolve()), str(tree))
    env = agent_env()
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(tree))
    start = time.time()
    try:
        proc = subprocess.run(
            ["bash", "-c", command],
            cwd=tree,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        code, output = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        code, output = -1, f"timed out after {timeout}s\n" + str(exc.stdout or "")[-TAIL:]
    return dict(
        command=command,
        exit=code,
        passed=code == 0,
        seconds=round(time.time() - start, 1),
        tail=output[-TAIL:],
    )


def quote(path):
    return shlex.quote(str(path))
