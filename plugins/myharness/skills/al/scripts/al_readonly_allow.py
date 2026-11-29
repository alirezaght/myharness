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
