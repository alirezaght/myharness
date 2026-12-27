"""Compact one-line and structured reporting of a finished Harness run (#329)."""

import json
import re
import shlex


def killed_of(m):
    return f"{m['killed']}/{m['total']}"


def verification_status(verification):
    if verification["passed"]:
        return "verification pass" + (" (writer)" if verification.get("source") == "writer" else "")
    if verification.get("env_error"):
        return "verification not run (check environment)"
    suffix = " (also failed on base)" if verification.get("preexisting") else ""
    return "verification failed" + suffix


def compact(result):
    """The one line the conversation sees."""
    m = result.get("mutants") or {}
    t = result.get("tests") or {}
    parts = [
        f"task {result['task']}: {result['status'].upper()}",
        f"{len(result['files'])} file(s) captured (uncommitted in your checkout)",
    ]
    if result.get("size"):
        parts.append(f"+{result['size']['added']}/-{result['size']['removed']} lines")
    if t.get("env_error") and not t.get("passed"):
        # the command could not run here (not found, missing tooling): that is not a failing suite
        tests = f"tests not run (exit {t.get('exit')}: check environment)"
    else:
        tests = f"tests {'pass' if t.get('passed') else 'FAIL' if t else 'not run'}"
    parts.append(tests)
    if verification := result.get("verification"):
        parts.append(verification_status(verification))
    if m:
        parts.append(f"mutants killed {m['killed']}/{m['total']}")
    review = result["review"] or "none"
    if result["status"] == "approved" and review != "APPROVE":
        review += " (removals only)"  # made in a cut round, or listed below
    parts.append(f"review {review}")
    parts.append(
        f"{result['rounds']} writer round(s), {result['usage']['tokens']:,} tokens, "
        f"{result['seconds']:.0f} s"
    )
    line = "; ".join(parts)
    if paths := result.get("possible_concurrent_files"):
        sample = ", ".join(json.dumps(p, ensure_ascii=False) for p in paths[:10])
        more = f" and {len(paths) - 10} more (see result.json)" if len(paths) > 10 else ""
        line += (
            f"\nPossible concurrent edits included in totals: {sample}{more}. "
            "Shell commands or generators can also change files without an edit event."
        )
    if result["open_findings"]:
        line += "\nopen findings:\n" + "\n".join(
            f"- {_finding_excerpt(f)}" for f in result["open_findings"]
        )
    if result.get("removal_candidates"):
        line += "\nremoval candidates (not made):\n" + "\n".join(
            f"- {f[:400]}" for f in result["removal_candidates"]
        )
    if restored := result.get("restore"):
        line += f"\nrestore {restored['to']} ({restored['source']}):"
        if restored["command"]:
            line += f"\n  {restored['command']}"
        if restored["delete"]:
            line += "\n  then delete the files the removal round added: " + " ".join(
                shlex.quote(p) for p in restored["delete"]
            )
    for n in result["notes"]:
        # which check failed, or how much of long lines the reviewer was not shown, is in the
        # detail; the remedy alone does not say
        which = (
            f" ({n['detail'][:200]})"
            if n["code"] in ("check_unavailable", "reviewer_failed", "review_long_lines")
            else ""
        )
        line += f"\nnote: {n['code']}{which}: {n['remedy']}"
    return line


def _finding_excerpt(finding):
    limit = 400
    heading, _, output = finding.partition("\n")
    if not heading.startswith("The test suite fails on your change (`"):
        return finding[:limit]

    summary, trace = [], []
    captured = False
    has_pytest_summary = False
    for row in re.sub(r"\x1b\[[0-9;:]*m", "", output).splitlines():
        if row.startswith(("===", "___")):
            captured = False
            if row.strip("= ") == "short test summary info":
                has_pytest_summary = True
                summary.clear()
        elif row.startswith("---") and row.lstrip("- ").startswith("Captured "):
            captured = True
        elif not captured and row.startswith(("FAILED ", "ERROR ")):
            summary.append(row)
        elif not captured and row.startswith("E   "):
            trace.append(row[1:].strip())

    if not (has_pytest_summary or trace) and not any(
        re.match(r"(?:FAILED|ERROR) \S+\.py::\S", row) for row in summary
    ):
        summary = [row for row in summary if not row.startswith("ERROR ")]
    if not (summary or trace):
        return finding[:limit]
    if summary and all(" - " in row and not row.endswith("...") for row in summary):
        trace = []
    excerpt = "\n".join([heading, *summary, *trace])
    if len(excerpt) > limit and len(summary) > 1:
        # A long reason should not consume the space for the other failed tests.
        entries = [row.partition(" - ") for row in summary]
        remaining = limit - len(heading) - sum(len(name) + 1 for name, _, _ in entries)
        reason_limit = max(0, remaining // len(entries) - len(" - "))
        summary = [
            name + (sep + reason[:reason_limit] if reason_limit else "")
            for name, sep, reason in entries
        ]
        excerpt = "\n".join([heading, *summary, *trace])
    return excerpt[:limit]
