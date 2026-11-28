"""Named pristine stages of one genuine same-path construction, restored entry by entry (#182).

`update_templates` restores a whole tree before every case: a complete copy and three
digests, about two seconds for an enrolled installer prefix. Most cases change a handful
of entries. A stage keeps the same guarantees at the cost of those entries:

* Every stage is captured from a genuine construction (or a verified restore of an earlier
  stage) into a private copy whose digest must equal the active tree's.
* Whenever the active tree is known to equal a stage, its stat index (type, inode, ctime,
  size, mode) is recorded. POSIX updates ctime on every change of content, mode, link count
  or link target, and it cannot be set back by the owner, so an entry whose inode and ctime
  are unchanged still holds the recorded bytes. Every other entry is removed or replaced
  from the stage copy, and each replacement is compared with that copy's bytes.
* The stage copy's own index must be unchanged before it is used; a stage switch, an
  unsettled restore or an unknown index falls back to a complete copy and digest.

The active directory is the same absolute path for every stage, so absolute paths recorded
by genuine construction (registries, pins, receipts) stay valid. Returned values are only
plain data and are deep-copied; nothing here caches a runtime decision.
"""

import hashlib
import os
import shutil
import stat
from copy import deepcopy
from pathlib import Path

from al.tests import update_templates as U


def _index(root):
    result = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in dirs + names:
            path = os.path.join(directory, name)
            info = os.lstat(path)
            result[os.path.relpath(path, root)] = (stat.S_IFMT(info.st_mode), info.st_ino, info.st_ctime_ns,
                                                    info.st_size, stat.S_IMODE(info.st_mode))
    return result


def _shape(index):
    """What a restored copy must share with its stage: names, types, file sizes and modes (a
    directory's own size depends on the file system's history, not on its members)."""
    return {name: (kind, 0 if kind == stat.S_IFDIR else size, mode) for name, (kind, _, _, size, mode) in index.items()}


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).digest()


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


class Stages:
    def __init__(self, container):
        self.container = Path(container).absolute()
        self.container_identity = U._directory_identity(self.container)
        self.active = self.container / 'active'
        self.stages = {}
        self.current = None      # stage the active tree last equalled
        self.index = None        # active stat index recorded at that moment
        self.untouched = False   # the active tree equals `current` and was never handed out
        self.genuine = False     # ... and every step that produced it ran in place, with no restore

    def __contains__(self, name):
        return name in self.stages

    def build(self, name, factory):
        """Genuine construction at the active path, captured as the first stage."""
        if self.stages or self.active.exists() or self.active.is_symlink():
            raise ValueError('stage construction requires an empty container')
        self.active.mkdir(mode=0o700)
        self.active_identity = U._directory_identity(self.active)
        self.genuine = True
        return self._capture(name, factory(self.active))

    def extend(self, base, name, step):
        """Continue genuinely from a verified-pristine `base` and capture the result as `name`."""
        if name in self.stages:
            raise ValueError('stage already captured: ' + name)
        if self.current == base and self.untouched:
            value = deepcopy(self.stages[base]['value'])
        else:
            value = self.restore(base)
        self.untouched = False
        return self._capture(name, step(self.active, value))

    def take(self, name):
        """Hand out the untouched genuine construction once (no step was ever restored); else None."""
        if self.current != name or not self.untouched or not self.genuine:
            return None
        self.untouched = False
        return deepcopy(self.stages[name]['value'])

    def _capture(self, name, value):
        U._plain(value)
        if U._directory_identity(self.active) != self.active_identity:
            raise ValueError('stage construction replaced its owned directory')
        U._files(self.active)
        backup = self.container / ('stage-' + name)
        if backup.exists() or backup.is_symlink():
            raise ValueError('stage copy path already exists')
        expected = U._digest(self.active)
        U._copy(self.active, backup)
        if U._digest(self.active) != expected or U._digest(backup) != expected:
            raise ValueError('stage changed during capture')
        self.stages[name] = {'backup': backup, 'identity': U._directory_identity(backup), 'digest': expected,
                             'index': _index(backup), 'value': deepcopy(value)}
        self.current, self.index, self.untouched = name, _index(self.active), True
        return deepcopy(value)

    def restore(self, name):
        stage = self.stages[name]
        if U._directory_identity(self.container) != self.container_identity:
            raise ValueError('stage container identity changed')
        if (U._directory_identity(stage['backup']) != stage['identity']
                or _index(stage['backup']) != stage['index']):
            raise ValueError('pristine stage copy was modified: ' + name)
        known = self.current == name and self.index
        self.current, self.index, self.untouched, self.genuine = None, None, False, False
        if known:
            if U._directory_identity(self.active) != self.active_identity:
                raise ValueError('stage active directory identity changed')
            self._replace_changed(stage, known)
        else:
            self._replace_all(stage)
        U._files(self.active)
        self.current, self.index = name, _index(self.active)
        return deepcopy(stage['value'])

    def _replace_changed(self, stage, recorded):
        now = _index(self.active)
        changed = {path for path in now.keys() | recorded.keys() if now.get(path) != recorded.get(path)}
        wanted = stage['index']
        # A changed path under an entry that is now a symlink would be resolved through that link
        # (removing files outside the active tree): restore the whole tree instead, which never
        # follows links.
        links = {path for path, entry in now.items() if entry[0] == stat.S_IFLNK}
        if any(os.path.dirname(path) and any(path.startswith(link + os.sep) for link in links) for path in changed):
            self._replace_all(stage)
            return
        # Remove foreign or replaced entries deepest first, then recreate shallowest first.
        for relative in sorted(changed, key=lambda item: item.count(os.sep), reverse=True):
            path = self.active / relative
            source = wanted.get(relative)
            if (path.exists() or path.is_symlink()) and (source is None or source[0] != stat.S_IFDIR
                                                         or not path.is_dir() or path.is_symlink()):
                _remove(path)
        replaced = []
        for relative in sorted(changed - {p for p in changed if p not in wanted}, key=lambda item: item.count(os.sep)):
            path, source = self.active / relative, stage['backup'] / relative
            kind = wanted[relative][0]
            if kind == stat.S_IFDIR:
                if not path.is_dir():
                    path.mkdir()
                path.chmod(wanted[relative][4])
            elif kind == stat.S_IFLNK:
                os.symlink(os.readlink(source), path)
            elif kind == stat.S_IFREG:
                shutil.copy2(source, path)
                replaced.append(relative)
            else:
                raise ValueError('stage contains a special file')
        after = _index(self.active)
        if _shape(after) != _shape(wanted):
            raise ValueError('stage restore differs from its pristine copy')
        for relative, entry in after.items():
            if relative in changed:
                continue
            # A directory's own ctime follows its member names, which the shape check covers.
            moved = entry[1] != now[relative][1] if entry[0] == stat.S_IFDIR else entry[1:3] != now[relative][1:3]
            if moved:
                raise ValueError('unchanged stage entry moved during restore: ' + relative)
        for relative in replaced:
            if _sha(self.active / relative) != _sha(stage['backup'] / relative):
                raise ValueError('stage replacement differs from its pristine copy: ' + relative)
        for relative in changed & wanted.keys():
            if wanted[relative][0] == stat.S_IFLNK and (
                    os.readlink(self.active / relative) != os.readlink(stage['backup'] / relative)):
                raise ValueError('stage link differs from its pristine copy: ' + relative)

    def _replace_all(self, stage):
        staging = self.container / 'restoring'
        if staging.exists() or staging.is_symlink():
            raise ValueError('stage restore staging is unsettled')
        U._copy(stage['backup'], staging)
        if U._digest(staging) != stage['digest']:
            raise ValueError('stage restore differs from its pristine copy')
        shutil.rmtree(self.active)
        staging.rename(self.active)
        self.active_identity = U._directory_identity(self.active)
        if U._digest(self.active) != stage['digest']:
            raise ValueError('stage changed at restore publication')
