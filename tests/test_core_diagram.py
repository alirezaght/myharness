"""Tests for #330: zero-token logical diagram, unified progress box, foreground announce,
Antigravity/Gemini progress events, and enriched Codex widget snapshots."""

import json
import os
import shutil
import stat
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from harness.core import cli, context, diagram, progress, viewer, widget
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
    assert by_path["test_billing.py"]["status"] == "unknown"

    edge_kinds = {e["kind"] for e in data["edges"]}
    assert {"imports", "covers", "warning"}.issubset(edge_kinds)
    assert "flowchart LR" in data["mermaid"]
    assert "billing.py" in data["mermaid"] and "util.py" in data["mermaid"]
    assert any("billing.py" in line and "★" in line for line in data["ascii"])
    assert any("⚠" in line for line in data["ascii"])
    assert any("plan: cap amount at 100 in charge()" in line for line in data["ascii"])

    feat = diagram.build(
        repo,
        edited_paths=["billing.py"],
        analysis="PLACE: billing.py\nOWNER: billing.py\nCHANGE: add currency helper",
    )
    assert any("place: billing.py" in line for line in feat["ascii"])
    assert any("plan: add currency helper" in line for line in feat["ascii"])


SOLVED = dict(
    tests=dict(passed=True),
    ascii=["callers(api.py) ──▶ [★billing.py (+2/-0)]"],
    change=dict(
        CAUSE="no cap in charge()",
        OWNER="billing.charge",
        CHANGE="cap the amount at 100 inside charge()",
        PLACE="billing.py",
    ),
    nodes=[
        dict(layer="changed", label="billing.py", added=2, removed=0),
        dict(layer="tests", label="test_billing.py", status="pass"),
    ],
)


def test_the_solution_is_cause_fix_proof_and_files_for_every_host():
    sol = diagram.solution(SOLVED)
    assert sol["ready"] and sol["cause"] == "no cap in charge()"
    assert sol["fix"] == "cap the amount at 100 inside charge()" and sol["place"] == "billing.py"
    assert [p["text"] for p in sol["proof"]] == ["Tests pass", "Review pending"]
    assert sol["files"] == [dict(name="billing.py", added=2, removed=0)]
    done = diagram.solution(
        SOLVED, dict(status="approved", review="APPROVE", findings=[], added=2, removed=0)
    )
    assert [p["tone"] for p in done["proof"]] == ["ok", "ok"] and done["size"] == "+2 −0 lines"
    assert (
        diagram.solution(SOLVED, dict(findings=["a gap"]))["proof"][2]["text"]
        == "1 open finding(s)"
    )
    assert diagram.solution(SOLVED, dict(stop=dict(code="x")))["proof"][-1]["tone"] == "bad"
    failing = dict(
        SOLVED, tests=dict(passed=False), nodes=[dict(layer="tests", label="t", status="fail")]
    )
    assert diagram.solution(failing)["proof"][0] == dict(text="Tests fail", tone="bad")
    rows = diagram.solution_lines(sol)
    assert rows[0].startswith("How it works") and rows[2] == "billing.py"
    assert rows[1].startswith("cap the amount") and rows[-1].strip() == "billing.py +2 −0"


def test_before_the_writer_states_a_cause_there_is_no_solution_to_draw():
    sol = diagram.solution(dict(nodes=[dict(layer="changed", label="a.py")]))
    assert sol["ready"] is False
    assert "Waiting for the writer" in diagram.solution_lines(sol)[0]
    assert diagram.solution(None)["ready"] is False


def test_draft_survives_edits_but_never_becomes_a_stopped_result(tmp_path):
    live = diagram.LiveDiagram(tmp_path, dict(round=1), None, [])
    live.update("Found the owner.")
    live.edit("fee.py")
    live.update("Found the owner.")
    live.update("The cap applies before tax.")
    data = diagram.read(tmp_path)
    assert data["solution"]["updates"] == ["Found the owner.", "The cap applies before tax."]
    assert not data["solution"]["proof"]
    assert data["solution"]["files"][0]["name"] == "fee.py"
    stopped = diagram.solution(data, dict(status="stopped", stop=dict(code="writer_failed")))
    assert not stopped["updates"] and "Found the owner." not in diagram.solution_lines(stopped)


def test_terminal_explanation_uses_live_phase_for_malformed_stage():
    sol = diagram.solution(dict(stage={}, round=1, change={"CHANGE": "Rename the label"}))
    assert diagram.solution_lines(sol)[:2] == ["How it works · live · round 1", "Rename the label"]


def test_progress_generic_tools_on_edit_and_render_box(tmp_path):
    edited = []
    p = progress.Progress(tmp_path, meta={"writer_model": "opus", "reviewer_model": "fable"})
    p.stage("writer, round 1", writer=True)
    turn = p.turn("agy", "/repo", on_edit=edited.append)
    turn({"type": "tool_use", "id": "1", "name": "search_web", "input": {"query": "x"}})
    turn(
        {
            "type": "tool_use",
            "id": "2",
            "name": "replace_file_content",
            "input": {"TargetFile": "/repo/billing.py"},
        }
    )
    turn(
        {"type": "tool_use", "id": "3", "name": "invoke_subagent", "input": {"Role": "Researcher"}}
    )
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
        diagram_data=SOLVED,
        meta=view_disk["meta"],
        color=False,
    )
    joined = "\n".join(box)
    assert box[0].startswith("╭") and box[-1].startswith("╰")
    assert "opus → fable" in joined
    assert "How it works" in joined and "cap the amount" in joined
    assert "billing.py +2 −0" in joined
    assert "Checks · Tests pass" in joined and "Review pending" in joined


def test_foreground_run_announces_live_writes_diagram_and_cli_diagram_works(
    tmp_path, monkeypatch, capsys
):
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
                print(json.dumps(dict(event="init", init=dict(agent="myharness-review", permission_mode="strict"))))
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

    # Enriched widget.snapshot() exposes status, meta, spec, diagram, and summary
    shot = widget.snapshot(task, since=0)
    assert shot["waiting"] is False and shot["final"] is True
    assert shot["status"] == "approved"
    assert shot["spec"] == "Cap charge at 100."
    assert shot["meta"]["writer_model"] == "gemini-4-neon-medium"
    assert shot["diagram"]["stage"] == "verified"
    assert shot["summary"]["status"] == "approved"
    assert shot["summary"]["added"] >= 1
    assert shot["summary"]["change"]["CHANGE"] == "cap charge at 100"

    # `harness diagram --mermaid` outputs Mermaid flowchart
    capsys.readouterr()
    assert cli.main(["diagram", task, "--repository", str(repo), "--mermaid"]) == 0
    out = capsys.readouterr().out
    assert "flowchart LR" in out and "billing.py" in out

    # plain `harness diagram` is the solution: cause, fix, proof, files; `--flow` the file flow
    assert cli.main(["diagram", task, "--repository", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "cap charge at 100" in out and "Checks · Tests pass" in out and "Review: approved" in out
    assert "billing.py" in out and "changed ·" in out
    assert cli.main(["diagram", task, "--repository", str(repo), "--flow"]) == 0
    assert "★billing.py" in capsys.readouterr().out


def sidecar(tmp_path, task=None, attempt=None, conversation=None):
    main_mjs = (
        Path(__file__).resolve().parents[1] / "plugins/myharness/sidecars/harness_progress/main.mjs"
    )
    script = f"""
import {{ registerHooks }} from 'node:module';
registerHooks({{
  resolve(specifier, ctx, next) {{
    if (specifier === 'sidecar_sdk') return {{ shortCircuit: true, url: 'mock://sidecar_sdk' }};
    return next(specifier, ctx);
  }},
  load(url, ctx, next) {{
    if (url === 'mock://sidecar_sdk') {{
      return {{
        shortCircuit: true,
        format: 'module',
        source: 'export class SidecarApp {{ page(){{}} api(){{}} run(){{}} }} export class Response {{}}',
      }};
    }}
    return next(url, ctx);
  }},
}});
const mod = await import({json.dumps(main_mjs.as_uri())});
console.log(JSON.stringify(mod.buildResponse(...{json.dumps([task, attempt, conversation])})));
"""
    env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(run.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_antigravity_sidecar_build_response_exposes_spec_plan_summary_and_rejects_symlink(tmp_path):
    task = "t20261209-120000-abcdef"
    folder = tmp_path / "repo/.git/myharness/tasks" / task
    folder.mkdir(parents=True)
    (folder / "spec.md").write_text(
        "Add rate limit.\n\nClarified with the developer:\nUse 100 req/min per key.\n"
    )
    (folder / "progress.view.json").write_text(
        json.dumps(
            {
                "task": task,
                "started": 1000,
                "head": "APPROVED · 1 round(s) · 420 tokens",
                "done": ["  ✓ writer, round 1: done (0:10)"],
                "stage": None,
                "rest": [],
                "plan": ["Inspect middleware", "Add token bucket"],
                "final": True,
                "t": 12,
            }
        )
    )
    (folder / "result.json").write_text(
        json.dumps(
            {
                "status": "approved",
                "rounds": 1,
                "size": {"added": 14, "removed": 2},
                "files": ["middleware.py", "version.txt"],
                "possible_concurrent_files": ["version.txt"],
                "open_findings": ["middleware.py: check burst edge case"],
                "removal_candidates": ["unused helper"],
                "root_cause": "PLACE: middleware.py\nOWNER: middleware.py\nCHANGE: enforce 100 req/min",
                "usage": {"tokens": 420, "breakdown": {"input": 300, "output": 120}},
            }
        )
    )
    live = tmp_path / "state/myharness/live"
    live.mkdir(parents=True)
    note = {"task": task, "view": str(folder / "progress.view.json"), "at": 1000}
    (live / f"{task}.json").write_text(json.dumps(note))
    (live / "latest.json").write_text(json.dumps(note))

    payload = sidecar(tmp_path, task)
    snap = payload["snapshot"]
    assert "Add rate limit." in snap["spec"]
    assert "Use 100 req/min per key." in snap["spec"]
    assert snap["plan"] == ["Inspect middleware", "Add token bucket"]
    assert snap["summary"]["added"] == 14 and snap["summary"]["removed"] == 2
    assert snap["summary"]["files"] == ["middleware.py", "version.txt"]
    assert snap["summary"]["possible_concurrent_files"] == ["version.txt"]
    assert snap["summary"]["findings"] == ["middleware.py: check burst edge case"]
    assert snap["summary"]["change"] == {
        "PLACE": "middleware.py",
        "OWNER": "middleware.py",
        "CHANGE": "enforce 100 req/min",
    }

    # Symlinked spec.md must never be read
    secret = tmp_path / "secret.md"
    secret.write_text("SECRET_SPEC")
    (folder / "spec.md").unlink()
    (folder / "spec.md").symlink_to(secret)
    snap2 = sidecar(tmp_path, task)["snapshot"]
    assert snap2["spec"] is None and "SECRET_SPEC" not in json.dumps(snap2)


def test_run_evidence_does_not_depend_on_the_graph():
    paths = [f"src/{i}/same.py" for i in range(12)] + [f"tests/test_{i}.py" for i in range(9)]
    d = diagram.build(changed=paths, tests=dict(command="pytest -k small", passed=True))
    sol = d["solution"]
    assert sol["counts"] == dict(total=21, source=12, tests=9)
    assert [f["name"] for f in sol["files"]] == paths
    assert "pytest -k small" in sol["proof"][0]["text"]
    assert all(n["status"] == "unknown" for n in d["nodes"] if n["layer"] == "tests")
    for tests, label in [
        (dict(env_error=True, passed=False), "unavailable"),
        (dict(skipped=True), "skipped"),
        (dict(preexisting=True), "base"),
        (dict(passed=False), "fail"),
    ]:
        assert label in diagram.evidence(tests)[0]["text"]
    assert diagram.evidence(None)[0]["text"] == "Tests pending"
    assert all(p["tone"] != "ok" for p in diagram.evidence(None, dict(status="unknown")))
    proof = diagram.evidence(
        None,
        dict(
            review="APPROVE",
            status="needs_attention",
            notes=[dict(code="review_unverified", detail="helper missing")],
        ),
    )
    assert [p["tone"] for p in proof] == ["wait", "ok", "wait", "wait"]
    assert "helper missing" in proof[2]["text"]
    resolved = diagram.evidence(
        dict(passed=True, exit=False), dict(open_findings=[], findings=["resolved"])
    )
    assert resolved[0]["tone"] != "ok"
    assert not any("open finding" in row["text"] for row in resolved)


def test_behavior_examples_are_optional_and_validate_the_captured_source(tmp_path):
    from harness.core import parsing

    repo = tmp_path / "demo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "view.astro").write_text("one\ntwo\n")
    (repo / "password.py").write_text("secret\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
        cwd=repo,
        check=True,
    )
    (repo / "view.astro").write_text("one\ntwo\nthree\n")
    for kind in ("branch", "sequence", "state"):
        data = dict(
            kind=kind,
            input="Submit again",
            rule="Use the same key",
            cases=[["Already paid", "Return receipt"], ["New", "Charge once"]],
            same="Amount",
            refs=["view.astro:2", "view.astro:3", "password.py:1", "../foo:1", "unknown:2"],
        )
        reply = "CHANGE: deduplicate\nFLOW: " + json.dumps(data) + "\nTEST_COMMAND: pytest"
        flow = diagram.explanation(reply, repo, "HEAD")
        assert flow["refs"] == ["view.astro:2"] and flow["cases"] == data["cases"]
        assert parsing.analysis(reply) == "CHANGE: deduplicate"
        sol = diagram.build(flow=flow, stage="provisional")["solution"]
        assert "Already paid → Return receipt" in "\\n".join(diagram.solution_lines(sol))
    for raw in ("", "{}", "[1]", "invalid", "x" * 3000):
        assert diagram.explanation("FLOW: " + raw, repo, "HEAD") is None


def test_a_list_of_places_is_one_field_of_the_change_the_views_read():
    from harness.core import parsing

    account = parsing.analysis(
        "CHANGE:\n- OWNER: the store\n- CHANGE: erase in each store\n- PLACES:\n"
        "  - CHANGE: the change log, entries rewritten\n  - users table: row deleted\n"
    )
    places = "- CHANGE: the change log, entries rewritten - users table: row deleted"
    change = dict(OWNER="the store", CHANGE="erase in each store", PLACES=places)
    assert diagram._parse_change(account) == change
    assert progress.result_summary(dict(root_cause=account))["change"] == change
    # the explanation still names the change itself, not an item of the list
    sol = diagram.solution({}, dict(root_cause=account, files=["store.py"]))
    assert sol["fix"] == "erase in each store" and sol["owner"] == "the store"


def test_damaged_saved_examples_fall_back_to_the_change_and_available_paths():
    data = dict(
        flow=dict(kind="branch", input="Retry", rule="Check key", cases=[["Missing"]]),
        nodes=5,
        files=[None, {}, dict(name=[]), dict(name="app.py")],
        change={"CHANGE": "Reuse the receipt"},
    )
    sol = diagram.solution(data, dict(root_cause=["legacy"], files=["app.py", "test_app.py"]))
    lines = "\n".join(diagram.solution_lines(sol))
    assert sol["flow"] is None and "Reuse the receipt" in lines and "Retry" not in lines
    assert "2 changed" in lines and "test_app.py" in lines
    assert progress.status_of({"final": True, "head": "APPROVEDISH"}) == "unknown"


def test_both_browser_views_render_the_same_untrusted_cases_and_all_files():
    if not shutil.which("node"):
        pytest.skip("Node unavailable")
    root = Path(__file__).resolve().parents[1]
    fixture = diagram.build(
        changed=[f"src/{i}/same.py" for i in range(20)],
        flow=dict(
            kind="branch",
            input="Send <b>again</b>",
            rule="Check ID",
            question="When is the filter sent?",
            cases=[
                ["On", "Send the filter"],
                ["Off", "Omit the filter"],
                ["Shared link without access", "Omit the filter"],
                ["Save an alert", "Save without the filter"],
            ],
            changed="The filter depends on recipient access",
            same="Amount",
            refs=["src/0/same.py:1"],
        ),
    )["solution"]
    output = []
    for path in ["harness/core/widget.html", "plugins/myharness/sidecars/harness_progress/app.js"]:
        text = (root / path).read_text()
        render = text[text.index("  let behaviorKey") : text.index("  function updateHistory")]
        esc = next(line for line in text.splitlines() if "const esc = " in line)
        js = (
            esc
            + render
            + """
const root={querySelector:()=>null,querySelectorAll:()=>[]}
const $=()=>root
renderSolution({ready:true,phase:"live",updates:["Find <owner>","Reuse the receipt."]})
console.log(JSON.stringify(root.innerHTML))
renderSolution({ready:false,phase:"updating"}, {
  nodes:[
    {id:"a",label:"<api>.py",layer:"callers"},
    {id:"b",label:"worker.py",layer:"changed",owner:true,added:3,removed:1},
    {id:"c",label:"io.py",layer:"dependencies"},
    {id:"d",label:"test.py",layer:"tests",status:"pass"}
  ],
  edges:[
    {from:"a",to:"b",kind:"calls"}, {from:"b",to:"c",kind:"calls"},
    {from:"c",to:"b",kind:"warning"}, {from:"b",to:"a",kind:"calls"},
    {from:"d",to:"b",kind:"covers"}, {from:"unknown",to:"b",kind:"calls"}
  ],
  mermaid:'flowchart LR\\n  A["</pre><img src=x>"] --> B'
})
console.log(JSON.stringify(root.innerHTML))
renderSolution(JSON.parse(process.argv[1]))
console.log(root.innerHTML)
renderSummary({summary:{possible_concurrent_files:["<i>version.txt"]}})
console.log(root.innerHTML)
"""
        )
        html = subprocess.check_output(["node", "-e", js, json.dumps(fixture)], text=True)
        draft, graph, html = html.split("\n", 2)
        preview = ET.fromstring("<root>" + json.loads(draft) + "</root>")
        assert preview.findtext("h3") == "Writer’s draft"
        assert [p.text for p in preview.findall("p")] == ["Find <owner>", "Reuse the receipt."]
        assert "Writer’s draft" not in graph + html
        view = ET.fromstring("<root>" + json.loads(graph) + "</root>")
        assert "Updating explanation" in view.findtext("p")
        assert view.findtext("h4") == "File relationships"
        assert [node.text for node in view.findall(".//code")] == [
            "<api>.py",
            "test.py",
            "★ worker.py",
            "io.py",
        ]
        arrows = view.findall("./div/svg/g")
        assert all(g.find("path") is not None and g.find("polygon") is not None for g in arrows)
        assert [g.findtext("title") for g in arrows] == [
            "<api>.py calls → worker.py",
            "worker.py calls → io.py",
            "io.py warning → worker.py",
            "worker.py calls → <api>.py",
            "test.py covers → worker.py",
        ]
        source = view.find("details")
        assert "open" not in source.attrib and source.findtext("summary") == "View source"
        assert source.findtext("pre") == 'flowchart LR\n  A["</pre><img src=x>"] --> B'
        assert view.find(".//img") is None
        assert "Send &lt;b&gt;" in html and "20 changed files" in html
        assert "When is the filter sent?" in html and "Changed" in html
        assert "Shared link without access" in html and "Save without the filter" in html
        assert "src/19/same.py" in html
        assert "aria-pressed" in html and "Tests pending" in html
        assert "Possible concurrent edits" in html and "&lt;i&gt;version.txt" in html
        output.append((graph, html))
    assert output[0] == output[1]


def _start(store, task):
    row = store.begin(task)
    meta = dict(attempt=row["attempt"], revision=row["revision"])
    cli.announce(task, store.folder(task))
    run = progress.Progress(store.folder(task), meta=meta)
    run.stage("writer, round 1")
    return run, meta


def _complete(store, task, change, status="approved"):
    run, meta = _start(store, task)
    run.emit("plan", "Plan", steps=[change])
    run.outcome("writer finished " + change)
    receipt = dict(
        task=task, status=status, root_cause="CHANGE: " + change, files=[change + ".py"], **meta
    )
    store.finish(task, receipt, notify=lambda r: run.emit("final", r["status"].upper()))
    return meta["attempt"]


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    store = Store(_seed_graph_repo(tmp_path))
    first = store.create("Limit charges", session="chat-a")
    before = _complete(store, first, "first try", "stopped")
    store.amend(first, "Exclude refunds")
    after = _complete(store, first, "revised")
    active = store.create("Add invoice", session="chat-a")
    _start(store, active)
    other = store.create("Outside", session="chat-b")
    private = _complete(store, other, "unrelated")
    cli.announce(first, store.folder(first))  # a wait mustn't move the conversation's live pointer
    return store, active, before, after, private


def test_codex_thread_panel_reopens_only_the_latest_run_in_this_chat(history):
    _, active, before, after, private = history

    def panel(thread, name="harness_progress", **args):
        params = dict(name=name, arguments=args, _meta={"threadId": thread})
        return widget.handle(dict(method="tools/call", params=params))["structuredContent"]

    assert panel("chat-a")["task"] == active
    view = panel("chat-a", "harness_progress_view", history=True)
    assert [run["attempt"] for run in view["recent"]] == [after, before]
    saved = panel("chat-a", "harness_progress_view", history=True, attempt=before)
    assert saved["spec"] == "Limit charges"
    wrong = panel("chat-a", "harness_progress_view", history=True, attempt=private)
    assert wrong["waiting"] and "unrelated" not in json.dumps(wrong)
    finished = panel("chat-b")
    assert finished["final"] and finished["meta"]["attempt"] == private
    for unknown in (None, "other"):
        assert panel(unknown)["task"] is None
        assert panel(unknown, "harness_progress_view", history=True)["task"] is None


def test_widget_and_local_page_use_the_current_tasks_session_and_preserve_attempts(history):
    store, active, before, after, private = history

    def refresh(attempt=None):
        args = dict(task=active, since=0, history=True)
        if attempt:
            args["attempt"] = attempt
        return widget.call("harness_progress_view", args)["structuredContent"]

    live = refresh()
    assert live["spec"] == "Add invoice" and live["status"] == "running"
    assert [r["attempt"] for r in live["recent"]] == [after, before]
    assert "recent" not in widget.call("harness_progress", dict(task=active))["structuredContent"]
    assert (
        "recent" not in widget.call("harness_progress_view", dict(task=active))["structuredContent"]
    )
    assert "chat-a" not in json.dumps(live)
    old = refresh(before)
    assert old["status"] == "stopped" and old["spec"] == "Limit charges"
    assert old["solution"]["fix"] == "first try" and old["plan"] == ["first try"]
    assert old["summary"]["files"] == ["first try.py"] and "first try" in old["done"][0]
    assert "Exclude refunds" in refresh(after)["spec"]
    assert refresh(after)["meta"]["revision"] == 2
    reopening = widget.snapshot(
        old["task"], since=refresh(after)["started"] + refresh(after)["elapsed"] + 1, history=True
    )
    assert reopening["waiting"] and reopening["recent"][0]["attempt"] == after
    assert refresh()["task"] == active
    url = f"/tok/view?task={active}&attempt={before}"
    assert json.loads(viewer.respond(url, "localhost:9", "tok", 9)[2]) == old
    for attempt in (private, "../index", "0" * 32):
        assert refresh(attempt)["waiting"] and "unrelated" not in json.dumps(refresh(attempt))
    # A missing or replaced archive must not fall through to a different attempt.
    saved = next((store.root / "history").glob(f"*/{before}.json"))
    saved.unlink()
    assert refresh(before)["waiting"]
    saved.symlink_to(saved.with_name(after + ".json"))
    assert refresh(before)["waiting"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_agy_follows_its_conversation_even_when_other_chats_and_waits_are_newer(tmp_path, history):
    store, active, before, after, private = history
    live = sidecar(tmp_path, conversation="chat-a")
    assert live["activeTask"] == live["latestRunning"] == active
    assert [r["attempt"] for r in live["recent"]] == [after, before]
    old = sidecar(tmp_path, attempt=before, conversation="chat-a")
    assert old["snapshot"]["spec"] == "Limit charges"
    assert old["snapshot"]["summary"]["solution"]["fix"] == "first try"
    assert old["latestRunning"] == active
    assert sidecar(tmp_path, active, after)["snapshot"]["meta"]["revision"] == 2
    assert not sidecar(tmp_path, active, private, "chat-a")["snapshot"]
    assert not sidecar(tmp_path, active, "../index", "chat-a")["snapshot"]
    assert not sidecar(tmp_path, active, conversation="empty")["snapshot"]
    assert not sidecar(tmp_path)["recent"]
    assert not sidecar(tmp_path, conversation="chat-b")["recent"]
    current = store.create("Another request", session="chat-a")
    _start(store, current)
    assert sidecar(tmp_path, conversation="chat-a")["activeTask"] == current


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_stale_revision_stays_out_of_the_live_view_and_archived_history(tmp_path, history):
    store, active, before, _, _ = history
    prior = next((store.root / "history").glob(f"*/{before}.json"))
    saved = json.loads(prior.read_text())
    prior.write_text(json.dumps(dict(saved, head="APPROVED")))
    assert not sidecar(tmp_path, active, before)["snapshot"]
    assert widget.snapshot(active, attempt=before)["waiting"]
    saved["summary"]["revision"] += 1
    prior.write_text(json.dumps(saved))
    assert not sidecar(tmp_path, active, before)["snapshot"]
    assert widget.snapshot(active, attempt=before)["waiting"]

    folder = store.folder(active)
    view = json.loads((folder / progress.VIEW).read_text())
    view.update(final=True, head="STOPPED")
    (folder / progress.VIEW).write_text(json.dumps(view))
    stale = dict(task=active, attempt=view["meta"]["attempt"], revision=0, status="approved")
    (folder / "result.json").write_text(json.dumps(stale))
    (folder / diagram.FILE).write_text(json.dumps(stale))
    snap = sidecar(tmp_path, active)["snapshot"]
    assert snap["waiting"] and not snap["diagram"] and not snap["final"]
    fresh = dict(task=active, status="stopped", **view["meta"])
    (folder / "result.json").write_text(json.dumps(fresh))
    snap = sidecar(tmp_path, active)["snapshot"]
    assert snap["final"] and snap["summary"]["status"] == "stopped" and not snap["diagram"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_agy_without_a_diagram_distinguishes_the_first_round_from_a_correction(tmp_path, history):
    store, task, _, _, _ = history
    path = store.folder(task) / progress.VIEW
    view = json.loads(path.read_text())
    for round_, phase in [(1, "live"), (2, "updating")]:
        path.write_text(json.dumps(dict(view, round=round_)))
        assert sidecar(tmp_path, task)["snapshot"]["solution"]["phase"] == phase


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_native_and_browser_drafts_follow_only_the_current_round(tmp_path, history):
    store, task, *_ = history
    folder = store.folder(task)
    path = folder / progress.VIEW
    view = json.loads(path.read_text())
    run = progress.Progress(folder, meta=view["meta"])
    run.stage("writer, round 1", writer=True, round=1)
    live = diagram.LiveDiagram(folder, dict(view["meta"], task=task, round=1), None, [])
    turn = run.turn("agy", "/repo", on_update=live.update, on_edit=live.edit)
    steps = [dict(title="Check retry ownership", status="in_progress")]
    turn(
        dict(
            event="step_update",
            step_update=dict(
                step_type="tool",
                step_index=1,
                state="DONE",
                tool_name="update_steps",
                tool_info=dict(parameters=dict(steps=steps)),
            ),
        )
    )
    turn(dict(type="tool_use", name="edit_file", input=dict(Path="/repo/checkout.py")))
    for snap in (sidecar(tmp_path, task)["snapshot"], widget.snapshot(task, since=0)):
        assert snap["solution"]["ready"]
        assert snap["solution"]["updates"] == ["Step 1/1 · Check retry ownership"]
        assert snap["solution"]["files"][0]["name"] == "checkout.py"
    run.stage("writer, round 2", writer=True, round=2)
    for snap in (sidecar(tmp_path, task)["snapshot"], widget.snapshot(task, since=0)):
        assert "Check retry ownership" not in json.dumps(snap)


def test_an_unknown_session_is_private_to_one_task_and_history_is_optional(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    store = Store(_seed_graph_repo(tmp_path))
    first, second = store.create("First"), store.create("Second")
    _complete(store, first, "private")
    attempt = _complete(store, second, "retry", "stopped")
    _complete(store, second, "done")
    shot = widget.snapshot(second, since=0, history=True)
    assert [r["attempt"] for r in shot["recent"]] == [attempt]
    path = next((store.root / "history").glob(f"*/{attempt}.json")).with_name("index.json")
    path.write_text("{")
    _complete(store, second, "next")
    assert store.get(second)["status"] == "approved"
    assert widget.snapshot(second, since=0, history=True)["recent"] == []


@pytest.mark.parametrize(
    "env", ["CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID", "CLAUDE_CODE_SESSION_ID"]
)
def test_history_follows_conversation_across_worktrees_but_task_lookup_stays_local(
    tmp_path, monkeypatch, env
):
    from io import StringIO

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv(env, "conversation")
    repo = _seed_graph_repo(tmp_path)
    monkeypatch.chdir(repo)
    if env == "CODEX_THREAD_ID":
        cli.intake(
            json.dumps(dict(prompt="$harness Original", session_id="conversation")), plain=True
        )
    elif env == "ANTIGRAVITY_CONVERSATION_ID":
        cli.intake(
            json.dumps(dict(lastUserInput="/harness Original", conversationId="conversation"))
        )
    else:
        cli.intake(json.dumps(dict(prompt="/harness Original", session_id="conversation")))
    store = Store(repo)
    previous = _complete(store, store.latest("conversation"), "saved")
    other = tmp_path / "other-worktree"
    git(repo, "worktree", "add", "-q", "--detach", str(other))
    sibling = Store(other)
    other_task = sibling.create("Another worktree", session="conversation")
    linked = _complete(sibling, other_task, "linked")
    assert store.latest("conversation") != other_task
    private = _complete(sibling, sibling.create("Another chat", session="elsewhere"), "private")
    monkeypatch.setattr(sys, "stdin", StringIO("Follow-up"))
    assert cli.main(["record"]) == 0
    current = store.latest()
    _start(store, current)
    shot = widget.snapshot(current, history=True)
    assert shot["spec"] == "Follow-up"
    assert [r["attempt"] for r in shot["recent"]] == [linked, previous]
    assert shot["recent"][0]["worktree"].endswith("other-worktree")
    assert shot["recent"][1]["worktree"].endswith("repo")
    assert widget.snapshot(current, attempt=linked)["solution"]["fix"] == "linked"
    assert widget.snapshot(current, attempt=private)["waiting"]
    if env == "ANTIGRAVITY_CONVERSATION_ID" and shutil.which("node"):
        assert sidecar(tmp_path, current, linked)["snapshot"]["spec"] == "Another worktree"


def test_retry_timeline_validates_ranges_and_keeps_actor_order(tmp_path, monkeypatch):
    repo = _seed_graph_repo(tmp_path)
    payload = dict(
        kind="sequence",
        input="Two workers retry one payment",
        rule="Lock the row until the first worker saves the receipt",
        before=[["Worker A", "Calls gateway"], ["Worker B", "Calls gateway again"]],
        cases=[
            ["Worker A", "Locks payment"],
            ["Worker B", "Waits"],
            ["Worker A", "Saves receipt"],
            ["Worker B", "Rechecks status and skips the gateway"],
        ],
        same="A second worker waits for the transaction.",
        refs=["billing.py:1-2", "billing.py:1-2", "billing.py:2-1", "billing.py:1-999"],
    )
    flow = diagram.explanation("FLOW: " + json.dumps(payload), repo, "HEAD")
    assert flow["refs"] == ["billing.py:1-2"]
    data = diagram.build(flow=flow, stage="verified")
    lines = diagram.solution_lines(data["solution"])
    assert (
        lines.index("Before")
        < lines.index("2. Worker B → Calls gateway again")
        < lines.index("After")
    )
    assert lines.index("2. Worker B → Waits") < lines.index(
        "4. Worker B → Rechecks status and skips the gateway"
    )
    monkeypatch.setenv("COLUMNS", "36")
    box = progress.render_box("task", [], diagram_data=data, color=False)
    assert all(len(line) <= 36 for line in box)
    assert "skips the gateway" in " ".join(" ".join(line.strip(" │") for line in box).split())


def test_each_attempt_keeps_only_its_own_solution_and_test_scope():
    old = diagram.build(
        identity=dict(task="sample", attempt="a", revision=1),
        commit="old",
        analysis="CHANGE: obsolete",
        tests=dict(passed=True, command="old-test"),
    )
    res = dict(
        task="sample",
        attempt="a",
        revision=1,
        commit="new",
        status="needs_attention",
        files=["tests/test_a.py", "tests/test_b.py"],
        review="APPROVE",
        tests=dict(passed=True, exit=0, command="new-test"),
        notes=[dict(code="no_test_command")],
    )
    current = diagram.solution(old, res)
    assert current["counts"] == dict(total=2, source=0, tests=2)
    assert "obsolete" not in str(current) and "old-test" not in str(current)
    assert current["proof"][0] == dict(text="Tests pass · new-test", tone="ok")
    proof = diagram.evidence(None, dict(status="approved", review="APPROVE", removal_only=True))
    assert all(row["tone"] != "ok" for row in proof)


def test_legacy_and_unsupported_snapshots_use_the_change_sentence(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _seed_graph_repo(tmp_path)
    store = Store(repo)
    task = store.create("Rename a label")
    run, identity = _start(store, task)
    receipt = dict(
        task=task,
        status="approved",
        solution={"version": 99},
        root_cause="CHANGE: Rename",
        **identity,
    )
    run.emit("final", "APPROVED")
    (store.folder(task) / "result.json").write_text(json.dumps(receipt))
    for result in (receipt, progress.result_summary(receipt)):
        box = progress.render_box(task, [], result=result, color=False)
        assert any("Rename" in row for row in box)
    shot = widget.snapshot(task, since=0)
    assert shot["solution"]["fix"] == "Rename" and shot["solution"]["flow"] is None

    # A task created before snapshots still has its ordinary change block.
    legacy = dict(status="approved", change={"CHANGE": "Rename"})
    old = store.create("Older request")
    store.finish(old, dict(legacy, task=old))
    assert cli.main(["diagram", old, "--repository", str(repo)]) == 0
    assert "Rename" in capsys.readouterr().out


def test_same_commit_cannot_relabel_an_old_rounds_branches_or_evidence():
    identity = dict(task="sample", attempt="a", revision=1)
    old = diagram.build(
        identity=dict(identity, round=1),
        commit="same",
        flow=dict(
            kind="branch", input="Example", rule="Old rule", cases=[["Old case", "Old result"]]
        ),
        tests=dict(passed=True, command="old-test"),
    )
    corrected = dict(
        identity, rounds=2, commit="same", status="approved", root_cause="CHANGE: Rename"
    )
    for receipt in (corrected, dict(corrected, solution=old["solution"])):
        sol = diagram.solution(old, receipt)
        assert sol["flow"] is None and sol["fix"] == "Rename" and sol["round"] == 2
        assert "old-test" not in str(sol)
    with_final = dict(corrected, rounds=1, solution=dict(old["solution"], flow=None))
    assert diagram.solution(old, with_final)["flow"] is None


@pytest.mark.skipif(not shutil.which("node"), reason="needs node to execute sidecar main.mjs")
def test_agy_reads_the_same_final_explanation_when_a_snapshot_is_unsupported(tmp_path, history):
    store, task, _, _, _ = history
    run, identity = _start(store, task)
    folder = store.folder(task)
    previous = diagram.build(
        identity=dict(identity, task=task, round=1),
        commit="same",
        flow=dict(kind="branch", input="Example", rule="Old rule", cases=[["Yes", "Old result"]]),
    )
    diagram.write(folder, previous)
    receipt = dict(
        identity,
        task=task,
        commit="same",
        rounds=2,
        status="approved",
        root_cause="CHANGE: Rename",
        solution=dict(previous["solution"], version=99),
    )
    run.emit("final", "APPROVED")
    (folder / "result.json").write_text(json.dumps(receipt))
    for snap in (sidecar(tmp_path, task)["snapshot"], widget.snapshot(task, since=0)):
        assert snap["final"] and snap["solution"]["fix"] == "Rename" and not snap["diagram"]
        assert "Old rule" not in json.dumps(snap["solution"])


def test_upgrade_collects_only_this_chats_saved_worktrees(tmp_path, monkeypatch):
    import hashlib

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _seed_graph_repo(tmp_path)
    other = tmp_path / "feature" / "repo"
    git(repo, "worktree", "add", "-q", "--detach", str(other))
    main, linked = Store(repo), Store(other)
    with monkeypatch.context() as legacy:

        def old_scope(store, row):
            data = [str(store.repo), "session", row["session"]]
            return hashlib.sha256(json.dumps(data).encode()).hexdigest()

        legacy.setattr(Store, "_scope", old_scope)
        legacy.setattr(Store, "_import_history", lambda *args: None)
        first = _complete(main, main.create("First", session="A"), "original")
        second = _complete(linked, linked.create("Second", session="A"), "feature")
        private = _complete(linked, linked.create("Private", session="B"), "other")
        index = next((main.root / "history").glob(f"*/{second}.json")).with_name("index.json")
        runs = json.loads(index.read_text())
        runs[0].pop("worktree")
        index.write_text(json.dumps([*runs, dict(runs[0], attempt="../invalid")]))

    task = main.create("Return", session="A")
    _start(main, task)
    shot = widget.snapshot(task, history=True)
    assert [(r["attempt"], r["worktree"]) for r in shot["recent"]] == [
        (second, "feature/repo"),
        (first, "repo"),
    ]
    assert widget.snapshot(task, attempt=second)["solution"]["fix"] == "feature"
    assert widget.snapshot(task, attempt=private)["waiting"]
    assert str(tmp_path) not in json.dumps(shot["recent"])


def test_history_preserves_the_matched_file_graph_across_retries(tmp_path, history):
    store, task, *_ = history
    run, meta = _start(store, task)
    diagram.publish(
        store.folder(task), edited_paths=["billing.py"], identity=dict(task=task, **meta)
    )
    receipt = dict(task=task, status="stopped", **meta)
    store.finish(task, receipt, notify=lambda r: run.emit("final", "STOPPED"))
    _start(store, task)
    assert widget.snapshot(task)["diagram"] is None
    old = widget.snapshot(task, attempt=meta["attempt"])
    assert "billing.py" in old["diagram"]["mermaid"]
    if shutil.which("node"):
        assert sidecar(tmp_path, task, meta["attempt"])["snapshot"]["diagram"] == old["diagram"]
    path = next((store.root / "history").glob(f"*/{meta['attempt']}.json"))
    archived = json.loads(path.read_text())
    archived["diagram"]["attempt"] = "wrong"
    path.write_text(json.dumps(archived))
    assert not widget.snapshot(task, attempt=meta["attempt"]).get("diagram")
    if shutil.which("node"):
        assert not sidecar(tmp_path, task, meta["attempt"])["snapshot"].get("diagram")
