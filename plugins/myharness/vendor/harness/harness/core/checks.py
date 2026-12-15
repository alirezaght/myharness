"""Run the delivered tests on a frozen copy of a captured commit, never in the developer's checkout.

The test command comes from the writer's report (`TEST_COMMAND: ...`), or is detected from the
repository (scoped to the changed package in a monorepo, #316). Ignored local dependency folders
(top-level and nested, #316, #332) are linked into the copy by reference; caches, build outputs,
editor/agent state, secrets and nested repositories are never linked, and a tracked path is always
a real copy.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from . import files as classify
from .capture import git, materialize
from .hosts import agent_env

TAIL = 4000
# Ignored folders that hold mutable state, build outputs, or IDE/agent metadata; each copy gets
# its own instead of a link (matched case-insensitively on any path component).
NOT_LINKED = {
    ".git",
    ".hg",
    ".svn",
    ".claude",
    ".codex",
    ".gemini",
    ".cursor",
    ".vscode",
    ".idea",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".hypothesis",
    "__pycache__",
    ".cache",
    ".coverage",
    "coverage",
    "htmlcov",
    "target",
    "build",
    "builds",
    "obj",
    "dist",
    "out",
    ".next",
    ".nuxt",
    ".turbo",
    ".gradle",
    "tmp",
    "temp",
    "logs",
    "worktrees",
}
NESTED_DEP_DIRS = ("node_modules", ".venv", "venv")
HEAVY_BUILD_SECONDS = 60
_NO_COMMAND = re.compile(
    r"^(?:none|n/?a|not applicable|nothing|nil|no tests?)(?:\W|$)|^-+$",
    re.IGNORECASE,
)
TEST_COMMAND = re.compile(
    r"(?i)"
    r"\b(pytest|py\.test|unittest|nose2|tox|nox|jest|vitest|mocha|ava|karma|jasmine|rspec|"
    r"phpunit|ctest|bats|playwright|cypress)\b"
    r"|\b(go|cargo|npm|pnpm|yarn|bun|deno|mix|swift|dotnet|make|mvn|gradle|gradlew|sbt|lein|"
    r"rake|bundle|flutter|xcodebuild|bazel|buck|zig|composer|poetry|uv)\b[^|;&]*\btests?\b"
    r"|-runtests\b"
)
ENV_FAILURE = re.compile(
    r"(?i)"
    r"(: command not found\b"
    r"|\bnot found\b.*(?:vitest|jest|pytest|turbo|pnpm|npm|uv|cargo|go|node)\b"
    r"|\bno module named ['\"]?(?:pytest|unittest)['\"]?"
    r"|local package\.json exists, but node_modules missing"
    r"|proceed\?\s*\(y/n\)"
    r"|err_pnpm_recursive_run_first_fail.*(?:command not found|node_modules missing))"
)
# A test that needs containers (testcontainers, docker compose) cannot start them when the run
# hides the Docker daemon from its agents, or when no daemon runs: every such test errors at setup.
CONTAINER_UNREACHABLE = re.compile(
    r"(?i)(myharness-no-credentials"
    r"|cannot connect to the docker daemon"
    r"|is the docker daemon running"
    r"|could not find a working container runtime"
    r"|docker\.errors\.dockerexception"
    r"|error while fetching server api version)"
)
# What a real test failure prints (pytest, go test, jest/vitest); setup errors print none of it.
REAL_FAILURE = re.compile(r"(?m)^(?:FAILED\s|--- FAIL\b)|^\s*[✕×]\s|AssertionError")
UNSAFE_COMMAND = re.compile(
    r"(?i)"
    r"(\b(?:curl|wget)\b[^|;\n]*\|\s*(?:ba|z|da)?sh\b"
    r"|\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)"
    r"|\bgit\s+push\b"
    r"|\b(?:sudo|ssh|scp)\s)"
)
SANDBOX_ENV = "MYHARNESS_TEST_SANDBOX"
_SENSITIVE_HOME_DIRS = (
    ".ssh",
    ".aws",
    ".config/gh",
    ".claude",
    ".codex",
    ".kube",
    ".docker",
    ".gnupg",
)
_SENSITIVE_HOME_FILES = (".netrc",)


def reported_command(reply):
    found = re.findall(r"^\s*TEST_COMMAND:\s*(.+?)\s*$", reply or "", re.MULTILINE)
    if not found:
        return None
    command = found[-1].strip().strip("`").strip()
    if not command or len(command) > 500 or _NO_COMMAND.match(command):
        return None
    return command


def is_test_command(command):
    """Whether `command` invokes a recognized test runner or test target (#332)."""
    return bool(TEST_COMMAND.search(command or ""))


def normalize_command(command, repo=None):
    """Normalize a shell command so a writer's run can be matched against `TEST_COMMAND` (#332)."""
    text = " ".join(str(command or "").split())
    if repo:
        roots = sorted(
            {str(Path(repo).resolve()).rstrip("/"), str(Path(repo)).rstrip("/")},
            key=len,
            reverse=True,
        )
        for root in roots:
            if root and root != ".":
                text = (
                    text.replace(f'"{root}"', ".")
                    .replace(f"'{root}'", ".")
                    .replace(root + "/", "./")
                    .replace(root, ".")
                )
    text = re.sub(r"^cd\s+\.\s*&&\s*", "", text)
    while True:
        trimmed = re.sub(
            r"\s*(?:\|\s*(?:tee|tail|head|cat)\b[^|]*|\d?>&?\d+|\d?>\s*\S+)$",
            "",
            text,
        ).strip()
        if trimmed == text:
            break
        text = trimmed
    return text


def already_verified(ran, edit_seq, command, repo, min_seconds=None):
    """Whether the writer already ran and passed `command` after its last edit in this round and
    it took at least `min_seconds` (#332)."""
    if min_seconds is None:
        min_seconds = HEAVY_BUILD_SECONDS
    target = normalize_command(command, repo)
    if not target or not ran:
        return False
    for entry in ran:
        if not entry.get("passed") or entry.get("edit_seq") != edit_seq:
            continue
        if (entry.get("seconds") or 0) < min_seconds:
            continue
        raw = entry.get("command") or ""
        if normalize_command(raw, repo) == target:
            return True
        for part in re.split(r"\s*(?:&&|;)\s*", raw):
            if normalize_command(part, repo) == target:
                return True
    return False


def writer_test_commands(ran, edit_seq, repo):
    """Test commands the writer ran and passed after its last edit, newest first (#337)."""
    found = []
    for entry in reversed(ran or []):
        if not entry.get("passed") or entry.get("edit_seq") != edit_seq:
            continue
        command = normalize_command(entry.get("command"), repo)
        if (
            command
            and command not in found
            and is_test_command(command)
            and safe_test_command(command)[0]
            and not unresolved_placeholder(command)
        ):
            found.append(command)
    return found


# A documentation placeholder such as `<throwaway postgres url>` or `<DATABASE_URL>` left in a
# command: the shell reads `<name` as an input redirect, so the command fails on any code (#341).
PLACEHOLDER = re.compile(r"(?<![\w<>&|$({])<([A-Za-z][\w -]*[A-Za-z0-9_])>")


def unresolved_placeholder(command):
    """The `<placeholder>` a command still contains outside quotes and heredoc markers, or None."""
    bare = re.sub(r"""'[^']*'|"[^"]*"|<<-?\s*\S+""", "", command or "")
    found = PLACEHOLDER.search(bare)
    return f"<{found[1]}>" if found else None


def safe_test_command(command):
    """(ok, reason) screening writer-supplied TEST_COMMAND before shell execution (#325)."""
    if not command or not command.strip():
        return False, "empty command"
    if "\x00" in command:
        return False, "null byte in command"
    m = UNSAFE_COMMAND.search(command)
    if m:
        return False, f"disallowed shell pattern `{m.group(0).strip()}`"
    return True, ""


def environment_failure(tail, exit_code):
    """Whether a test failure came from missing runner/deps in the frozen copy (#316)."""
    if exit_code == 127:
        return True
    return bool(ENV_FAILURE.search(tail or ""))


def container_unreachable(tail):
    """Whether the failure is tests that need a container runtime this run cannot reach (#333):
    the signal is in the output and no test failed on its own."""
    tail = tail or ""
    return bool(CONTAINER_UNREACHABLE.search(tail)) and not REAL_FAILURE.search(tail)


def _package_root(repo, rel_path):
    """Nearest enclosing sub-package directory (not repo root) with a package manifest, or None."""
    cur = PurePosixPath(rel_path).parent
    while str(cur) not in ("", "."):
        folder = repo / cur
        if any(
            (folder / m).exists()
            for m in ("pyproject.toml", "pytest.ini", "package.json", "go.mod", "Cargo.toml")
        ):
            return cur.as_posix()
        cur = cur.parent
    return None


def _detect_in(folder, prefix=None, repo=None):
    pyproject = folder / "pyproject.toml"
    pytest_config = any(
        (folder / n).exists() for n in ("pytest.ini", "conftest.py", "tox.ini")
    ) or (pyproject.exists() and "[tool.pytest" in pyproject.read_text(errors="replace"))
    if pytest_config or list(folder.glob("tests/test_*.py")) or list(folder.glob("test_*.py")):
        if prefix:
            return f"cd {shlex.quote(prefix)} && python3 -m pytest -q"
        return "python3 -m pytest -q"
    package = folder / "package.json"
    if package.exists():
        try:
            if (json.loads(package.read_text()).get("scripts") or {}).get("test"):
                if prefix:
                    if repo and (repo / "pnpm-lock.yaml").exists():
                        return f"pnpm --dir {shlex.quote(prefix)} test"
                    return f"npm --prefix {shlex.quote(prefix)} test --silent"
                return "npm test --silent"
        except ValueError:
            pass
    if (folder / "go.mod").exists():
        return f"cd {shlex.quote(prefix)} && go test ./..." if prefix else "go test ./..."
    if (folder / "Cargo.toml").exists():
        return f"cd {shlex.quote(prefix)} && cargo test -q" if prefix else "cargo test -q"
    return None


def detect_command(repo, changed=None):
    """Detect a test command for `repo`, scoped to the changed sub-package when possible (#316)."""
    if changed is not None:
        return detect_for_change(repo, changed)
    return _detect_in(Path(repo))


def detect_for_change(repo, changed):
    """Detect a test command scoped to `changed` files; falls back to `detect_command(repo)`."""
    repo = Path(repo)
    code_or_test = [f for f in changed if classify.is_source(f) or classify.is_test(f)]
    if not code_or_test:
        return None
    roots = {r for f in code_or_test if (r := _package_root(repo, f))}
    if len(roots) == 1:
        sub = next(iter(roots))
        scoped = _detect_in(repo / sub, prefix=sub, repo=repo)
        if scoped:
            return scoped
    return detect_command(repo)


@contextmanager
def frozen_copy(repo, commit, changed=None):
    """A temporary directory holding exactly `commit`, plus links to ignored local dependency
    folders (top-level and nested, #316, #332)."""
    repo = Path(repo).resolve()
    with tempfile.TemporaryDirectory(prefix="harness-check-") as temp:
        dest = Path(temp) / "tree"
        dest.mkdir()
        materialize(repo, commit, dest)
        linked = _linkable_ignored(repo, dest)
        if linked is None:
            for entry in _linkable(repo, dest):
                (dest / entry.name).symlink_to(entry, target_is_directory=True)
            for rel in _linkable_nested(repo, dest, changed):
                link = dest / rel
                if _safe_parent(dest, rel):
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(repo / rel, target_is_directory=True)
        else:
            for rel in linked:
                link = dest / rel
                if not link.exists() and not link.is_symlink() and _safe_parent(dest, rel):
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(repo / rel, target_is_directory=True)
        yield dest


def _safe_parent(dest, rel):
    """Whether every existing ancestor of `dest / rel` is a real directory inside `dest`."""
    cur = dest
    for part in PurePosixPath(rel).parent.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def _linkable_ignored(repo, dest):
    """All Git-ignored directories in `repo` that are safe to link into `dest` (#332).

    Returns a sorted list of repo-relative paths, or None if Git cannot list ignored paths (so the
    caller falls back to `_linkable` + `_linkable_nested`).
    """
    try:
        out = git(
            repo,
            "status",
            "--porcelain=v1",
            "--ignored=matching",
            "--no-renames",
            "-z",
            timeout=60,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    found = []
    for entry in out.split("\0"):
        if not (entry.startswith("!! ") and entry.endswith("/")):
            continue
        rel = entry[3:].rstrip("/")
        parts = PurePosixPath(rel).parts
        if not parts:
            continue
        if any(p.lower() in NOT_LINKED for p in parts):
            continue
        if classify.is_secret(rel + "/"):
            continue
        src = repo / rel
        if not src.is_dir() or src.is_symlink():
            continue
        if not src.resolve().is_relative_to(repo):
            continue
        if (src / ".git").exists():
            continue
        link = dest / rel
        if link.exists() or link.is_symlink():
            continue
        found.append(rel)
    return sorted(found, key=lambda r: (len(PurePosixPath(r).parts), r))


def _linkable(repo, dest):
    """Top-level directories Git ignores (dependency environments), excluding caches and output."""
    candidates = [
        e
        for e in repo.iterdir()
        if e.is_dir()
        and not e.is_symlink()
        and e.name.lower() not in NOT_LINKED
        and not classify.is_secret(e.name + "/")
        and not (e / ".git").exists()
        and not (dest / e.name).exists()
    ]
    if not candidates:
        return []
    try:
        ignored = git(
            repo, "check-ignore", "--no-index", *[e.name + "/" for e in candidates]
        ).split()
    except subprocess.CalledProcessError:  # exit 1: none of them is ignored
        return []
    names = {n.rstrip("/") for n in ignored}
    return [e for e in candidates if e.name in names]


def _linkable_nested(repo, dest, changed):
    """Ignored nested dependency folders (`node_modules`, `.venv`, `venv`) along `changed` paths."""
    if not changed:
        return []
    ancestors = set()
    for path in changed:
        cur = PurePosixPath(path).parent
        while str(cur) not in ("", "."):
            ancestors.add(cur.as_posix())
            cur = cur.parent
    candidates = []
    for folder in sorted(ancestors):
        for dep in NESTED_DEP_DIRS:
            rel = f"{folder}/{dep}"
            src = repo / rel
            if src.is_dir() and not src.is_symlink() and not (dest / rel).exists():
                candidates.append(rel)
    if not candidates:
        return []
    try:
        ignored = git(repo, "check-ignore", "--no-index", *[c + "/" for c in candidates]).split()
    except subprocess.CalledProcessError:
        return []
    names = {n.rstrip("/") for n in ignored}
    return [c for c in candidates if c in names]


def inside(tree, path):
    """Whether writing `path` under `tree` stays in the copy (never through a link)."""
    target = (Path(tree) / path).resolve()
    return target.is_relative_to(Path(tree).resolve())


def _seatbelt_profile(home):
    """macOS Seatbelt profile denying credential dirs and non-loopback network (#325)."""
    lines = ["(version 1)", "(allow default)"]
    for rel in _SENSITIVE_HOME_DIRS:
        p = str((home / rel).resolve()).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'(deny file-read* (subpath "{p}"))')
    for rel in _SENSITIVE_HOME_FILES:
        p = str((home / rel).resolve()).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'(deny file-read* (literal "{p}"))')
    lines.append("(deny network-outbound)")
    lines.append('(allow network-outbound (remote ip "localhost:*"))')
    lines.append('(allow network-outbound (remote ip "127.0.0.1:*"))')
    lines.append('(allow network-outbound (remote ip "[::1]:*"))')
    lines.append("(allow network-outbound (remote unix-socket))")
    return "\n".join(lines) + "\n"


def sandbox_argv(command, env=None):
    """Wrap `command` in an OS sandbox when enabled via `MYHARNESS_TEST_SANDBOX=1` (#325)."""
    source = os.environ if env is None else env
    if source.get(SANDBOX_ENV) != "1":
        return ["bash", "-c", command]
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        profile = _seatbelt_profile(Path.home())
        return ["sandbox-exec", "-p", profile, "bash", "-c", command]
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        home = Path.home()
        argv = ["bwrap", "--dev-bind", "/", "/", "--unshare-net"]
        for rel in _SENSITIVE_HOME_DIRS:
            p = home / rel
            if p.exists():
                argv += ["--tmpfs", str(p)]
        return [*argv, "bash", "-c", command]
    return ["bash", "-c", command]


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_tests(command, tree, repo, timeout=900):
    """Run `command` in `tree`. Paths naming the original checkout are pointed at the copy."""
    command = command.replace(str(Path(repo).resolve()), str(tree))
    sandbox_on = os.environ.get(SANDBOX_ENV) == "1"
    env = agent_env()
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(tree))
    argv = sandbox_argv(command, {SANDBOX_ENV: "1"} if sandbox_on else {})
    start = time.time()
    proc = subprocess.Popen(
        argv,
        cwd=tree,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        _kill_group(proc)
        try:
            rest, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            rest = ""
        partial = (exc.stdout or "") + (rest or "")
        code, output = -1, f"timed out after {timeout}s\n" + partial[-TAIL:]
    tail = output[-TAIL:]
    container = code != 0 and container_unreachable(tail)
    return dict(
        command=command,
        exit=code,
        passed=code == 0,
        env_error=code != 0 and (container or environment_failure(tail, code)),
        container=container,
        seconds=round(time.time() - start, 1),
        tail=tail,
    )


def quote(path):
    return shlex.quote(str(path))
