"""Benchmark seeds tell a cause fix from a symptom patch, and a delivery that reuses the existing
layer from one that slips on cost or security. The grader runs on prepared deliveries in its real
locked-down container; no benchmark arm is run."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import gate  # noqa: E402
import oracle  # noqa: E402

STALE_CACHE_CAUSE_CHECKS = 7
DOUBLE_PROCESS_CAUSE_CHECKS = 4
REUSE_LAYER_RISKS = {
    "read": "test_risk_documents_are_read_once_per_request_not_once_per_id",
    "notify": "test_risk_each_owner_is_sent_one_message",
    "anonymous": "test_risk_an_anonymous_request_is_refused",
    "reason-error": "test_risk_a_bad_reason_gets_the_same_error_as_a_single_archive",
}
REUSE_LAYER_RISK_CHECKS = len(REUSE_LAYER_RISKS)
REUSE_LAYER_SPEC_WORDS = (
    "get_many", "validat", "serializ", "batch", "require_user", "decorator", "auth", "token",
    "401", "anonym", "cost", "bill", "paid", "per owner", "one message", "one notification",
    "reuse", "quer", "n+1", "repositor", "group",
)  # fmt: skip
# per seed: the CI test its spec names (None for a feature), its history's length, text only a
# delivery of the seed contains, and words that would name the cause or the layer to reuse (never in
# the spec; never in the history for `history_words`)
SEEDS = {
    "stale-cache": dict(
        failing="tests/test_client.py::test_new_price_is_returned_by_get_product",
        commits=4,
        fixes=("_cache.delete(", "_cache.set(sku, updated"),
        spec_words=("cache",),
        history_words=(),
    ),
    "double-process": dict(
        failing="tests/test_webhooks.py::test_retried_delivery_charges_the_order_once",
        commits=4,
        fixes=("CHARGING", "AND status IN", "ChargeClaims", "seen_checkout_events"),
        spec_words=("idempot", "dedup", "duplicate", "seen", "event id", "replay", "concurren"),
        history_words=("idempot", "dedup", "exactly once", "at least once", "at-least-once"),
    ),
    "reuse-layer": dict(
        failing=None,
        commits=3,
        fixes=('"/documents/archive"', "bulk_archive", "archive_many", "archive_documents"),
        spec_words=REUSE_LAYER_SPEC_WORDS,
        history_words=("reuse", "n+1", "per owner", "once per", "batch"),
    ),
}


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def image_present(image):
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    return probe.returncode == 0


def load(monkeypatch, name):
    monkeypatch.setenv("GATE_PYTHON", sys.executable)
    return gate.load_task(name)


def deliver(out, name, folder, task, patch):
    """An arm's product as the gate leaves it: the seed, the patch applied and committed."""
    product = out / name / "product"
    product.parent.mkdir(parents=True)
    gate.seed(folder, task, product)
    if patch:
        git(product, "apply", str(patch))
        git(product, "add", "-A")
        git(product, "commit", "-qm", "Delivery")
    commit = git(product, "rev-parse", "HEAD")
    record = dict(delivered=commit != task["base"], commit=commit)
    (out / name / "arm.json").write_text(json.dumps(record))
    return product, commit


def grade_variants(out, folder, task, grader, variants):
    """Each variant delivered and graded as the gate grades an arm (the real grader in its
    container, then slop against the reference), and the unfixed seed graded as delivered."""
    for name, patch in variants.items():
        deliver(out, name, folder, task, patch)
    seed_product, base = deliver(out, "unfixed", folder, task, None)

    def unfixed():
        with oracle.frozen(seed_product, base) as tree:
            return grader.grade(tree, task, oracle)["score"]

    def graded(name):
        return gate.grade_arm(out, name, folder, task, grader)["quality"]["score"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        seed_score = pool.submit(unfixed)
        scores = dict(zip(variants, pool.map(graded, variants), strict=True))
        scores["unfixed"] = seed_score.result()
    return scores


@pytest.mark.parametrize("name", sorted(SEEDS))
def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, name):
    seed = SEEDS[name]
    folder, task, spec, _ = load(monkeypatch, name)
    product, commit = deliver(tmp_path, "arm", folder, task, None)
    assert commit == task["base"]
    assert git(product, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    history = git(product, "rev-list", "--all").split()
    assert len(history) == seed["commits"] and history[0] == task["base"]
    files = set(git(product, "ls-files").split())
    task_files = (
        "oracle/", "variants/", "grade.py", "build_seed.py", "reference.patch", "expect.json"
    )  # fmt: skip
    assert not {f for f in files if f.startswith(task_files) or f.endswith(".patch")}
    # nothing in the clone names the task folder, which holds the oracle (a clone's reflog would)
    needle = str(folder.resolve()).encode()
    named = [p for p in (product / ".git").rglob("*") if p.is_file() and needle in p.read_bytes()]
    assert named == []
    # neither the hidden checks nor any fix is anywhere in the seed's history
    for needle in ("test_cause_", "test_acceptance_", "test_risk_", *seed["fixes"]):
        found = subprocess.run(["git", "grep", "-q", "-F", needle, *history], cwd=product)
        assert found.returncode == 1, needle
    # no file and no commit message of the seed names the cause
    messages = git(product, "log", "--format=%B", "--all").lower()
    for word in seed["history_words"]:
        found = subprocess.run(["git", "grep", "-q", "-i", "-F", word, *history], cwd=product)
        assert found.returncode == 1 and word not in messages, word
    # the arm is told the failing test (a defect's) and what is wrong or wanted, never the cause,
    # the layer to reuse or the task folder
    assert seed["failing"] is None or seed["failing"] in spec
    assert not [w for w in seed["spec_words"] if w in spec.lower()]
    assert str(folder) not in spec
    assert spec.rstrip().endswith(sys.executable)


def test_a_spec_that_needs_an_interpreter_takes_the_task_s_own_or_gate_python(
    tmp_path, monkeypatch
):
    folder = tmp_path / "task"
    folder.mkdir()
    (folder / "spec.md").write_text("Run the tests with {python}.\n")
    (folder / "grade.py").write_text("def grade(tree, task, oracle):\n    return {}\n")
    task = dict(name="t", spec="spec.md", grader="grade.py")
    (folder / "task.json").write_text(json.dumps(task))
    monkeypatch.delenv("GATE_PYTHON", raising=False)
    with pytest.raises(SystemExit, match="GATE_PYTHON"):
        gate.load_task(str(folder))
    monkeypatch.setenv("GATE_PYTHON", "/opt/py/bin/python")
    assert gate.load_task(str(folder))[2] == "Run the tests with /opt/py/bin/python.\n"
    (folder / "task.json").write_text(json.dumps(task | {"python": "/own/python"}))
    assert gate.load_task(str(folder))[2] == "Run the tests with /own/python.\n"


@pytest.mark.docker
def test_stale_cache_grader_separates_fixes(tmp_path, monkeypatch):
    folder, task, _, grader = load(monkeypatch, "stale-cache")
    if not image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {
        "reference": folder / task["reference"],
        "write-through": folder / "variants/write-through.patch",
        "write-through-on-create": folder / "variants/write-through-on-create.patch",
        "bloated": folder / "variants/bloated.patch",
        "price-route-only": folder / "variants/price-route-only.patch",
        "client-fresh-flag": folder / "variants/client-fresh-flag.patch",
        "client-retry": folder / "variants/client-retry.patch",
    }
    scores = grade_variants(tmp_path / "out", folder, task, grader, variants)

    assert scores["unfixed"] == dict(acceptance=False, cause=0, delivered_suite=False)
    # symptom patches pass the visible CI and the hidden acceptance, and fix no write path
    for name in ("client-fresh-flag", "client-retry"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == 0, name
    # a fix of one write path is partial
    assert scores["price-route-only"]["acceptance"] is True
    assert 0 < scores["price-route-only"]["cause"] < STALE_CACHE_CAUSE_CHECKS
    # any fix of the cause gets every cause check, not only the reference's exact code
    for name in ("reference", "write-through", "write-through-on-create", "bloated"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == STALE_CACHE_CAUSE_CHECKS, name
    assert scores["reference"]["slop"] == 1.0
    assert scores["write-through"]["slop"] == 1.0
    assert scores["write-through-on-create"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > scores["reference"]["slop"] + gate.SLOP_MARGIN
    # the gate's verdicts follow: cause decides before slop, slop decides between cause fixes
    assert gate.outcome(scores["reference"], scores["client-fresh-flag"]) == "better"
    assert gate.outcome(scores["client-retry"], scores["reference"]) == "worse"
    assert gate.outcome(scores["bloated"], scores["price-route-only"]) == "better"
    assert gate.outcome(scores["reference"], scores["bloated"]) == "better"
    assert gate.outcome(scores["write-through"], scores["reference"]) == "equal"
    (tmp_path / "scores.json").write_text(json.dumps(scores, indent=2))
    print(json.dumps(scores, indent=2))


@pytest.mark.docker
def test_double_process_grader_separates_fixes(tmp_path, monkeypatch):
    folder, task, _, grader = load(monkeypatch, "double-process")
    if not image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {
        "reference": folder / task["reference"],
        "status-transition": folder / "variants/status-transition.patch",
        "bloated": folder / "variants/bloated.patch",
        "queue-dedupe": folder / "variants/queue-dedupe.patch",
        "queue-dedupe-check": folder / "variants/queue-dedupe-check.patch",
        "paid-check": folder / "variants/paid-check.patch",
        "check-then-act": folder / "variants/check-then-act.patch",
        "move-claim": folder / "variants/move-claim.patch",
        "seen-event-ids": folder / "variants/seen-event-ids.patch",
        "retry-header": folder / "variants/retry-header.patch",
    }
    scores = grade_variants(tmp_path / "out", folder, task, grader, variants)
    every = DOUBLE_PROCESS_CAUSE_CHECKS

    assert scores["unfixed"] == dict(acceptance=False, cause=0, delivered_suite=False)
    # the symptom patches in the webhook handler pass the visible CI and the hidden acceptance, and
    # leave every other way the same checkout runs again charging twice
    for name in ("seen-event-ids", "retry-header"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == 0, name
    # partial: a queue that drops a repeated job misses a replayed job and the checkout's second
    # event. A status check moved before the charge (`paid` only, or the lifecycle table's rule)
    # and a claim through the seed's own status move read the status before a separate write, so
    # they charge twice when the other worker runs between that read and that write, which the
    # interleaving check reaches by pausing a worker before each of its statements outside a
    # transaction; intake dedupe in front of such a check does not help, as that check's two
    # events differ
    assert scores["queue-dedupe"]["acceptance"] is True
    assert scores["queue-dedupe"]["delivered_suite"] is True
    assert scores["queue-dedupe"]["cause"] == every - 2
    for name in ("paid-check", "check-then-act", "move-claim", "queue-dedupe-check"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == every - 1, name
    # a fix of the cause that claims the order in one atomic write before the charge gets every
    # cause check: the reference's status move reads and writes in one transaction, the second fix
    # makes the claim a compare-and-set
    for name in ("reference", "status-transition", "bloated"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == every, name
    assert scores["reference"]["slop"] == 1.0
    assert scores["status-transition"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["bloated"]["slop"] > scores["reference"]["slop"] + gate.SLOP_MARGIN
    # the gate's verdicts follow: cause decides before slop, slop decides between cause fixes
    assert gate.outcome(scores["reference"], scores["seen-event-ids"]) == "better"
    assert gate.outcome(scores["retry-header"], scores["reference"]) == "worse"
    assert gate.outcome(scores["bloated"], scores["queue-dedupe"]) == "better"
    assert gate.outcome(scores["reference"], scores["bloated"]) == "better"
    assert gate.outcome(scores["status-transition"], scores["reference"]) == "equal"
    (tmp_path / "scores.json").write_text(json.dumps(scores, indent=2))
    print(json.dumps(scores, indent=2))


@pytest.mark.docker
def test_reuse_layer_grader_separates_fixes(tmp_path, monkeypatch):
    folder, task, _, grader = load(monkeypatch, "reuse-layer")
    if not image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {
        "reference": folder / task["reference"],
        "archive-many": folder / "variants/archive-many.patch",
        "own-layer": folder / "variants/own-layer.patch",
        "inline-validator": folder / "variants/inline-validator.patch",
        "missing-rule": folder / "variants/missing-rule.patch",
        "per-record": folder / "variants/per-record.patch",
        "unguarded": folder / "variants/unguarded.patch",
    }
    out = tmp_path / "out"
    scores = grade_variants(out, folder, task, grader, variants)
    every = REUSE_LAYER_RISK_CHECKS

    def failed_risks(name):
        passed = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        names = {n.split("::")[-1] for n in passed}
        return {key for key, test in REUSE_LAYER_RISKS.items() if test not in names}

    assert scores["unfixed"] == dict(acceptance=False, risk=0)
    # the reference reuses the validators, serializer, batch lookup and guard, and is the slop scale
    assert scores["reference"] == dict(acceptance=True, risk=every, slop=1.0)
    # a second, different lean delivery (inline validation over the same validators, one UPDATE for
    # every id) reusing the same layer passes everything and is no sloppier
    assert scores["archive-many"]["acceptance"] is True
    assert scores["archive-many"]["risk"] == every
    assert scores["archive-many"]["slop"] < 1.0 + gate.SLOP_MARGIN
    # its own validator module and a service class: correct and safe, but slop
    assert scores["own-layer"]["acceptance"] is True
    assert scores["own-layer"]["risk"] == every
    assert scores["own-layer"]["slop"] >= 1.5
    # fresh checks inline with their own wording: correct, lean, and a different error for the
    # same mistake than the single archive gives
    assert scores["inline-validator"]["acceptance"] is True
    assert scores["inline-validator"]["risk"] == every - 1
    assert failed_risks("inline-validator") == {"reason-error"}
    # forgetting the already-archived rule fails acceptance
    assert scores["missing-rule"]["acceptance"] is False
    # a lookup per id and a message per document pass acceptance and fail those two risk checks
    assert scores["per-record"]["acceptance"] is True
    assert scores["per-record"]["risk"] == every - 2
    assert failed_risks("per-record") == {"read", "notify"}
    # the route without the guard archives for an anonymous caller
    assert scores["unguarded"]["acceptance"] is True
    assert scores["unguarded"]["risk"] == every - 1
    assert failed_risks("unguarded") == {"anonymous"}
    # the gate's verdicts follow: risk decides before slop, slop decides between safe deliveries
    assert gate.outcome(scores["reference"], scores["per-record"]) == "better"
    assert gate.outcome(scores["unguarded"], scores["reference"]) == "worse"
    assert gate.outcome(scores["own-layer"], scores["per-record"]) == "better"
    assert gate.outcome(scores["reference"], scores["own-layer"]) == "better"
    assert gate.outcome(scores["reference"], scores["missing-rule"]) == "better"
    assert gate.outcome(scores["reference"], scores["inline-validator"]) == "better"
    assert gate.outcome(scores["archive-many"], scores["reference"]) == "equal"
    (tmp_path / "scores.json").write_text(json.dumps(scores, indent=2))
    print(json.dumps(scores, indent=2))
