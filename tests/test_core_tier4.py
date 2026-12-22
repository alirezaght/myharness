"""Tests for Tier 4:
- #328: optional tree-sitter polyglot AST backend (context, slop, risk, mutants) + clean fallback
- #314: self-evolving Harness (signal ledger, keep/edit/revert tracking, repo-local rules,
  mining, offline replay, immutable surface guardrails, review-branch proposals, rejection).
"""

import json
import subprocess
from dataclasses import dataclass, field

from harness.core import cli, context, evolve, mutants, polyglot, risk, slop
from harness.core.store import Store


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


# -- fake tree-sitter AST helpers (tests real polyglot traversal without external packages) ------
@dataclass
class FakeNode:
    type: str
    start_byte: int
    end_byte: int
    start_point: tuple[int, int]
    end_point: tuple[int, int]
    children: list = field(default_factory=list)
    fields: dict = field(default_factory=dict)

    def child_by_field_name(self, name):
        return self.fields.get(name)


class FakeTree:
    def __init__(self, root_node):
        self.root_node = root_node


def _span(src_bytes, needle, start=0):
    idx = src_bytes.index(needle.encode("utf-8"), start)
    end = idx + len(needle.encode("utf-8"))
    prefix = src_bytes[:idx].decode("utf-8")
    end_prefix = src_bytes[:end].decode("utf-8")
    sp = (prefix.count("\n"), len(prefix.rsplit("\n", 1)[-1]))
    ep = (end_prefix.count("\n"), len(end_prefix.rsplit("\n", 1)[-1]))
    return idx, end, sp, ep


def _mk(src_bytes, kind, needle, *, start=0, children=None, fields=None):
    sb, eb, sp, ep = _span(src_bytes, needle, start)
    return FakeNode(kind, sb, eb, sp, ep, children=children or [], fields=fields or {})


class FakeTSParser:
    """Minimal tree-sitter-compatible parser for our TypeScript fixture."""

    def parse(self, src_bytes):
        imp_src = _mk(src_bytes, "string", "'./db'")
        imp = _mk(
            src_bytes,
            "import_statement",
            "import { query } from './db';",
            fields={"source": imp_src},
        )

        cfg_id = _mk(src_bytes, "identifier", "MAX_ITEMS")
        cfg_decl = _mk(
            src_bytes,
            "variable_declarator",
            "MAX_ITEMS = 10",
            fields={"name": cfg_id},
        )
        lex = _mk(src_bytes, "lexical_declaration", "const MAX_ITEMS = 10;", children=[cfg_decl])

        # Function `syncOrders(items)` with guard `if (items.length <= 0) { return []; }`,
        # loop `for (const item of items) { db.query(item); }`, and `path.join(base, userPath)`
        fn_name = _mk(src_bytes, "identifier", "syncOrders")
        op = _mk(src_bytes, "operator", "<=")
        rhs = _mk(src_bytes, "number", "0")
        cond = _mk(
            src_bytes,
            "binary_expression",
            "items.length <= 0",
            children=[op, rhs],
            fields={"operator": op, "right": rhs},
        )
        ret = _mk(src_bytes, "return_statement", "return [];")
        guard = _mk(
            src_bytes,
            "if_statement",
            "if (items.length <= 0) { return []; }",
            children=[cond, ret],
            fields={"consequence": ret},
        )
        q_fn = _mk(src_bytes, "member_expression", "db.query")
        q_call = _mk(src_bytes, "call_expression", "db.query(item)", fields={"function": q_fn})
        loop = _mk(
            src_bytes,
            "for_of_statement",
            "for (const item of items) { db.query(item); }",
            children=[q_call],
        )
        pj_fn = _mk(src_bytes, "member_expression", "path.join")
        pj_arg = _mk(src_bytes, "identifier", "userPath")
        pj_args = _mk(src_bytes, "arguments", "(base, userPath)", children=[pj_arg])
        pj_call = _mk(
            src_bytes,
            "call_expression",
            "path.join(base, userPath)",
            children=[pj_fn, pj_args],
            fields={"function": pj_fn, "arguments": pj_args},
        )
        fn = _mk(
            src_bytes,
            "function_declaration",
            src_bytes[src_bytes.index(b"export function") :].decode("utf-8"),
            children=[fn_name, guard, loop, pj_call],
            fields={"name": fn_name},
        )
        root = FakeNode("program", 0, len(src_bytes), (0, 0), (10, 0), children=[imp, lex, fn])
        return FakeTree(root)


# -- #328 tests ----------------------------------------------------------------------------------
def test_polyglot_fallback_works_cleanly_without_tree_sitter(monkeypatch):
    monkeypatch.setattr(polyglot, "_cached_parser", lambda _lang: None)
    assert polyglot.supports("src/app.ts") is False
    assert polyglot.extract_facts("src/app.ts", "export function hi() { return 1; }") is None
    assert polyglot.ast_mutants("src/app.ts", "if (x <= 1) {}", {1}) is None
    assert polyglot.ast_risk_signals("src/app.ts", "for (x of y) { fetch(x); }", {1}) is None
    # context.facts_for still degrades cleanly to regex generic_facts
    facts = context.facts_for("src/app.ts", "export function hi() {\n  return 1;\n}\n")
    assert any(s["name"] == "hi" for s in facts["symbols"])


def test_polyglot_ast_facts_mutants_risk_and_slop_when_parser_available(tmp_path, monkeypatch):
    ts_code = (
        "import { query } from './db';\n"
        "const MAX_ITEMS = 10;\n"
        "export function syncOrders(items, base, userPath) {\n"
        "  if (items.length <= 0) { return []; }\n"
        "  for (const item of items) { db.query(item); }\n"
        "  return path.join(base, userPath);\n"
        "}\n"
    )
    fake_parser = FakeTSParser()
    monkeypatch.setattr(
        polyglot, "_cached_parser", lambda lang: fake_parser if lang == "typescript" else None
    )

    assert polyglot.supports("src/orders.ts") is True
    facts = context.facts_for("src/orders.ts", ts_code)
    assert "./db" in facts["imports"]
    assert "MAX_ITEMS" in facts["assigns"]
    fn = next(s for s in facts["symbols"] if s["name"] == "syncOrders")
    assert "query" in fn["calls"] and "join" in fn["calls"]

    # AST-level mutants (compare, bound, guard)
    muts = polyglot.ast_mutants("src/orders.ts", ts_code, {4})
    kinds = {m["kind"] for m in muts}
    assert {"compare", "bound", "guard"}.issubset(kinds)
    assert any("< 0" in m["source"] for m in muts if m["kind"] == "compare")

    # AST-level risk signals (n_plus_one inside loop + path_traversal)
    sigs = polyglot.ast_risk_signals("src/orders.ts", ts_code, {5, 6})
    sig_kinds = {k for k, _line, _txt in sigs}
    assert {"n_plus_one", "path_traversal"}.issubset(sig_kinds)

    # End-to-end slop symbol check on TypeScript file when polyglot supports it
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "db.ts").write_text("export function query(x) { return x; }\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    base = git(repo, "rev-parse", "HEAD")

    (repo / "orders.ts").write_text(ts_code)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "add orders")
    commit = git(repo, "rev-parse", "HEAD")

    store = Store(repo)
    cands, fresh_count = slop.scan(store, repo, base, commit)
    assert fresh_count >= 1
    assert any(c["kind"] == "dead_symbol" and c.get("symbol") == "syncOrders" for c in cands)
    mut_list = mutants.generate(repo, base, commit)
    assert any(m.kind == "guard" for m in mut_list)


# -- #314 tests ----------------------------------------------------------------------------------
def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    (repo / "app.py").write_text("def fetch_orders(db):\n    return db.query('orders')\n")
    (repo / "AGENTS.md").write_text("# Agent instructions\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    return repo


def test_immutable_surface_guardrails_refuse_protected_paths():
    assert evolve.is_editable(".myharness/rules.json") is True
    assert evolve.is_editable("AGENTS.md") is True
    assert evolve.is_editable("harness/core/risk.py") is True
    assert evolve.is_editable("harness/core/stops.py") is False
    assert evolve.is_editable("harness/core/hosts.py") is False
    assert evolve.is_editable("harness/core/coordination.py") is False
    assert evolve.is_editable("harness/core/evolve.py") is False
    assert evolve.is_editable("benchmarks/gate/tasks/stale-cache/spec.md") is False
    assert evolve.is_editable("../outside.py") is False
    assert evolve.is_editable("/etc/passwd") is False


def test_repo_local_rules_loaded_and_flagged_by_risk_scan(tmp_path):
    repo = _init_repo(tmp_path)
    (repo / ".myharness").mkdir()
    (repo / ".myharness/rules.json").write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "id": "repo.require_tenant",
                        "kind": "risk",
                        "pattern": r"raw_sql\(",
                        "paths": ["*.py"],
                        "question": "raw_sql bypasses tenant isolation: use scoped_query?",
                        "enabled": True,
                    }
                ],
            }
        )
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "add rules")
    base = git(repo, "rev-parse", "HEAD")

    (repo / "app.py").write_text("def fetch_orders(db):\n    return db.raw_sql('select 1')\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "use raw_sql")
    commit = git(repo, "rev-parse", "HEAD")

    sigs = risk.signals(repo, base, commit)
    assert any(s["kind"] == "repo_rule" and s["rule"] == "repo.require_tenant" for s in sigs)
    assert "scoped_query" in risk.evidence(sigs)


def test_evolve_end_to_end_mine_replay_branch_propose_outcomes_and_reject(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    store = Store(repo)
    head0 = git(repo, "rev-parse", "HEAD")

    # Seed 3 recurring reviewer findings referencing `raw_sql` + captured diffs, plus 2 clean diffs
    for i in range(3):
        t = store.create(f"Task {i}")
        (repo / "app.py").write_text(f"def fetch_orders_{i}(db):\n    return db.raw_sql('q{i}')\n")
        git(repo, "add", "app.py")
        git(repo, "commit", "-qm", f"task {i}")
        c_sha = git(repo, "rev-parse", "HEAD")
        store.finish(
            t,
            dict(
                task=t,
                status="needs_attention",
                head=head0,
                base=head0,
                commit=c_sha,
                files=["app.py"],
                findings=[
                    {
                        "kind": "risk",
                        "text": f"app.py:{i + 1}: avoid calling `raw_sql` without tenant filter",
                    }
                ],
            ),
        )
        # Also record 2 dismissed slop.single_use alarms per task (6 fires, 0 agreed -> demote)
        evolve.record_signals(
            store,
            t,
            1,
            slop_cands=[
                {"kind": "single_use", "path": "other.py", "line": 10},
                {"kind": "single_use", "path": "other.py", "line": 20},
            ],
            findings=[{"text": "app.py: unrelated"}],
        )

    # Seed 2 clean approved tasks that do NOT call raw_sql (to prove 0% false-alarm rate on replay)
    for j in range(2):
        prev = git(repo, "rev-parse", "HEAD")
        t = store.create(f"Clean {j}")
        (repo / "app.py").write_text(f"def ok_{j}():\n    return {j}\n")
        git(repo, "add", "app.py")
        git(repo, "commit", "-qm", f"clean {j}")
        c_sha = git(repo, "rev-parse", "HEAD")
        store.finish(
            t,
            dict(
                task=t,
                status="approved",
                head=prev,
                base=prev,
                commit=c_sha,
                files=["app.py"],
                findings=[],
            ),
        )

    report = evolve.mine(store, repo, min_promote=3, min_demote=5, max_agreement=0.20)
    assert report["outcomes"]["total"] == 5
    assert report["outcomes"]["kept"] >= 1
    assert len(report["promote"]) == 1
    prom = report["promote"][0]
    assert prom["scope"] == "repo"
    assert prom["surface"] == "rule"
    assert prom["pattern"] == "raw_sql"
    assert len(report["demote"]) == 1
    assert report["demote"][0]["rule"] == "slop.single_use"

    # Propose with --branch: replays against stored diffs and writes .myharness/rules.json on branch
    proposals = evolve.propose(store, repo, report, create_branch=True)
    repo_prop = next(p for p in proposals if p["id"] == prom["id"])
    assert repo_prop["status"] == "proposed"
    assert (repo_prop["replay"]["mined_hits"], repo_prop["replay"]["held_out_hits"]) == (2, 1)
    assert repo_prop["replay"]["false_alarm_rate"] == 0.0
    assert repo_prop["branch"] and repo_prop["branch"].startswith("evolve/")
    # Active working tree was NOT dirtied; rule lives on the review branch
    assert not (repo / ".myharness/rules.json").exists()
    branch_rules = json.loads(git(repo, "show", f"{repo_prop['branch']}:.myharness/rules.json"))
    assert any(r["pattern"] == "raw_sql" for r in branch_rules["rules"])

    # Rejecting a proposal permanently suppresses it from future reports via CLI
    assert cli.main(["evolve", "--repository", str(repo), "--reject", prom["id"]]) == 0
    capsys.readouterr()
    assert cli.main(["evolve", "--repository", str(repo), "--report", "--json"]) == 0
    after = json.loads(capsys.readouterr().out)
    assert all(p["id"] != prom["id"] for p in after["promote"])


def test_evolve_breaks_down_outcomes_by_intake_route(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    store = Store(repo)
    base = git(repo, "rev-parse", "HEAD")

    # 1. Answered task -> committed & kept
    t_ans = store.create("Answered task")
    (repo / "kept.py").write_text("VALUE = 1\n")
    git(repo, "add", "kept.py")
    git(repo, "commit", "-qm", "kept")
    c_ans = git(repo, "rev-parse", "HEAD")
    store.finish(
        t_ans,
        dict(
            task=t_ans,
            status="approved",
            intake="answered",
            head=base,
            base=base,
            commit=c_ans,
            files=["kept.py"],
            findings=[],
        ),
    )

    # 2. Clear task -> added a file, then developer reverted (deleted) it
    t_clr = store.create("Clear task")
    (repo / "dropped.py").write_text("DROP = True\n")
    git(repo, "add", "dropped.py")
    git(repo, "commit", "-qm", "dropped")
    c_clr = git(repo, "rev-parse", "HEAD")
    store.finish(
        t_clr,
        dict(
            task=t_clr,
            status="approved",
            intake="clear",
            head=c_ans,
            base=c_ans,
            commit=c_clr,
            files=["dropped.py"],
            findings=[],
        ),
    )
    git(repo, "reset", "-q", "--hard", c_ans)

    # 3. Assumed task -> developer edited the delivered file before committing
    t_asm = store.create("Assumed task")
    (repo / "tuned.py").write_text("MODE = 'default'\nLEVEL = 1\n")
    git(repo, "add", "tuned.py")
    git(repo, "commit", "-qm", "assumed candidate")
    c_asm = git(repo, "rev-parse", "HEAD")
    store.finish(
        t_asm,
        dict(
            task=t_asm,
            status="approved",
            intake="assumed",
            head=c_ans,
            base=c_ans,
            commit=c_asm,
            files=["tuned.py"],
            findings=[],
        ),
    )
    git(repo, "reset", "-q", "--hard", c_ans)  # the capture is not on a branch
    (repo / "tuned.py").write_text("MODE = 'custom'\nLEVEL = 1\n")
    git(repo, "add", "tuned.py")
    git(repo, "commit", "-qm", "developer tuned assumed default")

    report = evolve.mine(store, repo)
    by_intake = report["outcomes"]["by_intake"]
    assert by_intake["answered"]["kept"] == 1
    assert by_intake["clear"]["reverted"] == 1
    assert by_intake["assumed"]["edited"] == 1
    rendered = evolve.format_report(report)
    assert "outcomes by intake:" in rendered
    assert "answered (1 kept, 0 edited, 0 reverted)" in rendered
    assert "clear (0 kept, 0 edited, 1 reverted)" in rendered
    assert "assumed (0 kept, 1 edited, 0 reverted)" in rendered
