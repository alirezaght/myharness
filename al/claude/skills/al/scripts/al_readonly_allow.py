"""What a read-only role's Bash may run: a tiny exact grammar, checked on the raw text.

Checking arbitrary shell for safety cannot be won by patching (braces, `$'..'`, loop variables
and option abbreviations each reopened a write). So a read-only role's Bash is reduced to:

* **Syntax** (raw text, before any program check): words of plain characters
  `[A-Za-z0-9_./:@%+,=-]`, single-quoted strings, double-quoted strings without `$`, backtick
  or backslash, spaces, `|` between commands, and one trailing `2>/dev/null` or `>/dev/null`.
  Everything else is refused: `{ } $ \\` backtick `( ) ; & < >` (beyond those exact forms), globs
  outside single quotes, `~`, newlines, tabs, control keywords and any `NAME=value` prefix.
* **Programs**: read-only `git` (log, show, diff, status, ls-files, ls-tree, cat-file,
  rev-parse, blame, grep), each with an EXACT option allowlist (no abbreviation, no
  `-c`/`--config`/`--output`/`--ext-diff`/`--textconv`/`--open-files-in-pager`/`-O`), and the
  AL commands al_readonly_inbox admits. Files are read and searched with the Read, Grep and
  Glob tools, not the shell.

Codex read-only roles do not use this check: they run in the OS read-only sandbox (Codex
`sandbox_mode = "read-only"`), which keeps their shell reading. Stdlib only."""
import re

PLAIN = re.compile(r"[A-Za-z0-9_./:@%+,=-]")
KEYWORDS = {"for", "while", "until", "if", "then", "elif", "else", "fi", "case", "esac", "function", "select",
            "do", "done", "in", "time", "coproc"}
INERT_PREFIX = "/usr/bin/false && "
NULL_TAILS = (" 2>/dev/null", " >/dev/null")
HINT = ("Read files and search with the Read, Grep and Glob tools. A read-only role's Bash runs only read-only "
        "git (log, show, diff, status, ls-files, ls-tree, cat-file, rev-parse, blame, grep with their plain "
        "options) and its AL commands (inbox put, progress, ask, handoff-record), written with plain words, "
        "quotes and pipes.")


class SyntaxRefused(ValueError):
    pass


def words(text, *, launcher=False):
    """[[word, ...], ...] commands of `text` in the exact grammar, or raise SyntaxRefused.

    `launcher`: the first word may start with an unquoted `$HOME/` or `~/` (the AL launcher)."""
    if not isinstance(text, str) or not text.strip():
        raise SyntaxRefused("empty command")
    for tail in NULL_TAILS:
        if text.endswith(tail):
            text = text[:-len(tail)]
            break
    commands, current, word, started, i = [], [], "", False, 0

    def end_word():
        nonlocal word, started
        if started:
            current.append(word)
        word, started = "", False

    while i < len(text):
        c = text[i]
        if launcher and not commands and not current and not started:
            for prefix in ("$HOME/", "~/"):
                if text.startswith(prefix, i):
                    word, started, i = prefix, True, i + len(prefix)
                    break
            else:
                prefix = None
            if prefix:
                continue
        if c == " ":
            end_word()
        elif c == "|":
            end_word()
            if not current or text[i + 1:i + 2] == "|":
                raise SyntaxRefused("a pipe joins two commands")
            commands.append(current)
            current = []
        elif c == "'":
            close = text.find("'", i + 1)
            if close < 0 or "\n" in text[i + 1:close]:
                raise SyntaxRefused("unclosed single quote")
            word, started, i = word + text[i + 1:close], True, close
        elif c == '"':
            close = text.find('"', i + 1)
            body = text[i + 1:close] if close >= 0 else ""
            if close < 0 or any(m in body for m in ("$", "`", "\\", "\n")):
                raise SyntaxRefused("a double-quoted string holds no $, backtick, backslash or newline")
            word, started, i = word + body, True, close
        elif PLAIN.match(c):
            word, started = word + c, True
        else:
            raise SyntaxRefused("character " + repr(c) + " is outside the read-only grammar")
        i += 1
    end_word()
    if not current:
        raise SyntaxRefused("a pipe joins two commands")
    commands.append(current)
    for command in commands:
        if command[0] in KEYWORDS:
            raise SyntaxRefused("shell control keyword " + command[0])
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", command[0]):
            raise SyntaxRefused("environment assignment prefix")
    return commands


# ------------------------------------------------------------------ git: exact option allowlists

FORMAT = {"--oneline", "--stat", "--shortstat", "--numstat", "--summary", "--name-only", "--name-status", "-p",
          "--patch", "--no-patch", "-s", "--abbrev-commit", "--no-color", "--decorate", "--no-decorate", "--graph",
          "--reverse", "--first-parent", "--merges", "--no-merges", "--all", "--follow", "-w", "--ignore-all-space",
          "--cached", "--staged", "--minimal", "--no-renames", "-M", "--find-renames", "--relative", "--word-diff",
          "--no-ext-diff", "--no-textconv"}
FORMAT_VALUES = {"--format": r".*", "--pretty": r".*", "--date": r"[A-Za-z0-9:-]+", "--author": r".+",
                 "--grep": r".+", "--since": r".+", "--until": r".+", "--max-count": r"\d+", "--unified": r"\d+",
                 "--diff-filter": r"[ACDMRTUXBacdmrtuxb*]+", "--color": r"never"}
FORMAT_ATTACHED = r"-\d+|-n\d+|-U\d+|-S.+|-G.+"
GIT = {
    "log": (FORMAT, FORMAT_VALUES, FORMAT_ATTACHED, {"-n": r"\d+"}),
    "show": (FORMAT, FORMAT_VALUES, FORMAT_ATTACHED, {}),
    "diff": (FORMAT, FORMAT_VALUES, FORMAT_ATTACHED, {}),
    "status": ({"--short", "-s", "--porcelain", "--branch", "-b", "--ignored", "--no-renames", "-uno", "-unormal",
                "-uall"}, {"--porcelain": r"v[12]", "--untracked-files": r"no|normal|all"}, r"(?!)", {}),
    "ls-files": ({"--cached", "-c", "--others", "-o", "--exclude-standard", "--modified", "-m", "--deleted", "-d",
                  "--stage", "-s", "-z", "--error-unmatch", "--full-name"}, {}, r"(?!)", {}),
    "ls-tree": ({"-r", "-t", "-d", "--name-only", "--name-status", "-l", "--long", "--full-tree", "--full-name", "-z"},
                {}, r"(?!)", {}),
    "cat-file": ({"-t", "-s", "-e", "-p"}, {}, r"(?!)", {}),
    "rev-parse": ({"--short", "--abbrev-ref", "--verify", "--show-toplevel", "--git-dir", "--is-inside-work-tree",
                   "--symbolic-full-name", "-q", "--quiet"}, {"--short": r"\d+"}, r"(?!)", {}),
    "blame": ({"-w", "-M", "--porcelain", "--line-porcelain", "-s", "-e"}, {"--date": r"[A-Za-z0-9:-]+"}, r"(?!)",
              {"-L": r"\d+,(\d+|[+-]\d+)"}),
    "grep": ({"-n", "--line-number", "-i", "--ignore-case", "-w", "--word-regexp", "-l", "--files-with-matches",
              "-c", "--count", "-E", "--extended-regexp", "-F", "--fixed-strings", "-h", "-H", "-I", "--cached",
              "--untracked", "-v", "--invert-match", "-q", "--quiet", "--heading", "--break", "--name-only",
              "--all-match"}, {"--max-depth": r"\d+"}, r"-[ABC]\d+", {"-e": r".*"}),
}


def git_problem(argv):
    """Why `argv` (starting with `git`) is not an exact read-only git form, or None."""
    args = argv[1:]
    if args[:1] == ["--no-pager"]:
        args = args[1:]
    if not args or args[0] not in GIT:
        return "git " + (args[0] if args else "") + " is not a read-only subcommand (" + ", ".join(sorted(GIT)) + ")"
    sub, rest = args[0], args[1:]
    flags, values, attached, separate = GIT[sub]
    i = 0
    while i < len(rest):
        token = rest[i]
        if token == "--":
            return None  # paths follow
        if not token.startswith("-"):
            i += 1
            continue
        name, equals, value = token.partition("=")
        if name in ("--format", "--pretty") and "%G" in value:
            return "git " + sub + " signature placeholders (%G...) run the GPG program"
        if token in flags and not equals:
            i += 1
        elif equals and name in values and re.fullmatch(values[name], value):
            i += 1
        elif not equals and re.fullmatch(attached, token):
            i += 1
        elif token in separate and i + 1 < len(rest) and re.fullmatch(separate[token], rest[i + 1]):
            i += 2
        else:
            return "git " + sub + " option " + token + " is not on its exact read-only list"
    return None


def check(command):
    """Reasons `command` leaves the read-only grammar or programs ([] when it is admitted)."""
    try:
        commands = words(command)
    except SyntaxRefused as exc:
        return [str(exc)]
    out = []
    for argv in commands:
        if argv[0] != "git":
            out.append("program " + argv[0] + " is not allowed for a read-only role")
            continue
        problem = git_problem(argv)
        if problem:
            out.append(problem)
    return out


# ------------------------------------------------------------------ git: run without planted programs

# A writer can plant programs that read-only git would run: core.fsmonitor, hooks (post-index-change),
# diff drivers (textconv, command), filter drivers, gpg.program (signatures), lazy fetch in a partial
# clone, pagers, submodule recursion, and GIT_* environment. Every admitted git stage is rewritten to
# run from a cleared environment, with AL's safe configuration, without optional locks (no index
# write), and without external diff or textconv; a repository whose config defines filter drivers
# is refused (no option disables a clean filter), so the role reads with Read/Grep/Glob instead.
# The helper must be the same reviewed code on both sides of the host's tool boundary.
GIT_INSPECTION_SHA256 = "f343b96d1f703ae717c6dba279a853647e3c76a017590d54a0ea5e2c62a52cb2"
LOAD_INSPECTION = """import hashlib
import os
import stat
import sys
path, digest = sys.argv[1:3]
fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
with os.fdopen(fd, 'rb') as stream:
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        sys.exit(2)
    code = stream.read(65537)
if len(code) > 65536 or hashlib.sha256(code).hexdigest() != digest:
    sys.exit(2)
sys.argv = [path, *sys.argv[3:]]
exec(compile(code, path, 'exec'))
"""
SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
SAFE_CONFIG = (("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null"), ("log.showSignature", "false"),
               ("diff.external", ""), ("core.pager", "cat"), ("diff.submodule", "short"),
               ("status.submoduleSummary", "false"), ("protocol.allow", "never"), ("core.sshCommand", "false"))
SAFE_ENV = ("PATH=/usr/bin:/bin", "LC_ALL=C", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
            "GIT_NO_LAZY_FETCH=1", "GIT_ALLOW_PROTOCOL=", "GIT_TERMINAL_PROMPT=0", "GIT_OPTIONAL_LOCKS=0")
NO_DRIVERS = {"log": ("--no-ext-diff", "--no-textconv"), "show": ("--no-ext-diff", "--no-textconv"),
              "diff": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=all"),
              "blame": ("--no-textconv",), "status": ("--ignore-submodules=all",)}
FILTER = re.compile(r"filter\..+\.(clean|smudge|process)\Z", re.I)


def git_binary():
    import shutil
    return shutil.which("git", path=SYSTEM_PATH)


def safe_git(git, home, *, lazy=True):
    """The env-cleared git prefix with AL's safe global options."""
    argv = ["/usr/bin/env", "-i", "HOME=" + home, *SAFE_ENV, git, "--no-pager", "--no-optional-locks"]
    if lazy:
        argv.append("--no-lazy-fetch")
    for key, value in SAFE_CONFIG:
        argv += ["-c", key + "=" + value]
    return argv


def lazy_fetch_option(git):
    """True when this git knows --no-lazy-fetch (2.44+); older git relies on protocol.allow=never."""
    import subprocess
    try:
        out = subprocess.run([git, "version"], capture_output=True, text=True, timeout=5,
                             env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    found = re.search(r"(\d+)\.(\d+)", out or "")
    return bool(found) and (int(found.group(1)), int(found.group(2))) >= (2, 44)


def filter_drivers(cwd, git, home, lazy):
    """Configured filter drivers (no option disables them), read without running anything."""
    import subprocess
    try:
        out = subprocess.run(safe_git(git, home, lazy=lazy) + ["config", "--list", "-z"], cwd=cwd, capture_output=True,
                             timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ["(repository config unreadable)"]
    keys = [entry.split(b"\n", 1)[0].decode(errors="replace") for entry in out.split(b"\0") if entry]
    return sorted({key for key in keys if FILTER.match(key)})


def rewrite(command, *, cwd, home):
    """(rewritten command, None) running each git stage safely, or (None, refusal)."""
    import shlex
    import shutil
    from pathlib import Path
    git = git_binary()
    if not git:
        return None, "no system git found in " + SYSTEM_PATH
    lazy = lazy_fetch_option(git)
    drivers = filter_drivers(cwd, git, home, lazy)
    if drivers:
        return None, ("the repository config defines filter drivers git would run (" + ", ".join(drivers)
                      + "); read the files with the Read, Grep and Glob tools")
    tail = next((t for t in NULL_TAILS if command.endswith(t)), "")
    stages = []
    for argv in words(command):
        args = argv[1:]
        if args[:1] == ["--no-pager"]:
            args = args[1:]
        sub, rest = args[0], args[1:]
        prefix = safe_git(git, home, lazy=lazy)
        if sub != "rev-parse":
            # Use the same reviewed helper bytes even when running from a project-scoped install.
            # rev-parse only reads metadata and must report the original git-dir.
            helper = Path(__file__).with_name("al_readonly_git.py").resolve()
            interpreter = shutil.which("python3", path=SYSTEM_PATH)
            if not interpreter:
                return None, "no system Python for the private Git inspection; use Read, Grep and Glob"
            position = prefix.index(git)
            prefix[position:position] = [interpreter, "-I", "-S", "-B", "-c", LOAD_INSPECTION, str(helper), GIT_INSPECTION_SHA256]
        stages.append(shlex.join(prefix + [sub, *NO_DRIVERS.get(sub, ()), *rest]))
    return " | ".join(stages) + tail, None
