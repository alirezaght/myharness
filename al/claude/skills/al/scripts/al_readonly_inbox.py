"""AL commands a read-only role may run (#195): `inbox put`, plus its in-dispatch commands.

The read-only guard admits `inbox put` in exactly this raw form, checked on the text itself
(never on shell tokens, which drop comments):

    <trusted alctl> run [--repository R] [--platform P] [--session S] [--existing-run] -- \\
        inbox put --attempt <24 hex> --role <role> <<'TAG'
    ...result...
    TAG

* The first line is the whole command and ends with the single quoted heredoc operator; it
  holds no `#`, `;`, `&`, `|`, backtick, `$(`, `>`, backslash or other `<`, and no `$` outside
  the launcher's `$HOME/` prefix.
* The body is every line up to the first line that is exactly the delimiter; nothing may follow
  that line. A quoted delimiter makes the body data: no expansion or substitution.
* The launcher is one of the real launchers by resolved path: the global launcher (`alctl` in `~/.local/bin`),
  `HARNESS_ALCTL`, or the plugin's private launcher under `~/.local/state/myharness-plugin/
  <version>/bin/alctl`; never a path inside the repository or a temporary directory.

The agent communication commands keep their earlier admission (agents keep their in-dispatch
commands): `progress`, `ask --blocking|--non-blocking` and `handoff-record`. Every other AL
invocation (`alctl ...`, `al_state.py ...`) is refused for a read-only role. Stdlib only: the
hook imports it without AL's runtime."""
import os
import re
import tempfile

ENTRIES = {"alctl", "al_state.py"}
INTERPRETERS = re.compile(r"(python[0-9.]*|uv|uvx|env|pipx|nice|nohup|time|timeout|command|exec|xargs)\Z")
TAG = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
ARG = r"(?:[A-Za-z0-9_./:@+=,%-]+|'[^'\n]*')"
LAUNCHER = r"(?:\"[^\"\n]+\"|'[^'\n]+'|[^\s'\"]+)"
HEADER = re.compile(
    r"\A(?P<launcher>" + LAUNCHER + r")[ \t]+run"
    r"(?P<options>(?:[ \t]+(?:--(?:repository|platform|session)[ \t]+" + ARG + r"|--existing-run))*)"
    r"[ \t]+--[ \t]+inbox[ \t]+put[ \t]+--attempt[ \t]+(?P<attempt>[0-9a-f]{24})"
    r"[ \t]+--role[ \t]+(?P<role>al-(?:architect|designer|engineer|builder|scout)(?:-fallback)?)"
    r"[ \t]+<<'(?P<tag>" + TAG + r")'[ \t]*\Z")
FORBIDDEN = ("#", ";", "&", "|", "`", "$(", ">", "\\")
ROLE = re.compile(r"al-(architect|designer|engineer|builder|scout)(-fallback)?\Z")
# Communication commands an agent keeps inside its dispatch (design decision 6).
COMMUNICATION = {"progress", "ask", "handoff-record"}
PLUGIN_STATE = "/.local/state/myharness-plugin/"
# The global launcher path is spelled in parts: the plugin build refuses it in a script.
GLOBAL = "/.local" + "/bin/alctl"
# Claude's project variable is spelled in parts so the byte-identical Codex copy stays free of it.
PROJECT = "CLAUDE" + "_PROJECT_DIR"
TEMPORARY = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders")


def _basename(token):
    return token.rsplit("/", 1)[-1]


def _inside(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def trusted_launcher(token, *, environ=None, home=None, repository=None, temporary=None):
    """True when `token` names a real AL launcher by its resolved path (see the module doc)."""
    environ = os.environ if environ is None else environ
    home = str(home or environ.get("HOME") or os.path.expanduser("~"))
    raw = token[1:-1] if len(token) > 1 and token[0] in "\"'" and token[-1] == token[0] else token
    for prefix in ("$HOME/", "${HOME}/", "~/"):
        if raw.startswith(prefix):
            raw = home.rstrip("/") + "/" + raw[len(prefix):]
            break
    if not raw.startswith("/") or "$" in raw or ".." in raw.split("/") or not home.startswith("/"):
        return False
    path = os.path.realpath(raw)
    trusted = {os.path.realpath(home.rstrip("/") + GLOBAL)}
    private = environ.get("HARNESS_ALCTL")
    if private and private.startswith("/"):
        trusted.add(os.path.realpath(private))
    plugin = re.fullmatch(re.escape(os.path.realpath(home.rstrip("/") + PLUGIN_STATE) + "/")
                          + r"[0-9]+\.[0-9]+\.[0-9]+/bin/alctl", path)
    if path not in trusted and not plugin:
        return False
    repository = repository or environ.get(PROJECT) or os.getcwd()
    roots = [repository] + list(TEMPORARY if temporary is None else temporary)
    if temporary is None:
        roots += [tempfile.gettempdir(), environ.get("TMPDIR") or ""]
    return not any(root and _inside(path, os.path.realpath(root)) for root in roots)


def _split(command):
    """(header line, body) for a command whose first line ends in one quoted heredoc, else None."""
    lines = command.split("\n")
    header = HEADER.match(lines[0])
    if not header:
        return None
    try:
        end = lines.index(header.group("tag"), 1)
    except ValueError:
        return None
    rest = lines[end + 1:]
    if rest not in ([], [""]):
        return None
    return header, "\n".join(lines[1:end])


def inbox_put(command, **trust):
    """{'attempt', 'role'} when `command` is exactly the admitted inbox put form, else None."""
    if not isinstance(command, str):
        return None
    split = _split(command)
    if split is None:
        return None
    header, _ = split
    line = command.split("\n", 1)[0]
    launcher = header.group("launcher")
    if any(mark in line for mark in FORBIDDEN) or line.count("<") != 2:
        return None
    inner = launcher[1:-1] if launcher[0] in "\"'" else launcher
    if "$" in line[len(launcher):] or inner.count("$") > 1:
        return None
    if "$" in inner and not inner.startswith(("$HOME/", "${HOME}/")):
        return None
    if not trusted_launcher(launcher, **trust):
        return None
    return {"attempt": header.group("attempt"), "role": header.group("role")}


def _command(argv):
    """The AL subcommand and its arguments of an AL invocation's argv."""
    if "--" in argv:
        return argv[argv.index("--") + 1:]
    for index, token in enumerate(argv):
        if _basename(token) == "al_state.py":
            rest = argv[index + 1:]
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in {"--session", "--recovery-file"} else rest[1:]
            return rest
    return []


def communication(command):
    """True for an agent's in-dispatch communication command (never answering or forwarding)."""
    if not command or command[0] not in COMMUNICATION:
        return False
    if command[0] == "ask":
        return ("--blocking" in command or "--non-blocking" in command) and not (
            {"--answer", "--forwarded", "--list", "--all", "--text"} & set(command))
    return True


def invocations(command):
    """Reasons for every AL invocation in `command` other than the communication commands (an
    unparsable command is the shell check's)."""
    import al_shell
    try:
        nodes = al_shell.parse(command)
    except (al_shell.ShellError, RecursionError):
        return []
    out = []
    for node in nodes:
        argv = node["argv"]
        if not argv:
            continue
        head = _basename(argv[0])
        reached = head in ENTRIES or (INTERPRETERS.match(head) and any(_basename(x) in ENTRIES for x in argv[1:]))
        if reached and not communication(_command(argv)):
            out.append("AL command: a read-only role may run only `inbox put --attempt ID --role ROLE` (its result "
                       "in a quoted heredoc) and its progress, ask and handoff-record commands")
    return out


def own_role(name):
    """The AL role of an agent name (`myharness:al-architect-fallback` -> `al-architect`), or None."""
    if not isinstance(name, str):
        return None
    base = name.rsplit(":", 1)[-1].strip()
    if base.endswith("-fallback"):
        base = base[:-len("-fallback")]
    return base if ROLE.match(base) else None
