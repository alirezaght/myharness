"""Compact one-line and structured reporting of a finished Harness run (#329)."""

import json
import shlex


def killed_of(m):
    return f"{m['killed']}/{m['total']}"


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
        line += "\nopen findings:\n" + "\n".join(f"- {f[:400]}" for f in result["open_findings"])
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
        # which check failed is in the detail; the remedy alone does not say
        which = (
            f" ({n['detail'][:200]})"
            if n["code"] in ("check_unavailable", "reviewer_failed")
            else ""
        )
        line += f"\nnote: {n['code']}{which}: {n['remedy']}"
    return line
