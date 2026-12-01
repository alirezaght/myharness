import importlib.util
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[1] / "benchmarks/native_rollout/qualify.py"
spec = importlib.util.spec_from_file_location("qualify_native", path)
qualify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualify)


def rows():
    return [
        dict(
            arm=arm,
            trial=t,
            phase=p,
            base_tree="base" if p == "build" else "build",
            tree=p,
            model="writer",
            usage_complete=True,
            accepted_seconds=11,
            cohort={
                "image": "sha256:" + "0" * 64,
                "contracts": ["1" * 64, "2" * 64],
                "host": "codex",
                "workload": "fixture",
                "settings": {"model": "writer", "effort": "medium"},
            },
            seconds=10,
            input=100 if arm == "direct" else 80,
            output=10,
            cached=50,
            passed=True,
            mutation_caught=True,
        )
        for arm in ["direct", "native"]
        for t in (1, 2)
        for p in ["build", "maintenance"]
    ]


def test_screen_counts_cache_once_and_rejects_missing_or_failed_trials():
    clean = rows()
    report = qualify.summarize(clean, "direct", "native", 2)
    assert report["functional_and_cost_screen"] == "PASS"
    assert report["trials"][0]["native"]["uncached_plus_output"] == 80
    failed = rows()
    failed[-1]["passed"] = False
    assert qualify.summarize(failed, "direct", "native", 2)["functional_and_cost_screen"] == "HOLD"
    assert (
        qualify.summarize(clean[:-1], "direct", "native", 2)["functional_and_cost_screen"] == "HOLD"
    )
    with pytest.raises(ValueError, match="duplicate"):
        qualify.summarize(clean + [clean[-1]], "direct", "native", 2)


def test_wrong_base_or_slow_candidate_does_not_pass():
    data = rows()
    data[-1].update(base_tree="other", seconds=90)
    result = qualify.summarize(data, "direct", "native", 2)
    assert result["functional_and_cost_screen"] == "HOLD"
    assert "maintenance did not begin at frozen build" in result["reasons"]


def test_usage_gaps_or_invalid_mutation_cannot_qualify():
    data = rows()
    data[-1]["usage_complete"] = False
    report = qualify.summarize(data, "direct", "native", 2)
    assert report["functional_and_cost_screen"] == "HOLD" and report["token_ratio"] is None
    data[-1]["mutation_caught"] = "false"
    with pytest.raises(ValueError):
        qualify.summarize(data, "direct", "native", 2)
