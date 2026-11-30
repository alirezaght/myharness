"""Evidence scope containment, normalization, and submodule boundaries."""
from pathlib import Path

from evidence_helpers import entries, git, ok_cmd

def test_a_scope_git_cannot_describe_is_infra_not_pass(cli, tmp_path, monkeypatch, state_file):
    import al_store
    plain = tmp_path / "not-a-repo"
    (plain / "svc").mkdir(parents=True)
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    monkeypatch.setattr(al_store, "REPO_ROOT", plain)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    code, *_ = cli("evidence", "run", "--area", "svc", "--scope", "svc", "--", *ok_cmd("1 passed"))
    assert code != 0 and "not a git repository" in str(code)
    assert entries(state_file) == []
def test_scope_patterns_are_refused(cli):
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    for pattern in ("svc/*.py", ":(glob)svc/**", "svc/[ab].py"):
        code, *_ = cli("evidence", "plan", "--area", "x", "--scope", pattern, "--", *ok_cmd("1 passed"))
        assert isinstance(code, str) and "is a pattern" in code, pattern
def test_real_files_with_glob_characters_are_literal_scopes(cli, repo, state_file):
    # Astro dynamic routes name real files with brackets; git must not glob-match them.
    route = repo / "web/pages/[id].ts"
    route.parent.mkdir(parents=True)
    route.write_text("export const id = 1\n")
    (repo / "web/pages/i.ts").write_text("export const i = 1\n")
    git(repo, "add", "web");git(repo, "commit", "-qm", "routes")
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    code, out, err = cli("evidence", "plan", "--area", "route", "--scope", "web/pages/[id].ts", "--", *ok_cmd("1 passed"))
    assert code == 0, (code, out, err)
    code, out, err = cli("evidence", "run", "--area", "route")
    assert code == 0, (code, out, err)
    assert entries(state_file)[-1]["scope"] == ["web/pages/[id].ts"]
    import al_scope as S
    assert S.git_bytes("ls-files", "-z", "--", "web/pages/[id].ts").split(b"\0")[0] == b"web/pages/[id].ts"
    code, *_ = cli("evidence", "plan", "--area", "glob", "--scope", "web/pages/[ab].ts", "--", *ok_cmd("1 passed"))
    assert isinstance(code, str) and "is a pattern" in code
def test_symlinked_directories_cannot_hide_scope_changes(cli, repo, tmp_path):
    real = tmp_path / "outside-lib"
    real.mkdir()
    (real / "mod.py").write_text("a = 1\n")
    (repo / "svc/lib").symlink_to(real)
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    code, *_ = cli("evidence", "plan", "--area", "x", "--scope", "svc/lib", "--", *ok_cmd("1 passed"))
    assert isinstance(code, str) and "symlink" in code
    code, *_ = cli("evidence", "run", "--area", "svc", "--scope", "svc", "--", *ok_cmd("1 passed"))
    assert code == 1  # a symlinked directory inside the scope cannot be fingerprinted
def test_absolute_scopes_become_repository_relative(cli, repo, state_file):
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    cli("evidence", "plan", "--area", "svc", "--scope", str(repo / "svc"), "--", *ok_cmd("1 passed"))
    cli("evidence", "run", "--area", "svc")
    assert entries(state_file)[0]["scope"] == ["svc"]
def test_an_unchanged_submodule_in_parent_scope_is_opaque(cli, repo, tmp_path):
    sub = tmp_path / "sub"
    (sub / "x.py").parent.mkdir(parents=True)
    (sub / "x.py").write_text("1\n")
    git(sub, "init", "-q")
    git(sub, "add", ".")
    git(sub, "commit", "-qm", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "svc/vendor")
    git(repo, "commit", "-qam", "unchanged submodule")
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    from gitlink_helpers import source_file
    code, *_ = cli("evidence", "run", "--area", "svc", "--scope", "svc", "--sources-file", source_file(tmp_path), "--", *ok_cmd("1 passed"))
    assert code == 0
def test_a_scope_inside_a_submodule_is_refused(cli, repo, tmp_path):
    sub = tmp_path / "sub2"
    (sub / "pkg").mkdir(parents=True)
    (sub / "pkg/x.py").write_text("1\n")
    git(sub, "init", "-q")
    git(sub, "add", ".")
    git(sub, "commit", "-qm", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor")
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    code, *_ = cli("evidence", "plan", "--area", "x", "--scope", "vendor/pkg", "--", *ok_cmd("1 passed"))
    assert isinstance(code, str) and "submodule" in code


def test_declared_future_gate_scope_preserves_evidence_typo_and_symlink_guards(cli,repo,tmp_path):
    import sys
    import al_ledger as L
    from batch16_helpers import manifest, plan
    from batch13_helpers import start
    from hook_regression_helpers import invoke
    start(cli,repo)
    declared=manifest(cli,repo,['future.py'])
    gate=next(g for g in declared['gates'] if g['id']=='loc')
    gate['argv']=[sys.executable,'-c','from pathlib import Path; assert not Path("future.py").exists()']
    plan(cli,tmp_path,declared)
    for stage in ('base','candidate'):
        invoke(cli,'gates','run','--stage',stage,'--id','loc')
    marker=tmp_path/'not-launched'
    result=cli('evidence','run','--area','typo','--scope','typo.py','--',*ok_cmd('1 passed',marker))
    assert result[0]!=0 and 'matches nothing' in str(result) and not marker.exists()
    (repo/'scope-link').symlink_to(repo/'svc/app.py')
    assert any('symlink' in problem for problem in L.check_scope(['scope-link'],require_matches=False))
def test_a_symlinked_directory_inside_the_repository_is_fingerprinted_by_its_link(cli, repo, state_file):
    (repo / "svc/real").mkdir()
    (repo / "svc/real/mod.py").write_text("a = 1\n")
    (repo / "svc/alias").symlink_to("real", target_is_directory=True)
    git(repo, "add", "svc");git(repo, "commit", "-qm", "inner link")
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    code, out, err = cli("evidence", "run", "--area", "svc", "--scope", "svc", "--", *ok_cmd("1 passed"))
    assert code == 0, (code, out, err)
    assert entries(state_file)[-1]["status"] == "PASS"
def test_a_mistaken_planned_check_is_retired_with_reason_and_its_run_kept(cli, repo, state_file):
    import json
    cli("start", "--spec", "Verify the candidate task preserves repository state while recording evidence for its implementation.")
    from evidence_helpers import PY
    assert cli("evidence", "plan", "--area", "wrong", "--scope", "svc", "--", PY, "-c", "import sys; print('1 failed'); sys.exit(1)")[0] == 0
    cli("evidence", "run", "--area", "wrong")
    assert cli("evidence", "plan", "--area", "right", "--scope", "svc", "--", *ok_cmd("1 passed"))[0] == 0
    assert cli("evidence", "run", "--area", "right")[0] == 0
    right = entries(state_file)[-1]["id"]
    code, *_ = cli("evidence", "retire", "--area", "wrong", "--reason", "Linted with a config CI does not use", "--replaced-by", "E999")
    assert code != 0
    code, out, err = cli("evidence", "retire", "--area", "wrong", "--reason", "Linted with a config CI does not use", "--replaced-by", right)
    assert code == 0, (code, out, err)
    state = json.loads(state_file().read_text())
    assert "wrong" not in state["evidence"]["plan"] and state["evidence"]["retired"][-1]["replaced_by"] == [right]
    assert any(e["area"] == "wrong" for e in state["evidence"]["entries"])


def test_a_check_may_be_planned_before_its_files_exist_but_runs_only_once_they_do(cli, repo, run_state, state_file):
    """Greenfield work (#184): supervisors register the check before any writer starts or any file
    exists. Planning accepts the missing paths with a note; running the check still requires every
    path to exist, so a typo is caught there and nothing is recorded for it."""
    run_state("implemented")
    planned = cli("evidence", "plan", "--area", "unit", "--scope", "inventory,tests/test_app.py",
                  "--", *ok_cmd("1 passed"))
    assert planned[0] == 0 and "not present yet" in str(planned), planned
    typo = cli("evidence", "plan", "--area", "typo", "--scope", "inventry", "--", *ok_cmd("1 passed"))
    assert typo[0] == 0 and "inventry" in str(typo)
    assert cli("writer", "start", "--id", "eng", "--role", "al-engineer",
               "--files", "inventory/app.py,tests")[0] == 0
    body = repo.parent / "handoff-body.md"
    body.write_text("Implement the inventory module.\n")
    early, *_ = cli("evidence", "run", "--area", "unit")
    assert isinstance(early, str) and "matches nothing" in early
    (repo / "inventory").mkdir()
    (repo / "inventory/app.py").write_text("x = 1\n")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_app.py").write_text("def test_x():\n    pass\n")
    assert cli("writer", "finish", "--id", "eng", "--outcome", "success")[0] == 0
    stale, *_ = cli("evidence", "run", "--area", "typo")
    assert isinstance(stale, str) and "inventry matches nothing" in stale
    assert cli("evidence", "run", "--area", "unit")[0] == 0
    assert [e["status"] for e in entries(state_file) if e["area"] == "unit"] == ["PASS"]
    assert [e for e in entries(state_file) if e["area"] == "typo"] == []


def test_handoff_refusal_names_the_registration_with_the_writers_files(cli, repo, run_state):
    run_state("implemented")
    assert cli("writer", "start", "--id", "eng", "--role", "al-engineer",
               "--files", "inventory/app.py,tests")[0] == 0
    body = repo.parent / "handoff-body.md"
    body.write_text("Implement the inventory module.\n")
    unregistered, *_ = cli("writer", "handoff", "--id", "eng", "--body-file", str(body))
    assert isinstance(unregistered, str) and "handoff requires registered evidence areas" in unregistered
    assert "`evidence plan --area <name> --tier broad --scope inventory/app.py,tests -- <test command>`" in unregistered


def test_repeated_scope_keeps_both_paths(cli):
    import json
    from hook_regression_helpers import invoke

    invoke(cli, "start", "--spec", "Record evidence for both implementation and tests.")
    invoke(cli, "evidence", "plan", "--area", "scope-repeat", "--kind", "check", "--tier", "focused",
           "--scope", "svc", "--scope", "web,svc", "--", "python3", "-m", "compileall", "svc", "web")
    assert json.loads(cli("show")[1])["evidence"]["plan"]["scope-repeat"]["scope"] == ["svc", "web"]
