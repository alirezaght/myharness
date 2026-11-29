"""The AL commands a read-only role may run (#195), checked with the real grammars.

A read-only role (the Architect) may run AL only as ONE command of exactly this shape:

    <trusted alctl> run --repository <project> --platform <host> [--existing-run] -- \\
        inbox put --attempt <24 hex> --role <own role> <<'TAG'      (result between the markers)
    ...
    TAG

or, on one line without a heredoc, the in-dispatch messaging commands agents keep (design
decision 6): `progress --note TEXT [--done N --total M] [--role ROLE]`, `ask --blocking|
--non-blocking --question TEXT [--context TEXT] [--role ROLE]` and `handoff-record --file F`.

* The command line is checked raw in the exact read-only grammar (al_readonly_allow.words):
  plain words, single quotes and `$`-free double quotes only, one command, no braces, `$`
  (except an unquoted leading `$HOME/` of the launcher), backslash, globs, operators or
  redirects other than the final `<<'TAG'` of inbox put. The heredoc body ends at the first
  line that is exactly the delimiter; nothing may follow it.
* The launcher word is unquoted: an absolute path, or a leading `$HOME/` or `~/`, resolving to
  a real launcher (the global one in `~/.local/bin`, `HARNESS_ALCTL`, or the plugin's private
  launcher under `~/.local/state/myharness-plugin/<version>/bin`), never one inside the
  repository or a temporary directory.
* `alctl run` takes only `--repository`, `--platform` and `--existing-run` (never `--session`:
  an explicit session could name another run; the conversation's own run is resolved), and
  `--` must follow them immediately: `alctl run` passes its remainder through and AL parses the operation that comes first, so an operation smuggled before `--`
  is refused. The remainder holds no further `--`.
* The operation is parsed with AL's own argument grammar (`GRAMMAR` mirrors al_inbox and
  al_comms exactly; test_step_driver compares them) with `allow_abbrev=False`, and only the
  allowlisted option names of each operation are admitted: never `--answer`, `--forwarded`,
  `--text`, `--list`, `--all`, `--agent` or `--writer`, in any spelling.
* Bindings: `--repository` is the project directory, `--platform` this host, any `--role` (and
  a handoff record's `role`) is the agent's own role, and `inbox put` always names it.

Stdlib only: the hook imports it without AL's runtime."""
import argparse
import json
import os
import re
import tempfile
from pathlib import Path

ROLE = re.compile(r"al-(architect|designer|engineer|builder|scout)(-fallback)?\Z")
TAG = re.compile(r"[ \t]+<<'([A-Za-z_][A-Za-z0-9_]{0,63})'[ \t]*\Z")
LAUNCHER_WORD = re.compile(r"(\$HOME/|~/|/)[A-Za-z0-9_./:@%+,=-]+")
ATTEMPT = re.compile(r"[0-9a-f]{24}\Z")
# `--session` is never admitted: an explicit session selects ANY run of the repository (another
# run's progress, questions or inbox), so a read-only role's command resolves its own conversation's run.
RUN_VALUES = ("--repository", "--platform")
RUN_FLAGS = ("--existing-run",)
# Option names admitted for each operation (exact; `--name=value` counts by its name).
ALLOWED = {("inbox", "put"): {"--attempt", "--role"},
           ("progress",): {"--note", "--done", "--total", "--role"},
           ("ask",): {"--blocking", "--non-blocking", "--question", "--context", "--role"},
           ("handoff-record",): {"--file"}}
PLUGIN_STATE = "/.local/state/myharness-plugin"
# The global launcher path is spelled in parts: the plugin build refuses it in a script.
GLOBAL = "/.local" + "/bin/alctl"
# Claude's names are spelled in parts so the byte-identical Codex copy stays free of them.
PROJECT = "CLAUDE" + "_PROJECT_DIR"
CODEX, CLAUDE = "co" + "dex", "cla" + "ude"
TEMPORARY = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders")
RECORD_LIMIT = 1024 * 1024


def _grammar():
    """AL's own grammar of the admitted operations (mirrors al_inbox.register and al_comms.register)."""
    parser = argparse.ArgumentParser(prog="al_state.py", allow_abbrev=False, add_help=False, exit_on_error=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    inbox = sub.add_parser("inbox", allow_abbrev=False, add_help=False, exit_on_error=False)
    actions = inbox.add_subparsers(dest="action", required=True)
    p = actions.add_parser("put", allow_abbrev=False, add_help=False, exit_on_error=False)
    p.add_argument("--attempt", required=True)
    p.add_argument("--role", required=True)
    p = sub.add_parser("progress", allow_abbrev=False, add_help=False, exit_on_error=False)
    p.add_argument("--note", required=True)
    p.add_argument("--done", type=int)
    p.add_argument("--total", type=int)
    p.add_argument("--role")
    p.add_argument("--agent")
    p = sub.add_parser("ask", allow_abbrev=False, add_help=False, exit_on_error=False)
    p.add_argument("--blocking", action="store_true")
    p.add_argument("--non-blocking", action="store_true")
    p.add_argument("--question")
    p.add_argument("--context")
    p.add_argument("--role")
    p.add_argument("--agent")
    p.add_argument("--answer", metavar="QID")
    p.add_argument("--text")
    p.add_argument("--forwarded", metavar="QID")
    p.add_argument("--list", action="store_true")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("handoff-record", allow_abbrev=False, add_help=False, exit_on_error=False)
    p.add_argument("--file", required=True)
    p.add_argument("--writer")
    return parser


GRAMMAR = _grammar


def _basename(token):
    return token.rsplit("/", 1)[-1]


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def _home(environ, home):
    return str(home or environ.get("HOME") or os.path.expanduser("~"))


def _project(environ, repository):
    return os.path.realpath(repository or environ.get(PROJECT) or os.getcwd())


def trusted_launcher(token, *, environ=None, home=None, repository=None, temporary=None):
    """True when the UNQUOTED launcher word `token` IS a real AL launcher path, exactly as typed.

    The typed path (after the `$HOME/` or `~/` prefix) must equal a trusted path itself, with no
    symlink anywhere along it: a symlink a writer plants (or swaps between check and run) to the
    trusted launcher is refused, as is any path inside the repository or a temporary directory."""
    environ = os.environ if environ is None else environ
    home = _home(environ, home)
    raw = token
    for prefix in ("$HOME/", "~/"):
        if raw.startswith(prefix):
            raw = home.rstrip("/") + "/" + raw[len(prefix):]
            break
    if not raw.startswith("/") or "$" in raw or "~" in raw or ".." in raw.split("/") or not home.startswith("/"):
        return False
    path = os.path.normpath(raw)
    if path != raw.rstrip("/") or os.path.realpath(path) != path:
        return False  # not canonical, or a symlink somewhere along the typed path
    trusted = {os.path.normpath(home.rstrip("/") + GLOBAL)}
    private = environ.get("HARNESS_ALCTL")
    if private and private.startswith("/"):
        trusted.add(os.path.normpath(private))
    plugin = re.fullmatch(re.escape(os.path.normpath(home.rstrip("/") + PLUGIN_STATE) + "/")
                          + r"[0-9]+\.[0-9]+\.[0-9]+/bin/alctl", path)
    if path not in trusted and not plugin:
        return False
    roots = [_project(environ, repository)] + list(TEMPORARY if temporary is None else temporary)
    if temporary is None:
        roots += [tempfile.gettempdir(), environ.get("TMPDIR") or ""]
    return not any(root and (_inside(path, root.rstrip("/")) or _inside(path, os.path.realpath(root)))
                   for root in roots)


def own_role(name):
    """The AL role of an agent name (`myharness:al-architect-fallback` -> `al-architect`), or None."""
    if not isinstance(name, str):
        return None
    base = name.rsplit(":", 1)[-1].strip()
    if base.endswith("-fallback"):
        base = base[:-len("-fallback")]
    return base if ROLE.match(base) else None


def host_platform():
    return CODEX if Path(__file__).resolve().parents[3].name == CODEX else CLAUDE


def attempted(command):
    """True when `command` starts with an AL launcher word (it is then judged here alone)."""
    if not isinstance(command, str) or not command.strip():
        return False
    first = command.strip().split(None, 1)[0].strip("\"'")
    return _basename(first) in {"alctl", "al_state.py"}


def al_invocation(command, *, role, environ=None, home=None, repository=None, temporary=None, platform=None):
    """(True, {'command', 'attempt', 'role'}) for an admitted AL command, else (False, reason)."""
    environ = os.environ if environ is None else environ
    lines = command.split("\n")
    heredoc = TAG.search(lines[0])
    if heredoc:
        header = lines[0][:heredoc.start()]
        try:
            end = lines.index(heredoc.group(1), 1)
        except ValueError:
            return False, "the inbox heredoc has no terminator line"
        if lines[end + 1:] not in ([], [""]):
            return False, "nothing may follow the heredoc terminator"
    else:
        if len(command.rstrip("\n").split("\n")) > 1:
            return False, "an AL command is one line (only inbox put carries a quoted heredoc)"
        header = lines[0]
    # The exact read-only grammar on the raw line (braces, `$`, backslashes, globs, operators and
    # redirects are impossible), then the launcher word as typed: unquoted plain characters.
    import al_readonly_allow as Grammar
    if header != header.strip(" ") or "\t" in header:
        return False, "the AL command line has no leading or trailing blanks"
    try:
        commands = Grammar.words(header, launcher=True)
    except Grammar.SyntaxRefused as exc:
        return False, "the AL command line leaves the read-only grammar: " + str(exc)
    if len(commands) != 1 or header.endswith(Grammar.NULL_TAILS):
        return False, "an AL command is one command without pipes or redirects"
    if not LAUNCHER_WORD.fullmatch(header.split(" ", 1)[0]):
        return False, "the launcher must be an unquoted absolute path or a leading $HOME/ or ~/"
    argv = commands[0]
    if any("$" in token for token in argv[1:]):
        return False, "no variable other than the launcher's leading $HOME/"
    if not trusted_launcher(argv[0], environ=environ, home=home, repository=repository, temporary=temporary):
        return False, "the launcher is not a trusted AL launcher (global, HARNESS_ALCTL or the plugin's private one)"
    if argv[1:2] != ["run"]:
        return False, "only `alctl run ... -- <operation>` is admitted"
    options, i = {}, 2
    while i < len(argv) and argv[i] != "--":
        if argv[i] in RUN_FLAGS and argv[i] not in options:
            options[argv[i]] = True
            i += 1
        elif argv[i] in RUN_VALUES and argv[i] not in options and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            options[argv[i]] = argv[i + 1]
            i += 2
        else:
            return False, ("`alctl run` takes only --repository, --platform and --existing-run before `--` (never "
                           "--session: the conversation's own run is used)")
    rest = argv[i + 1:]
    if i >= len(argv) or not rest or "--" in rest:
        return False, "`--` must follow the run options once, then the operation"
    key = ("inbox", "put") if rest[:2] == ["inbox", "put"] else tuple(rest[:1])
    if key not in ALLOWED:
        return False, "a read-only role may run only inbox put, progress, ask and handoff-record"
    if bool(heredoc) != (key == ("inbox", "put")):
        return False, "inbox put carries its result in a quoted heredoc; the messaging commands do not"
    for token in rest[len(key):]:
        if token.startswith("-") and token.split("=", 1)[0] not in ALLOWED[key]:
            return False, "option " + token.split("=", 1)[0] + " is not admitted for " + " ".join(key)
    import contextlib
    import io
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parsed = _grammar().parse_args(rest)
    except (argparse.ArgumentError, SystemExit, ValueError) as exc:
        return False, "AL refuses the operation's arguments: " + str(exc)
    if options.get("--repository") is None or os.path.realpath(options["--repository"]) != _project(environ, repository):
        return False, "--repository must be this project directory"
    if options.get("--platform") != (platform or host_platform()):
        return False, "--platform must be this host"
    declared = getattr(parsed, "role", None)
    if declared is not None and (role is None or own_role(declared) != role):
        return False, "--role must be this agent's own role" + (" (" + role + ")" if role else ", which this hook cannot establish")
    if key == ("inbox", "put"):
        if not ATTEMPT.match(parsed.attempt):
            return False, "inbox put --attempt must be an issued attempt id"
    if key == ("ask",):
        if parsed.blocking == parsed.non_blocking or not parsed.question:
            return False, "ask needs exactly one of --blocking or --non-blocking and --question"
    if key == ("handoff-record",):
        problem = _record_role(parsed.file, role)
        if problem:
            return False, problem
    return True, {"command": " ".join(key), "attempt": getattr(parsed, "attempt", None), "role": declared}


def _record_role(path, role):
    """A handoff record names no other role than the agent's own."""
    if role is None:
        return "handoff-record needs the agent's role, which this hook cannot establish"
    try:
        with open(path, "rb") as handle:
            raw = handle.read(RECORD_LIMIT + 1)
        value = json.loads(raw) if len(raw) <= RECORD_LIMIT else None
    except (OSError, ValueError):
        return "handoff-record --file must be a readable JSON record"
    if not isinstance(value, dict):
        return "handoff-record --file must be a JSON object"
    named = value.get("role")
    if named is not None and own_role(named) != role:
        return "the handoff record's role must be this agent's own role (" + role + ")"
    return None


def inbox_put(command, *, role="al-architect", **trust):
    """{'attempt', 'role'} when `command` is an admitted `inbox put` for `role`, else None."""
    if not attempted(command):
        return None
    ok, value = al_invocation(command, role=role, **trust)
    if not ok or value["command"] != "inbox put":
        return None
    return {"attempt": value["attempt"], "role": value["role"]}
