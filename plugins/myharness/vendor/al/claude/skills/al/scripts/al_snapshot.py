"""The working copy as one Git tree, through a private per-worktree index (#25).

`snapshot()` runs `git add` (tracked files and AL's untracked members) and `git write-tree` against an index kept in the
worktree's own Git directory (`git rev-parse --git-path al-snapshot`, file `index`), never
the user's index. It is incremental through Git's stat cache, racy-clean handling and
`core.fsmonitor` where configured. The private index is seeded from the real index,
with assume-unchanged and skip-worktree flags cleared so those files are checked
against the disk like any other. The resulting tree's blob ids are content hashes of
the working copy; AL's own membership rules, symlink, nested-repository and torn
capture checks are unchanged and decide what the tree may vouch for.

A snapshot of a working copy that has not changed since the last one (#36) reuses that tree
after a two-call probe (the untracked listing and `git ls-files -m -d` against the private
index) instead of `add`, `ls-files`, `rm` and `write-tree`; see `TREE_RECORD` for why a clean
probe proves the tree is the one a full snapshot would write.

All state here is per worktree and mutable; the shared fact store holds only facts.
Concurrent snapshots in one worktree never wait: a busy private index is a fallback to
direct reads. Snapshot trees used by a run are pinned under `refs/al/snapshots/<run>/`
so `git gc` keeps them; a run's refs are dropped when it is approved (`release`), and every
new run sweeps the refs of runs that pinned nothing for `ORPHAN_SECONDS` (`sweep`).

Under a sandbox that admits only AL's private paths (the Harness operation sandbox, #31),
`AL_SNAPSHOT_OBJECTS=private` keeps the objects a snapshot writes in the private directory
(`al-snapshot/objects`, the repository's object store read as an alternate): tree ids are
content hashes, so they are the same ids a snapshot with the shared object store computes."""
import contextlib
import contextvars
import os
import re
import subprocess
from pathlib import Path

import al_store

PRIVATE = 'al-snapshot'
INDEX = 'index'
REF_PREFIX = 'refs/al/snapshots/'
EXCLUDED = ('.git', '.codex', '.claude', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '.ruff_cache',
            'dist', 'build', '.next', '.turbo')
# Attributes under which Git's blob bytes may differ from the working-tree bytes.
CONVERSIONS = ('text', 'eol', 'crlf', 'filter', 'ident', 'working-tree-encoding')
_GIT = ['git', '--no-optional-locks', '-c', 'core.excludesFile=/dev/null', '-c', 'advice.addEmbeddedRepo=false',
        '-c', 'core.safecrlf=false']


# A tree an enclosing capture took and will confirm unchanged when it ends (attribution, #25).
_REUSE = contextvars.ContextVar('al_snapshot_reuse', default=None)

_OPERATOR = contextvars.ContextVar('al_snapshot_operator', default=None)


def operator_source(root=None):
    source = _OPERATOR.get()
    if source is not None and root is not None and Path(root) != source.repository:
        raise Unavailable('operator source repository mismatch')
    return source


@contextlib.contextmanager
def using_operator(source):
    token = _OPERATOR.set(source)
    try:
        yield
    finally:
        _OPERATOR.reset(token)


@contextlib.contextmanager
def reusing(root, tree):
    """Inside, `vouched` answers from `tree` instead of a new snapshot of `root`. Only for a
    caller that compares the working copy with `tree` again afterwards and refuses movement."""
    token = _REUSE.set((str(_root(root)), tree))
    try:
        yield
    finally:
        _REUSE.reset(token)


class Unavailable(Exception):
    """The snapshot cannot be taken now (busy private index, no repository): read directly."""


_OBJECTS = {}


def _objects(root):
    """GIT_OBJECT_DIRECTORY/alternates for a private object store, or {} (see module doc)."""
    if os.environ.get('AL_SNAPSHOT_OBJECTS') != 'private':
        return {}
    key = str(root)
    if key not in _OBJECTS:
        def path(name):
            result = subprocess.run(_GIT + ['rev-parse', '--path-format=absolute', '--git-path', name], cwd=key,
                                    capture_output=True, timeout=30,
                                    env={k: v for k, v in os.environ.items()
                                         if k not in ('GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES')})
            if result.returncode:
                raise Unavailable('git rev-parse failed')
            return Path(result.stdout.decode().strip())
        private = path(PRIVATE) / 'objects'
        if private.is_symlink() or private.parent.is_symlink():
            raise Unavailable('private snapshot object store is a symlink')
        private.mkdir(mode=0o700, parents=True, exist_ok=True)
        _OBJECTS[key] = {'GIT_OBJECT_DIRECTORY': str(private), 'GIT_ALTERNATE_OBJECT_DIRECTORIES': str(path('objects'))}
    return _OBJECTS[key]


def _run(root, args, *, env=None, data=None, timeout=120):
    source = operator_source(root)
    if source is not None:
        return source.run(args, env=env, data=data, timeout=timeout)
    import al_retry_control
    control = al_retry_control.current()
    if control:
        if (len(args) == 3 and args[:2] == ['cat-file', '-e']
                and isinstance(args[2], str)
                and re.fullmatch(r'[0-9a-f]{40}\^\{tree\}|[0-9a-f]{64}\^\{tree\}', args[2])
                and env is None and data is None):
            return control.git('retained_tree', {'revision': args[2][:-7]}, root)
        raise Unavailable('snapshot operation unavailable in sealed control')
    result = subprocess.run(_GIT + args, cwd=str(root), input=data, capture_output=True, timeout=timeout,
                            env={**os.environ, **_objects(root), **(env or {})})
    if result.returncode:
        raise Unavailable(result.stderr.decode(errors='replace').strip() or 'git ' + args[0] + ' failed')
    return result.stdout


def _root(root):
    return Path(root or al_store.REPO_ROOT)


# Git-directory paths of a worktree, per process: a worktree's Git directory does not move while
# a command runs, so `rev-parse --git-path` is asked once per (worktree, name).
_GIT_PATHS = {}


def _git_path(root, name):
    key = (str(root), name)
    if key not in _GIT_PATHS:
        _GIT_PATHS[key] = Path(_run(root, ['rev-parse', '--path-format=absolute', '--git-path', name]).decode().strip())
    return _GIT_PATHS[key]


def index_path(root=None):
    """The private index, in AL's own directory of the worktree's Git directory (created 0700)."""
    root = _root(root)
    directory = _git_path(root, PRIVATE)
    if directory.is_symlink():
        raise Unavailable('private snapshot directory is a symlink')
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise Unavailable('private snapshot directory unavailable: ' + str(exc)) from exc
    return directory / INDEX


def _real_index(root):
    return _git_path(root, 'index')


def _identity(path):
    """(inode, size, mtime, ctime, sha256) of a file, or None when it is absent."""
    import hashlib
    try:
        before = os.stat(path)
        with open(path, 'rb') as handle:
            data = handle.read()
        after = os.stat(path)
    except FileNotFoundError:
        return None
    state = [before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns]
    if state != [after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns]:
        return ['moving']
    return state + [hashlib.sha256(data).hexdigest()]


def _seeded(root, target):
    """Whether the private index was seeded from the real index as it is now.

    The private index then holds the real index's tracked set (flags cleared), refreshed by
    earlier snapshots: Git's own stat cache of this index makes the next `git add -u` look only
    at files that changed since. Any change of the real index reseeds it."""
    import json
    record = target.with_name(INDEX + '.seed')
    try:
        if record.is_symlink() or not target.is_file() or target.is_symlink():
            return None
        value = json.loads(record.read_bytes())
    except (OSError, ValueError):
        return None
    current = _identity(_real_index(root))
    return current if current is not None and current != ['moving'] and value == current else None


def _record_seed(root, target, identity):
    import json
    record = target.with_name(INDEX + '.seed')
    temporary = str(record) + '.' + str(os.getpid())
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(identity, handle)
        os.replace(temporary, record)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _seed(root, target):
    """Start from the real index: its entries are the tracked set, its stat cache makes the
    snapshot incremental. The copy keeps the index's own timestamp: Git's racy-clean check
    compares entries with it, and a newer copy would let racily-clean entries pass unchecked."""
    real = _real_index(root)
    temporary = str(target) + '.seed.' + str(os.getpid())
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        state = None
        with os.fdopen(fd, 'wb') as handle:
            try:
                handle.write(real.read_bytes())
                state = real.stat()
            except FileNotFoundError:
                pass
        if state is not None:
            os.utime(temporary, ns=(state.st_atime_ns, state.st_mtime_ns))
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def untracked(root=None):
    """Untracked members by AL's capture rule: repository .gitignore files only (no global or
    info/exclude rules), AL's generated/cache directory names excluded."""
    excluded = [v for name in EXCLUDED for v in ('--exclude=' + name + '/', '--exclude=**/' + name + '/')]
    raw = _run(_root(root), ['ls-files', '--others', '--exclude-per-directory=.gitignore', *excluded, '-z'])
    return [row for row in raw.split(b'\0') if row]


_RELAY = {}


def _relay_answer(root, value):
    """The service's snapshot answer through the supervisor's relay (#34, Linux sandbox).

    `AL_SERVICE_FD` is `<fd>:<inode>`: an inherited, already connected socket whose other end
    the Harness supervisor holds outside the sandbox; the supervisor adds the service token and
    relays `snapshot` requests only. The inode proves the descriptor is still that socket (a
    child that did not inherit it may have reused the number). Requests on it are sequential."""
    import json
    import socket
    import stat
    import struct
    import threading
    lock = _RELAY.setdefault('lock', threading.Lock())
    try:
        fd, inode = (int(part) for part in value.split(':'))
        state = os.fstat(fd)
        if not stat.S_ISSOCK(state.st_mode) or state.st_ino != inode:
            return None
        sock = socket.socket(fileno=os.dup(fd))
    except (ValueError, OSError):
        return None
    with lock, sock:
        try:
            sock.settimeout(10)
            data = json.dumps({'op': 'snapshot', 'repository': str(root)}, sort_keys=True,
                              separators=(',', ':')).encode()
            sock.sendall(struct.pack('>I', len(data)) + data)

            def exact(size):
                raw = b''
                while len(raw) < size:
                    chunk = sock.recv(size - len(raw))
                    if not chunk:
                        raise ValueError('relay closed')
                    raw += chunk
                return raw
            size = struct.unpack('>I', exact(4))[0]
            if size > 65536:
                return None
            return json.loads(exact(size))
        except (OSError, ValueError, UnicodeError):
            return None


def _service_tree(root):
    """The resident AL service's proven-current tree of `root` (`AL_SERVICE_SNAPSHOT` names the
    service directory a supervisor admitted, #31; `AL_SERVICE_FD` its relay, #34), or None.
    Any doubt is None."""
    import json
    import socket
    import stat
    import struct
    relay = os.environ.get('AL_SERVICE_FD')
    if relay:
        return _checked_tree(root, _relay_answer(root, relay))
    directory = os.environ.get('AL_SERVICE_SNAPSHOT')
    if not directory or not os.path.isabs(directory):
        return None
    here = None
    try:
        for path, kind, mode in ((directory, stat.S_ISDIR, 0o700), (os.path.join(directory, 'token'), stat.S_ISREG, 0o600)):
            state = os.lstat(path)
            if not kind(state.st_mode) or state.st_uid != os.getuid() or stat.S_IMODE(state.st_mode) != mode:
                return None
        with open(os.path.join(directory, 'token'), 'rb') as handle:
            token = handle.read(256).decode().strip()
        here = os.open('.', os.O_RDONLY)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            os.chdir(directory)  # a relative name keeps long paths under the socket limit
            sock.connect('s')
            os.fchdir(here)
            data = json.dumps({'protocol': 1, 'op': 'snapshot', 'token': token, 'repository': str(root)},
                              sort_keys=True, separators=(',', ':')).encode()
            sock.sendall(struct.pack('>I', len(data)) + data)
            raw = b''
            while len(raw) < 4 or len(raw) < 4 + struct.unpack('>I', raw[:4])[0]:
                chunk = sock.recv(4096)
                if not chunk or len(raw) > 65536:
                    return None
                raw += chunk
        answer = json.loads(raw[4:4 + struct.unpack('>I', raw[:4])[0]])
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        if here is not None:
            try:
                os.fchdir(here)
            finally:
                os.close(here)
    return _checked_tree(root, answer)


# The resident service's change-set asker, installed by al_service_cache in a command child.
_SERVICE_CHANGES = None


def service_changes(root, since):
    """The resident service's change set of `root` since the token `since` (#35):
    `{'token': now, 'paths': [absolute paths changed since]}`; an empty `since` asks for a
    token only. None without the service or whenever it cannot prove the set complete."""
    ask = _SERVICE_CHANGES
    if ask is None:
        return None
    try:
        return ask(str(_root(root)), since)
    except (OSError, ValueError, TypeError):
        return None


def _checked_tree(root, answer):
    """The tree id an answer names, when it is a well-formed snapshot answer naming a tree."""
    tree = answer.get('tree') if isinstance(answer, dict) and answer.get('event') == 'snapshot' else None
    if not isinstance(tree, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', tree):
        return None
    try:
        return tree if _run(root, ['cat-file', '-t', tree]).decode().strip() == 'tree' else None
    except (Unavailable, OSError, subprocess.SubprocessError):
        return None


def snapshot(root=None):
    source = operator_source(root)
    if source is not None:
        return source.snapshot()
    import al_retry_control
    if al_retry_control.current() is not None:
        raise Unavailable("snapshot optimization disabled for sealed control")
    """The tree id of the working copy with AL's membership: every tracked file, wherever it
    lives (generated-looking directories included), plus untracked files by AL's rule."""
    root = _root(root)
    served = _service_tree(root)
    if served is not None:
        return served
    target = index_path(root)
    if target.is_symlink():
        raise Unavailable('private snapshot index is a symlink')
    # One snapshot of a worktree at a time (#35): a concurrent one (the resident service's
    # background refresh, another command) holds the private index's lock, and Git refuses
    # instead of waiting, which used to drop the command to the slow double-read capture.
    with _exclusive(target):
        return _snapshot(root, target)


@contextlib.contextmanager
def _exclusive(target, timeout=60.0):
    import fcntl
    import time
    try:
        fd = os.open(str(target.parent / 'snapshot.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise Unavailable('snapshot lock unavailable: ' + str(exc))
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Unavailable('another snapshot of this worktree holds its lock')
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


def _snapshot(root, target):
    env = {'GIT_INDEX_FILE': str(target)}
    # The tracked set is exactly the real index's: the private index is reseeded whenever the
    # real index changed, and members an earlier snapshot added that are no longer members
    # are removed below, so nothing an earlier snapshot added can linger.
    seeded = _seeded(root, target)
    extra = None
    if seeded is not None:
        extra = untracked(root)
        tree = _unchanged(root, target, seeded, extra)
        if tree is not None:
            return tree
    if seeded is None:
        identity = _identity(_real_index(root))
        _seed(root, target)
        flagged = [row[2:] for row in _run(root, ['ls-files', '-v', '-z'], env=env).split(b'\0')
                   if row[:1].islower() or row[:1] == b'S']
        if flagged:
            # Git trusts flagged entries without looking at the disk; AL checks them like any file.
            for flag in ('--no-assume-unchanged', '--no-skip-worktree'):
                _run(root, ['update-index', flag, '-z', '--stdin'], env=env, data=b'\0'.join(flagged) + b'\0')
    _run(root, ['add', '-u', '--ignore-errors'], env=env, timeout=600)
    if extra is None:
        extra = untracked(root)
    if seeded is not None:
        # Untracked members an earlier snapshot added that are no longer members (now ignored).
        tracked = set(_run(root, ['ls-files', '-z']).split(b'\0'))
        members = {p.rstrip(b'/') for p in extra}
        stale = sorted(p for p in set(_run(root, ['ls-files', '-z'], env=env).split(b'\0'))
                       if p and p not in tracked and p not in members)
        if stale:
            _run(root, ['rm', '--cached', '-f', '-q', '--ignore-unmatch', '--pathspec-from-file=-', '--pathspec-file-nul'],
                 env={**env, 'GIT_LITERAL_PATHSPECS': '1'}, data=b'\0'.join(stale) + b'\0')
    if extra:
        _run(root, ['add', '-f', '--ignore-errors', '--pathspec-from-file=-', '--pathspec-file-nul'], env=env,
             data=b'\0'.join(extra) + b'\0', timeout=600)
    tree = _run(root, ['write-tree'], env=env).decode().strip()
    if seeded is None and identity is not None and identity != ['moving']:
        try:
            _record_seed(root, target, identity)
        except OSError:
            pass
    real = seeded if seeded is not None else identity
    if real is not None and real != ['moving']:
        _record_tree(target, real, extra, tree)
    return tree


# The tree a snapshot wrote, keyed by everything it was computed from (#36). The next snapshot
# of the worktree reuses it instead of `add`/`rm`/`write-tree` only when the working copy still
# matches it: the private index is byte-identical to the one `write-tree` read (so its entries,
# hence the tree, are the same: the tree is a content hash of those entries), the real index is
# unchanged (the same tracked set), the untracked listing by AL's rule is byte-identical (the
# same untracked members, none newly ignored), and `git ls-files -m -d` against the private
# index lists nothing: no entry was modified, removed or changed mode on disk. That is Git's
# own stat-cache check, racily-clean entries compared by content, the check `git add -u` uses
# to choose what to hash again, so a clean probe means `add -u` would change nothing.
TREE_RECORD = INDEX + '.tree'


def _listing(extra):
    import hashlib
    return hashlib.sha256(b'\0'.join(extra)).hexdigest()


def _record_tree(target, real, extra, tree):
    import json
    record = target.with_name(TREE_RECORD)
    temporary = str(record) + '.' + str(os.getpid())
    try:
        index = _identity(target)
        if index is None or index == ['moving']:
            return
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump({'index': index, 'real': real, 'untracked': _listing(extra), 'tree': tree}, handle)
        os.replace(temporary, record)
    except OSError:
        pass
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _unchanged(root, target, real, extra):
    """The recorded tree when the working copy provably still matches it (see TREE_RECORD), else None."""
    import json
    record = target.with_name(TREE_RECORD)
    try:
        # A held index lock is a writer of the private index at work: take the snapshot itself.
        if record.is_symlink() or os.path.lexists(str(target) + '.lock'):
            return None
        value = json.loads(record.read_bytes())
    except (OSError, ValueError):
        return None
    tree = value.get('tree') if isinstance(value, dict) else None
    if (not isinstance(tree, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', tree)
            or value.get('real') != real or value.get('untracked') != _listing(extra)):
        return None
    index = _identity(target)
    if index is None or index == ['moving'] or value.get('index') != index:
        return None
    # Every entry is checked against the disk: no fsmonitor answers, the full stat comparison.
    if _run(root, ['-c', 'core.fsmonitor=false', '-c', 'core.checkStat=default', 'ls-files', '-z', '-m', '-d'],
            env={'GIT_INDEX_FILE': str(target)}):
        return None
    return tree if _has_tree(root, tree) else None


def _has_tree(root, tree):
    """Whether the object store still holds `tree` (a recorded tree may have been pruned)."""
    directory = _objects(root).get('GIT_OBJECT_DIRECTORY')
    loose = Path(directory) if directory else _git_path(root, 'objects')
    if (loose / tree[:2] / tree[2:]).is_file():
        return True
    try:
        return _run(root, ['cat-file', '-t', tree], timeout=30).decode().strip() == 'tree'
    except Unavailable:
        return False


# The latest full listing, by (worktree, tree id): a tree id names immutable content.
_ENTRIES = {}


def entries(root, tree, paths=None):
    """{path: (mode, kind, oid, size or None)} of a tree, recursively (optionally under `paths`)."""
    source = operator_source(root)
    if source is not None:
        return {p: row for p, row in source.entries(tree).items()
                if not paths or any(p == q or p.startswith(q.rstrip('/') + '/') for q in paths)}
    key = (str(_root(root)), tree)
    if not paths and key in _ENTRIES:
        return dict(_ENTRIES[key])
    out = {}
    raw = _run(_root(root), ['ls-tree', '-r', '-l', '-z', '--full-tree', tree, *(['--', *paths] if paths else [])])
    for row in raw.split(b'\0'):
        if not row:
            continue
        meta, path = row.split(b'\t', 1)
        mode, kind, oid, size = meta.split()
        out[path.decode()] = (mode.decode(), kind.decode(), oid.decode(), int(size) if size.isdigit() else None)
    if not paths:
        _ENTRIES.clear()
        _ENTRIES[key] = dict(out)
    return out


def convertible(root, paths):
    """Paths whose working-tree bytes Git may convert (so their blob is not their content)."""
    root = _root(root)
    source = operator_source(root)
    if source is not None:
        return source.convertible(paths)
    config = _run(root, ['config', '--get', 'core.autocrlf'], timeout=10) if _has_config(root, 'core.autocrlf') else b''
    if config.strip().lower() in {b'true', b'input'}:
        return set(paths)
    if not paths:
        return set()
    raw = _run(root, ['check-attr', '-z', '--stdin', *CONVERSIONS], data=b'\0'.join(p.encode() for p in paths) + b'\0')
    fields = raw.split(b'\0')
    out = set()
    for index in range(0, len(fields) - 2, 3):
        if fields[index + 2] != b'unspecified':
            out.add(fields[index].decode())
    return out


BLOB_SHA256 = 'sha256-of-git-blob-v1'
FILE_BYTES = 2 * 1024 * 1024


def blob_sha256(root, oids, *, batch_bytes=4 * 1024 * 1024, sizes=None):
    """{oid: sha256} of Git blobs: stored facts first, then verified object reads (recorded).

    Blobs larger than the per-file limit or unreadable are left out."""
    import hashlib
    import al_analysis_index as index
    from al_git_cache import blobs
    oids = list(dict.fromkeys(oids))
    known = index.lookup('git-blob-sha256', BLOB_SHA256, oids, root=root)
    out = {oids[i]: v for i, v in known.items() if isinstance(v, str) and len(v) == 64}
    missing = [o for o in oids if o not in out]
    batch, size = [], 0

    def read(batch):
        try:
            values = blobs(root, batch, max_bytes=max(batch_bytes, FILE_BYTES), file_bytes=FILE_BYTES)
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        found = [(oid, hashlib.sha256(values[oid]).hexdigest()) for oid in batch]
        out.update(found)
        index.record('git-blob-sha256', BLOB_SHA256, found, root=root)
    for oid in missing:
        weight = (sizes or {}).get(oid) or 0
        if batch and size + weight > batch_bytes:
            read(batch)
            batch, size = [], 0
        batch.append(oid)
        size += weight
    if batch:
        read(batch)
    return out


def vouched(root, wanted, *, observed=None, indexed_hashes=None):
    """{path: (sha256, size)} for working-copy files whose snapshot blob is their content.

    `wanted(path)` selects candidate paths. Only regular blobs within the per-file limit and
    without Git conversions qualify; the caller still checks each file's identity (regular,
    blob size, older than the racy window) before relying on it. Empty when the store is
    disabled or the snapshot is unavailable."""
    import al_analysis_index as index
    from al_analysis_cache import CURRENT
    observation = CURRENT.get()
    # Read-only inspections never write Git objects, not even to a private index.
    if not index.enabled() or (observation is not None and observation.readonly_git):
        return {}
    root = _root(root)
    try:
        reused = _REUSE.get()
        if observed is not None and reused == (str(root), observed.tree) and observed.root == str(root):
            # Conversion eligibility is part of the closing observation for every
            # candidate (modes). Other paths and converted files get a direct read.
            eligible = ((p, row) for p, row in observed.exact.items() if p in observed.modes)
            check_conversions = False
        else:
            tree = reused[1] if reused is not None and reused[0] == str(root) else snapshot(root)
            eligible = entries(root, tree).items()
            check_conversions = True
        rows = {p: row for p, row in eligible
                if row[0] in ('100644', '100755') and row[1] == 'blob' and row[3] is not None
                and row[3] <= FILE_BYTES and wanted(p)}
        if check_conversions:
            for p in convertible(root, sorted(rows)):
                rows.pop(p, None)
    except (Unavailable, OSError, ValueError, subprocess.SubprocessError):
        return {}
    # Only blobs whose sha256 is already a stored fact (recorded from verified object reads of
    # the index and the base); anything else is read from the working copy by the caller.
    # The caller may have already verified these exact blob IDs for this
    # repository's index during the same capture.
    digests = dict(indexed_hashes or {})
    missing = sorted({r[2] for r in rows.values()} - digests.keys())
    if missing:
        known = index.lookup('git-blob-sha256', BLOB_SHA256, missing, root=root)
        digests.update((missing[i], v) for i, v in known.items() if isinstance(v, str) and len(v) == 64)
    return {p: (digests[r[2]], r[3]) for p, r in rows.items() if r[2] in digests}


def _has_config(root, key):
    result = subprocess.run(['git', 'config', '--get', key], cwd=str(root), capture_output=True, timeout=10)
    return result.returncode == 0


def input_tree(st, paths):
    """The Git tree hash of the working copy restricted to `paths` (files or directories).

    Equal hashes mean byte-identical content, modes and layout under those paths; it is
    the freshness identity of a check's inputs."""
    root = al_store.REPO_ROOT
    tree = snapshot(root)
    paths = sorted({p.rstrip('/') for p in paths if p not in {'', '.'}}) if '.' not in paths else []
    if not paths:
        return tree
    rows = _run(root, ['ls-tree', '-r', '-z', '--full-tree', tree, '--', *paths])
    target = index_path(root).with_name(INDEX + '.input.' + str(os.getpid()))
    try:
        env = {'GIT_INDEX_FILE': str(target)}
        _run(root, ['read-tree', '--empty'], env=env)
        info = b''.join(meta + b'\t' + path + b'\0' for meta, path in (r.split(b'\t', 1) for r in rows.split(b'\0') if r))
        _run(root, ['update-index', '-z', '--index-info'], env=env, data=info)
        return _run(root, ['write-tree'], env=env).decode().strip()
    finally:
        if target.exists():
            target.unlink()


def _safe_name(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}', value) or '..' in value:
        raise ValueError('unsafe snapshot ref name')
    return value


def pin(run, name, tree, root=None):
    """Keep a run's snapshot tree reachable for `git gc`."""
    _run(_root(root), ['update-ref', REF_PREFIX + _safe_name(run) + '/' + _safe_name(name), tree])


def pinned(root=None):
    raw = _run(_root(root), ['for-each-ref', '--format=%(refname)', REF_PREFIX]).decode()
    return [line for line in raw.splitlines() if line]


def unpin(run, root=None):
    prefix = REF_PREFIX + _safe_name(run) + '/'
    for ref in pinned(root):
        if ref.startswith(prefix):
            _run(_root(root), ['update-ref', '-d', ref])


def release(run, root=None):
    """Run end: drop the run's snapshot refs. Best effort; `sweep` collects what is left."""
    try:
        unpin(run, root)
    except (Unavailable, OSError, ValueError, subprocess.SubprocessError):
        pass


# A run's state lives in its own (per-session, possibly protected) runtime directory that no
# other run can enumerate, so an orphan is recognised by age: no pin written for 30 days.
ORPHAN_SECONDS = 30 * 24 * 3600


def _ages(root, refs, now):
    """Lower bounds of each ref's age: its loose ref file's mtime, else the packed-refs file's
    (a packed ref was written before the file that holds it)."""
    common = Path(_run(root, ['rev-parse', '--path-format=absolute', '--git-common-dir']).decode().strip())
    try:
        packed = now - (common / 'packed-refs').stat().st_mtime
    except OSError:
        packed = 0
    out = {}
    for ref in refs:
        try:
            out[ref] = now - (common / ref).lstat().st_mtime
        except OSError:
            out[ref] = packed
    return out


def sweep(keep=(), root=None, *, now=None):
    """Drop the snapshot refs of every run except `keep` whose newest pin is older than
    `ORPHAN_SECONDS`; returns the runs swept. Best effort: an unavailable repository sweeps nothing."""
    import time
    root = _root(root)
    keep = {_safe_name(r) for r in keep}
    try:
        refs = pinned(root)
        ages = _ages(root, refs, time.time() if now is None else now)
        runs = {}
        for ref in refs:
            runs.setdefault(ref[len(REF_PREFIX):].split('/', 1)[0], []).append(ref)
        swept = sorted(run for run, rows in runs.items()
                       if run not in keep and min(ages[r] for r in rows) > ORPHAN_SECONDS)
        for run in swept:
            for ref in runs[run]:
                _run(root, ['update-ref', '-d', ref])
        return swept
    except (Unavailable, OSError, ValueError, subprocess.SubprocessError):
        return []
