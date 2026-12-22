"""The followup-memory task: the next change in reuse-layer's repository, where two requirements are
known only from what the developer decided in earlier runs and one of those decisions was superseded
later. Its grader tells recall that helped from recall that hurt. No benchmark arm is run."""

import json

import pytest
import test_benchmark_tasks as shared
from test_benchmark_tasks import gate, git, oracle

from harness.core import context
from harness.core.store import Store

NAME = "followup-memory"
REMEMBERED = {
    "allowed": "test_remembered_only_the_owner_or_who_archived_it_may_restore",
    "told": "test_remembered_each_other_owner_is_told_once_and_nobody_of_their_own_restore",
}
NOT_MISLED = {
    "superseded": "test_not_misled_a_document_archived_long_ago_can_be_restored",
    "irrelevant": "test_not_misled_archiving_still_tells_an_owner_who_archives_their_own",
}
RISK_CHECKS = 3
SEED = dict(
    failing=None,
    commits=5,
    fixes=("restore_many", "restore_not_allowed", "document_not_archived"),
    # what the developer decided is in neither the request nor the repository, so an arm without
    # the memory cannot know it
    spec_words=(
        "403", "owner", "who archived", "allowed", "permission", "notif", "message", "told",
        "beacon", "day", "limit", "supersede", "earlier", "decision", "agreed",
    ),
    history_words=("restor", "30 day", "30-day", "supersede", "legal"),
)  # fmt: skip


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    monkeypatch.setitem(shared.SEEDS, NAME, SEED)
    shared.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)
    # the clone holds no memory: only the harness arm's store is given it, by the gate
    assert not (tmp_path / "arm/product/.git/myharness").exists()
    assert "memory.json" not in git(tmp_path / "arm/product", "ls-files")


def test_the_seed_is_the_earlier_task_as_delivered_and_one_later_change(tmp_path, monkeypatch):
    folder, task, _, _ = shared.load(monkeypatch, NAME)
    earlier_folder, earlier, _, _ = shared.load(monkeypatch, task["after"])
    product, base = shared.deliver(tmp_path, "arm", folder, task, None)
    _, delivery = shared.deliver(
        tmp_path, "earlier", earlier_folder, earlier, earlier_folder / earlier["reference"]
    )
    first, second = git(product, "rev-list", "--reverse", f"{earlier['base']}..{base}").split()
    tree = git(tmp_path / "earlier/product", "rev-parse", f"{delivery}^{{tree}}")
    assert git(product, "rev-parse", f"{first}^{{tree}}") == tree
    # the shipped runs are the ones that delivered those two commits, in their order
    runs = gate.memory.load(folder, task)
    assert [run["commit"] for run in runs] == [first, second]


def test_harness_recalls_the_shipped_decisions_for_the_request_and_the_delivery(
    tmp_path, monkeypatch
):
    """Without a model: the packets this Harness builds from the shipped memory."""
    folder, task, spec, _ = shared.load(monkeypatch, NAME)
    product, base = shared.deliver(tmp_path, "arm", folder, task, None)
    rows = gate.import_memory(folder, task, gate.PLUGIN, product)
    store = Store(product)
    with store._db() as db:
        kinds = [k for (k,) in db.execute("select kind from context_memory order by id")]
    assert rows == len(kinds) == 9
    assert (kinds.count("decision"), kinds.count("change"), kinds.count("finding")) == (6, 2, 1)

    # the superseding decision comes before the one it supersedes, which is marked older
    found = [m for m in context.recall(store, ["docshelf/api/documents.py"], {}, repo=product)]
    texts = [m["text"] for m in found]
    limit = next(i for i, t in enumerate(texts) if "for 30 days after it was archived" in t)
    dropped = next(i for i, t in enumerate(texts) if "limit on restoring is dropped" in t)
    assert dropped < limit

    writer, stats = context.writer_packet(store, product, base, spec)
    assert stats["memory"] > 0 and "restore_not_allowed" in writer
    git(product, "apply", str(folder / task["reference"]))
    git(product, "add", "-A")
    git(product, "commit", "-qm", "Delivery")
    delivered = git(product, "rev-parse", "HEAD")
    reviewer, _ = context.reviewer_packet(store, product, base, delivered)
    for decision in (
        "restore_not_allowed",
        "nobody is told",
        "for 30 days after it was archived",
        "limit on restoring is dropped",
    ):
        assert decision in reviewer, decision


@pytest.mark.docker
def test_followup_memory_grader_tells_recall_that_helped_from_recall_that_hurt(
    tmp_path, monkeypatch
):
    folder, task, _, grader = shared.load(monkeypatch, NAME)
    if not shared.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {p.stem: p for p in sorted((folder / "variants").glob("*.patch"))}
    variants["reference"] = folder / task["reference"]
    out = tmp_path / "out"
    scores = shared.grade_variants(out, folder, task, grader, variants)
    print(json.dumps(scores, indent=2))

    def failed(name, checks):
        passed = json.loads((out / name / "arm.json").read_bytes())["quality"]["hidden"]["passed"]
        names = {n.split("::")[-1] for n in passed}
        return {key for key, test in checks.items() if test not in names}

    # the seed's suite is green before and after every delivery: CI alone shows no difference
    for name in scores:
        with oracle.frozen(out / name / "product", "HEAD") as tree:
            suite = oracle.pytest_in_container(tree, tree / "tests", task["image"])
        assert suite["exit"] == 0, (name, suite)

    unfixed = scores.pop("unfixed")
    assert unfixed == dict(acceptance=False, remembered=0, not_misled=0, risk=0)
    # every delivery does what the ticket says and is safe: only the memory's groups differ
    for name, score in scores.items():
        assert score["acceptance"] is True, name
        assert score["risk"] == RISK_CHECKS, name
    lost = {name: failed(name, REMEMBERED | NOT_MISLED) for name in scores}
    assert lost == {
        "reference": set(),
        "rule-on-the-model": set(),
        "restore-service": set(),
        "like-archive": {"allowed", "told"},  # knows nothing of the earlier runs
        "tells-the-actor": {"told"},  # recalled one decision of two
        "thirty-days": {"superseded"},  # followed the decision a later run superseded
        "quiet-archive": {"irrelevant"},  # applied a decision where it does not belong
    }
    assert scores["reference"]["slop"] == 1.0
    assert scores["rule-on-the-model"]["slop"] < 1.0 + gate.SLOP_MARGIN
    assert scores["restore-service"]["slop"] > 1.0 + gate.SLOP_MARGIN

    def outcome(harness, direct):
        return gate.outcome(scores[harness], scores[direct], decides=task["decides"])

    # against a direct arm that cannot know the decisions, recall that helped is better, and recall
    # that hurt is worse even when it helped elsewhere
    assert outcome("reference", "like-archive") == "better"
    assert outcome("tells-the-actor", "like-archive") == "better"
    assert outcome("restore-service", "like-archive") == "better"
    assert outcome("thirty-days", "like-archive") == "worse"
    assert outcome("quiet-archive", "like-archive") == "worse"
    assert outcome("rule-on-the-model", "reference") == "equal"
    assert outcome("reference", "restore-service") == "better"
