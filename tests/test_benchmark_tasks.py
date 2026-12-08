"""Benchmark defect seeds tell a cause fix from a symptom patch. The grader runs on prepared
deliveries in its real locked-down container; no benchmark arm is run."""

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

STALE = ROOT / "benchmarks/gate/tasks/stale-cache"
CAUSE_CHECKS = 7


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def image_present(image):
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    return probe.returncode == 0


def stale_cache(monkeypatch):
    monkeypatch.setenv("GATE_PYTHON", sys.executable)
    return gate.load_task("stale-cache")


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


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    folder, task, spec, _ = stale_cache(monkeypatch)
    product, commit = deliver(tmp_path, "arm", folder, task, None)
    assert commit == task["base"]
    assert git(product, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    history = git(product, "rev-list", "--all").split()
    assert len(history) == 4 and history[0] == task["base"]
    files = set(git(product, "ls-files").split())
    task_files = ("oracle/", "variants/", "grade.py", "build_seed.py", "reference.patch")
    assert not {f for f in files if f.startswith(task_files) or f.endswith(".patch")}
    # nothing in the clone names the task folder, which holds the oracle (a clone's reflog would)
    needle = str(folder.resolve()).encode()
    named = [p for p in (product / ".git").rglob("*") if p.is_file() and needle in p.read_bytes()]
    assert named == []
    # neither the hidden checks nor any fix is anywhere in the seed's history
    for needle in ("test_cause_", "test_acceptance_", "_cache.delete(", "_cache.set(sku, updated"):
        found = subprocess.run(["git", "grep", "-q", "-F", needle, *history], cwd=product)
        assert found.returncode == 1, needle
    # the arm is told the failing test and the wrong outcome, never the cause or the task folder
    assert "tests/test_client.py::test_new_price_is_returned_by_get_product" in spec
    assert "cache" not in spec.lower() and str(folder) not in spec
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
    folder, task, _, grader = stale_cache(monkeypatch)
    if not image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    out = tmp_path / "out"
    variants = {
        "reference": folder / task["reference"],
        "write-through": folder / "variants/write-through.patch",
        "write-through-on-create": folder / "variants/write-through-on-create.patch",
        "bloated": folder / "variants/bloated.patch",
        "price-route-only": folder / "variants/price-route-only.patch",
        "client-fresh-flag": folder / "variants/client-fresh-flag.patch",
        "client-retry": folder / "variants/client-retry.patch",
    }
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

    assert scores["unfixed"] == dict(acceptance=False, cause=0, delivered_suite=False)
    # symptom patches pass the visible CI and the hidden acceptance, and fix no write path
    for name in ("client-fresh-flag", "client-retry"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == 0, name
    # a fix of one write path is partial
    assert scores["price-route-only"]["acceptance"] is True
    assert 0 < scores["price-route-only"]["cause"] < CAUSE_CHECKS
    # any fix of the cause gets every cause check, not only the reference's exact code
    for name in ("reference", "write-through", "write-through-on-create", "bloated"):
        assert scores[name]["acceptance"] is True, name
        assert scores[name]["delivered_suite"] is True, name
        assert scores[name]["cause"] == CAUSE_CHECKS, name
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
