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
from .capture import LOCAL_GIT_ENV, git, materialize
from .hosts import DOCKER_OPT_IN, agent_env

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
    r"(?i)^(?:"
    r"(?:\S+\s+-m\s+|node\s+(?:\S*/)?|bundle\s+exec\s+)?"
    r"(?:pytest|py\.test|unittest|nose2|tox|nox|jest|vitest|mocha|ava|karma|jasmine|rspec|"
    r"phpunit|ctest|bats|playwright|cypress)(?=\s|$)"
    r"|(?:go|cargo|npm|pnpm|yarn|bun|deno|mix|swift|dotnet|make|mvn|gradle|gradlew|sbt|lein|"
    r"rake|bundle|flutter|xcodebuild|bazel|buck|zig|composer|poetry|uv)\s+.*"
    r"(?<![\w/.-])tests?(?=[:\s]|$)"
    r"|Unity(?:\.exe)?\s+.*(?<!\S)-runtests(?=\s|$)"
    r")"
)
SHELL_PART = re.compile(
    r"""((?:[^'"\\;&|()`#\n]|'[^']*'|"(?:\\.|[^"\\])*"|\\[^\n]|(?<=>)&|&(?=>)|(?<=>)\|)+)"""
)
GROUP_OPEN = re.compile(r"[ \t]*\(")
GROUP_DEPTH = 8  # deeper than a command is written by hand; it bounds the recursion
GROUP_TEXT = re.compile(r"""(?:[^'"\\()]|'[^']*'|"(?:\\.|[^"\\])*"|\\[^\n])*""")
OPERATOR = re.compile(r"[ \t]*\n*((?:&(?!>)|\|)+)\n*")
COMMAND_END = re.compile(r"[ \t]*\Z")
PIPEFAIL = re.compile(r"^set[ \t]+-o[ \t]+pipefail[ \t]*(?:&&|[;\n])\s*")
# `shopt -o` changes the options `set -o` does; `coproc` runs its command in the background.
SHELL_CONTROL = re.compile(
    r"^(?:(?:builtin|command)\s+)?"
    r"(?:!|[{}]|if|then|else|elif|fi|for|while|until|case|do|done|function|"
    r"set|shopt(?=(?:\s+-\w+)*?\s+-\w*o)|coproc|exit|return|eval|exec|trap)(?=\s|$)"
)
SHELL_SETUP = re.compile(r"^(?:cd|export|source|\.|true|:)(?=\s|$)")
INFORMATIONAL_FLAGS = {"-h", "--help", "--version"}
# Flags that make a build or check tool print or list what it would do, running none of it. Only
# `checks_nothing` reads them: how a first report is classified does not depend on them.
NO_EXECUTE_FLAGS = frozenset(
    "--dry-run --just-print --recon --listTests --showConfig --print-config --show-only".split()
)
# The short spelling means this for these tools only. It may follow, in one argument, other flags
# of the tool that take no value (`make -kn`). A lone `-v` is left out on purpose: it is verbose
# for some tools and the version for others, so `gcc -v` still counts as a check.
NO_EXECUTE_SHORT = {
    "make": re.compile(r"-[bBdeikLmpqrRsStw]*n"),
    "ninja": re.compile(r"-v*n"),
    "ctest": re.compile(r"-N$"),
}
UV_RUN_VALUE_OPTIONS = frozenset(
    """
    --extra --no-extra --group --no-group --only-group --env-file -w --with
    --with-editable --with-requirements --package --python-platform -p --python
    --index --default-index -i --index-url --extra-index-url -f --find-links
    --index-strategy --keyring-provider -P --upgrade-package --resolution --prerelease
    --fork-strategy --exclude-newer --exclude-newer-package --no-sources-package
    --reinstall-package --link-mode -C --config-setting --config-settings-package
    --no-build-isolation-package --no-build-package --no-binary-package --cache-dir
    --refresh-package --color --allow-insecure-host --directory --project --config-file
    """.split()
)
UV_RUN_FLAGS = frozenset(
    """
    --all-extras --no-dev --no-default-groups --all-groups -m --module --only-dev
    --no-editable --exact --no-env-file --isolated --active --no-sync --locked --frozen
    -s --script --gui-script --all-packages --no-project --no-index -U --upgrade
    --no-sources --reinstall --compile-bytecode --no-build-isolation --no-build
    --no-binary -n --no-cache --refresh --managed-python --no-managed-python
    --no-python-downloads --quiet --verbose --native-tls --system-certs --offline
    --no-progress --no-config
    """.split()
)
# Commands that only read state or print: a zero exit says nothing about the change.
INSPECTION = (
    r"git\s+(?:diff|status)\b|command\s+-[vV](?=\s|$)"
    r"|(?:echo|printf|grep|cat|tee|tail|head|ls|which|type|test)(?=\s|$)"
)
INSPECTION_COMMAND = re.compile(r"(?i)^(?:" + INSPECTION + r")")
# Match the tool and its action. Unknown scripts can be custom test runners.
VERIFICATION_COMMAND = re.compile(
    r"(?ix)^"
    r"(?:"
    r"(?:compileall|py_compile|ruff|mypy|pyright|pylint|flake8|black)\b"
    r"|build(?=\s|$)"
    r"|(?:(?:python(?:\d+(?:\.\d+)?)?|bash|sh)\s+(?:\S*/)?)?"
    r"build(?![-\w]*[-_]tests?(?:[-_.]|\s|$))(?:[-_][\w-]+)?\.(?:py|sh)\b"
    r"|(?:bash|sh|zsh)\s+-n\b|(?:node|ruby)\s+(?:-c|--check)\b"
    r"|(?:cmake|ninja)\b(?!.*\b(?:tests?|check)\b)"
    r"|(?:tsc|eslint|prettier|gcc|g\+\+|clang\+\+|clang|javac|msbuild)(?=\s|$)"
    r"|(?:go|cargo|deno|bun|dotnet|swift|flutter|bazel|buck)\s+"
    r"(?:build|check|vet|fmt|clippy|analyze|format)\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:--\S+\s+\S+\s+)*(?:run(?:-script)?\s+)?"
    r"(?:build|compile|lint|typecheck|format)(?=[:\s]|$)"
    r"|(?:make|mvn|gradlew?)\s+(?!.*\btests?\b)(?:-\S+\s+)*"
    r"(?:build|compile\w*|lint\w*|assemble\w*|bundle\w*|checkstyle\w*)(?=[:\s]|$)"
    r"|Unity(?:\.exe)?\b(?!.*-runTests\b).*(?:-buildTarget|-executeMethod)\b"
    r"|cargo\s+test\b.*--no-run\b|go\s+test\b.*\s-c(?:\s|$)"
    r"|ctest\b.*\s(?:-N|--show-only)(?:[\s=]|$)|(?:jest|vitest)\b.*\s--listTests\b"
    r"|" + INSPECTION + r")"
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
# A line reporting one failed or errored test, in the shapes the common runners print: a status
# then a name (`FAILED id - why`, `FAIL file`, `FAIL: test (id)`, `--- FAIL: Name`, `✕ name`,
# `not ok 3 - name`, `Failed Name [2 ms]`, `rspec ./spec:12`, `1) Class::name`) or a name then a
# status ending the line (`id FAILED [ 50%]`, `test name ... FAILED`, `Class > name FAILED`).
# The first set group names it.
FAILED_TEST = re.compile(
    r"(?m)^[ \t]*(?:"
    r"(?:FAILED|FAIL|ERROR)[ \t]+([^\s(]\S*)"
    r"|(?:FAIL|ERROR):[ \t]+(\w+ \(\S+\))"
    r"|--- FAIL:[ \t]+(\S+)"
    r"|(?:[✕×✗]|not ok[ \t]+\d+(?:[ \t]+-)?)[ \t]+(.+?)(?:[ \t]+\(?[\d.]+[ \t]*m?s\)?)?[ \t]*$"
    r"|Failed[ \t]+(\S+)[ \t]+\[[\d.]+[ \t]*m?s\]"
    r"|rspec[ \t]+(\./\S+)"
    r"|\d+\)[ \t]+(\S+::\S+)"
    r"|(?:test[ \t]+)?(\S[^\n]*?[^\s:])[ \t]+(?:\.\.\.[ \t]+)?(?:FAILED|FAIL|ERROR)"
    r"(?:[ \t]+\[[ \d]+%\]|[ \t]+\(?[\d.]+[ \t]*m?s\)?)?[ \t]*$"
    r")"
)
# A count of executed tests, or a line a runner prints per test or suite that ran.
TESTS_RAN = re.compile(
    r"(?im)\b[1-9]\d*\s+(?:passed|passing|failed|failing|failures?|examples?)\b"
    r"|^[ \t]*(?:ran[ \t]+[1-9]\d*[ \t]+tests?\b|ok[ \t]|pass[ \t]|--- pass:|test result:)"
)
NO_TESTS = re.compile(
    r"(?i)\bno tests? (?:ran|found|to run|were found|executed)\b|\bcollected 0 items\b"
    r"|\bran 0 tests\b"
)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_COPY_PATH = re.compile(r"\S*/harness-check-[^/\s]+/tree/")
UNSAFE_COMMAND = re.compile(
    r"(?i)"
    r"(\b(?:curl|wget)\b[^|;\n]*\|[\s(]*(?:ba|z|da)?sh\b"
    r"|\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?=[\s;&|)]|$)"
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
_DENIED = re.compile(r"operation not permitted|permission denied|EPERM|EACCES", re.IGNORECASE)


def reported_command(reply):
    found = re.findall(r"^\s*TEST_COMMAND:\s*(.+?)\s*$", reply or "", re.MULTILINE)
    if not found:
        return None
    command = found[-1].strip().strip("`").strip()
    if not command or _NO_COMMAND.match(command):
        return None
    return command


def is_test_command(command):
    """Whether `command` invokes a recognized test runner or test target (#332)."""
    return command_kind(command) == "tests"


def _group_end(command, start):
    """Index of the `)` that closes the `(` at `start`, quoted text skipped, or None."""
    depth, pos = 0, start
    while pos < len(command) and depth <= GROUP_DEPTH:
        pos = GROUP_TEXT.match(command, pos).end()
        if pos == len(command) or command[pos] not in "()":
            return None  # an unclosed quote
        depth += 1 if command[pos] == "(" else -1
        if not depth:
            return pos
        pos += 1
    return None


def _status_tree(command, allowed=("&&",)):
    """`_status_parts` with each parenthesised group kept as a nested list (#418). A group counts
    only where a command can stand, and only when its content splits the same way. It is never
    one side of a pipe, so the unsafe screen reads each pipeline as it does without groups."""
    command = (command or "").strip()
    if pipefail := PIPEFAIL.match(command):
        command, allowed = command[pipefail.end() :], ("&&", "|", "|&")
    tree, pos, piped = [], 0, False
    while True:
        if group := GROUP_OPEN.match(command, pos):
            start = group.end() - 1
            end = _group_end(command, start)
            # `((` opens arithmetic, not a group.
            if end is None or piped or command[start + 1] == "(":
                return []
            term = _status_tree(command[start + 1 : end], allowed)
            pos = end + 1
        else:
            part = SHELL_PART.match(command, pos)
            term = part and part[0].strip()
            if not term or SHELL_CONTROL.match(term):
                return []
            pos = part.end()
        if not term:
            return []
        tree.append(term)
        if COMMAND_END.match(command, pos):
            return tree
        operator = OPERATOR.match(command, pos)
        if not operator or operator[1] not in allowed:
            return []
        piped = operator[1] != "&&"
        if piped and group:
            return []
        pos = operator.end()


def _flat(tree):
    return [part for term in tree for part in (_flat(term) if isinstance(term, list) else [term])]


def _status_parts(command):
    """Split commands only where a zero exit status vouches for each part."""
    return _flat(_status_tree(command))


def _invocation(part):
    """Unwrap common launchers for classification while preserving the original shell command."""
    lexer = shlex.shlex(part, posix=True, punctuation_chars="<>&")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    while words:
        launcher, *args = words
        name = os.path.basename(launcher)
        if (
            re.match(r"^\w+=", launcher)
            or name in {"env", "npx"}
            or (name == "command" and args and not args[0].startswith("-"))
        ):
            words = args
            continue
        if (name in {"uv", "poetry"} and args[:1] == ["run"]) or (
            name in {"npm", "pnpm"} and args[:1] == ["exec"]
        ):
            words = args[1:]
            while words and words[0].startswith("-"):
                option = words.pop(0)
                if name == "uv":
                    if option == "--":
                        break
                    if option in INFORMATIONAL_FLAGS:
                        return [name, option]
                    flag, equals, _ = option.partition("=")
                    if flag in UV_RUN_VALUE_OPTIONS:
                        if not equals:
                            if not words:
                                return None
                            words.pop(0)
                    elif option not in UV_RUN_FLAGS and not re.fullmatch(
                        r"-[qv]+|-[qv]*[wipfPC].+", option
                    ):
                        return None
                elif option in {"--directory", "--project", "--python", "--with"} and words:
                    words.pop(0)
            continue
        if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", name):
            options = iter(args)
            for option in options:
                if option == "--check-hash-based-pycs":
                    if next(options, None) is None:
                        return None
                    continue
                flag = re.fullmatch(r"-(?=[A-Za-z])[bBdEiIOPqRsSuvx]*(?:([mWX])(.*))?", option)
                if not flag:
                    return [name, *args]
                mode, value = flag.groups()
                if mode:
                    value = value or next(options, None)
                    if value is None:
                        return None
                    if mode == "m":
                        if not value:
                            return None
                        words = [value, *options]
                        break
            else:
                return [name, *args]
            continue
        elif name in {"bash", "sh", "zsh", "dash", "ksh", "fish"}:
            options = iter(args)
            for option in options:
                if option in {"--", "-"} or not option.startswith(("-", "+")):
                    break
                if option == "--command" or re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", option):
                    return None
                if option in {"-o", "+o", "-O", "+O"}:
                    next(options, None)
        return [name, *args]
    return []


def command_kind(command):
    """Recognize test and verification commands, leaving custom commands unclassified."""
    parts = _status_parts(command)
    if not parts:
        return "ambiguous"
    kinds = set()
    for part in parts:
        if re.match(r"^(?:\d*[<>]|&>)", part):
            return "ambiguous"
        argv = _invocation(part)
        if argv is None:
            return "ambiguous"
        if not argv:
            continue
        invocation = shlex.join(argv)
        if SHELL_CONTROL.match(invocation):
            return "ambiguous"
        if SHELL_SETUP.match(invocation):
            continue
        flags = set(argv[1:])
        collect_only = argv[0].lower() in {"pytest", "py.test"} and bool(
            flags & {"--collect-only", "--co"}
        )
        if VERIFICATION_COMMAND.match(invocation) or flags & INFORMATIONAL_FLAGS or collect_only:
            kinds.add("verification")
        elif TEST_COMMAND.match(invocation):
            kinds.add("tests")
        else:
            kinds.add("custom")
    if "tests" in kinds:
        return "tests"
    if "verification" in kinds or not kinds:
        return "verification"
    return None


def checks_nothing(command):
    """Whether no part of a verification command vouches for the change: a part does only when it
    is a recognised build or check, not a command that reads state, and no flag turns it into
    printing help or listing what it would run."""
    for part in _status_parts(command):
        argv = _invocation(part) or []
        invocation = shlex.join(argv)
        flags = {arg.partition("=")[0] for arg in argv[1:]}
        short = NO_EXECUTE_SHORT.get(argv[0].lower()) if argv else None
        if (
            argv
            and VERIFICATION_COMMAND.match(invocation)
            and not INSPECTION_COMMAND.match(invocation)
            and not flags & (INFORMATIONAL_FLAGS | NO_EXECUTE_FLAGS)
            and not (short and any(short.match(arg) for arg in argv[1:]))
        ):
            return False
    return True


def normalize_command(command, repo=None):
    """Normalize a shell command so a writer's run can be matched against `TEST_COMMAND` (#332)."""
    text = str(command or "").strip()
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
            r"\s*(?:\d?>&?\d+|\d?>\s*\S+)$",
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
    if not target or not ran or not _status_parts(command):
        return False
    for entry in reversed(ran):
        if entry.get("edit_seq") != edit_seq:
            continue
        raw = entry.get("command") or ""
        if command_kind(raw) == "ambiguous":
            continue
        comparable = raw
        if pipefail := PIPEFAIL.match(raw):
            comparable = re.sub(
                r"\s*\|&?\s*(?:tee|tail|head|cat)\b[^|]*$", "", raw[pipefail.end() :]
            )
        if target in (normalize_command(raw, repo), normalize_command(comparable, repo)):
            return bool(entry.get("passed") and (entry.get("seconds") or 0) >= min_seconds)
        # A successful && chain also establishes each command's result in its directory.
        tree = _status_tree(comparable) if command_kind(comparable) != "ambiguous" else []
        if _ran_in(tree, [], target, repo):
            return bool(entry.get("passed") and (entry.get("seconds") or 0) >= min_seconds)
    return False


def _ran_in(tree, cwd, target, repo):
    """Whether a chain ran `target` in the directory it names. A group's `cd` ends with it."""
    cwd = list(cwd)
    for term in tree:
        if isinstance(term, list):
            if _ran_in(term, cwd, target, repo):
                return True
            continue
        invocation = _invocation(term)
        if invocation and invocation[0] in {"cd", "pushd", "popd"}:
            cwd.append(term)
        elif normalize_command(" && ".join([*cwd, term]), repo) == target:
            return True
    return False


def writer_test_commands(ran, edit_seq, repo):
    """Test commands the writer ran and passed after its last edit, newest first (#337)."""
    found = []
    for entry in reversed(ran or []):
        if not entry.get("passed") or entry.get("edit_seq") != edit_seq:
            continue
        raw = entry.get("command")
        if not is_test_command(raw):
            continue
        command = normalize_command(raw, repo)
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
PLACEHOLDER = re.compile(r"(?<![\w<>&|${])(?<![$<>]\()<([A-Za-z][\w -]*[A-Za-z0-9_])>")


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


def environment_failure(output, exit_code):
    """Whether a test failure came from missing runner/deps in the frozen copy (#316)."""
    output = output or ""
    return (
        exit_code == 127 or bool(ENV_FAILURE.search(output[-TAIL:]))
    ) and not REAL_FAILURE.search(output)


def failed_tests(output):
    """The tests the whole `output` reports as failed or errored, by identifier (#373)."""
    found = set()
    for match in FAILED_TEST.finditer(_ANSI.sub("", output or "")):
        name = next(g for g in match.groups() if g)
        found.add(_COPY_PATH.sub("", name).strip())
    return sorted(found)


def tests_ran(output, code):
    """Whether any test executed: True, False, or None when the output cannot tell (#373)."""
    output = _ANSI.sub("", output or "")
    if FAILED_TEST.search(output) or TESTS_RAN.search(output):
        return True
    if code in (126, 127) or NO_TESTS.search(output):
        return False
    return None


def container_unreachable(output):
    """Whether the failure is tests that need a container runtime this run cannot reach (#333):
    the signal is in the output and no test failed on its own."""
    output = output or ""
    return bool(CONTAINER_UNREACHABLE.search(output[-TAIL:])) and not REAL_FAILURE.search(output)


MANIFESTS = ("pyproject.toml", "pytest.ini", "package.json", "go.mod", "Cargo.toml")


def _package_root(repo, rel_path, tracked=None):
    """Nearest enclosing sub-package directory (not repo root) with a package manifest, or None.
    With `tracked` (paths of a commit) the manifest is looked up there, not in the checkout."""
    cur = PurePosixPath(rel_path).parent
    while str(cur) not in ("", "."):
        if any(
            (cur / m).as_posix() in tracked if tracked is not None else (repo / cur / m).exists()
            for m in MANIFESTS
        ):
            return cur.as_posix()
        cur = cur.parent
    return None


def packages(repo, commit, paths):
    """{package root: (its paths, {manifest or lock file: blob})} for `paths` at `commit` (#373).

    A path's package is its `_package_root`, or `.` for the repository root. The package's
    manifest and lock files are those in its root and in every directory above it: a workspace
    keeps its lock there, and the test command starts there."""
    above = sorted({d.as_posix() + "/" for p in paths for d in PurePosixPath(p).parents} - {"./"})
    listed = git(repo, "ls-tree", "--full-tree", "-z", commit)
    if above:
        listed += git(repo, "ls-tree", "--full-tree", "-z", commit, "--", *above)
    tracked = {}
    for entry in listed.split("\0"):
        meta, _, path = entry.partition("\t")
        if path and meta.split()[1] == "blob":
            tracked[path] = meta.split()[2]
    found = {}
    for path in sorted(paths):
        root = _package_root(repo, path, tracked) or "."
        found.setdefault(root, ([], {}))[0].append(path)
    for root, (_, manifests) in found.items():
        chain = {".", root, *(d.as_posix() for d in PurePosixPath(root).parents)}
        for path, blob in sorted(tracked.items()):
            file = PurePosixPath(path)
            if file.parent.as_posix() in chain and (
                file.name in MANIFESTS or classify.is_lockfile(path)
            ):
                manifests[path] = blob
    return found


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
        made = []
        if linked is None:
            for entry in _linkable(repo, dest):
                (dest / entry.name).symlink_to(entry, target_is_directory=True)
                made.append(entry.name)
            for rel in _linkable_nested(repo, dest, changed):
                link = dest / rel
                if _safe_parent(dest, rel):
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(repo / rel, target_is_directory=True)
                    made.append(rel)
        else:
            for rel in linked:
                link = dest / rel
                if not link.exists() and not link.is_symlink() and _safe_parent(dest, rel):
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(repo / rel, target_is_directory=True)
                    made.append(rel)
        if made and (dest / ".git").is_dir():
            # A link is not a directory to Git, so `dir/` patterns miss it: the copy ignores it.
            exclude = dest / ".git" / "info" / "exclude"
            exclude.parent.mkdir(exist_ok=True)
            escaped = [re.sub(r"([\\*?[])", r"\\\1", rel) for rel in made]
            exclude.write_text("".join(f"/{rel}\n" for rel in escaped))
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


def _protected(level):
    """(relative path, resolved path, is a folder) of what checks at `level` may not read. With the
    Docker opt-in the floor leaves the Docker client's folder readable."""
    docker = level == "floor" and os.environ.get(DOCKER_OPT_IN) == "1"
    home = Path.home()
    return [
        (rel, (home / rel).resolve(), rel in _SENSITIVE_HOME_DIRS)
        for rel in (*_SENSITIVE_HOME_DIRS, *_SENSITIVE_HOME_FILES)
        if not (docker and rel == ".docker")
    ]


def _repo_inside(level, repo):
    """(protected folder, repo) when the checkout itself lies inside a protected folder (a host's
    worktrees): the copy links its dependency folders, so the floor leaves the checkout readable."""
    if level != "floor" or repo is None:
        return None
    repo = Path(repo).resolve()
    for _, path, _ in _protected(level):
        if path in repo.parents:
            return path, repo
    return None


def _seatbelt_profile(level, repo=None):
    """macOS Seatbelt profile: no credential reads, and at `full` no non-loopback network (#325)."""

    def rule(verb, kind, path):
        escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
        return f'({verb} ({kind} "{escaped}"))'

    lines = ["(version 1)", "(allow default)"]
    for _, path, folder in _protected(level):
        lines.append(rule("deny file-read*", "subpath" if folder else "literal", path))
    if inside_protected := _repo_inside(level, repo):
        folder, repo = inside_protected
        lines.append(rule("allow file-read*", "subpath", repo))
        # Tools resolve a path by looking at each of its parents.
        for parent in (p for p in repo.parents if p.is_relative_to(folder)):
            lines.append(rule("allow file-read-metadata", "literal", parent))
    # macOS refuses setuid programs in a sandbox; test suites that manage processes need `ps`.
    lines.append('(allow process-exec (with no-sandbox) (literal "/bin/ps"))')
    if level == "full":
        lines.append("(deny network-outbound)")
        # `localhost` covers 127.0.0.1 and ::1; a profile that names an address is rejected.
        lines.append('(allow network-outbound (remote ip "localhost:*"))')
        lines.append("(allow network-outbound (remote unix-socket))")
    return "\n".join(lines) + "\n"


def sandbox_level(env=None):
    """The level `MYHARNESS_TEST_SANDBOX` asks for: `1` full, `0` none, otherwise the floor."""
    source = os.environ if env is None else env
    return {"1": "full", "0": "none"}.get(source.get(SANDBOX_ENV, ""), "floor")


def sandbox_argv(command, env, repo=None):
    """`command` wrapped in the OS sandbox for the resolved setting in `env`: `1` for the full
    profile (#325), `floor` for the credential reads only (#380), anything else for none."""
    level = {"1": "full", "floor": "floor"}.get(env.get(SANDBOX_ENV))
    plain = ["bash", "-c", command]
    if not level:
        return plain
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return ["sandbox-exec", "-p", _seatbelt_profile(level, repo), *plain]
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        argv = ["bwrap", "--dev-bind", "/", "/"]
        if level == "full":
            argv.append("--unshare-net")
        for _, path, folder in _protected(level):
            if folder and path.is_dir():
                argv += ["--tmpfs", str(path)]
            elif not folder and path.is_file():
                argv += ["--ro-bind", os.devnull, str(path)]
        if inside_protected := _repo_inside(level, repo):
            argv += ["--dev-bind", str(inside_protected[1]), str(inside_protected[1])]
        return [*argv, *plain]
    return plain


def _wrap(command, level, repo):
    return sandbox_argv(command, {SANDBOX_ENV: "1" if level == "full" else level}, repo)


def resolve_sandbox(repo=None):
    """(level, reason): the level the checks can run at. When the sandbox asked for cannot start
    (no platform tool, or already inside a sandbox) that is `none`, with the reason."""
    level = sandbox_level()
    if level == "none":
        return level, None
    argv = _wrap("exit 0", level, repo)
    if argv[0] == "bash":
        tool = {"darwin": "sandbox-exec", "linux": "bwrap"}.get(sys.platform)
        missing = f"{tool} is not installed" if tool else f"no OS sandbox on {sys.platform}"
        return "none", missing
    try:
        probe = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "none", f"{argv[0]}: {type(exc).__name__}"
    if probe.returncode:
        return "none", probe.stderr.strip()[-200:] or f"{argv[0]} exited {probe.returncode}"
    return level, None


def denied_reads(output, level, repo=None):
    """What the sandbox kept a failing command from, as its output shows it: the protected paths it
    could not read, and a sandbox of its own that a tool could not start inside this one."""
    if level == "none":
        return []
    denied = _DENIED
    if sys.platform.startswith("linux"):  # bwrap hides a folder instead of refusing the read
        denied = re.compile(f"{_DENIED.pattern}|no such file or directory|ENOENT", re.IGNORECASE)
    lines = [ln for ln in _ANSI.sub("", output or "").splitlines() if denied.search(ln)]
    if _repo_inside(level, repo):
        for root in {str(repo), str(Path(repo).resolve())}:
            lines = [ln.replace(root, "") for ln in lines]
    found = []
    for rel, path, _ in _protected(level):
        spellings = {str(Path.home() / rel), str(path), f"~/{rel}"}
        named = re.compile(f"(?:{'|'.join(map(re.escape, spellings))})(?![\\w-]|\\.\\w)")
        if any(named.search(ln) for ln in lines):
            found.append(f"~/{rel}")
    if any("sandbox_apply" in ln for ln in lines):
        found.append("a tool's own sandbox")
    return found


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_tests(command, tree, repo, timeout=900, sandbox=None):
    """Run `command` in `tree`. Paths naming the original checkout are pointed at the copy.
    `sandbox` is the level the run resolved (resolve_sandbox); None resolves it here."""
    sandbox = sandbox or resolve_sandbox(repo)[0]
    command = command.replace(str(Path(repo).resolve()), str(tree))
    env = {k: v for k, v in agent_env().items() if k not in LOCAL_GIT_ENV}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(tree))
    argv = _wrap(command, sandbox, repo)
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
    container = code != 0 and container_unreachable(output)
    return dict(
        command=command,
        exit=code,
        passed=code == 0,
        env_error=code != 0 and (container or environment_failure(output, code)),
        container=container,
        seconds=round(time.time() - start, 1),
        tail=output[-TAIL:],
        failed=failed_tests(output),
        ran=tests_ran(output, code),
        sandbox=sandbox,
        denied=denied_reads(output, sandbox, repo) if code else [],
    )


def quote(path):
    return shlex.quote(str(path))
