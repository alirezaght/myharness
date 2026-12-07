"""#298: an in-session run reaches dependent work and checks through supported commands only.

The conversation is the worker: no native `submit_output`, no draft store. A writer's typed
result goes through `artifact output --result` while the writer is active, the core task's authored output releases
its dependent, and a CI-style check that reads both tasks plus files no task owns (a lockfile,
root CI config) is admitted. Every step is a public command; none is a fixture shortcut.
"""
import json
import sys

import al_store as S
from execution_helpers import bound, register_task, report


def ok(cli, *args):
    result = cli(*args)
    assert result[0] == 0, result
    return result


def test_in_session_typed_result_releases_the_dependent_task_and_checks_span_both(
        cli, tmp_path, repo, monkeypatch):
    controller, eid, sid = bound(cli, tmp_path, repo, monkeypatch, mode='in-session')
    from harness.execution_in_session import IN_SESSION, execution_mode
    from harness.execution_store import get_execution
    assert execution_mode(get_execution(controller.conn, eid)) == IN_SESSION
    ok(cli, 'spec-gate', 'SPEC_READY')
    ok(cli, 'classify', 'STANDARD', '--designer', 'no', '--implementers', 'al-engineer')
    assert register_task(cli, tmp_path, 'core', ['svc'])[0] == 0
    assert register_task(cli, tmp_path, 'docs', ['docs'], ['core'])[0] == 0
    ok(cli, 'phase', 'IMPLEMENTATION')
    assert cli('integration', 'task-admit', '--task', 'docs')[0] != 0  # core is not done yet

    # A check reading both tasks and unowned inputs runs before core is done (#298).
    (repo / 'uv.lock').write_text('# lock\n')
    (repo / '.gitlab-ci.yml').write_text('test: {}\n')
    ok(cli, 'evidence', 'run', '--area', 'ci-config', '--kind', 'check',
       '--scope', 'svc,docs,uv.lock,.gitlab-ci.yml', '--', sys.executable, '-c', 'print("ok")')

    assert report(cli, tmp_path, 'agent-register',
                  {'id': 'engineer', 'name': 'engineer', 'role': 'al-engineer', 'task': 'core'})[0] == 0
    assert report(cli, tmp_path, 'agent-update', {'id': 'engineer', 'status': 'Running'})[0] == 0
    ok(cli, 'integration', 'task-start', '--task', 'core')
    ok(cli, 'writer', 'start', '--id', 'write-core', '--role', 'al-engineer',
       '--files', 'svc/app.py', '--task', 'core', '--agent', 'engineer')
    ok(cli, 'evidence', 'plan', '--area', 'core-unit', '--tier', 'focused', '--scope', 'svc/app.py',
       '--kind', 'check', '--', sys.executable, '-c', 'print("1 passed")')
    body = tmp_path / 'handoff.md'
    body.write_text('Engineer owns svc/app.py.\n')
    ok(cli, 'writer', 'handoff', '--id', 'write-core', '--body-file', str(body))
    (repo / 'svc/app.py').write_text('answer = 42\n')

    # The typed result, through AL's validated channel (no worker in an in-session run):
    # AL derives it from the writer's handoff, so the conversation never hand-builds a contract.
    st = S.load(sid)
    (tmp_path / 'result.md').write_text('Core implemented: svc/app.py answers 42.')
    ok(cli, 'artifact', 'output', '--name', 'result.md', '--file', str(tmp_path / 'result.md'),
       '--writer', 'write-core', '--result')
    published = S.load(sid)['agent_outputs']['result.md']
    assert published['contract']['kind'] == 'implementation-result'
    assert published['contract']['acceptance_criteria'] == \
        st['writers']['write-core']['handoffs'][-1]['contract']['acceptance_criteria']
    assert S.load(sid)['agent_outputs']['result.md']['graph_revision'] == st['integration']['graph_revision']

    again = ok(cli, 'artifact', 'output', '--name', 'result.md', '--file', str(tmp_path / 'result.md'),
               '--writer', 'write-core', '--result')  # same bytes, same handoff: the same record
    assert json.loads(again[1]) == published
    body.write_text('Engineer owns svc/app.py; keep the answer stable.\n')  # a regenerated handoff
    ok(cli, 'writer', 'handoff', '--id', 'write-core', '--body-file', str(body))
    again = ok(cli, 'artifact', 'output', '--name', 'result.md', '--file', str(tmp_path / 'result.md'),
               '--writer', 'write-core', '--result')  # same bytes, new contract: a new version
    current = S.load(sid)
    assert current['agent_output_history'][-1] == published
    assert current['agent_outputs']['result.md']['contract'] != published['contract']
    nowriter = cli('artifact', 'output', '--name', 'x.md', '--file', str(tmp_path / 'result.md'), '--result')
    assert 'pass --writer' in str(nowriter[0]), nowriter
    late = cli('artifact', 'output', '--name', 'both.md', '--file', str(tmp_path / 'result.md'),
               '--writer', 'write-core', '--result', '--contract-file', str(tmp_path / 'result.md'))
    assert 'not both' in str(late[0]), late
    ok(cli, 'writer', 'finish', '--id', 'write-core', '--outcome', 'success')
    late = cli('artifact', 'output', '--name', 'late.md', '--file', str(tmp_path / 'result.md'),
               '--writer', 'write-core', '--result')
    assert 'before `writer finish`' in str(late[0]), late  # the refusal names its remedy
    assert report(cli, tmp_path, 'agent-update', {'id': 'engineer', 'status': 'Completed'})[0] == 0
    request = tmp_path / 'authored.json'
    request.write_text(json.dumps({'schema_version': 1, 'task_id': 'core',
                                   'output_refs': [{'kind': 'source', 'path': 'svc/app.py'}]}))
    ok(cli, 'integration', 'task-authored', '--task', 'core', '--file', str(request))
    ok(cli, 'integration', 'task-admit', '--task', 'docs')  # released by core's authored output
    controller.conn.close()
