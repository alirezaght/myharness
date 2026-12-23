"""Tests for Tier 3 (#320 Gemini/Antigravity hosts, #325 env/sandbox, #329 HostAdapter & eval)
and #319 amended task base preservation."""

import json
import stat
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

from harness.core import checks, cli, executor, hosts, progress, untrusted
from harness.core.store import Store

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def make_fake_host(path, host_kind):
    """Create a fake host CLI executable that speaks the corresponding event format."""
    script = textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        from pathlib import Path

        prompt = sys.stdin.read()
        argv = sys.argv[1:]
        if {host_kind!r} == "agy":
            # Enforce real `agy` CLI flags: no `-p` ordering trap, no `--no-user-config` / `--tools`.
            for bad in ("-p", "--no-user-config", "--tools"):
                if bad in argv:
                    sys.stderr.write(f"flags provided but not defined: {{bad}}\\n")
                    raise SystemExit(2)
            assert argv[argv.index("--input-format") + 1] == "text"
            assert argv[argv.index("--output-format") + 1] == "stream-json"
            perms = json.loads(argv[argv.index("--settings") + 1])["permissions"]
            is_reviewer = "allow" not in perms
        elif {host_kind!r} == "codex":
            is_reviewer = "read-only" in argv
        else:
            is_reviewer = "--allowed-tools" in argv
        calls_file = Path(os.environ["FAKE_CALLS"])
        calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
        calls.append(dict(argv=argv, role="reviewer" if is_reviewer else "writer", prompt=prompt))
        calls_file.write_text(json.dumps(calls))

        if os.environ.get("FAKE_AUTH_ERR") == "1":
            if {host_kind!r} == "gemini":
                print(json.dumps(dict(type="error", message="Please login to authenticate")))
            else:
                print(json.dumps(dict(
                    event="result",
                    result=dict(status="ERROR", error="Please login to authenticate"),
                )))
            raise SystemExit(1)

        if is_reviewer:
            assert not Path("calc.py").exists()
            reply = json.dumps(dict(verdict="APPROVE", findings=[]))
            # FAKE_REVIEW=risk: the first review raises one finding; later reviews approve.
            if os.environ.get("FAKE_REVIEW") == "risk" and [c["role"] for c in calls].count("reviewer") == 1:
                finding = dict(kind="risk", where="calc.py:2", problem="clamp is recomputed.", fix="Inline it.")
                reply = json.dumps(dict(verdict="REQUEST_CHANGES", findings=[finding]))
            if {host_kind!r} == "codex":
                assert "--ignore-rules" in argv and "--ignore-user-config" in argv
                disabled = {{argv[i+1] for i, flag in enumerate(argv) if flag == "--disable"}}
                assert {{"shell_tool", "code_mode_host", "plugins", "hooks", "apps", "unified_exec"}} <= disabled
                print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=reply))))
                print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=20, output_tokens=5))))
                raise SystemExit(0)
            if {host_kind!r} == "agy":
                agent = argv[argv.index("--agent")+1]
                assert "excludeDefaultComponents: true" in Path(".agents/agents", agent + ".md").read_text()
                assert json.loads(argv[argv.index("--settings")+1])["toolPermission"] == "strict"
                if "unavailable-model" in argv:
                    print(json.dumps(dict(event="result", result=dict(status="ERROR", error="model unavailable"))))
                    raise SystemExit(1)
            else:
                config = json.loads((Path(os.environ["GEMINI_CLI_HOME"])/".gemini/settings.json").read_text())
                assert config["tools"]["core"] == [] and not config["admin"]["mcp"]["enabled"]
                assert not config["hooksConfig"]["enabled"]
            if {host_kind!r} == "gemini":
                print(json.dumps(dict(type="init", session_id="gem-rev-1")))
                print(json.dumps(dict(type="message", role="assistant", content=reply)))
                print(json.dumps(dict(
                    type="result",
                    status="success",
                    stats=dict(tokens=dict(input=100, cached=20, output=30)),
                )))
            else:
                print(json.dumps(dict(event="init", init=dict(agent="myharness-review", permission_mode="strict"))))
                print(json.dumps(dict(
                    event="result",
                    result=dict(
                        conversation_id="agy-rev-1",
                        status="SUCCESS",
                        response=reply,
                        usage=dict(input_tokens=110, cache_read_tokens=15, output_tokens=25),
                    ),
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
        if {host_kind!r} == "codex":
            print(json.dumps(dict(type="item.completed", item=dict(type="file_change", changes=[dict(path="calc.py")]))))
            print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=reply))))
            print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=100, output_tokens=30))))
        elif {host_kind!r} == "gemini":
            print(json.dumps(dict(type="init", session_id="gem-w-1")))
            print(json.dumps(dict(type="tool_use", tool_id="t1", tool_name="write_file", parameters=dict(file_path="calc.py"))))
            print(json.dumps(dict(type="message", role="assistant", content=reply)))
            print(json.dumps(dict(
                type="result",
                status="success",
                stats=dict(tokens=dict(input=200, cached=50, output=40)),
            )))
        else:
            # A resumed conversation reports what all its turns used.
            turns = [c["role"] for c in calls].count("writer") if "--resume" in argv else 1
            print(json.dumps(dict(event="init", conversation_id="agy-w-1")))
            print(json.dumps(dict(
                event="step_update",
                step_update=dict(
                    conversation_id="agy-w-1",
                    step_index=2,
                    state="ACTIVE",
                    step_type="tool",
                    tool_name="write_file",
                    tool_info=dict(name="write_file", parameters=dict(Path="calc.py")),
                ),
            )))
            print(json.dumps(dict(
                event="step_update",
                step_update=dict(
                    conversation_id="agy-w-1",
                    step_index=2,
                    state="DONE",
                    step_type="tool",
                    tool_name="write_file",
                    tool_info=dict(name="write_file", parameters=dict(Path="calc.py")),
                ),
            )))
            print(json.dumps(dict(
                event="result",
                result=dict(
                    conversation_id="agy-w-1",
                    status="SUCCESS",
                    response=reply,
                    num_turns=turns,
                    usage=dict(
                        input_tokens=210 * turns,
                        cache_read_tokens=40 * turns,
                        output_tokens=35 * turns,
                    ),
                ),
            )))
    """)
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.parametrize(
    "host_kind,override",
    [("gemini", None), ("agy", None), ("codex", None), ("agy", "unavailable-model")],
)
def test_same_host_model_pairs_run_end_to_end(tmp_path, monkeypatch, host_kind, override):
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
        store,
        task,
        repo,
        host=host_kind,
        executable=str(fake),
        home=tmp_path,
        reviewer_model=override,
    ).execute()

    assert result["status"] == "approved" and result["tests"]["passed"]
    assert result["review"] == "APPROVE"
    assert result["usage"]["tokens"] > 0
    assert result["usage"]["breakdown"]["input"] > 0 and result["usage"]["breakdown"]["output"] > 0
    calls = json.loads(calls_file.read_text())
    assert [c["role"] for c in calls] == ["writer", "reviewer"] + (["reviewer"] if override else [])
    assert (override or hosts.REVIEWER_MODEL[host_kind]) in calls[1]["argv"]
    assert "--effort" not in calls[1]["argv"]
    if override:
        assert "--model" not in calls[2]["argv"]
        assert calls[2]["prompt"] == calls[1]["prompt"]
        assert any(n["code"] == "reviewer_fallback" for n in result["notes"])
    assert "calc.py" in calls[1]["prompt"] and "## Diff" in calls[1]["prompt"]
    assert hosts.WRITER_MODEL[host_kind][0] in calls[0]["argv"]
    # Live progress parsed the edit event from the new host adapter
    records, _, _ = progress.read(store.folder(task))
    assert any(rec.get("kind") == "edit" and "calc.py" in rec.get("text", "") for rec in records)


def test_antigravity_rounds_are_each_counted_once_in_the_result(tmp_path, monkeypatch):
    """A correction round, in the same run or asked for later with `--continue`, resumes the
    writer's conversation, whose result then covers every turn so far (#420)."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    fake = make_fake_host(tmp_path / "fake-agy", "agy")

    def attempt(name, **kw):
        monkeypatch.setenv("FAKE_CALLS", str(tmp_path / f"{name}.json"))
        repo = tmp_path / name
        if not repo.exists():
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "t")
            git(repo, "config", "user.email", "t@t")
            (repo / "calc.py").write_text("def clamp(x):\n    return x\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "seed")
        store = Store(repo)
        task = kw.pop("task", None) or store.create("Add clamp(x): values above 10 become 10.")
        run = executor.Run(store, task, repo, host="agy", executable=str(fake), home=tmp_path, **kw)
        result = run.execute()
        return result, result["usage"]["sessions"]["writer"]

    result, writer = attempt("corrected")
    assert result["rounds"] == 2 and writer["turns"] == 2
    assert writer["tokens"] == 570
    assert writer["breakdown"] == dict(input=420, cache_read=80, cache_write=0, output=70)

    first, writer = attempt("continued", rounds=1)
    assert first["open_findings"] and writer["tokens"] == 285
    result, later = attempt("continued", rounds=1, task=first["task"], continued=True)
    calls = json.loads((tmp_path / "continued.json").read_text())
    assert [c["role"] for c in calls] == ["writer", "reviewer", "writer", "reviewer"]
    assert calls[2]["argv"][-2:] == ["--resume", writer["thread"]]
    assert result["continued_from"] == first["attempt"]
    assert later["turns"] == 1 and later["tokens"] == 285


def test_codex_reviewer_startup_diagnostic_is_not_tool_activity(tmp_path):
    reviewer = hosts.Session("codex", "reviewer1", tmp_path, tmp_path)
    reply = json.dumps(dict(verdict="REQUEST_CHANGES", findings=[]))
    events = [
        {
            "type": "item.completed",
            "item": {"type": "error", "message": "Code Mode is unavailable"},
        },
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": reply}},
        {"type": "turn.completed"},
    ]
    transcript = "\n".join(map(json.dumps, events))
    parsed, _, _ = reviewer.adapter.parse_log(reviewer, transcript, tmp_path / "log", 0)
    assert parsed == reply

    events[-1] = {"type": "turn.failed"}
    with pytest.raises(hosts.Stop) as exc:
        reviewer.adapter.parse_log(
            reviewer, "\n".join(map(json.dumps, events)), tmp_path / "log", 0
        )
    assert exc.value.code == "writer_failed"


@pytest.mark.parametrize(
    "host,event",
    [
        ("agy", {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE"}}),
        ("agy", {"event": "init", "init": {"permission_mode": "auto"}}),
        ("gemini", {"type": "tool_use", "tool_name": "read_file"}),
        ("codex", {"type": "item.started", "item": {"type": "command_execution"}}),
        ("codex", {"type": "item.completed", "item": {"type": "mcp_tool_call"}}),
        ("codex", {"type": "item.completed", "item": {"type": "unknown_tool"}}),
        ("codex", {"type": "item.completed", "item": {"type": "error"}, "tools": ["shell"]}),
        ("codex", {"type": "item.completed", "item": {"type": "error"}, "mcp_servers": ["db"]}),
    ],
)
def test_tool_activity_invalidates_a_successful_review(tmp_path, host, event):
    reviewer = hosts.Session(host, "reviewer1", tmp_path, tmp_path)
    approve = json.dumps(dict(verdict="APPROVE", findings=[]))
    result = {
        "codex": dict(type="item.completed", item=dict(type="agent_message", text=approve)),
        "agy": dict(event="result", result=dict(status="SUCCESS", response=approve)),
        "gemini": dict(type="result", status="success", response=approve),
    }[host]
    events = [event, result]
    if host == "agy" and event["event"] == "step_update":
        events.insert(
            0, dict(event="init", init=dict(agent="myharness-review", permission_mode="strict"))
        )
    transcript = "\n".join(map(json.dumps, events))
    with pytest.raises(hosts.Stop) as exc:
        reviewer.adapter.parse_log(reviewer, transcript, tmp_path / "log", 0)
    assert exc.value.code == "reviewer_isolation_failed"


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
            perms = json.loads(argv[argv.index("--settings") + 1])["permissions"]
            is_rev = "allow" not in perms
            calls.append(dict(role="reviewer" if is_rev else "writer", prompt=prompt))
            calls_file.write_text(json.dumps(calls))
            if is_rev:
                print(json.dumps(dict(event="init", init=dict(agent="myharness-review", permission_mode="strict"))))
                verdict = "REQUEST_CHANGES" if len([c for c in calls if c["role"] == "reviewer"]) == 1 else "APPROVE"
                findings = [dict(kind="requirement", where="a.py:1", problem="check a")] if verdict != "APPROVE" else []
                print(json.dumps(dict(
                    event="result",
                    result=dict(conversation_id="r", status="SUCCESS", response=json.dumps(dict(verdict=verdict, findings=findings))),
                )))
                raise SystemExit(0)
            turn = len([c for c in calls if c["role"] == "writer"])
            if turn == 1:
                Path("a.py").write_text("A = 2\\n")
                Path("b.py").write_text("B = 2\\n")
            else:
                Path("b.py").write_text("B = 3\\n")
            print(json.dumps(dict(
                event="result",
                result=dict(conversation_id="w", status="SUCCESS", response="TEST_COMMAND: {sys.executable} -m pytest -q -p no:cacheprovider"),
            )))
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

    # every benchmark patch's detector output matches its task's expect.json (#374)
    assert eval_detectors.main(["--check"]) == 0
    assert cli.main  # sanity import


@pytest.mark.parametrize("oversized", [False, True])
def test_cross_host_reviewer_and_default_writer_fallback(tmp_path, monkeypatch, oversized):
    """#331: --reviewer-host routes review to a different host; unavailable default writer falls back."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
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

    # Fake agy writer rejects `gemini-4-neon-medium` once to prove writer_fallback -> user default
    fake_agy = tmp_path / "fake-agy"
    fake_agy.write_text(
        textwrap.dedent(f"""\
            #!{sys.executable}
            import json, os, sys
            from pathlib import Path
            sys.stdin.read()
            argv = sys.argv[1:]
            calls_file = Path(os.environ["FAKE_CALLS"])
            calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
            calls.append(dict(host="agy", argv=argv))
            calls_file.write_text(json.dumps(calls))
            if "--model" in argv:
                print(json.dumps(dict(
                    event="result",
                    result=dict(status="ERROR", error="model gemini-4-neon-medium not found"),
                )))
                raise SystemExit(1)
            code = "def clamp(x):\\n    return 10 if x > 10 else x\\n"
            if {oversized!r}:
                code += "# " + "x" * 65000 + "UNSHOWN_TAIL\\n"
            else:
                Path("test_calc.py").write_text("from calc import clamp\\n\\ndef test_clamp():\\n    assert clamp(15) == 10\\n")
            Path("calc.py").write_text(code)
            print(json.dumps(dict(
                event="result",
                result=dict(
                    conversation_id="agy-fb",
                    status="SUCCESS",
                    response="TEST_COMMAND: {sys.executable} -m pytest -q -p no:cacheprovider",
                    usage=dict(input_tokens=50, output_tokens=10),
                ),
            )))
        """)
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

    # Collect the Claude reviewer's invocation and its stdin packet.
    fake_claude = tmp_path / "fake-claude"
    fake_claude.write_text(
        textwrap.dedent(f"""\
            #!{sys.executable}
            import json, os, sys
            from pathlib import Path
            prompt = sys.stdin.read()
            argv = sys.argv[1:]
            calls_file = Path(os.environ["FAKE_CALLS"])
            calls = json.loads(calls_file.read_text()) if calls_file.exists() else []
            calls.append(dict(host="claude", argv=argv, prompt=prompt))
            calls_file.write_text(json.dumps(calls))
            reply = json.dumps(dict(verdict="APPROVE", findings=[]))
            print(json.dumps(dict(
                type="result",
                subtype="success",
                is_error=False,
                session_id="cl-rev",
                result=reply,
                usage=dict(input_tokens=40, output_tokens=15),
            )))
        """)
    )
    fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IXUSR)

    store = Store(repo)
    task = store.create("Clamp values above 10.")
    rc = cli.main(
        [
            "run",
            task,
            "--foreground",
            "--repository",
            str(repo),
            "--host",
            "agy",
            "--executable",
            str(fake_agy),
            "--reviewer-host",
            "claude",
            "--reviewer-executable",
            "../fake-claude",
            "--reviewer-model",
            "review-override",
        ]
    )
    assert rc == (2 if oversized else 0)
    result = json.loads((store.folder(task) / "result.json").read_text())
    assert result["status"] == ("needs_attention" if oversized else "approved")
    assert "writer_fallback" in {n["code"] for n in result["notes"]}
    recorded = json.loads(calls_file.read_text())
    assert [c["host"] for c in recorded] == ["agy", "agy", "claude"]
    assert "gemini-4-neon-medium" in recorded[0]["argv"]
    assert "--model" not in recorded[1]["argv"]
    settings_idx = recorded[2]["argv"].index("--settings") + 1
    assert json.loads(recorded[2]["argv"][settings_idx])["model"] == "review-override"
    tools_idx = recorded[2]["argv"].index("--tools") + 1
    assert recorded[2]["argv"][tools_idx] == ""
    prompt = recorded[2]["prompt"]
    assert "## Request\n\nClamp values above 10." in prompt
    packet_diff = prompt.split("## Diff\n", 1)[1]
    if oversized:
        prefix, marker, _ = packet_diff.partition("[diff truncated: the rest was not shown]")
        assert marker and len(prefix) <= 60_001
        assert "-    return x\n+    return 10 if x > 10 else x" in prefix
        assert "UNSHOWN_TAIL" not in prompt
        return
    captured_diff = git(
        repo,
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-renames",
        result["base"],
        result["commit"],
    )
    assert captured_diff and packet_diff.startswith(untrusted.data(captured_diff + "\n") + "\n\n")

    # Background worker forwarding preserves --reviewer-host / --reviewer-executable
    from types import SimpleNamespace

    started = []
    monkeypatch.setattr(
        cli,
        "subprocess",
        SimpleNamespace(
            Popen=lambda argv, **kw: (
                started.append(argv) or SimpleNamespace(pid=1, wait=lambda: None)
            ),
            DEVNULL=None,
        ),
    )
    monkeypatch.setattr(cli, "_worker", lambda _store, _task: None)
    args = SimpleNamespace(
        host="agy",
        reviewer_host="claude",
        reviewer_executable=str(fake_claude),
        rounds=2,
        reviewer_effort="medium",
        executable=str(fake_agy),
        writer_model=None,
        reviewer_model=None,
        no_context=False,
        verbose=False,
        mutants=False,
    )
    assert cli.start_worker(store, task, repo, args) is False
    store.amend(task, "Add another case")
    assert cli.start_worker(store, task, repo, args) is True
    assert ["--reviewer-host", "claude"] == started[0][
        started[0].index("--reviewer-host") : started[0].index("--reviewer-host") + 2
    ]
    assert ["--reviewer-executable", str(fake_claude)] == started[0][
        started[0].index("--reviewer-executable") : started[0].index("--reviewer-executable") + 2
    ]


def test_explicit_host_model_and_effort_defaults_ignore_user_settings_and_allow_overrides(tmp_path):
    """Explicit defaults across all hosts; Claude never inherits model/effort from settings.json."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text(
        json.dumps(
            {
                "model": "sonnet",
                "effortLevel": "low",
                "permissions": {"defaultMode": "acceptEdits"},
            }
        )
    )
    posture = hosts.claude_posture(home)
    assert "model" not in posture and "effortLevel" not in posture

    assert hosts.WRITER_MODEL == {
        "claude": ("opus", "high"),
        "codex": ("gpt-6.2-sol", "high"),
        "gemini": ("gemini-4-neon-medium", None),
        "agy": ("gemini-4-neon-medium", None),
    }
    assert hosts.REVIEWER_MODEL == {
        "claude": "fable",
        "codex": "gpt-6.3-astra",
        "gemini": "gemini-4-neon-xhigh",
        "agy": "gemini-4-neon-xhigh",
    }

    # Claude writer argv uses explicit opus/high even when settings.json says sonnet/low
    cw = hosts.Session(
        "claude", "writer", tmp_path, tmp_path, model="opus", effort="high", home=home
    )
    c_argv = cw.adapter.build_argv(cw)
    c_settings = json.loads(c_argv[c_argv.index("--settings") + 1])
    assert (c_settings["model"], c_settings["effortLevel"]) == ("opus", "high")

    # Codex writer argv uses explicit gpt-6.2-sol + high
    xw = hosts.Session(
        "codex", "writer", tmp_path, tmp_path, model="gpt-6.2-sol", effort="high", home=home
    )
    x_argv = xw.adapter.build_argv(xw)
    assert x_argv[x_argv.index("-m") + 1] == "gpt-6.2-sol"
    assert 'model_reasoning_effort="high"' in x_argv

    # --writer-effort overrides default effort in Run while keeping default model
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "a.py").write_text("x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    store = Store(repo)
    task = store.create("Test effort override")
    run = executor.Run(
        store, task, repo, host="claude", writer_effort="low", reviewer_effort="high", home=home
    )
    assert (run.writer.model, run.writer.effort) == ("opus", "low")
    rev = run.make_reviewer(1)
    assert (rev.model, rev.effort) == ("fable", "high")


def test_agy_cli_flags_permissions_and_real_stream_json_parsing(tmp_path):
    """`agy` uses stdin (`--input-format text`), valid flags, least-privilege `--settings`, and real NDJSON."""
    writer = hosts.Session(
        "agy", "writer", tmp_path, tmp_path, model="gemini-4-neon-medium", effort="high"
    )
    writer.thread = "conv-123"
    w_argv = writer.adapter.build_argv(writer)
    for bad in ("-p", "--print", "--no-user-config", "--tools"):
        assert bad not in w_argv
    assert w_argv[w_argv.index("--input-format") + 1] == "text"
    assert w_argv[w_argv.index("--output-format") + 1] == "stream-json"
    assert "--disable-slash-commands" in w_argv
    assert w_argv[w_argv.index("--model") + 1] == "gemini-4-neon-medium"
    assert w_argv[w_argv.index("--effort") + 1] == "high"
    assert w_argv[w_argv.index("--resume") + 1] == "conv-123"
    w_perms = json.loads(w_argv[w_argv.index("--settings") + 1])["permissions"]
    assert "write_file(*)" in w_perms["allow"] and "command(*)" in w_perms["allow"]
    assert "command(git push*)" in w_perms["deny"] and "mcp(*)" in w_perms["deny"]

    reviewer = hosts.Session("agy", "reviewer", tmp_path, tmp_path, model="gemini-4-neon-xhigh")
    r_argv = reviewer.adapter.build_argv(reviewer)
    r_perms = json.loads(r_argv[r_argv.index("--settings") + 1])["permissions"]
    assert "allow" not in r_perms
    assert {"command(*)", "write_file(*)", "read_file(*)", "mcp(*)"}.issubset(set(r_perms["deny"]))

    # Real `agy` NDJSON parsing: init + streamed step_update + nested result with cache_read_tokens
    log = tmp_path / "writer-1.log"
    stream = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "conv-real-1"}),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-real-1",
                        "step_index": 1,
                        "state": "ACTIVE",
                        "step_type": "agent_response",
                        "text_delta": "Hello ",
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "conversation_id": "conv-real-1",
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "agent_response",
                        "text_delta": "world",
                    },
                }
            ),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "conv-real-1",
                        "status": "SUCCESS",
                        "response": "Hello world\n",
                        "usage": {
                            "input_tokens": 1000,
                            "output_tokens": 50,
                            "thinking_tokens": 20,
                            "cache_read_tokens": 800,
                            "total_tokens": 1050,
                        },
                    },
                }
            ),
        ]
    )
    sess = hosts.Session("agy", "writer", tmp_path, tmp_path)
    reply, total, bd = hosts._agy_parse(sess, stream, log, 0)
    assert reply == "Hello world\n"
    assert sess.thread == "conv-real-1"
    assert bd == {"input": 200, "cache_write": 0, "cache_read": 800, "output": 50}
    assert total == 1050

    # Denied action with empty response raises writer_failed rather than silent empty success
    denied_stream = json.dumps(
        {
            "event": "result",
            "result": {
                "conversation_id": "conv-denied",
                "status": "SUCCESS",
                "response": "",
                "denied_actions": [{"action": "write_file", "display_name": "Edit"}],
            },
        }
    )
    with pytest.raises(hosts.Stop) as exc:
        hosts._agy_parse(sess, denied_stream, log, 0)
    assert exc.value.code == "writer_failed" and "write_file" in exc.value.detail

    # Real `agy` step_update live progress deduplicates ACTIVE->DONE tool steps and buffers text
    edited = []
    prog = progress.Progress(tmp_path)
    turn = prog.turn("agy", "/repo", on_edit=edited.append)
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "read_file",
                "tool_info": {"name": "read_file", "parameters": {"Path": "/repo/a.py"}},
            },
        }
    )
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "read_file",
                "tool_info": {"name": "read_file", "parameters": {"Path": "/repo/a.py"}},
            },
        }
    )
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": "/repo/a.py"}},
            },
        }
    )
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"name": "write_file", "parameters": {"Path": "/repo/a.py"}},
            },
        }
    )
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 3,
                "state": "ACTIVE",
                "step_type": "agent_response",
                "text_delta": "Updated ",
            },
        }
    )
    turn(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 3,
                "state": "DONE",
                "step_type": "agent_response",
                "text_delta": "a.py cleanly.",
            },
        }
    )
    turn.close()
    assert edited == ["a.py"]
    texts = [r["text"] for r in progress.read(tmp_path)[0]]
    assert "read 1 file(s)" in texts
    assert texts.count("edit a.py") == 1
    assert "Updated a.py cleanly." in texts


def test_codex_usage_excludes_cache_from_fresh_input(tmp_path):
    def event(total, cached, output):
        return json.dumps(
            dict(
                type="turn.completed",
                usage=dict(
                    input_tokens=total,
                    cached_input_tokens=cached,
                    output_tokens=output,
                    reasoning_output_tokens=3,
                ),
            )
        )

    raw = "\n".join(
        [event(100, 80, 10), event(40, 0, 9), event(5, 99, -1), event(None, None, None)]
    )
    _, total, bd = hosts._codex_parse(None, raw, tmp_path / "unknown", 0)
    assert bd == dict(input=60, cache_read=85, output=19, cache_write=0)
    assert total == 164


@pytest.mark.parametrize("host", ["gemini", "agy"])
@pytest.mark.parametrize("reported,expected", [(None, 195), (195, 195), (110, 110)])
def test_host_totals_disambiguate_inclusive_and_legacy_cache_counts(
    tmp_path, host, reported, expected
):
    session = hosts.Session(host, "writer", tmp_path, tmp_path)
    if host == "agy":
        usage = dict(
            input_tokens=100,
            output_tokens=10,
            cache_read_tokens=80,
            cache_creation_input_tokens=5,
            total_tokens=reported,
        )
        event = dict(event="result", result=dict(status="SUCCESS", response="done", usage=usage))
    else:
        usage = dict(input=100, output=10, cached=80, cache_write=5, total=reported)
        event = dict(type="result", status="success", response="done", stats=dict(tokens=usage))
    _, total, breakdown = session.adapter.parse_log(session, json.dumps(event), tmp_path / "log", 0)
    assert total == sum(breakdown.values()) == expected
    assert breakdown["cache_read"] == 80 and breakdown["cache_write"] == 5


# -- usage of a resumed turn (#420) ----------------------------------------------------------------
def scripted_host(tmp_path, *turns):
    """A stand-in host whose n-th call prints the n-th turn's events, and what each call was
    started with."""
    seen = tmp_path / "started.json"
    fake = tmp_path / "host"
    fake.write_text(
        textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path
        sys.stdin.read()
        seen = Path({str(seen)!r})
        calls = json.loads(seen.read_text()) if seen.exists() else []
        calls.append(sys.argv[1:])
        seen.write_text(json.dumps(calls))
        for event in {turns!r}[len(calls) - 1]:
            print(json.dumps(event))
        """)
    )
    fake.chmod(0o700)
    return str(fake), lambda: json.loads(seen.read_text())


def codex_turn(thread, total, cached, output):
    usage = dict(
        input_tokens=total,
        cached_input_tokens=cached,
        cache_write_input_tokens=0,
        output_tokens=output,
        reasoning_output_tokens=0,
    )
    return [
        dict(type="thread.started", thread_id=thread),
        dict(type="item.completed", item=dict(type="agent_message", text="ok")),
        dict(type="turn.completed", usage=usage),
    ]


def agy_turn(thread, turns, fresh, cached, output):
    usage = dict(
        input_tokens=fresh,
        output_tokens=output,
        thinking_tokens=output // 2,
        cache_read_tokens=cached,
        total_tokens=fresh + output,
    )
    result = dict(
        conversation_id=thread,
        status="SUCCESS",
        response="ok",
        duration_seconds=40.5 * turns,
        num_turns=turns,
        usage=usage,
    )
    return [dict(event="init", conversation_id=thread), dict(event="result", result=result)]


def test_codex_resumed_turn_reports_the_thread_total_and_is_counted_once(tmp_path):
    # `codex exec resume` reports the usage of the whole thread: a second one-word turn on a real
    # thread reported about twice the first one's input, cache reads and output.
    fake, started = scripted_host(
        tmp_path, codex_turn("t1", 9000, 8000, 6), codex_turn("t1", 18100, 16900, 13)
    )
    session = hosts.Session("codex", "writer", tmp_path, tmp_path, executable=fake)
    session.send("work")
    session.send("work")
    assert "resume" not in started()[0] and started()[1][-3:] == ["resume", "t1", "-"]
    first, second = session.turns
    assert first["tokens"] == 9006
    assert first["breakdown"] == dict(input=1000, cache_read=8000, cache_write=0, output=6)
    assert second["tokens"] == 9107
    assert second["breakdown"] == dict(input=200, cache_read=8900, cache_write=0, output=7)
    assert session.tokens == sum(session.breakdown.values()) == 18113
    # The log keeps what the host said.
    reported = json.loads(Path(second["log"]).read_text().splitlines()[-1])["usage"]
    assert reported["input_tokens"] == 18100 and reported["output_tokens"] == 13


def test_antigravity_second_round_is_counted_without_the_first(tmp_path):
    # The result of a resumed conversation counts both turns (`num_turns` 2).
    fake, started = scripted_host(
        tmp_path, agy_turn("conv-1", 1, 1200, 9000, 300), agy_turn("conv-1", 2, 2000, 14000, 380)
    )
    session = hosts.Session("agy", "writer", tmp_path, tmp_path, executable=fake)
    session.send("work")
    session.send("correct it")
    assert "--resume" not in started()[0] and started()[1][-2:] == ["--resume", "conv-1"]
    assert [turn["tokens"] for turn in session.turns] == [1500, 880]
    assert session.turns[1]["breakdown"] == dict(input=0, cache_read=800, cache_write=0, output=80)
    assert session.tokens == sum(session.breakdown.values()) == 2380
    assert session.thread_usage == dict(input=0, cache_read=2000, cache_write=0, output=380)


def test_a_host_that_reports_each_turn_alone_still_adds_up(tmp_path):
    turn = [
        dict(
            type="result",
            subtype="success",
            session_id="s1",
            result="ok",
            usage=dict(
                input_tokens=100,
                cache_creation_input_tokens=5,
                cache_read_input_tokens=1000,
                output_tokens=10,
            ),
        )
    ]
    fake, started = scripted_host(tmp_path, turn, turn)
    session = hosts.Session("claude", "writer", tmp_path, tmp_path, executable=fake, home=tmp_path)
    session.send("work")
    session.send("correct it")
    assert started()[1][-2:] == ["--resume", "s1"]
    assert [turn["tokens"] for turn in session.turns] == [1115, 1115]
    assert session.tokens == sum(session.breakdown.values()) == 2230


def test_gemini_turns_are_counted_as_reported(tmp_path):
    # What the Gemini CLI reports on a resumed turn was not measured: nothing is taken off.
    turn = [
        dict(type="init", session_id="gem-1"),
        dict(type="message", role="assistant", content="ok"),
        dict(
            type="result",
            status="success",
            stats=dict(tokens=dict(input=200, cached=50, output=40)),
        ),
    ]
    fake, started = scripted_host(tmp_path, turn, turn)
    session = hosts.Session("gemini", "writer", tmp_path, tmp_path, executable=fake)
    session.send("work")
    session.send("correct it")
    assert started()[1][-2:] == ["--resume", "gem-1"]
    assert [turn["tokens"] for turn in session.turns] == [290, 290]
    assert session.tokens == sum(session.breakdown.values()) == 580


@pytest.mark.parametrize("dropped, answered", [(True, "t2"), (False, "t2"), (True, None)])
def test_a_new_thread_is_counted_whole(tmp_path, dropped, answered):
    # After a fallback the session starts a new thread, named in the log or not; a host may also
    # answer on a new thread instead of the one it was asked to resume. None of them has the first
    # thread's usage in it.
    second = codex_turn(answered, 12000, 9000, 9)[0 if answered else 1 :]
    fake, started = scripted_host(tmp_path, codex_turn("t1", 9000, 8000, 6), second)
    session = hosts.Session("codex", "writer", tmp_path, tmp_path, executable=fake)
    session.send("work")
    if dropped:
        session.thread = None
    session.send("work")
    assert ("resume" in started()[1]) is not dropped
    assert session.thread == answered
    assert [turn["tokens"] for turn in session.turns] == [9006, 12009]
    assert session.turns[1]["breakdown"] == dict(
        input=3000, cache_read=9000, cache_write=0, output=9
    )


def test_tokens_the_host_moved_between_parts_are_not_counted_again(tmp_path):
    # Input of the first turn is reported as cache reads once the thread has more of those: the
    # parts change by -5000, +8000 and +50, and the thread grew by 3050.
    fake, _ = scripted_host(
        tmp_path, agy_turn("conv-1", 1, 5000, 0, 100), agy_turn("conv-1", 2, 8000, 20000, 150)
    )
    session = hosts.Session("agy", "writer", tmp_path, tmp_path, executable=fake)
    session.send("work")
    session.send("correct it")
    assert session.turns[0]["breakdown"] == dict(
        input=5000, cache_read=0, cache_write=0, output=100
    )
    assert session.turns[1]["breakdown"] == dict(input=0, cache_read=3000, cache_write=0, output=50)
    assert session.tokens == sum(session.breakdown.values()) == 8150


def test_a_turn_that_reports_no_usage_leaves_the_thread_total_standing(tmp_path):
    silent = agy_turn("conv-1", 2, 0, 0, 0)
    del silent[1]["result"]["usage"]
    fake, _ = scripted_host(
        tmp_path,
        agy_turn("conv-1", 1, 1200, 9000, 300),
        silent,
        agy_turn("conv-1", 3, 2600, 19000, 450),
    )
    session = hosts.Session("agy", "writer", tmp_path, tmp_path, executable=fake)
    for prompt in ("work", "correct it", "correct it again"):
        session.send(prompt)
    assert [turn["tokens"] for turn in session.turns] == [1500, 0, 1550]
    assert session.tokens == sum(session.breakdown.values()) == 3050


@pytest.mark.parametrize("total, cached, output", [(9400, 9000, 30), (4000, 3500, 80)])
def test_a_figure_below_what_the_thread_reported_is_that_turn_alone(
    tmp_path, total, cached, output
):
    # A thread never has less output, or less in all, than it had before. A CLI version that
    # reports each turn alone shows that way when a turn used less than the thread had, and such a
    # turn is not cut down.
    fake, _ = scripted_host(
        tmp_path,
        codex_turn("t1", 9000, 8000, 60),
        codex_turn("t1", total, cached, output),
        codex_turn("t1", 6000, 5000, 90),
    )
    session = hosts.Session("codex", "writer", tmp_path, tmp_path, executable=fake)
    for _ in range(3):
        session.send("work")
    assert [turn["tokens"] for turn in session.turns] == [9060, total + output, 6090]
    assert session.turns[1]["breakdown"] == dict(
        input=total - cached, cache_read=cached, cache_write=0, output=output
    )
    assert session.tokens == sum(session.breakdown.values()) == 15150 + total + output


@pytest.mark.parametrize("total, cached, grew", [(9000, 8000, 0), (9500, 8400, 500)])
def test_a_figure_equal_to_what_the_thread_reported_is_still_its_total(
    tmp_path, total, cached, grew
):
    # A resumed turn that adds no output, or nothing at all, still reports the thread: neither it
    # nor the turn after it counts the thread again.
    fake, _ = scripted_host(
        tmp_path,
        codex_turn("t1", 9000, 8000, 6),
        codex_turn("t1", total, cached, 6),
        codex_turn("t1", 18100, 16900, 13),
    )
    session = hosts.Session("codex", "writer", tmp_path, tmp_path, executable=fake)
    for _ in range(3):
        session.send("work")
    assert [turn["tokens"] for turn in session.turns] == [9006, grew, 9107 - grew]
    assert session.tokens == sum(session.breakdown.values()) == 18113


@pytest.mark.parametrize(
    "host, turns, alone",
    [
        (
            "codex",
            [
                codex_turn("t1", 9000, 8000, 60),
                codex_turn("t1", 9400, 9000, 30),
                codex_turn("t1", 12000, 9000, 95),
                codex_turn("t1", 15000, 12000, 200),
            ],
            [9060, 9430, 12095, 15200],
        ),
        (
            # the second turn has more output and less in all: still a turn reported alone
            "codex",
            [
                codex_turn("t1", 9000, 8000, 60),
                codex_turn("t1", 4000, 3500, 80),
                codex_turn("t1", 12000, 9000, 95),
            ],
            [9060, 4080, 12095],
        ),
        (
            "agy",
            [
                agy_turn("conv-1", 1, 1200, 9000, 300),
                agy_turn("conv-1", 1, 900, 9000, 100),
                agy_turn("conv-1", 1, 2500, 9000, 400),
            ],
            [1500, 1000, 2900],
        ),
    ],
)
def test_a_thread_seen_to_report_each_turn_alone_is_counted_as_reported_from_then_on(
    tmp_path, host, turns, alone
):
    # The second turn is smaller than the thread was, so this CLI reports each turn alone. The
    # larger turns after it are not totals either, in this run or in one that continues it from
    # what the receipt kept of the thread.
    fake, _ = scripted_host(tmp_path, *turns, turns[-1])
    session = hosts.Session(host, "writer", tmp_path, tmp_path, executable=fake)
    for _ in turns:
        session.send("work")
    assert [turn["tokens"] for turn in session.turns] == alone
    assert session.tokens == sum(session.breakdown.values()) == sum(alone)
    continued = hosts.Session(host, "writer", tmp_path, tmp_path, executable=fake)
    continued.thread = session.thread
    continued.thread_usage = json.loads(json.dumps(session.thread_usage))
    continued.send("correct it")
    assert continued.tokens == sum(continued.breakdown.values()) == alone[-1]


def test_a_thread_resumed_from_an_earlier_attempt_counts_only_its_own_turn(tmp_path):
    # A continued run resumes the writer's thread of an earlier attempt, whose receipt has what the
    # thread had used by then.
    fake, started = scripted_host(tmp_path, agy_turn("conv-1", 3, 2600, 19000, 450))
    session = hosts.Session("agy", "writer", tmp_path, tmp_path, executable=fake)
    session.thread = "conv-1"
    session.thread_usage = dict(input=0, cache_read=2000, cache_write=0, output=380)
    session.send("correct it")
    assert started()[0][-2:] == ["--resume", "conv-1"]
    assert session.tokens == 670
    assert session.breakdown == dict(input=0, cache_read=600, cache_write=0, output=70)


# -- Codex isolation from the developer's own home (#396) ------------------------------------------
SIGN_IN = '{"tokens": "do-not-copy-me"}'


@pytest.fixture
def codex_user(tmp_path, monkeypatch):
    """A developer with global Codex instructions, rules, skills, a plugin and a sign-in, and a
    stand-in Codex that records what it is started with and what its CODEX_HOME holds."""
    home = tmp_path / "home"
    for name, text in {
        ".codex/auth.json": SIGN_IN,
        ".codex/AGENTS.md": "Always use my plugin.",
        ".codex/AGENTS.override.md": "Always use my plugin.",
        ".codex/config.toml": "",
        ".codex/rules/default.rules": "",
        ".codex/skills/mine/SKILL.md": "mine",
        ".codex/plugins/cache/p/plugin.json": "{}",
        ".agents/skills/own/SKILL.md": "own",
    }.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(text)
    seen = tmp_path / "seen.jsonl"
    fake = tmp_path / "codex"
    fake.write_text(
        textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        from pathlib import Path
        sys.stdin.read()
        home = Path(os.environ["CODEX_HOME"])
        held = {{p.name: os.readlink(p) if p.is_symlink() else None for p in home.iterdir()}}
        with open({str(seen)!r}, "a") as out:
            out.write(json.dumps(dict(argv=sys.argv[1:], env=dict(os.environ), held=held)) + "\\n")
        (home / "sessions").mkdir(exist_ok=True)
        if os.environ.get("FAKE_CODEX_FAILS"):
            sys.exit("overloaded")
        print(json.dumps(dict(type="thread.started", thread_id="t1")))
        print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text="ok"))))
        """)
    )
    fake.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    def turns():
        return [json.loads(line) for line in seen.read_text().splitlines()]

    return dict(home=home, fake=str(fake), turns=turns)


def config(argv):
    """The `-c key=value` settings, read as Codex reads them."""
    merged = {}
    for flag, value in zip(argv, argv[1:], strict=False):
        if flag == "-c":
            key, _, text = value.partition("=")
            merged[key] = tomllib.loads(f"v = {text}")["v"]
    return merged


@pytest.mark.parametrize("role", ["writer", "reviewer1"])
@pytest.mark.parametrize("moved", [False, True])
def test_a_codex_agent_sees_only_a_link_to_the_sign_in(
    codex_user, tmp_path, monkeypatch, role, moved
):
    real = codex_user["home"] / ".codex"
    if moved:  # the developer's own CODEX_HOME is where the sign-in is
        real = real.rename(tmp_path / "elsewhere")
        monkeypatch.setenv("CODEX_HOME", str(real))
        monkeypatch.setenv("CODEX_SQLITE_HOME", str(real))
    before = sorted(p.relative_to(real) for p in real.rglob("*"))
    session = hosts.Session("codex", role, tmp_path, tmp_path, executable=codex_user["fake"])
    session.send("one")
    session.send("two")
    first, second = codex_user["turns"]()
    private = Path(first["env"]["CODEX_HOME"])
    assert private != real and private.is_dir()
    assert first["held"] == {"auth.json": str(real / "auth.json")}
    # the next turn resumes the first one's thread, so it gets the same home
    assert second["env"]["CODEX_HOME"] == str(private) and "sessions" in second["held"]
    assert "CODEX_SQLITE_HOME" not in first["env"] and "CODEX_SQLITE_HOME" not in second["env"]
    assert "do-not-copy-me" not in json.dumps([first, second])
    settings = config(first["argv"])
    assert settings["skills.bundled.enabled"] is False
    assert settings.get("skills.include_instructions") is (None if role == "writer" else False)
    session.close()
    assert not private.exists()
    # nothing of the developer's was changed or removed with it
    assert sorted(p.relative_to(real) for p in real.rglob("*")) == before
    assert (real / "auth.json").read_text() == SIGN_IN


def test_a_codex_writer_loses_the_users_skills_and_keeps_the_repositorys(codex_user, tmp_path):
    skills = codex_user["home"] / ".agents/skills"
    linked = tmp_path / "shared/linked"
    for folder in (linked, skills / "pack/nested", skills / ".hidden/x"):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("s")
    (skills / "linked").symlink_to(linked)
    (skills / "pack/loop").symlink_to(skills)
    repo = tmp_path / "repo"
    (repo / ".agents/skills/ours").mkdir(parents=True)
    (repo / ".agents/skills/ours/SKILL.md").write_text("ours")
    session = hosts.Session("codex", "writer", repo, tmp_path, executable=codex_user["fake"])
    session.send("work")
    [turn] = codex_user["turns"]()
    off = config(turn["argv"])["skills.config"]
    assert all(rule["enabled"] is False for rule in off)
    assert sorted(rule["path"] for rule in off) == sorted(
        str(path.resolve() / "SKILL.md")
        for path in (linked, skills / "own", skills / "pack/nested")
    )


@pytest.mark.parametrize("role", ["writer", "reviewer1"])
def test_without_a_sign_in_file_codex_is_still_kept_from_the_users_home(
    codex_user, tmp_path, monkeypatch, role
):
    (codex_user["home"] / ".codex/auth.json").unlink()
    monkeypatch.setenv("ORDINARY_SETTING", "kept")
    session = hosts.Session("codex", role, tmp_path, tmp_path, executable=codex_user["fake"])
    assert session.send("work") == "ok"
    [turn] = codex_user["turns"]()
    assert turn["held"] == {} and turn["env"]["ORDINARY_SETTING"] == "kept"
    assert turn["env"]["CODEX_HOME"] != str(codex_user["home"] / ".codex")


@pytest.mark.parametrize("ends", ["approved", "writer_failed", "crash"])
def test_a_run_removes_the_private_codex_homes_however_it_ends(
    codex_user, tmp_path, monkeypatch, ends
):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "calc.py").write_text("def clamp(x):\n    return x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(hosts.tempfile, "tempdir", str(temp))
    store = Store(repo)
    fake = codex_user["fake"]
    homes = []
    if ends == "approved":
        monkeypatch.setenv("FAKE_CALLS", str(tmp_path / "calls.json"))
        fake = str(make_fake_host(tmp_path / "fake-codex", "codex"))
    elif ends == "writer_failed":
        monkeypatch.setenv("FAKE_CODEX_FAILS", "1")
    else:
        monkeypatch.setattr(
            hosts, "_events", lambda text: homes.extend(temp.glob("harness-codex-*")) or 1 / 0
        )
    task = store.create("Add clamp(x): values above 10 become 10.")
    run = executor.Run(store, task, repo, host="codex", executable=fake)
    if ends == "approved":
        assert run.execute()["status"] == "approved"
    else:
        with pytest.raises(hosts.Stop) as stopped:
            run.execute()
        assert stopped.value.code == ("internal_error" if ends == "crash" else ends)
        assert bool(homes) == (ends == "crash")
    assert list(temp.glob("harness-codex-*")) == []
    assert (codex_user["home"] / ".codex/auth.json").read_text() == SIGN_IN


@pytest.mark.parametrize("host", ["claude", "gemini", "agy"])
def test_other_hosts_get_no_codex_home_or_skill_flags(tmp_path, monkeypatch, host):
    seen, fake = tmp_path / "seen.json", tmp_path / host
    fake.write_text(
        f"#!{sys.executable}\nimport json, os, sys\nsys.stdin.read()\n"
        f"json.dump([sys.argv, dict(os.environ)], open({str(seen)!r}, 'w'))\nsys.exit(1)\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("CODEX_HOME", "/the/users/own")
    for role in ("writer", "reviewer1"):
        session = hosts.Session(host, role, tmp_path, tmp_path, executable=str(fake))
        with pytest.raises(hosts.Stop):
            session.send("work")
        argv, env = json.loads(seen.read_text())
        assert env["CODEX_HOME"] == "/the/users/own" and "skills." not in " ".join(argv)
