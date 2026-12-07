"""A decision reuses one worktree observation only while the worktree stays put."""
import hashlib
import subprocess

import pytest

import al_scope as S


def _state(repo):
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    return {'baseline_head': head, 'identity': {'merge_base': head, 'target_oid': head}}


def test_stable_decision_reads_once_inside_the_window(repo):
    st = _state(repo)
    seen = []

    @S.decision
    def decide(state):
        seen.append(S.records(state['baseline_head']))
        seen.append(S.records(state['baseline_head']))
        seen[-1][0]['path'] = 'mutated-by-caller'
        return len(seen)

    assert decide(st) == 2
    assert seen[0] == S.records(st['baseline_head']) and seen[1][0]['path'] == 'mutated-by-caller'


def test_moved_worktree_reevaluates_the_decision_fresh(repo):
    st = _state(repo)
    calls = []

    @S.decision
    def decide(state):
        calls.append(S.records(state['baseline_head']))
        if len(calls) == 1:
            (repo / 'moved-during-decision.txt').write_text('moved\n')
        return calls[-1]

    result = decide(st)
    assert len(calls) == 2
    assert any(row['path'] == 'moved-during-decision.txt' for row in result)


@pytest.mark.parametrize("metadata", ["attributes", "exclude"])
def test_git_info_changes_refresh_the_candidate_inside_a_decision(repo, metadata):
    st = _state(repo)
    (repo / "svc/app.py").write_text("new_value = 42\n")
    (repo / "note.txt").write_text("candidate note\n")
    calls = []

    @S.decision
    def decide(state):
        candidate = S.capture_candidate(state)
        calls.append(candidate)
        if len(calls) == 1:
            (repo / ".git/info" / metadata).write_text(
                "svc/app.py binary\n" if metadata == "attributes" else "note.txt\n"
            )
        return candidate

    latest = decide(st)
    assert latest == S.capture_candidate(st)
    if metadata == "attributes":
        assert "+new_value = 42" in calls[0]["diff"]
        assert "GIT binary patch" in latest["diff"]
    else:
        assert "note.txt" in calls[0]["untracked"]
        assert "note.txt" not in latest["untracked"]


def test_settled_converted_file_uses_its_physical_bytes_inside_a_decision(repo, monkeypatch):
    st = _state(repo)
    path = repo / "svc/app.py"
    original = path.read_bytes()
    physical = original.replace(b"x", b"X")
    assert physical != original and len(physical) == len(original)
    subprocess.run(["git", "config", "filter.small-x.clean", "tr X x"], cwd=repo, check=True)
    (repo / ".git/info/attributes").write_text("svc/app.py filter=small-x\n")
    path.write_bytes(physical)
    blob = S.git_bytes("hash-object", "--path=svc/app.py", "svc/app.py", root=repo).strip()
    assert blob == S.git_bytes("rev-parse", "HEAD:svc/app.py", root=repo).strip()
    monkeypatch.setattr(S, "_DIGEST_RACY_NS", 0)

    @S.decision
    def candidate_digest(state):
        rows = S.records(state["baseline_head"])
        return next(r for r in rows if r["path"] == "svc/app.py")["worktree"]["sha256"]

    assert candidate_digest(st) == hashlib.sha256(physical).hexdigest()


def test_refusal_is_kept_only_for_a_stable_worktree(repo):
    st = _state(repo)
    attempts = []

    @S.decision
    def refuse_once(state):
        attempts.append(1)
        if len(attempts) == 1:
            (repo / 'moved-before-refusal.txt').write_text('moved\n')
            raise SystemExit('refused against a moving worktree')
        return 'fresh answer'

    assert refuse_once(st) == 'fresh answer'

    @S.decision
    def always_refuse(state):
        raise SystemExit('stable refusal')

    with pytest.raises(SystemExit, match='stable refusal'):
        always_refuse(st)
