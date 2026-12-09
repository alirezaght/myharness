"""Tests for #330: zero-token logical diagram, unified progress box, foreground announce,
Antigravity/Gemini progress events, and enriched Codex widget snapshots."""

import json
import stat
import subprocess
import sys
import textwrap

from harness.core import cli, context, diagram, progress, widget
from harness.core.store import Store


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def _seed_graph_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "util.py").write_text("def normalize(x):\n    return max(0, x)\n")
    (repo / "billing.py").write_text(
        "from util import normalize\n\ndef charge(amount):\n    return normalize(amount)\n"
    )
    (repo / "api.py").write_text(
        "from billing import charge\n\ndef handle(req):\n    return charge(req)\n"
    )
    (repo / "test_billing.py").write_text(
        "from billing import charge\n\ndef test_charge():\n    assert charge(5) == 5\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    return repo


def test_diagram_builds_four_layers_mermaid_ascii_and_warnings(tmp_path):
    repo = _seed_graph_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD")
    (repo / "billing.py").write_text(
        "from util import normalize\n\n"
        "def charge(amount):\n    if amount > 100:\n        return 100\n    return normalize(amount)\n"
    )
    (repo / "test_billing.py").write_text(
        "from billing import charge\n\ndef test_charge():\n    assert charge(150) == 100\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "cap charge")
    commit = git(repo, "rev-parse", "HEAD")

    store = Store(repo)
    graph = context.Graph(store, repo, commit)
    analysis = (
        "CAUSE: charge did not cap values above 100\n"
        "OWNER: billing.py\n"
        "CHANGE: cap amount at 100 in charge()\n"
        "REUSE: util.normalize"
    )
    data = diagram.build(
        repo,
        base=base,
        commit=commit,
        changed=["billing.py", "test_billing.py"],
        graph=graph,
        analysis=analysis,
        arch=[{"path": "billing.py", "text": "cycle billing.py -> util.py"}],
        tests={"passed": True},
        findings=[{"text": "billing.py: check negative inputs"}],
        stage="verified",
    )

    by_path = {n["path"]: n for n in data["nodes"]}
    assert by_path["api.py"]["layer"] == "callers"
    assert by_path["billing.py"]["layer"] == "changed"
    assert by_path["billing.py"]["owner"] is True
    assert by_path["billing.py"]["added"] >= 2
    assert by_path["billing.py"]["findings"]
    assert by_path["util.py"]["layer"] == "dependencies"
    assert by_path["util.py"]["reused"] is True
    assert by_path["test_billing.py"]["layer"] == "tests"
    assert by_path["test_billing.py"]["status"] == "pass"

    edge_kinds = {e["kind"] for e in data["edges"]}
    assert {"imports", "covers", "warning"}.issubset(edge_kinds)
    assert "flowchart LR" in data["mermaid"]
    assert "billing.py" in data["mermaid"] and "util.py" in data["mermaid"]
    assert any("billing.py" in line and "★" in line for line in data["ascii"])
    assert any("⚠" in line for line in data["ascii"])


def test_progress_generic_tools_on_edit_and_render_box(tmp_path):
    edited = []
    p = progress.Progress(tmp_path, meta={"writer_model": "opus", "reviewer_model": "fable"})
    p.stage("writer, round 1", writer=True)
    turn = p.turn("agy", "/repo", on_edit=edited.append)
    turn({"type": "tool_use", "id": "1", "name": "search_web", "input": {"query": "x"}})
    turn({"type": "tool_use", "id": "2", "name": "replace_file_content", "input": {"TargetFile": "/repo/billing.py"}})
    turn({"type": "tool_use", "id": "3", "name": "invoke_subagent", "input": {"Role": "Researcher"}})
    turn.close()

    assert edited == ["billing.py"]
    records = progress.read(tmp_path)[0]
    texts = [r["text"] for r in records]
    assert "read 1 search(es)" in texts
    assert "edit billing.py" in texts
    assert "invoke_subagent: Researcher" in texts

    view_disk = json.loads((tmp_path / progress.VIEW).read_text())
    assert view_disk["meta"]["writer_model"] == "opus"

    box = progress.render_box(
        "t20261209-120000-abcdef",
        records,
        now=12,
        diagram_data={"ascii": ["callers(api.py) ──▶ [★billing.py (+2/-0)]"]},
        meta=view_disk["meta"],
        color=False,
    )
    joined = "\n".join(box)
    assert box[0].startswith("╭") and box[-1].startswith("╰")
    assert "opus → fable" in joined
    assert "diagram:" in joined and "★billing.py" in joined


def test_foreground_run_announces_live_writes_diagram_and_cli_diagram_works(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _seed_graph_repo(tmp_path)

    fake_agy = tmp_path / "fake-agy"
    fake_agy.write_text(
        textwrap.dedent(f"""\
            #!{sys.executable}
            import json, sys
            from pathlib import Path
            sys.stdin.read()
            argv = sys.argv[1:]
            perms = json.loads(argv[argv.index("--settings") + 1])["permissions"]
            if "allow" not in perms:
                reply = json.dumps(dict(verdict="APPROVE", findings=[]))
                print(json.dumps(dict(event="result", result=dict(conversation_id="rev", status="SUCCESS", response=reply, usage=dict(input_tokens=10, output_tokens=5)))))
                raise SystemExit(0)
            print(json.dumps(dict(event="step_update", step_update=dict(step_index=1, state="ACTIVE", step_type="tool", tool_name="replace_file_content", tool_info=dict(name="replace_file_content", parameters=dict(TargetFile="billing.py"))))), flush=True)
            Path("billing.py").write_text("from util import normalize\\n\\ndef charge(amount):\\n    return min(100, normalize(amount))\\n")
            Path("test_billing.py").write_text("from billing import charge\\n\\ndef test_charge():\\n    assert charge(150) == 100\\n")
            reply = (
                "CHANGE:\\n"
                "CAUSE: charge lacked an upper bound\\n"
                "OWNER: billing.py\\n"
                "CHANGE: cap charge at 100\\n"
                "REUSE: util.normalize\\n"
                "TEST_COMMAND: {sys.executable} -m pytest -q -p no:cacheprovider"
            )
            print(json.dumps(dict(event="result", result=dict(conversation_id="wr", status="SUCCESS", response=reply, usage=dict(input_tokens=40, output_tokens=15)))))
        """)
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

    store = Store(repo)
    task = store.create("Cap charge at 100.")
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
        ]
    )
    assert rc == 0

    # Foreground runs now announce live notes so every widget can see them
    live_note = tmp_path / "state/myharness/live" / f"{task}.json"
    assert live_note.is_file()

    # Verified logical diagram was saved at 0 model tokens
    diag = diagram.read(store.folder(task))
    assert diag and diag["stage"] == "verified"
    assert any(n["path"] == "billing.py" and n["owner"] for n in diag["nodes"])

    # Enriched widget.snapshot() exposes status, meta, diagram, and summary
    shot = widget.snapshot(task, since=0)
    assert shot["waiting"] is False and shot["final"] is True
    assert shot["status"] == "approved"
    assert shot["meta"]["writer_model"] == "gemini-4-neon-medium"
    assert shot["diagram"]["stage"] == "verified"
    assert shot["summary"]["status"] == "approved"

    # `harness diagram --mermaid` outputs Mermaid flowchart
    capsys.readouterr()
    assert cli.main(["diagram", task, "--repository", str(repo), "--mermaid"]) == 0
    out = capsys.readouterr().out
    assert "flowchart LR" in out and "billing.py" in out
