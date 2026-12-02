"""Operator replay for #240. Docker must have the recorded immutable verifier image."""

import hashlib
import json
import runpy
import tarfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "plugins/myharness/scripts"
REPORT = HERE / "public-access-v97-2026-12-03.json"
IMAGE = "sha256:b1e0e8e1553596895b5f8a8bd807349236733f7019abb3b2c98913e2ea8edb9e"


def read_archive(report_name):
    report = json.loads((HERE / report_name).read_bytes())
    proof = report["public_replay"]
    archive = HERE / proof["archive"]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == proof["sha256"]
    return tarfile.open(archive, "r:gz")


@pytest.mark.parametrize("phase", ["initial", "maintenance"])
@pytest.mark.parametrize("healthy", [True, False], ids=["healthy", "exited"])
def test_real_startup_controls(tmp_path, monkeypatch, phase, healthy):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    driver = runpy.run_path(str(SCRIPTS / "standard.py"))
    with read_archive(REPORT.name) as fresh:
        fresh.extract("grader/startup-only.json", tmp_path, filter="data")
    contract = tmp_path / "grader/startup-only.json"
    assert hashlib.sha256(contract.read_bytes()).hexdigest() == (
        "8b9445c30e31af35a18bd3ed30d42f96f497f3082eac6eaca63e2d423fee9911"
    )
    product = f"snapshots/governed/{phase}"
    source_report = REPORT.name if healthy else "public-access-v95-2026-12-02.json"
    with read_archive(source_report) as archive:
        for name in json.loads(contract.read_bytes())["sources"]:
            archive.extract(f"{product}/{name}", tmp_path, filter="data")
    check = driver["StartupCheck"](tmp_path / product, contract, IMAGE)
    dispatch = {
        "id": "D2",
        "role": "al-engineer",
        "stage": "writer",
        "prompt": str(tmp_path / "D2-prompt.md"),
    }
    if healthy:
        check(dispatch)
    else:
        with pytest.raises(driver["HostStop"], match="startup FAIL"):
            check(dispatch)
    (receipt,) = (json.loads(p.read_bytes()) for p in tmp_path.glob("D2-startup-*.json"))
    assert receipt["verdict"] == ("PASS" if healthy else "FAIL")
    assert receipt["image"] == IMAGE and len(receipt["snapshot_sha256"]) == 64
    if not healthy:
        (failure,) = receipt["cases"][0]["failures"]
        assert failure["observed"]["error"] == "service exited before completing requests"


def test_measured_comparison_reconciles():
    report = json.loads(REPORT.read_bytes())
    assert len(report["phases"]) == 4
    for phase in ("initial", "maintenance"):
        pair = [r for r in report["phases"] if r["phase"] == phase]
        assert {r["arm"] for r in pair} == {"direct", "governed"}
        assert len({r["request_sha256"] for r in pair}) == 1
        for row in pair:
            grade = row["independent_grade"]["external"]
            assert grade["exit"] == 0 and grade["passed"] == (21 if phase == "initial" else 36)
            if row["arm"] == "governed":
                assert row["al_outcome"]["al_approved"] is False
                tokens = sum(
                    stage[role]["tokens"]["total_tokens"]
                    for stage in row["stages"]
                    for role in ("parent", "role_only")
                )
                assert tokens == row["native_cost"]["tokens"]["total_tokens"]
    for arm, totals in report["costs"]["current"]["per_arm"].items():
        phases = [row for row in report["phases"] if row["arm"] == arm]
        assert (
            sum(row["native_cost"]["tokens"]["total_tokens"] for row in phases)
            == (totals["tokens"]["total_tokens"])
        )

    stages = [stage for row in report["phases"] for stage in row.get("stages", [])]
    lifecycle = report["lifecycle"]["current"]
    assert (
        sum(s["lifecycle"]["all_waits"]["count"] for s in stages) == lifecycle["native_wait_calls"]
    )
    assert (
        sum(s["lifecycle"]["clock_sleeps"]["count"] for s in stages)
        == lifecycle["clock_sleep_calls"]
    )
    for row in report["phases"]:
        timing = row["timing"]
        if row["arm"] == "direct":
            assert 0 < timing["native_writer_seconds"] <= timing["writer_start_to_freeze_seconds"]
        else:
            assert sum(s["wall_seconds"] for s in row["stages"]) == pytest.approx(
                timing["native_dispatch_wall_sum_seconds"]
            )
            assert (
                timing["native_dispatch_wall_sum_seconds"]
                <= timing["whole_protected_workflow_seconds"]
            )
