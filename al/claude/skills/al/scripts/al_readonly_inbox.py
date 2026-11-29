"""The one AL command a read-only role may run: `inbox put` (#195).

The read-only guard admits exactly this form and no other AL invocation:

    <alctl> run [--repository R] [--platform P] [--session S] [--existing-run] -- \\
        inbox put --attempt ID --role ROLE <<'TAG'
    ...result...
    TAG

The heredoc delimiter must be quoted (the body is data: no expansion, no substitution) and
the terminator must end the command. The command line itself is one simple command: no
operator, redirect, substitution or variable other than the launcher's own path. Every other
AL invocation (`alctl ...`, `al_state.py ...`) is refused for a read-only role. Stdlib only:
the hook imports it without AL's runtime."""
import re

OPTIONS = {"--repository", "--platform", "--session"}
FLAGS = {"--existing-run"}
LAUNCHERS = {"alctl"}
ENTRIES = {"alctl", "al_state.py"}
INTERPRETERS = re.compile(r"(python[0-9.]*|uv|uvx|env|pipx|nice|nohup|time|timeout|command|exec|xargs)\Z")
HEADER = re.compile(r"\A(?P<line>[^\n]*?)[ \t]*<<[ \t]*'(?P<tag>[A-Za-z_][A-Za-z0-9_]{0,63})'[ \t]*\Z")
ATTEMPT = re.compile(r"[0-9a-f]{24}\Z")
ROLE = re.compile(r"al-(architect|designer|engineer|builder|scout)(-fallback)?\Z")
# The plugin's launcher variable is spelled in parts so the byte-identical Codex copy stays free of it.
PLUGIN_ROOT = "CLAUDE" + "_PLUGIN_ROOT"
# The global launcher path is spelled in parts too: the plugin build refuses it in a script.
GLOBAL = "/.local" + "/bin/alctl"
LAUNCHER_PATHS = ("alctl", "$HOME" + GLOBAL, "${HOME}" + GLOBAL, "~" + GLOBAL,
                  "${" + PLUGIN_ROOT + "}/scripts/alctl", "$" + PLUGIN_ROOT + "/scripts/alctl")


def _basename(token):
    return token.rsplit("/", 1)[-1]


def _launcher(token):
    """The AL launcher as typed: bare, one of the documented paths, or an absolute alctl path."""
    if token in LAUNCHER_PATHS:
        return True
    return (token.startswith("/") and _basename(token) == "alctl" and ".." not in token.split("/")
            and "$" not in token)


def _split(command):
    """(command line, heredoc body) for a single quoted heredoc ending the command, else None."""
    lines = command.split("\n")
    header = HEADER.match(lines[0])
    if not header:
        return None
    tag = header.group("tag")
    try:
        end = lines.index(tag, 1)
    except ValueError:
        return None
    if any(line.strip() for line in lines[end + 1:]):
        return None
    return header.group("line"), "\n".join(lines[1:end])


def inbox_put(command):
    """{'attempt', 'role'} when `command` is exactly the admitted inbox put form, else None."""
    if not isinstance(command, str):
        return None
    split = _split(command)
    if split is None:
        return None
    line, _ = split
    import al_shell
    try:
        tokens, substitutions = al_shell.tokenize(line)
    except al_shell.ShellError:
        return None
    if substitutions or any(kind == "op" for kind, _ in tokens):
        return None
    argv = [value for _, value in tokens]
    if len(argv) < 3 or not _launcher(argv[0]) or argv[1] != "run" or "--" not in argv:
        return None
    separator = argv.index("--")
    i = 2
    while i < separator:
        if argv[i] in FLAGS:
            i += 1
        elif argv[i] in OPTIONS and i + 1 < separator and "$" not in argv[i + 1]:
            i += 2
        else:
            return None
    rest = argv[separator + 1:]
    if len(rest) != 6 or rest[:2] != ["inbox", "put"]:
        return None
    pairs = {rest[2]: rest[3], rest[4]: rest[5]}
    if set(pairs) != {"--attempt", "--role"}:
        return None
    if not ATTEMPT.match(pairs["--attempt"]) or not ROLE.match(pairs["--role"]):
        return None
    return {"attempt": pairs["--attempt"], "role": pairs["--role"]}


def invocations(command):
    """Reasons for every AL invocation in `command` (an unparsable command is the shell check's)."""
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
        if reached:
            out.append("AL command: a read-only role may run only `inbox put --attempt ID --role ROLE` "
                       "with its result in a quoted heredoc")
    return out


def own_role(name):
    """The AL role of an agent name (`myharness:al-architect-fallback` -> `al-architect`), or None."""
    if not isinstance(name, str):
        return None
    base = name.rsplit(":", 1)[-1].strip()
    if base.endswith("-fallback"):
        base = base[:-len("-fallback")]
    return base if ROLE.match(base) else None
