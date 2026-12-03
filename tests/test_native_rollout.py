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


def test_plain_request_attribution_rejects_missing_or_mismatched_usage(tmp_path, monkeypatch):
    import json

    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "benchmarks/native_rollout")
    )
    from plain_attribution import reconcile

    usage = {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 2}
    (tmp_path / "writer.jsonl").write_text(
        "\n".join(
            map(
                json.dumps,
                [
                    {"type": "thread.started", "thread_id": "trial"},
                    {"type": "turn.completed", "usage": usage},
                ],
            )
        )
    )
    logs = tmp_path / "sessions/2026/12/01"
    logs.mkdir(parents=True)
    (logs / "rollout-trial.jsonl").write_text(
        json.dumps(
            {
                "type": "token_usage_record",
                "payload": {"usage": usage},
            }
        )
    )
    row = {"input": 40, "cached": 30, "output": 2, "usage_complete": False}
    assert reconcile(row, tmp_path, tmp_path / "sessions")["requests"] == [usage]
    assert row["usage_complete"] and not row["recorded_usage_complete"]
    row["cached"] = 31
    with pytest.raises(ValueError, match="meters disagree"):
        reconcile(row, tmp_path, tmp_path / "sessions")
    (tmp_path / "writer.jsonl").write_text(
        json.dumps({"type": "thread.started", "thread_id": "trial"})
    )
    with pytest.raises(ValueError, match="incomplete"):
        reconcile(row, tmp_path, tmp_path / "sessions")


def test_resume_cannot_mix_batching_protocols(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(path.parent))
    from paired import batch_guidance, bind_protocol

    args = SimpleNamespace(plain_pair=True, trials=2, image="same", resume=False)
    guidance = batch_guidance()
    assert "exec_command" in guidance and "On Claude" not in guidance
    digest = bind_protocol(tmp_path, args, guidance)
    args.resume = True
    assert bind_protocol(tmp_path, args, guidance) == digest
    with pytest.raises(ValueError, match="matching recorded"):
        bind_protocol(tmp_path, args, "")


def test_trace_preserves_shell_order_and_excludes_patch_payload(tmp_path, monkeypatch):
    import json

    monkeypatch.syspath_prepend(str(path.parent))
    from batch_trace import inspect

    def trace(cmd):
        entries = [
            {"type": "custom_tool_call", "call_id": "id"},
            {
                "type": "item_completed",
                "item": {
                    "type": "CommandExecution",
                    "command": ["sh", "-c", cmd],
                    "aggregated_output": "Ran 1 test in 0.1s\n\nOK\n",
                    "exit_code": 0,
                },
            },
            {"type": "custom_tool_call_output", "call_id": "id"},
        ]
        logfile = tmp_path / "ledger"
        logfile.write_text("\n".join(json.dumps({"payload": e}) for e in entries))
        return inspect(logfile)[1]

    assert trace("python3 -B -m unittest discover; git apply -") == [["test passed", "edit"]]
    assert trace("git apply - <<'PATCH'\npython3 -B -m unittest discover\nPATCH") == [["edit"]]


def test_resumed_writer_counts_only_new_tokens(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(path.parent / "public-access-2026-12-02"))
    from compare_reviews import writer

    first = {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 5}
    combined = {"input_tokens": 100, "cached_input_tokens": 75, "output_tokens": 12}
    counts = iter([first, combined])

    def execute(args, *, stdout, **kwargs):
        usage = next(counts)
        if usage == combined:
            assert args[-3:] == ["resume", "same-writer", "-"]
        for event in [
            {"type": "thread.started", "thread_id": "same-writer"},
            {"type": "turn.completed", "usage": usage},
        ]:
            stdout.write(json.dumps(event) + "\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("subprocess.run", execute)
    for name in ("build", "maintenance"):
        (tmp_path / name).mkdir()
    one = writer(tmp_path, tmp_path / "build", "build it")
    two = writer(tmp_path, tmp_path / "maintenance", "extend it", one)
    assert two["turn_usage"] == {"input_tokens": 60, "cached_input_tokens": 45, "output_tokens": 7}
    assert one["turn_usage"] == first and two["usage"] == [combined]
