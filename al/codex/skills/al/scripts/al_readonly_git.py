"""Run an admitted inspection with private Git configuration.

Only the original repository's object and ref data, index, excludes and attributes are
visible to this Git invocation. No local config, hooks or remote definitions are linked
into the private administrative directory, even if a writer changes them after admission.
The caller supplies the qualified absolute Git and its allowlisted argv in a clean environment.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def git_output(git, *args):
    return subprocess.run([git, *args], check=True, stdout=subprocess.PIPE, timeout=5).stdout


def expose(path, target):
    if path.exists():
        target.symlink_to(path, target_is_directory=path.is_dir())


def upstream_config(git):
    # Git supplies normalized refnames: control characters and backslashes are forbidden.
    # Quote literal double quotes and keep non-UTF-8 branch names intact.
    rows = git_output(git, 'for-each-ref', '--format=%(refname)%00%(upstream)', 'refs/heads/')
    result = bytearray()
    for row in rows.split(b'\n'):
        if not row:
            continue
        ref, upstream = row.split(b'\0')
        if upstream:
            branch = ref[len(b'refs/heads/'):].replace(b'"', b'\\"')
            merge = upstream.replace(b'"', b'\\"')
            result.extend(b'[branch "' + branch + b'"]\n\tremote = .\n\tmerge = "' + merge + b'"\n')
    return result


def inspect(git, argv):
    query = git_output(git, 'rev-parse', '--path-format=absolute', '--absolute-git-dir',
                       '--git-common-dir', '--show-toplevel', '--show-object-format')
    admin, common, work, object_format = (Path(os.fsdecode(value)) for value in query.rstrip(b'\n').split(b'\n'))
    if str(object_format) not in {'sha1', 'sha256'} or not all(p.is_absolute() for p in (admin, common, work)):
        raise ValueError('unsupported Git repository layout')
    options = argv[:argv.index('--')] if '--' in argv else argv
    if any('@{push}' in arg.lower() for arg in options):
        raise ValueError('push destinations are unavailable in private inspection; resolve the ref with git rev-parse')
    if (common / 'worktrees').is_dir() and any(
        arg == '--all' or 'main-worktree/' in arg or 'worktrees/' in arg for arg in options
    ):
        raise ValueError('cross-worktree inspection is unavailable; resolve individual refs with git rev-parse')
    # Preserve worktree interpretation without inheriting any executable configuration.
    settings = {}
    for item in git_output(git, 'config', '--list', '-z').split(b'\0'):
        key, _, value = item.partition(b'\n')
        key, value = key.lower(), value.lower()
        if key == b'extensions.refstorage' and value != b'files':
            raise ValueError('unsupported ref storage')
        if key in {b'core.filemode', b'core.ignorecase', b'core.symlinks', b'core.autocrlf'}:
            if value not in {b'true', b'false', b'yes', b'no', b'on', b'off', b'1', b'0', b'input'}:
                raise ValueError('unsupported worktree configuration')
            settings[key.decode().split('.')[1]] = value.decode()
        if key == b'core.sparsecheckout' and value not in {b'false', b'no', b'off', b'0'}:
            raise ValueError('unsupported sparse checkout')
    with tempfile.TemporaryDirectory(prefix='al-readonly-git-') as name:
        private = Path(name)
        (private / 'info').mkdir()
        core = dict(settings, repositoryformatversion='1' if str(object_format) == 'sha256' else '0')
        config = '[core]\n' + ''.join(f'\t{k} = {v}\n' for k, v in core.items())
        if str(object_format) == 'sha256':
            config += '[extensions]\n\tobjectFormat = sha256\n'
        (private / 'config').write_bytes(config.encode() + upstream_config(git))
        for key in ('objects', 'refs', 'logs', 'packed-refs', 'shallow'):
            expose(common / key, private / key)
        # Preserve Git's own routing for HEAD, pseudo-refs and the private refs/bisect,
        # refs/rewritten and refs/worktree namespaces, including their reflogs.
        local = private
        if admin != common:
            local = private / 'current'
            local.mkdir()
            (local / 'commondir').write_text('..\n')
            for key in ('refs', 'logs'):
                expose(admin / key, local / key)
        # Git interprets a HEAD symlink as a symbolic ref and requires its literal
        # target to be a ref name. Recreate HEAD from Git's own read-only result.
        symbolic = subprocess.run([git, 'symbolic-ref', '--quiet', 'HEAD'], stdout=subprocess.PIPE)
        if symbolic.returncode not in {0, 1}:
            raise ValueError('unreadable HEAD')
        head = b'ref: ' + symbolic.stdout if symbolic.returncode == 0 else git_output(git, 'rev-parse', '--verify', 'HEAD')
        (local / 'HEAD').write_bytes(head)
        for key in ('index', 'ORIG_HEAD', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'FETCH_HEAD',
                    'AUTO_MERGE', 'BISECT_HEAD', 'REBASE_HEAD', 'MERGE_AUTOSTASH'):
            expose(admin / key, local / key)
        for index in admin.glob('sharedindex.*'):
            expose(index, local / index.name)
        for key in ('attributes', 'exclude'):
            expose(common / 'info' / key, private / 'info' / key)
        return subprocess.run([git, '--git-dir=' + str(local), '--work-tree=' + str(work), *argv]).returncode


if __name__ == '__main__':
    try:
        sys.exit(inspect(sys.argv[1], sys.argv[2:]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'AL read-only Git inspection unavailable ({error}). Use Read, Grep and Glob.', file=sys.stderr)
        sys.exit(2)
