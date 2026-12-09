"""Tests for Tier 3 (#320 Gemini/Antigravity hosts, #325 env/sandbox, #329 HostAdapter & eval)
and #319 amended task base preservation."""

import json
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.core import checks, cli, executor, hosts, progress
from harness.core.store import Store

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def make_fake_host(path, host_kind):
    """Create a fake `gemini` or `agy` CLI executable that speaks stream-json."""
    script = textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        from pathlib import Path

        prompt = sys.stdin.read()
        argv = sys.argv[1:]
        calls_file = Path(os.environ["FAKE_CALLS"])
        calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
        is_reviewer = ("--allowed-tools" in argv) or ("--tools" in argv)
        calls.append(dict(argv=argv, role="reviewer" if is_reviewer else "writer", prompt=prompt))
        calls_file.write_text(json.dumps(calls))

        if os.environ.get("FAKE_AUTH_ERR") == "1":
            print(json.dumps(dict(type="error", message="Please login to authenticate")))
            raise SystemExit(1)

        if is_reviewer:
            reply = json.dumps(dict(verdict="APPROVE", findings=[]))
            if {host_kind!r} == "gemini":
                print(json.dumps(dict(type="init", session_id="gem-rev-1")))
                print(json.dumps(dict(type="message", role="assistant", content=reply)))
                print(json.dumps(dict(
                    type="result",
                    status="success",
                    stats=dict(tokens=dict(input=100, cached=20, output=30)),
                )))
            else:
                print(json.dumps(dict(
                    type="result",
                    session_id="agy-rev-1",
                    result=reply,
                    usage=dict(input_tokens=110, cache_read_input_tokens=15, output_tokens=25),
                )))
            raise SystemExit(0)

        # Writer turn: make a small valid edit + test
        Path("calc.py").write_text("def clamp(x):\\n    return 10 if x > 10 else x\\n")
        Path("test_calc.py").write_text(
            "from calc import clamp\\n\\ndef test_clamp():\\n    assert clamp(15) == 10\\n"
        )
        reply = (
            "CHANGE:\\n"
            "- PLACE: calc.py\\n"
            "- OWNER: calc\\n"
            "- CHANGE: clamp values above 10\\n"
            "- REUSE: none\\n"
            "TEST_COMMAND: {sys.executable} -m pytest -q -p no:cacheprovider\\n"
        )
        if {host_kind!r} == "gemini":
            print(json.dumps(dict(type="init", session_id="gem-w-1")))
            print(json.dumps(dict(type="tool_use", tool_id="t1", tool_name="write_file", parameters=dict(file_path="calc.py"))))
            print(json.dumps(dict(type="message", role="assistant", content=reply)))
            print(json.dumps(dict(
                type="result",
                status="success",
                stats=dict(tokens=dict(input=200, cached=50, output=40)),
            )))
        else:
            print(json.dumps(dict(type="tool_use", id="t1", name="write_file", input=dict(path="calc.py"))))
            print(json.dumps(dict(
                type="result",
                session_id="agy-w-1",
                result=reply,
                usage=dict(input_tokens=210, cache_read_input_tokens=40, output_tokens=35),
            )))
    """)
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.parametrize("host_kind", ["gemini", "agy"])
def test_gemini_and_antigravity_hosts_run_end_to_end(tmp_path, monkeypatch, host_kind):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    calls_file = tmp_path / "calls.json"
    monkeypatch.setenv("FAKE_CALLS", str(calls_file))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "calc.py").write_text("def clamp(x):\n    return x\n")
    (repo / "test_calc.py").write_text(
        "from calc import clamp\n\ndef test_clamp():\n    assert clamp(5) == 5\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")

    fake = make_fake_host(tmp_path / f"fake-{host_kind}", host_kind)
    store = Store(repo)
    task = store.create("Add clamp(x): values above 10 become 10.")
    result = executor.Run(
        store, task, repo, host=host_kind, executable=str(fake), home=tmp_path
    ).execute()

    assert result["status"] == "approved"
    assert result["tests"]["passed"] is True
    assert result["usage"]["tokens"] > 0
    assert result["usage"]["breakdown"]["input"] > 0
    assert result["usage"]["breakdown"]["output"] > 0
    calls = json.loads(calls_file.read_text())
    assert [c["role"] for c in calls] == ["writer", "reviewer"]
    # Live progress parsed the edit event from the new host adapter
    records, _, _ = progress.read(store.folder(task))
    assert any(rec.get("kind") == "edit" and "calc.py" in rec.get("text", "") for rec in records)


@pytest.mark.parametrize("host_kind", ["gemini", "agy"])
def test_gemini_and_antigravity_auth_error_is_host_signed_out(tmp_path, monkeypatch, host_kind):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("FAKE_CALLS", str(tmp_path / "calls.json"))
    monkeypatch.setenv("FAKE_AUTH_ERR", "1")
    fake = make_fake_host(tmp_path / f"fake-{host_kind}", host_kind)
    sess = hosts.Session(host_kind, "writer", tmp_path, tmp_path, executable=str(fake))
    with pytest.raises(hosts.Stop) as exc:
        sess.send("hi")
    assert exc.value.code == "host_signed_out"


def test_antigravity_preinvocation_intake_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    hook = json.loads((PLUGIN / "hooks.json").read_text())["myharness-intake"]["PreInvocation"][0]
    event = json.dumps(
        {
            "conversationId": "conv-1",
            "cwd": str(repo),
            "lastUserInput": "/harness Fix the cache race",
            "hookEventName": "PreInvocation",
        }
    )
    done = subprocess.run(
        hook["command"], shell=True, input=event, capture_output=True, text=True, cwd=PLUGIN
    )
    assert done.returncode == 0
    payload = json.loads(done.stdout)
    msg = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Harness recorded this request as task " in msg
    # Non-harness prompt returns empty JSON object for Antigravity
    other = subprocess.run(
        hook["command"],
        shell=True,
        input=json.dumps({"cwd": str(repo), "lastUserInput": "hello"}),
        capture_output=True,
        text=True,
        cwd=PLUGIN,
    )
    assert other.returncode == 0 and json.loads(other.stdout) == {}


def test_generic_secret_env_stripping_and_sandbox_argv():
    env = hosts.agent_env(
        {
            "PATH": "/usr/bin",
            "GEMINI_API_KEY": "secret-gem",
            "GOOGLE_API_KEY": "secret-goog",
            "MY_VENDOR_API_KEY": "secret-1",
            "CUSTOM_WEBHOOK_SECRET": "secret-2",
            "SERVICE_TOKEN": "secret-3",
            "DB_PASSWORD": "secret-4",
            "DATABASE_URL": "postgres://user:pass@host/db",
            "SAFE_FLAG": "keep-me",
        }
    )
    assert env["SAFE_FLAG"] == "keep-me"
    for secret in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "MY_VENDOR_API_KEY",
        "CUSTOM_WEBHOOK_SECRET",
        "SERVICE_TOKEN",
        "DB_PASSWORD",
        "DATABASE_URL",
    ):
        assert secret not in env
    assert checks.sandbox_argv("pytest -q", {}) == ["bash", "-c", "pytest -q"]
    if sys.platform == "darwin":
        argv = checks.sandbox_argv("pytest -q", {checks.SANDBOX_ENV: "1"})
        assert argv[0] == "sandbox-exec" and ".ssh" in argv[2]


def test_rerun_after_amend_reviews_whole_task_diff_against_original_base(tmp_path, monkeypatch):
    """#319: an amended re-run preserves refs/myharness/<task>/start on the same HEAD."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    calls_file = tmp_path / "calls.json"
    monkeypatch.setenv("FAKE_CALLS", str(calls_file))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "a.py").write_text("A = 1\n")
    (repo / "b.py").write_text("B = 1\n")
    (repo / "test_ab.py").write_text("import a, b\n\ndef test_ab():\n    assert a.A and b.B\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")

    fake = tmp_path / "fake-agy"
    fake.write_text(
        textwrap.dedent(f"""\
            #!{sys.executable}
            import json, os, sys
            from pathlib import Path
            prompt = sys.stdin.read()
            argv = sys.argv[1:]
            calls_file = Path(os.environ["FAKE_CALLS"])
            calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
            is_rev = "--tools" in argv
            calls.append(dict(role="reviewer" if is_rev else "writer", prompt=prompt))
            calls_file.write_text(json.dumps(calls))
            if is_rev:
                verdict = "REQUEST_CHANGES" if len([c for c in calls if c["role"] == "reviewer"]) == 1 else "APPROVE"
                findings = [dict(kind="requirement", where="a.py:1", problem="check a")] if verdict != "APPROVE" else []
                print(json.dumps(dict(type="result", session_id="r", result=json.dumps(dict(verdict=verdict, findings=findings)))))
                raise SystemExit(0)
            turn = len([c for c in calls if c["role"] == "writer"])
            if turn == 1:
                Path("a.py").write_text("A = 2\\n")
                Path("b.py").write_text("B = 2\\n")
            else:
                Path("b.py").write_text("B = 3\\n")
            print(json.dumps(dict(type="result", session_id="w", result="TEST_COMMAND: {sys.executable} -m pytest -q -p no:cacheprovider")))
        """)
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)

    store = Store(repo)
    task = store.create("Update A and B.")
    # Run 1 (1 round): edits a.py and b.py, gets REQUEST_CHANGES -> needs_attention
    r1 = executor.Run(
        store, task, repo, host="agy", executable=str(fake), rounds=1, home=tmp_path
    ).execute()
    assert r1["status"] == "needs_attention" and sorted(r1["files"]) == ["a.py", "b.py"]

    # Developer amends and re-runs; writer only tweaks b.py, yet a.py MUST stay in diff & files!
    store.amend(task, "Confirm both a.py and b.py.")
    r2 = executor.Run(
        store, task, repo, host="agy", executable=str(fake), rounds=1, home=tmp_path
    ).execute()
    assert r2["status"] == "approved"
    assert sorted(r2["files"]) == ["a.py", "b.py"]
    reviewers = [c for c in json.loads(calls_file.read_text()) if c["role"] == "reviewer"]
    assert "a.py" in reviewers[-1]["prompt"] and "b.py" in reviewers[-1]["prompt"]


def test_gate_summary_aggregate_and_offline_eval(tmp_path):
    sys.path.insert(0, str(ROOT / "benchmarks/gate"))
    import eval_detectors
    import gate

    for i, (outcome, tok, sec) in enumerate(
        [("better", 1.1, 1.5), ("better", 1.3, 1.8), ("equal", 1.2, 1.6)], 1
    ):
        d = tmp_path / f"r{i}"
        d.mkdir()
        (d / "gate.json").write_text(
            json.dumps(
                dict(
                    task="stale-cache",
                    role="compare",
                    outcome=outcome,
                    within_budget=True,
                    ratio=dict(tokens=tok, seconds=sec),
                    gate="PASS",
                )
            )
        )
    res = gate.summary(
        [tmp_path / "r1", tmp_path / "r2", tmp_path / "r3"], tasks=["stale-cache"], aggregate=True
    )
    assert res["gate"] == "PASS"
    row = res["tasks"]["stale-cache"]
    assert row["count"] == 3 and row["outcome"] == "better"
    assert row["ratio"] == {"tokens": 1.2, "seconds": 1.6}

    # Offline detector evaluator runs cleanly with zero model calls on stale-cache variants
    rows = eval_detectors.evaluate_task(ROOT / "benchmarks/gate/tasks/stale-cache")
    assert rows and all("slop" in row and "risk" in row for row in rows)
    assert cli.main  # sanity import
