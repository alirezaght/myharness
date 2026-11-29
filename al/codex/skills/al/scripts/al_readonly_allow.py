"""The read-only role's shell allowlist: only read-only programs in safe forms run.

The read-only guard used to deny known writers and allow everything else; an unknown program
(`ksh -c`, `python3 script.py`, `curl -o`, `make`, `./anything`) wrote freely. Every command
node (pipelines, loops, `sh -c` programs and substitutions included) must now name a program on
this list by its bare name, in its safe form:

* plain readers: cat, head, tail, wc, ls, stat, du, cut, tr, nl, column, fold, expand,
  unexpand, od, cmp, comm, paste, strings, rev, seq, echo, printf, true, false, pwd,
  basename, dirname, realpath, readlink, which, date, test, read (a loop's `read NAME`),
  sha256sum, shasum, md5, grep/egrep/fgrep;
* restricted forms: `uniq` (at most one file), `sort` (no -o/--output/--compress-program),
  `diff` (no --output), `file` (no -C/--compile), `tree` (no -o), `rg` (no --pre or
  --hostname-bin), `jq`, `find` (no -exec, -execdir, -ok, -okdir, -delete, -fprint*, -fls),
  `sed -n` with print-only addresses (`10,20p`, `/re/p`), and read-only `git` subcommands
  (log, show, diff, status, ls-files, ls-tree, cat-file, rev-parse, blame, grep, merge-base,
  describe, and `branch` listing forms) without --output, external diff, textconv or filters.

Deliberately absent: interpreters (python, node, ruby, perl, awk), shells other than the sh/bash
-c programs AL parses, build and package tools, network tools, editors, archivers, `less`, `xargs`
and `tee`. A program given by path (`./x`, `/tmp/x/cat`) is refused. Output redirects are refused
except to /dev/null. Environment assignments are limited to locale, time zone and display ones.
Stdlib only: the hook imports it without AL's runtime."""
import contextlib
import re

PLAIN = {"cat", "head", "tail", "wc", "ls", "stat", "du", "cut", "tr", "nl", "column", "fold", "expand",
         "unexpand", "od", "cmp", "comm", "paste", "strings", "rev", "seq", "echo", "printf", "true", "false",
         "pwd", "basename", "dirname", "realpath", "readlink", "which", "date", "test", "read", "sha256sum",
         "shasum", "md5", "grep", "egrep", "fgrep"}
RESTRICTED = {"uniq", "sort", "diff", "file", "tree", "rg", "jq", "find", "sed", "git"}
ALLOWED = PLAIN | RESTRICTED
ENVIRONMENT = re.compile(r"(LC_[A-Z_]+|LANG|LANGUAGE|TZ|NO_COLOR|TERM|COLUMNS|LINES)\Z")
GIT_READ = {"log", "show", "diff", "status", "ls-files", "ls-tree", "cat-file", "rev-parse", "blame", "grep",
            "merge-base", "describe", "branch"}
GIT_REFUSED = ("--output", "--ext-diff", "--textconv", "--filters", "--open-files-in-pager")
BRANCH_READ = {"--list", "-l", "--show-current", "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose",
               "--no-color", "--color"}
FIND_REFUSED = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
FIND_OPERANDS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-type",
                 "-xtype", "-size", "-maxdepth", "-mindepth", "-mtime", "-mmin", "-atime", "-amin", "-ctime",
                 "-cmin", "-newer", "-anewer", "-cnewer", "-newermt", "-user", "-group", "-uid", "-gid", "-perm",
                 "-links", "-inum", "-samefile", "-fstype", "-printf"}
SED_ADDRESS = r"(?:\d+|\$|/[^/\n]*/)"
SED_PRINT = re.compile(r"\s*" + SED_ADDRESS + r"(?:\s*,\s*" + SED_ADDRESS + r")?\s*p\s*\Z")
HINT = ("The read-only allowlist: cat, head, tail (tail -n +1 FILE... prints several files with headers), wc, ls, "
        "stat, du, cut, grep, rg, jq, find (no -exec/-delete), sed -n 'N,Mp', sort/uniq/diff without output files, "
        "file, tree, echo/printf, and read-only git (log, show, diff, status, ls-files, ls-tree, cat-file, rev-parse, "
        "blame, grep, branch --list); pipes and simple for/while loops of these (for f in a b; do wc -l \"$f\"; "
        "done). Inline interpreters such as python3 -c, build tools, editors and programs given by path are "
        "refused; use jq or the Read/Grep tools instead.")


class _KeepPath:
    """Stands in for PurePosixPath while parsing: the executable keeps the path it was given."""

    def __init__(self, value):
        self.name = str(value)


@contextlib.contextmanager
def _paths_kept():
    import al_shell_wrappers as W
    original = W.PurePosixPath
    W.PurePosixPath = _KeepPath
    try:
        yield
    finally:
        W.PurePosixPath = original


def nodes(command):
    """Every command node of `command` with its executable exactly as given (or raises ShellError)."""
    import al_shell
    with _paths_kept():
        return al_shell.parse(command)


def _short(option, letter):
    return option.startswith("-") and not option.startswith("--") and letter in option[1:]


def _operands(args):
    return [a for a in args if not a.startswith("-") or a == "-"]


def _sed(args):
    scripts, files, quiet, i = [], [], False, 0
    while i < len(args):
        a = args[i]
        if a in {"-n", "--quiet", "--silent"}:
            quiet = True
        elif a in {"-E", "-r", "--regexp-extended"}:
            pass
        elif a == "-e" and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 1
        elif a.startswith("-") and a != "-":
            return "sed option " + a + " is not a read-only form"
        else:
            files.append(a)
        i += 1
    if not scripts and files:
        scripts.append(files.pop(0))
    if not quiet or not scripts or not all(SED_PRINT.match(s) for s in scripts):
        return "sed runs only as `sed -n 'N,Mp'` (print-only addresses)"
    return None


def _find(args):
    i = 0
    while i < len(args):
        a = args[i]
        if a in FIND_REFUSED:
            return "find " + a + " is not a read-only form"
        i += 2 if a in FIND_OPERANDS else 1
    return None


def _git(args, environment):
    import al_git_policy as G
    if any(name.startswith("GIT_") or name in {"PAGER", "SSH_ASKPASS"} for name in environment):
        return "Git environment overrides are refused"
    try:
        sub, rest = G.parse(args)
    except G.GitError as exc:
        return str(exc)
    if sub not in GIT_READ:
        return "git " + (sub or "") + " is not a read-only subcommand"
    if any(t.startswith(GIT_REFUSED) for t in rest) or (sub == "grep" and any(t.startswith("-O") for t in rest)):
        return "git " + sub + " option executes or writes"
    if sub == "branch":
        listing = "--list" in rest or "-l" in rest
        if any((t.startswith("-") and t not in BRANCH_READ and not t.startswith(("--sort=", "--format=")))
               or (not t.startswith("-") and not listing) for t in rest):
            return "git branch only lists (--list, --show-current, -a, -r, -v)"
    if sub == "cat-file":
        try:
            G.cat_file(rest)
        except G.GitError as exc:
            return str(exc)
    return None


def _node(node):
    argv, environment = node["argv"], node.get("environment") or []
    program = argv[0]
    if "/" in program:
        return "a program given by path (" + program + ") is refused"
    if program not in ALLOWED:
        return "program " + program + " is not on the read-only allowlist"
    if any(not ENVIRONMENT.match(name) for name in environment):
        return "environment assignment " + ", ".join(environment) + " is refused"
    args = argv[1:]
    if program == "uniq" and len(_operands(args)) > 1:
        return "uniq with an output file is refused"
    if program == "sort" and any(a.startswith(("--output", "--compress-program")) or _short(a, "o") for a in args):
        return "sort output options are refused"
    if program == "diff" and any(a.startswith("--output") for a in args):
        return "diff --output is refused"
    if program == "file" and any(a.startswith("--compile") or _short(a, "C") for a in args):
        return "file -C writes a compiled magic file"
    if program == "tree" and any(a == "-o" or a.startswith("-o") for a in args):
        return "tree -o writes a file"
    if program == "rg" and any(a.startswith(("--pre", "--hostname-bin")) for a in args):
        return "rg --pre and --hostname-bin run programs"
    if program == "sed":
        return _sed(args)
    if program == "find":
        return _find(args)
    if program == "git":
        return _git(argv, environment)
    return None


def check(command):
    """Reasons `command` leaves the read-only allowlist ([] when every node is a read-only form)."""
    import al_shell
    try:
        parsed = nodes(command)
    except (al_shell.ShellError, RecursionError) as exc:
        return ["unsupported shell syntax: " + str(exc)]
    out = []
    for node in parsed:
        for op, target in node["redirects"]:
            if op in {">", ">>"} and target != "/dev/null":
                out.append("output redirect to " + target + " is refused")
        if node["argv"] == [":"]:
            continue
        reason = _node(node)
        if reason:
            out.append(reason)
    return out
