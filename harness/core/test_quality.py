"""Model-free test quality signals: catch weak, self-mocking, or missing-concurrency tests (#327).

Runs quickly on every reviewed diff even when `--mutants` is off, and surfaces cited questions
to the reviewer (never hard blocks):
- `weak_or_mocked_test`: a newly added test has zero assertions, asserts only on mock calls
  without checking observable outputs/state, or mocks/patches a changed production symbol;
- `untested_concurrency`: a diff adds locking, transactions, or atomic status transitions for
  a concurrency/ordering request, yet no added or modified test exercises concurrency.
"""

import ast
import re

from . import context, coordination, untrusted
from . import files as classify
from .coordination import added_lines

KINDS = ("weak_or_mocked_test", "untested_concurrency")
QUESTIONS = {
    "weak_or_mocked_test": (
        "test lacks observable assertions or mocks the changed unit: does it prove real behavior?"
    ),
    "untested_concurrency": (
        "adds lock/transaction/CAS for a concurrency request with no concurrent test: add one?"
    ),
}
SECTION_LIMIT = 10
TEXT_CHARS = 160

SYNC_CODE = re.compile(
    r"\b(Lock|RLock|Semaphore|Condition|FOR\s+UPDATE|BEGIN\s+IMMEDIATE|compare_and_swap|"
    r"atomic|threading\.Lock|asyncio\.Lock)\b"
)
CONCURRENT_TEST = re.compile(
    r"\b(Thread|ThreadPoolExecutor|ProcessPoolExecutor|Barrier|asyncio\.gather|"
    r"concurrent\.futures|multiprocessing|Promise\.all)\b"
)
ASSERT_CALL = re.compile(
    r"^(assert\w*|raises|warns|deprecated_call|expect|fail|equal|strictEqual|deepEqual)$",
    re.IGNORECASE,
)
MOCK_ASSERT = re.compile(r"^assert_(called|not_called|any_call|has_calls)")
PATCH_NAMES = {"patch", "monkeypatch", "setattr"}


def _sig(kind, path, line, text):
    return dict(kind=kind, path=path, line=line, text=text.strip()[:TEXT_CHARS])


def _inspect_py_test(node, changed_prod_names):
    """Return a concrete weakness reason string for one Python test function, or None."""
    has_real_assert = False
    has_mock_assert = False
    patches_changed = None

    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            has_real_assert = True
        elif isinstance(sub, ast.Call):
            f = sub.func
            attr = (
                f.attr
                if isinstance(f, ast.Attribute)
                else (f.id if isinstance(f, ast.Name) else "")
            )
            if MOCK_ASSERT.match(attr):
                has_mock_assert = True
            elif ASSERT_CALL.match(attr):
                has_real_assert = True
            if attr in PATCH_NAMES and sub.args:
                for arg in sub.args[:2]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        leaf = arg.value.rsplit(".", 1)[-1]
                        if leaf in changed_prod_names:
                            patches_changed = arg.value
        elif isinstance(sub, ast.With):
            for item in sub.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call):
                    f = expr.func
                    attr = (
                        f.attr
                        if isinstance(f, ast.Attribute)
                        else (f.id if isinstance(f, ast.Name) else "")
                    )
                    if attr in ("raises", "assertRaises", "warns"):
                        has_real_assert = True

    if not has_real_assert and has_mock_assert:
        return f"`{node.name}` asserts only mock calls without checking observable behavior"
    if not has_real_assert:
        return f"`{node.name}` has no assertions"
    if patches_changed:
        return f"`{node.name}` patches changed symbol `{patches_changed}`"
    return None


def scan(store, repo, base, commit, request="", new=None, old=None):
    """Static test-quality signals for the change from `base` to `commit`."""
    added = added_lines(repo, base, commit)
    if not added:
        return []
    new = new or context.Graph(store, repo, commit)
    old = old or context.Graph(store, repo, base)

    changed_prod_lines = [
        (p, n, t) for p, n, t in added if classify.is_source(p) and not classify.is_test(p)
    ]
    changed_test_lines = [(p, n, t) for p, n, t in added if classify.is_test(p)]

    changed_prod_names = set()
    prod_lines_by_path = {}
    for p, n, _ in changed_prod_lines:
        prod_lines_by_path.setdefault(p, set()).add(n)
    for p, nums in prod_lines_by_path.items():
        for s in new.by_path.get(p, []):
            if not s.test and any(s.line <= n <= s.end for n in nums):
                changed_prod_names.add(s.name)

    signals = []
    test_lines_by_path = {}
    for p, n, _ in changed_test_lines:
        test_lines_by_path.setdefault(p, set()).add(n)

    for path, nums in sorted(test_lines_by_path.items()):
        if not path.endswith(".py"):
            continue
        text = new.text(path)
        if not text:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            continue
        old_test_names = {s.name for s in old.by_path.get(path, []) if s.test}
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.lower().startswith("test"):
                continue
            if node.name in old_test_names:
                continue  # inspect newly added test functions only
            if not any(node.lineno <= n <= (node.end_lineno or node.lineno) for n in nums):
                continue
            reason = _inspect_py_test(node, changed_prod_names)
            if reason:
                signals.append(_sig("weak_or_mocked_test", path, node.lineno, reason))

    if coordination.ORDERING.search(request or ""):
        sync_hit = next(((p, n, t) for p, n, t in changed_prod_lines if SYNC_CODE.search(t)), None)
        if sync_hit:
            has_conc_test = any(CONCURRENT_TEST.search(t) for _, _, t in changed_test_lines)
            if not has_conc_test:
                p, n, t = sync_hit
                signals.append(
                    _sig(
                        "untested_concurrency",
                        p,
                        n,
                        f"synchronization `{t.strip()[:80]}` has no concurrent test in diff",
                    )
                )

    return sorted(signals, key=lambda s: (KINDS.index(s["kind"]), s["path"], s["line"]))


def evidence(sigs, limit=10):
    rows = [
        f"- {s['path']}:{s['line']} {s['kind']} — {QUESTIONS[s['kind']]} `{s['text']}`"
        for s in sigs[:limit]
    ]
    if len(sigs) > limit:
        rows.append(f"- … {len(sigs) - limit} more")
    return "\n".join(rows)


def reviewer_section(sigs):
    if not sigs:
        return ""
    return (
        "## Test quality signals (Harness, from the diff)\n"
        "Each is a question for you, not a finding.\n\n"
        + untrusted.data(evidence(sigs, SECTION_LIMIT))
    )
