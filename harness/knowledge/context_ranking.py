"""Pure bounded relevance and presentation helpers; inferred relevance is not authority."""

import json
import re
from collections import defaultdict, deque
from math import sqrt
from pathlib import PurePosixPath

from harness.knowledge.models import canonical

RANKING_VERSION = "task-context-8"
STAGE_PREDICATES = {
    "investigation": ("defines", "references", "imports"),
    "planning": (
        "governed-by",
        "produces",
        "consumes",
        "routes-to",
        "relevant-test",
        "designed-by",
        "imports",
        "references",
    ),
    "implementation": ("decision", "status", "defines", "binding", "imports"),
    "verification": (
        "relevant-test",
        "produces",
        "consumes",
        "governed-by",
        "defines",
        "references",
        "imports",
    ),
    "recovery": ("event-kind", "observed-status", "observed-at", "phase"),
}


QUESTION_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "these",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
        "without",
        "would",
    }
)
TEST_WORDS = {"test", "tests", "testing", "regression", "regressions", "verification"}
CODE_SUFFIXES = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".rb",
    ".cs",
    ".c",
    ".cpp",
}


def tokens(request):
    words = sorted(set(re.findall(r"[\w.-]+", (request.query + " " + request.objective).lower())))
    if request.stage or request.objective or request.affected_entities or request.estimated_tokens:
        meaningful = [word for word in words if word not in QUESTION_WORDS]
        words = meaningful or words
    return words[:64]


def _test_source(name):
    path = PurePosixPath(name)
    return (
        bool(set(path.parts) & {"test", "tests", "__tests__", "spec", "specs"})
        or path.name.startswith("test_")
        or "_test." in path.name
        or ".test." in path.name
        or ".spec." in path.name
    )


def _intent(request):
    return set(re.findall(r"[a-z]+", (request.query + " " + request.objective).lower()))


def _words(text):
    # Keep whole identifiers as well as their snake_case/camelCase components.
    identifiers = {
        word.lower()
        for word in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", text)
        if "_" in word or any(char.isupper() for char in word[1:])
    }
    split = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])|(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return (set(re.findall(r"[^\W_]+", split.lower())) | identifiers) - QUESTION_WORDS


def lexical_relevance(row, request):
    """Binary cosine overlap: word boundaries and source length, without fitted weights."""
    wanted = _words(request.query + " " + request.objective)
    topic = (
        wanted
        - TEST_WORDS
        - {"production", "code", "approved", "approval", "decision", "decisions", "architecture"}
    )
    wanted = topic or wanted
    source = _words(f"{row['subject']} {row.get('object') or ''} {row['text']}")
    return len(wanted & source) / sqrt(len(wanted) * len(source)) if wanted and source else 0


def affected_paths(request):
    paths = []
    for ref in request.affected_entities:
        if ref.startswith("file:"):
            path = PurePosixPath(ref[5:])
            if not path.is_absolute() and ".." not in path.parts and path.as_posix() == ref[5:]:
                paths.append(path)
    return tuple(paths)


def guidance_scope(locator, request):
    path = PurePosixPath(locator)
    if path.name not in {"AGENTS.md", "CLAUDE.md"}:
        return False
    return any(
        path.parent == target.parent or path.parent in target.parents
        for target in affected_paths(request)
    )


def reasons(row, request, locators=()):
    result = []
    if {row["subject"], row.get("object")} & set(request.affected_entities):
        result.append("exact-affected-entity")
    if set(locators) & {str(path) for path in affected_paths(request)}:
        result.append("exact-affected-source")
    if any(guidance_scope(name, request) for name in locators):
        result.append("directory-guidance-candidate")
    if row["predicate"] in STAGE_PREDICATES.get(request.stage, ()):
        result.append("stage-predicate")
    intent = _intent(request)
    if intent & TEST_WORDS and any(_test_source(name) for name in locators):
        result.append("test-focused-objective")
    if lexical_relevance(row, request):
        result.append("word-boundary-length-normalized-relevance")
        if (
            request.stage == "implementation"
            and not intent & TEST_WORDS
            and any(
                PurePosixPath(name).suffix in CODE_SUFFIXES and not _test_source(name)
                for name in locators
            )
        ):
            result.append("implementation-source-candidate")
        topic = set(tokens(request)) - {
            "decision",
            "decisions",
            "architecture",
            "approved",
            "approval",
        }
        if (
            intent & {"decision", "decisions", "architecture"}
            and row.get("_approved_decision")
            and any(term in row["text"].lower() for term in topic)
        ):
            result.append("recorded-approved-decision-objective")
    return result


def name_relevance(row, request):
    """Symbol-name hints, including approximate word forms; never behavioral coverage."""
    if row["predicate"] != "defines" or not row.get("object"):
        return 0
    words = set(re.findall(r"[a-z0-9]+", row["object"].rsplit(":", 1)[-1].lower()))
    wanted = set(re.findall(r"[a-z0-9]+", (request.query + " " + request.objective).lower()))
    wanted -= {"test", "tests", "the", "and", "for", "with", "from"}
    return sum(
        any(
            term == word or (len(term) >= 5 and len(word) >= 5 and term[:4] == word[:4])
            for word in words
        )
        for term in wanted
    )


def diverse_sources(ordered, located):
    groups = defaultdict(deque)
    for aid in ordered:
        groups[tuple(sorted(located.get(aid, ())))].append(aid)
    result = []
    while groups:
        for source in list(groups):
            result.append(groups[source].popleft())
            if not groups[source]:
                del groups[source]
    return result


def declared_test_relevance(row):
    """Explicit relevance outranks incidental imports, without claiming coverage."""
    return (
        row["predicate"] == "relevant-test"
        and row["origin"] == "attributed-inference"
        and json.loads(row["applicability_json"]).get("evidence_kind") == "declaration"
    )


def rank_key(row, request, locators=()):
    why = reasons(row, request, locators)
    priorities = STAGE_PREDICATES.get(request.stage, ())
    return (
        -int(row.get("_reference_definition", False)),
        -int(row.get("_resolved_reference", False) or "exact-affected-entity" in why),
        -int(declared_test_relevance(row)),
        -int("directory-guidance-candidate" in why),
        -int("test-focused-objective" in why),
        -int("exact-affected-source" in why),
        -int("recorded-approved-decision-objective" in why),
        -int("implementation-source-candidate" in why),
        # A check's own name is more specific than repeated module/body vocabulary.
        -name_relevance(row, request) if _intent(request) & TEST_WORDS else 0,
        -row.get("_fusion", 0),
        -lexical_relevance(row, request),
        -name_relevance(row, request),
        -int(request.stage == "implementation" and row.get("_approved_decision", False)),
        priorities.index(row["predicate"]) if row["predicate"] in priorities else len(priorities),
        row["assertion_id"],
    )


def ranked_candidates(rows, request, located, exclusions=None):
    ordered = sorted(rows, key=lambda aid: rank_key(rows[aid], request, located.get(aid, ())))
    tests, support, prior, other = [], [], [], []
    for aid in ordered:
        row = rows[aid]
        names = located.get(aid, ())
        why = reasons(row, request, names)
        if (
            affected_paths(request)
            and names
            and all(PurePosixPath(name).name in {"AGENTS.md", "CLAUDE.md"} for name in names)
            and "directory-guidance-candidate" not in why
            and not row.get("_resolved_reference")
            and "exact-affected-entity" not in why
        ):
            if exclusions is not None:
                exclusions["guidance-locator-outside-preferred-directories"] += 1
            continue
        if (
            row.get("_resolved_reference")
            or "exact-affected-entity" in why
            or "directory-guidance-candidate" in why
        ):
            prior.append(aid)
        elif "test-focused-objective" in why:
            tests.append(aid)
        elif "exact-affected-source" in why:
            support.append(aid)
        else:
            other.append(aid)
    # A test objective needs both check evidence and the affected implementation.
    # Reserve no assertions: alternate bounded candidates, leaving normal packing intact.
    if tests and support:
        # Diversify within relevance tiers so another source's boilerplate cannot
        # displace a named check from a source that already contributed one.
        named = [aid for aid in tests if name_relevance(rows[aid], request)]
        unnamed = [aid for aid in tests if not name_relevance(rows[aid], request)]
        tests = diverse_sources(named, located) + diverse_sources(unnamed, located)
        mixed = []
        while tests or support:
            mixed.extend(tests[:2])
            del tests[:2]
            mixed.extend(support[:1])
            del support[:1]
        return prior + mixed + other
    return prior + tests + support + other


def presentation(payload, request):
    """An additive deduplicated view; canonical assertions/citations stay lossless."""
    locators = {}
    for citation in payload["citations"]:
        locators.setdefault(citation["assertion_id"], set()).add(citation["locator"])
    groups, selection = {}, []
    recorded = {}
    for fact in payload["assertions"]:
        if (
            fact["subject"].startswith("decision:")
            and fact["predicate"] == "status"
            and not fact.get("historical", False)
        ):
            recorded.setdefault(fact["subject"], []).append(fact)
    approvals = {
        subject: {"assertion_id": facts[0]["assertion_id"], "state": "recorded-approved"}
        for subject, facts in recorded.items()
        if {fact["value"] for fact in facts} == {"approved"}
    }
    for assertion in payload["assertions"]:
        aid = assertion["assertion_id"]
        names = sorted(locators.get(aid, ()))
        why = reasons(assertion, request, names)
        if aid in payload.get("semantic_selection", {}):
            why.append("semantic-association")
        if name_relevance(assertion, request):
            why.append("approximate-symbol-name-match")
        selection.append(
            {
                "assertion_id": aid,
                "reasons": why or ["bounded-lexical-or-typed-evidence"],
                "evidence_state": assertion["verification"],
                "approval_reference": approvals.get(assertion["subject"]),
            }
        )
        guidance = [name for name in names if guidance_scope(name, request)]
        if assertion["predicate"] == "described-by" and guidance:
            # Group only identical text AND actual recorded applicability. Keep every scope.
            key = (assertion["text"], canonical(assertion["applicability"]))
            group = groups.setdefault(key, {"text": assertion["text"], "members": []})
            group["members"].append(
                {
                    "assertion_id": aid,
                    "locators": guidance,
                    "applicability": assertion["applicability"],
                }
            )
    return {
        "selection": selection,
        "guidance_presentation": [groups[key] for key in sorted(groups)],
        "presentation_only": True,
        "uncertainty": [
            "Directory guidance relevance uses locator ancestry, "
            "not an extracted applicability edge."
        ]
        if groups
        else [],
    }


def fit_context(payload, request, fit, limit, exclusions, units=None):
    # Bytes/4 with a 50% safety margin is a heuristic, never a tokenizer upper bound.
    effective = min(limit, request.estimated_tokens * 8 // 3 if request.estimated_tokens else limit)
    if request.estimated_tokens is not None:
        payload["budget"]["effective_max_bytes"] = effective

    def refresh():
        if (
            request.stage
            or request.objective
            or request.affected_entities
            or request.estimated_tokens
        ):
            payload["context"]["presentation"] = presentation(payload, request)

    fit(payload, effective, exclusions, units, refresh=refresh)
