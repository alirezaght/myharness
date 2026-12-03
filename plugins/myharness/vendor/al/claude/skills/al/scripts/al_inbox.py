"""Results handed back by dispatched agents without retyping (#195).

A read-only role (the Architect) cannot write files, so it used to return its report inline and
the supervisor retyped it into a file before `planning report` / `review-fresh --file`. The
admitted report was then not byte-for-byte what the Architect validated.

`inbox put --attempt ID --role ROLE` reads the result on standard input and stores it as an
immutable artifact in the run, bound to the exact issued attempt (role, stage and attempt id):

* an attempt this run does not currently await a result for (another attempt, an abandoned or
  saved one) is refused;
* a second put for the same attempt is refused (the first result is immutable);
* a put naming a role other than the dispatched one is refused. The read-only guard admits
  `inbox put` only with the calling agent's own role, and no other AL command.

`planning report`, `review-fresh` and `review-result` take `--from-inbox` (and `al step`
consumes the inbox itself); the stored bytes then go through the same validators as `--file`.
"""
import secrets
import sys
import time

import al_artifacts as A
import al_store
from al_schema import refuse

LIMIT = 4 * 1024 * 1024
KIND = "inbox-result"
ROLES = ("al-architect", "al-designer", "al-engineer", "al-builder", "al-scout")
SAVED = {"fresh": "fresh", "compare": "comparison", "light": "light"}


def role_of(name):
    """The AL role an agent name runs: `myharness:al-architect-fallback` -> `al-architect`."""
    if not isinstance(name, str):
        return None
    base = name.rsplit(":", 1)[-1].strip()
    if base.endswith("-fallback"):
        base = base[:-len("-fallback")]
    return base if base in ROLES else None


def new_attempt():
    return secrets.token_hex(12)


def issued(st):
    """{attempt id: {'role', 'stage', 'attempt'}} for every attempt this run awaits a result for.

    Planning and review attempts are the issued packets' own attempts; writer and Designer
    dispatches of `al step` carry an attempt of their own. A saved, abandoned or superseded
    attempt is not issued."""
    import al_proof_json as J
    out = {}
    dispatches = (st.get("step") or {}).get("dispatches", [])
    # A packet attempt `al step` dispatched is put through the dispatch's own attempt instead.
    driven = {d.get("packet_attempt") for d in dispatches if d.get("packet_attempt")}
    authorship = st.get("planning_authorship")
    if (authorship and not authorship.get("report")
            and (st.get("proof_admission") or {}).get("status") == "pending"):
        attempt = J.read(authorship["attempt"])["attempt_id"]
        if attempt not in driven:
            out[attempt] = {"role": "al-architect", "stage": "planning", "attempt": attempt}
    review = st.get("review") or {}
    for stage, reference in sorted((review.get("attempts") or {}).items()):
        if review.get(SAVED.get(stage, stage)) or stage not in (review.get("packets") or {}):
            continue
        attempt = A.read_json(reference)["attempt_id"]
        if attempt not in driven:
            out[attempt] = {"role": "al-architect", "stage": "review-" + stage, "attempt": attempt}
    for dispatch in dispatches:
        if dispatch.get("status") == "issued":
            out[dispatch["attempt"]] = {"role": dispatch["role"], "stage": dispatch["stage"],
                                        "attempt": dispatch["attempt"]}
    return out


def stored(st, attempt):
    """The stored inbox entry for `attempt`, or None."""
    return (st.get("inbox") or {}).get(attempt)


def put(st, sid, attempt, role, raw):
    """Store `raw` for the issued `attempt` (refusing any other attempt, a second put or another role)."""
    if any(d.get("attempt") == attempt and d.get("delivery")
           for d in (st.get("step") or {}).get("dispatches", [])):
        refuse("inbox put: this attempt was issued for authenticated native final-message delivery")
    current = issued(st)
    if attempt not in current:
        known = ", ".join(v["stage"] + " " + k for k, v in sorted(current.items())) or "none"
        refuse("inbox put: attempt " + str(attempt) + " is not an issued attempt awaiting a result in this run "
               "(issued: " + known + ")")
    if stored(st, attempt):
        refuse("inbox put: attempt " + attempt + " already has its stored result; a result is immutable, "
               "a second put is refused")
    expected = current[attempt]["role"]
    if role_of(role) != expected:
        refuse("inbox put: role " + str(role) + " is not the dispatched role " + expected + " of attempt " + attempt)
    if not raw or len(raw) > LIMIT:
        refuse("inbox put: the result on standard input must be nonempty and at most 4 MiB")
    try:
        raw.decode("utf-8")
    except UnicodeError:
        refuse("inbox put: the result must be UTF-8 text")
    reference = A.snapshot_bytes(sid, raw, KIND, "inbox put --attempt " + attempt)
    entry = {"attempt": attempt, "role": expected, "stage": current[attempt]["stage"], "artifact": reference,
             "at": time.time()}
    st.setdefault("inbox", {})[attempt] = entry
    return entry


def cmd_inbox(a, sid):
    st = al_store.load(sid)
    if a.action == "put":
        raw = sys.stdin.buffer.read(LIMIT + 1)
        entry = put(st, sid, a.attempt, a.role, raw)
        al_store.save(sid, st)
        print("AL · inbox result stored for " + entry["stage"] + " attempt " + entry["attempt"] + " ("
              + entry["role"] + ", sha256 " + entry["artifact"]["sha256"][:12] + "); the supervisor consumes it")
        return
    rows = issued(st)
    for attempt, value in sorted(rows.items()):
        print(value["stage"] + " " + attempt + " " + value["role"] + " · "
              + ("stored" if stored(st, attempt) else "awaiting result"))
    if not rows:
        print("AL · no issued attempt awaits a result")


def consume(st, attempt, stage=None):
    """The stored bytes for `attempt` (refusing a missing one or one of another stage)."""
    entry = stored(st, attempt)
    if not entry:
        refuse("no inbox result is stored for attempt " + str(attempt) + "; the dispatched agent stores it with "
               "`inbox put --attempt " + str(attempt) + " --role ROLE`")
    if stage is not None and entry["stage"] != stage:
        refuse("the inbox result of attempt " + attempt + " belongs to " + entry["stage"] + ", not " + stage)
    return A.read(entry["artifact"])


def current_attempt(st, stage):
    """The issued attempt id of `stage` (planning, review-fresh, review-compare, review-light)."""
    for attempt, value in issued(st).items():
        if value["stage"] == stage:
            return attempt
    refuse("no issued " + stage + " attempt awaits a result; issue its packet first")


def from_inbox_file(a, st, stage):
    """Point `a.file` at the immutable stored inbox result of the current `stage` attempt (`--from-inbox`)."""
    if not getattr(a, "from_inbox", False):
        return
    if getattr(a, "file", None):
        refuse("supply one of --file or --from-inbox")
    attempt = current_attempt(st, stage)
    consume(st, attempt, stage)  # verifies the stored bytes
    a.file = st["inbox"][attempt]["artifact"]["stored_path"]


def review_stage(st, command):
    review = st.get("review") or {}
    if review.get("route") == "light":
        return "review-light"
    return "review-fresh" if command == "review-fresh" else "review-compare"


def register(sub):
    children = sub.add_parser("inbox", help="store a dispatched agent's result for its issued attempt (#195)") \
        .add_subparsers(dest="action", required=True)
    p = children.add_parser("put", help="read the result on standard input; bound to the issued attempt")
    p.add_argument("--attempt", required=True)
    p.add_argument("--role", required=True, help="the dispatched role putting the result (for example al-architect)")
    p.set_defaults(fn=cmd_inbox)
    children.add_parser("status").set_defaults(fn=cmd_inbox)
