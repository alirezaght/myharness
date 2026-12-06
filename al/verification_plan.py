"""Complete collections, conservative tiers and independently checked equivalence."""
from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
from pathlib import Path
import subprocess
import sys
import time
import uuid

from al.verification_profile import digest, read_json, write_json
from al.verification_isolation import isolation_current, chunk_size

# Reviewed local arm64 Python 3.13 / pytest 8.4.2 / Git Linux verification image.
LINUX_INOTIFY_IMAGE = 'sha256:c2950bb67b33ecbd7df3250e2be953f24f447aa87a5327f066d98e653e959f05'
APPROVED_LINUX_INOTIFY_IMAGES = frozenset({
    LINUX_INOTIFY_IMAGE,
    "sha256:80b6df8bd6b8864eb1fe567ba5c8c9e0b452a4f4f8c0d81c0a23c8aa25a0b460",
})


SUITES = {'installer': ('.', 'al/tests'), 'codex': ('al/codex/skills/al', 'tests'), 'claude': ('al/claude/skills/al', 'tests')}
PLATFORM_BOUNDARIES = ('cli', 'execution', 'evidence', 'runtime', 'hook', 'recovery', 'gate', 'review', 'native', 'session', 'config', 'role', 'resource', 'parity', 'consistency', 'docs')


def environment(root, home, *, profile=False, cache_mode='cold'):
    home = Path(home)
    for name in ('tmp', 'home', 'runtime', 'distribution', 'harness'):(home / name).mkdir(parents=True, exist_ok=True)
    allowed = ('PATH', 'SYSTEMROOT', 'COMSPEC', 'LANG', 'LC_ALL', 'SDKROOT')
    env = {name: os.environ[name] for name in allowed if name in os.environ}
    linux_image = os.environ.get('AL_TEST_LINUX_IMAGE')
    if linux_image is not None:
        if linux_image not in APPROVED_LINUX_INOTIFY_IMAGES:
            raise ValueError('AL_TEST_LINUX_IMAGE requires the approved Linux verification image')
        env['AL_TEST_LINUX_IMAGE'] = linux_image
    go_executable = os.environ.get('AL_TEST_GO_EXECUTABLE')
    if go_executable is not None:
        valid = bool(go_executable) and len(os.fsencode(go_executable)) <= 4096
        if valid:
            path = Path(go_executable)
            valid = path.is_absolute()
            if valid:
                try:
                    info = path.stat()
                except OSError:
                    valid = False
                else:
                    valid = (
                        stat.S_ISREG(info.st_mode)
                        and bool(info.st_mode & 0o111)
                        and os.access(path, os.X_OK)
                    )
        if not valid:
            raise ValueError('invalid AL_TEST_GO_EXECUTABLE')
        env['AL_TEST_GO_EXECUTABLE'] = go_executable
    env.update(HOME=str(home / 'home'), USERPROFILE=str(home / 'home'), TMPDIR=str(home / 'tmp'),
               TMP=str(home / 'tmp'), TEMP=str(home / 'tmp'), AL_RUNTIME_DIR=str(home / 'runtime'),
               AL_DISTRIBUTION_STATE=str(home / 'distribution'), HARNESS_HOME=str(home / 'harness'),
               PYTHONPATH=os.pathsep.join(dict.fromkeys([str(Path(root).resolve()), str(Path(__file__).resolve().parents[1])])), PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',
               PYTEST_ADDOPTS='', AL_PROFILE='1' if profile else '0', AL_ANALYSIS_CACHE='0' if cache_mode == 'disabled' else '1',
               CODEX_HOME=str(home / 'home/.codex'), CLAUDE_CONFIG_DIR=str(home / 'home/.claude'))
    return env


def pytest_argv(cwd):
    return [sys.executable, '-m', 'pytest', '-q', '--rootdir', str(cwd), '-o', 'addopts=', '-p', 'no:cacheprovider', '-p', 'al.verification_pytest']


COLLECTION_LOG_BYTES = 4096
COLLECTION_LOG_CHARS = 8192


def _display_safe(text, limit, *, multiline=True):
    parts=[];size=0
    for char in text:
        rendered=char if (multiline and char=='\n') or char.isprintable() else (f'\\x{ord(char):02x}' if ord(char)<256 else f'\\u{ord(char):04x}')
        if size+len(rendered)>limit:return ''.join(parts),True
        parts.append(rendered);size+=len(rendered)
    return ''.join(parts),False


def _collection_error(suite, category, log):
    """Carry owned output into the parent error before private scratch is settled."""
    location,cut=_display_safe(str(log),512,multiline=False)
    label,_=_display_safe(category+': '+suite,256,multiline=False)
    message=label+'; log='+location+(' [location truncated]' if cut else '')
    try:
        if log.is_symlink():raise OSError('symlink collection log refused')
        fd=os.open(log,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise OSError('nonregular collection log refused')
            raw=stream.read(COLLECTION_LOG_BYTES+1)
    except OSError as exc:
        detail,_=_display_safe(type(exc).__name__+': '+str(exc),256,multiline=False)
        return ValueError(message+'\ncollection.log unavailable: '+detail)
    excerpt,display_cut=_display_safe(raw[:COLLECTION_LOG_BYTES].decode('utf-8',errors='replace'),COLLECTION_LOG_CHARS)
    truncated=len(raw)>COLLECTION_LOG_BYTES or display_cut
    return ValueError(message+'\ncollection.log excerpt (utf-8 errors=replace; bounded bytes='+str(COLLECTION_LOG_BYTES)
                      +', chars='+str(COLLECTION_LOG_CHARS)+'; truncated='+str(truncated).lower()+'):\n'+excerpt)


def collect_suites(root, context):
    root = Path(root).resolve()
    artifact_root = Path(context['artifact_root'])
    collections = {}
    for suite, (relative, tests) in SUITES.items():
        directory = artifact_root / ('collect-' + suite);directory.mkdir(parents=True,mode=0o700)
        report = directory / 'collection.json';log = directory / 'collection.log'
        storage_manager, storage_binding = allocate_verification_storage(directory, 'collection:' + suite)
        cwd = root / relative
        argv = pytest_argv(cwd) + ['--collect-only', '--al-collection-report', str(report), tests]
        started = time.monotonic()
        with log.open('wb') as output:
            from al.verification_process import execute
            owner = execute(argv, cwd=cwd, env=environment(root, storage_binding["allocation"]["path"]), output=output, directory=directory, assignment='collection:'+suite, timeout=120)
            process = owner.process
        if not report.is_file():raise _collection_error(suite,'missing collection report',log)
        try:value = read_json(report)
        except (OSError,ValueError) as exc:
            raise _collection_error(suite,'invalid collection report ('+type(exc).__name__+')',log) from exc
        if not isinstance(value,dict):raise _collection_error(suite,'invalid collection report shape',log)
        if value.get('launch_token') != owner.token:raise _collection_error(suite,'collection launch token mismatch',log)
        if process.returncode or value.get('exitstatus') != 0 or value.get('errors') or value.get('deselected') or not value.get('nodes') or value.get('finalized') is not True:
            raise _collection_error(suite,'incomplete/unfiltered collection',log)
        if not isinstance(value['nodes'],list) or any(not isinstance(n,dict) or not isinstance(n.get('nodeid'),str) for n in value['nodes']):
            raise _collection_error(suite,'invalid collection node shape',log)
        if 'effective_config' not in value or 'pytest_version' not in value:
            raise _collection_error(suite,'missing collection metadata',log)
        if len({n['nodeid'] for n in value['nodes']}) != len(value['nodes']):raise _collection_error(suite,'duplicate collection identity',log)
        storage_result = record_verification_storage(directory, storage_manager, storage_binding, owner,
            success=True, complete=True, artifacts=[report, log, directory / 'process-journal.json'])
        collections[suite] = {'storage_result': storage_result, 'suite': suite, 'cwd': str(cwd), 'relative': relative, 'nodes': value['nodes'],
                              'config': value['effective_config'], 'pytest_version': value['pytest_version'],
                              'collection_seconds': time.monotonic() - started,
                              'log': str(log), 'log_sha256': hashlib.sha256(log.read_bytes()).hexdigest()}
    return collections


def qualified(suite, nodeid):
    return suite + ':' + nodeid


def validate_equivalence(declaration, collections, binding):
    try:
        omitted, executed = declaration['omitted'], declaration['executed']
        a, b = (collections[row['suite']]['nodes_by_id'][row['nodeid']] for row in (omitted, executed))
        if omitted['suite'] == executed['suite'] or {omitted['suite'], executed['suite']} != {'codex', 'claude'}:
            raise ValueError('shared execution must map the two platform suites')
        if any(word in a['nodeid'].lower() for word in PLATFORM_BOUNDARIES):raise ValueError('platform boundary must execute on both')
        if a != b or any(f.get('dynamic') for f in a['fixtures']):raise ValueError('test/parameter/fixture equality not established')
        closure = declaration['closure']
        if not closure or declaration.get('reason', '').strip() == '':raise ValueError('equivalence closure/reason required')
        left, right = binding['files'], binding['files']
        checked = []
        for relative in closure:
            paths = ['al/' + suite + '/skills/al/' + relative for suite in ('codex', 'claude')]
            if left.get(paths[0]) != right.get(paths[1]) or paths[0] not in left:raise ValueError('shared source/resource drift')
            checked.append([relative, left[paths[0]]])
        # Both autouse conftests and the complete implementation/helper tree are mandatory.
        required = {'tests/conftest.py', a['source']['path']}
        required.update(p.split('/skills/al/', 1)[1] for p in binding['files'] if p.startswith('al/codex/skills/al/scripts/'))
        required.update(f['source']['path'] for f in a['fixtures'] if not f['source']['path'].startswith('external:'))
        if not required <= set(closure):raise ValueError('equivalence omits implementation/fixture inputs')
        return {'valid': True, 'omitted': qualified(**omitted), 'executed': qualified(**executed), 'proof': checked, 'proof_digest': digest(checked)}
    except (KeyError, TypeError, ValueError) as exc:
        return {'valid': False, 'reason': str(exc)}


def build_plan(collections, declarations, *, tier, changed_paths, binding):
    if tier not in {'full', 'fast', 'affected', 'acceptance'} or declarations.get('schema_version') != 1:
        raise ValueError('invalid verification tier/declarations')
    all_nodes = {}
    for suite, collection in collections.items():
        collection['nodes_by_id'] = {n['nodeid']: n for n in collection['nodes']}
        for node in collection['nodes']:
            all_nodes[qualified(suite, node['nodeid'])] = {'suite': suite, **node}
    if set(collections) != set(SUITES) or not all_nodes:raise ValueError('all three complete collections required')
    # Long end-to-end proofs form a separate, required pre-release acceptance tier.
    acceptance = {q for q in all_nodes if any(fnmatch.fnmatchcase(q, p) for p in declarations.get('acceptance', []))}
    selection = set(all_nodes) - acceptance
    if tier == 'acceptance':
        selection = set(acceptance)
    elif tier == 'fast':
        patterns = declarations.get('fast', [])
        selection = {q for q in all_nodes if any(fnmatch.fnmatchcase(q, p) for p in patterns)}
        selection.update(q for q in all_nodes if all_nodes[q]['suite'] == 'installer' and any(name in q for name in ('test_verification', 'test_release')))
    elif tier == 'affected':
        mapping = declarations.get('affected', [])
        covered = [row for path in changed_paths for row in mapping if fnmatch.fnmatchcase(path, row['source'])]
        if changed_paths and all(any(fnmatch.fnmatchcase(path, row['source']) for row in mapping) for path in changed_paths):
            patterns = [pattern for row in covered for pattern in row['tests']]
            selection = {q for q in all_nodes if any(fnmatch.fnmatchcase(q, p) for p in patterns)}
        # Unknown/empty change information broadens to all; no absent-mapping exemption.
    # Classification is explicit: newly collected nodes never inherit an omission.
    classified = set(declarations.get('classified_nodes', []))
    if tier != 'acceptance':
        selection.update(set(all_nodes) - classified - acceptance)
    if not selection:raise ValueError('empty verification selection')
    equivalents, rejected, omitted = [], [], set()
    for declaration in declarations.get('shared', []):
        result = validate_equivalence(declaration, collections, binding)
        if not result['valid']:
            rejected.append(result);continue
        a, b = result['omitted'], result['executed']
        if a in omitted or b in omitted or any(e['executed'] == a for e in equivalents):
            raise ValueError('duplicate/chained/cyclic equivalence')
        if a in selection and b in selection:
            omitted.add(a);equivalents.append(result)
    isolation = declarations.get('isolated_files', {})
    assignments = [];group_offsets = {}
    closure_current = isolation_current(declarations, binding)
    executed = selection - omitted
    # Keep pytest's collected order: module fixtures can have ordered lifecycle effects.
    for q in all_nodes:
        if q not in executed:
            continue
        node = all_nodes[q];suite = node['suite'];file = node['source']['path']
        file_key = suite + ':' + file
        conftest = ('al/tests/conftest.py' if suite == 'installer' else 'al/' + suite + '/skills/al/tests/conftest.py')
        expected = {'test': node['source']['sha256'], 'fixtures': binding['files'].get(conftest)}
        isolated = closure_current and isolation.get(file_key) == expected
        size = chunk_size(declarations, suite, file, isolated)
        offset = group_offsets.get(file_key, 0);group_offsets[file_key] = offset + 1
        group = file_key + (':chunk-' + str(offset // size) if size else '')
        assignments.append({'id': q, 'suite': suite, 'node': {k: v for k, v in node.items() if k != 'suite'},
                            'group': group, 'serialization_group': None if isolated else 'unclassified-external-resource'})
    return {'schema_version': 1, 'run_id': uuid.uuid4().hex, 'tier': tier, 'source_binding': binding,
            'environment_binding': {'linux_test_image': os.environ.get('AL_TEST_LINUX_IMAGE'), 'python': sys.version, 'executable': sys.executable, 'pytest': {s: c['pytest_version'] for s, c in collections.items()},
                                    'isolation_version': 1, 'inherited_pytest_addopts_ignored': bool(os.environ.get('PYTEST_ADDOPTS'))},
            'collection_digest': digest({s: c['nodes'] for s, c in collections.items()}), 'declarations_digest': digest(declarations), 'isolation_closure_current': closure_current,
            'collected_obligations': sorted(all_nodes), 'execution_assignments': assignments, 'shared_equivalents': equivalents,
            'rejected_equivalences': rejected, 'intentionally_unselected': sorted(set(all_nodes) - selection),
            'serialization_groups': sorted({a['serialization_group'] for a in assignments if a['serialization_group']}),
            'acceptance_obligations': sorted(acceptance),
            'complete_required': tier == 'full' and selection == set(all_nodes) - acceptance,
            'collections': {s: {k: v for k, v in c.items() if k not in {'nodes', 'nodes_by_id'}} for s, c in collections.items()}}


def reconcile(plan, reports):
    observed = {}
    errors = []
    for report in reports:
        errors.extend(report.get('errors', []))
        for node, status in report.get('outcomes', {}).items():
            if node in observed:errors.append('duplicate execution: ' + node)
            observed[node] = status
    required = {a['id'] for a in plan['execution_assignments']}
    missing = sorted(required - observed.keys())
    extra = sorted(observed.keys() - required)
    failed = sorted(q for q in required & observed.keys() if observed[q] != 'passed')
    equivalents = [e['omitted'] for e in plan['shared_equivalents'] if observed.get(e['executed']) == 'passed']
    accounted = {q for q, status in observed.items() if status == 'passed'} | set(equivalents)
    unaccounted = sorted(set(plan['collected_obligations']) - accounted - set(plan['intentionally_unselected']))
    return {'complete': plan['complete_required'] and not (missing or extra or failed or unaccounted or errors),
            'selected_success': not (missing or extra or failed or unaccounted or errors),
            'executed_passed': sum(v == 'passed' for v in observed.values()),
            'executed_failed': sum(v == 'failed' for v in observed.values()),
            'executed_errors': sum(v == 'error' for v in observed.values()),
            'skipped': sum(v == 'skipped' for v in observed.values()),
            'xfailed': sum(v == 'xfailed' for v in observed.values()), 'xpassed': sum(v == 'xpassed' for v in observed.values()),
            'executed_outcomes': observed, 'equivalent_obligations': equivalents, 'missing': missing,
            'extra': extra, 'failed': failed, 'unaccounted': unaccounted, 'errors': errors}


def _storage_permission_error(error, root, stage):
    """Keep the original failure while naming the descriptor-relative namespace."""
    message = (
        'verification storage ' + stage + ' denied at namespace ' + str(Path(root).absolute())
        + '; original operation: ' + str(error)
        + '. Use a host-reviewed execution context with write access to this namespace. '
        'Keep existing results and owned-process cleanup obligations; no automatic retry occurred. '
        'If uv fails before the verifier starts, use an owned writable UV_CACHE_DIR.'
    )
    return PermissionError(error.errno, message, error.filename)


# Storage is deliberately finalized by the CLI only after its source/report recheck.
def verification_storage_manager():
    from al.installer.storage_lifecycle import StorageManager
    from al.installer.storage_filesystem import read_reference, StorageError

    def load(record, reference):
        value = read_reference(reference, root=Path(record["owner"]["identity"]))
        binding = {"owner": record["owner"], "allocation_id": record["allocation_id"],
                   "declaration_digest": record["declaration_digest"]}
        if (not isinstance(value, dict) or set(value) != {"schema_version", "binding", "completion", "artifacts", "producer", "capture_state"}
                or type(value["schema_version"]) is not int or value["schema_version"] != 2
                or value["binding"] != binding):
            raise StorageError("foreign_verification_publication")
        return value

    base = Path(os.environ["HARNESS_HOME"]) if os.environ.get("HARNESS_HOME") else Path.home() / ".local/share/harness"
    root = base.absolute() / "managed-storage"
    try:
        return StorageManager(root,
            verify_owner=lambda record, reference: load(record, reference)["completion"],
            verify_publication=lambda record, reference: {
                "binding": load(record, reference)["binding"], "artifacts": load(record, reference)["artifacts"]})
    except PermissionError as exc:
        raise _storage_permission_error(exc, root, 'namespace initialization') from exc


def allocate_verification_storage(directory, assignment):
    from al.installer.storage_filesystem import publish_json

    directory = Path(directory).absolute()
    manager = verification_storage_manager()
    try:
        allocation = manager.allocate(owner={"adapter_kind": "release", "identity": str(directory),
            "reservation": assignment}, allocation_class="verification-fixtures",
            declaration_digest=digest({"schema_version": 1, "assignment": assignment}))
    except PermissionError as exc:
        raise _storage_permission_error(exc, manager.root, 'allocation') from exc
    binding = {"schema_version": 1, "manager": str(manager.root), "allocation": allocation,
               "assignment": assignment}
    publish_json(directory / "storage-binding.json", binding)
    return manager, binding


def record_verification_storage(directory, manager, binding, owner, *, success, complete, artifacts):
    from al.installer.storage_filesystem import artifact, publish_json

    allocation = binding["allocation"]
    from al.installer.verification_contracts import producer_settled, settlement_observation
    producer = settlement_observation(owner.last_cleanup)
    settled = bool(complete) and producer_settled(producer)
    try:
        manager.mark_running(allocation["allocation_id"], generation=allocation["generation"],
                             owner_receipt=owner.record())
        if not settled:
            manager.retain(allocation["allocation_id"], reason="descendant_settlement_unproven")
        value = {"schema_version": 2, "binding": binding, "producer": producer,
                 "capture_state": "protected_capture",

                 "completion": {"outcome": "passed" if success else "failed", "settled": settled,
                                "accounting_complete": bool(success), "classification_current": True},
                 "artifacts": [artifact(path) for path in [*artifacts, owner.receipt]]}
        return publish_json(Path(directory) / "storage-result.json", value)
    except (OSError, ValueError, KeyError, TypeError):
        try:
            manager.retain(allocation["allocation_id"], reason="publication_unverified")
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {"schema_version": 1, "storage_error": "publication_unverified",
                "allocation_id": allocation["allocation_id"]}


def finalize_verification_storage(report_path, suites=None, *, references=None):
    from al.installer.storage_filesystem import artifact, read_reference, publish_json, StorageError

    report_path = Path(report_path).absolute()
    report_artifact = artifact(report_path)
    with report_path.open("rb") as stream:
        os.fsync(stream.fileno())
    parent = os.open(report_path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    if references is None:
        plan = read_json(suites["plan_path"])
        references = [c.get("storage_result") for c in plan["collections"].values()]
        references += [row.get("storage_result") for row in suites.get("shards", [])]
    results = []
    manager = verification_storage_manager()
    for reference in references:
        if not reference:
            results.append({"state": "RETAINED", "reason": "verification_publication_missing"})
            continue
        try:
            if reference.get("storage_error"):
                results.append({"state": "RETAINED", "reason": reference["storage_error"],
                                "allocation_id": reference["allocation_id"]})
                continue
            result_path = Path(reference["reference"])
            result = read_reference(reference, root=result_path.parent)
            binding = result["binding"]
            allocation = binding["allocation"]
            if binding["manager"] != str(manager.root) or result_path.parent != Path(allocation["owner"]["identity"]):
                raise StorageError("foreign_verification_publication")
            for retained in result["artifacts"]:
                if artifact(retained["path"]) != retained:
                    raise StorageError("verification_publication_changed")
            completion = result["completion"] | {"source_current": True}
            publication = {"schema_version": 2,
                "producer": result.get("producer"), "capture_state": "protected_capture",
                "binding": {"owner": allocation["owner"], "allocation_id": allocation["allocation_id"],
                            "declaration_digest": allocation["declaration_digest"]},
                "completion": completion, "artifacts": [*result["artifacts"], report_artifact]}
            publication_reference = publish_json(result_path.parent / "storage-publication.json", publication)
            results.append(manager.finalize(allocation["allocation_id"],
                publication_reference=publication_reference, completion_reference=publication_reference))
        except (OSError, ValueError, KeyError, TypeError):
            results.append({"state": "RETAINED", "reason": "verification_storage_unverified"})
    return {"schema_version": 1, "results": results,
            "complete": all(row["state"] == "REMOVED" for row in results)}
