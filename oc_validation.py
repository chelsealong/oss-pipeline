"""OpenClaw validation triage and a local-only Git snapshot for upgrade proof."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile


def visual_hold(issue):
    """Only unmistakable Android rendering bugs on runners without a configured target."""
    title = (issue.get('title') or '').lower()
    body = (issue.get('body') or '').lower()
    if not (re.match(r'^(?:\[bug\]:?\s*)?android(?: app)?\s*[:\-]', title)
            and re.search(r'\bandroid app\b', body)
            and re.search(r'\b(shows?|displays?|renders?|overlaps?|clipped|invisible|misaligned)\b', title)
            and re.search(r'\b(row|button|dialog|banner|layout|screen|menu|icon|badge|toolbar)\b', body)
            and not re.search(r'\b(crash\w*|logs?|cli|api|server|gateway|build|docs?|sdk|backend)\b', title)):
        return ''
    if any(os.getenv(name) for name in ('ANDROID_SERIAL', 'ADB_SERVER_SOCKET', 'ANDROID_ADB_SERVER_PORT')):
        return ''
    # SDK tools alone do not provide a configured virtual device. Test local
    # hints only, without starting adb or inspecting any device contents.
    roots = [Path.home()/'.android'/'avd']
    for key, suffix in (('ANDROID_AVD_HOME', ''), ('ANDROID_EMULATOR_HOME', 'avd'),
                        ('ANDROID_USER_HOME', 'avd'), ('ANDROID_SDK_HOME', '.android/avd')):
        if os.getenv(key):
            roots.append(Path(os.environ[key])/suffix)
    if any(any(root.glob('*.ini')) or any(root.glob('*.avd/config.ini')) for root in roots):
        return ''
    return ('VALIDATION_ENVIRONMENT: Android visual proof needs actual app before/after captures. '
            'No configured Android target hint found. Confirm the UI scope and target before coding.')


def prompt(work, key, kind, base):
    if key != 'openclaw' or kind != 'fix' or not re.fullmatch(r'[0-9a-f]{40}', base or ''):
        return ''
    helper = shlex.join(['python3', '-I', '-B', str(Path(__file__).resolve()), base])
    return (f'\nOnly if upstream requires upgrade proof from a clean HEAD, from the task checkout run {helper}. '
            'This controller helper alone may make a disposable local Git snapshot in $OSS_TASK_CACHE. '
            'Never commit in the task checkout, push, change remotes, or publish packages. '
            'Use the printed directory for the required published-baseline upgrade lane with its own frozen install, '
            'only on a permitted host with trusted source and no credentials. Record the base, snapshot SHA, tree and raw '
            'test evidence. Recreate after edits. A synthetic SHA is not a published commit or proof of passing tests. '
            'Reviewers must verify the tested tree matches the current patch. If the sandbox denies staging or '
            'the required execution is unsafe or unavailable, do not change permissions or bypass the sandbox. '
            'Retain the patch and return VALIDATION_ENVIRONMENT: with the exact missing evidence.\n')


def _git(directory, *args, stdin=None):
    # No controller credentials, external filters from global config, lazy network
    # fetches, hooks, or optional index refreshes in the source checkout.
    env = dict(PATH=os.environ['PATH'], GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='file', GIT_OPTIONAL_LOCKS='0',
               GIT_LITERAL_PATHSPECS='1', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
    return subprocess.run(['git', '-c', 'core.hooksPath='+os.devnull, *args], cwd=directory,
                          env=env, input=stdin, stdout=subprocess.PIPE, timeout=180, check=True).stdout


def snapshot(work, cache, base):
    """Materialize only the exact source patch in an isolated, remote-free checkout.

    Run inside the executor's normal sandbox. This never runs upstream code.
    The synthetic commit has a parent and a stable tree for review.
    """
    work = Path(work).resolve()
    cache = Path(cache)
    if (work.name != 'work' or cache.is_symlink() or not cache.is_dir()
            or cache.resolve() != work.parent/'tool-cache' or not (work/'.git').is_dir()
            or (work/'.git').is_symlink()):
        raise ValueError('expected task checkout and sibling tool-cache')
    if not re.fullmatch(r'[0-9a-f]{40}', base) or _git(work, 'rev-parse', 'HEAD').decode().strip() != base:
        raise ValueError('task HEAD differs from the controller base')
    others = ('ls-files', '--others', '--exclude-standard', '-z')
    untracked = _git(work, *others)
    changes = _git(work, 'diff', '--no-renames', '--name-only', '-z', 'HEAD', '--') + untracked
    names = [os.fsdecode(n) for n in changes.split(b'\0') if n]
    if not names:
        raise ValueError('expected a nonempty update patch')
    for name in names:
        path = work/name
        if path.resolve() != path or not path.is_relative_to(work) or (path.exists() and not path.is_file()):
            raise ValueError('unexpected file in update patch')
    out = Path(tempfile.mkdtemp(prefix='upgrade-proof-', dir=cache.resolve()))
    try:
        _git(out, 'init', '-q', '--template=')
        _git(out, 'fetch', '-q', '--no-tags', '--depth=1', work.as_uri(), 'HEAD')
        if _git(out, 'rev-parse', 'FETCH_HEAD').decode().strip() != base:
            raise ValueError('task base changed during snapshot')
        _git(out, 'read-tree', base)
        # Read only explicit changed paths. Use the disposable index and object
        # database, leaving the source checkout, index and remotes untouched.
        scratch = ('--git-dir='+str(out/'.git'), '--work-tree='+str(work))
        _git(work, *scratch, 'add', '-A', '--pathspec-from-file=-', '--pathspec-file-nul', stdin=changes)
        tree = _git(out, 'write-tree').decode().strip()
        commit = _git(out, '-c', 'user.name=Local validation', '-c', 'user.email=validation@example.invalid',
                      'commit-tree', tree, '-p', base, '-m', 'Disposable upgrade proof').decode().strip()
        _git(out, 'update-ref', '--no-deref', 'HEAD', commit)
        _git(out, 'checkout-index', '--all')
        _git(work, *scratch, 'diff', '--exit-code', 'HEAD', '--')
        if (_git(out, 'status', '--porcelain') or _git(work, *others) != untracked or
                _git(work, 'rev-parse', 'HEAD').decode().strip() != base):
            raise ValueError('snapshot is not clean or patch changed during staging')
        return {'directory': str(out), 'base': base, 'tree': tree, 'sha': commit}
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise


if __name__ == '__main__':
    import sys
    print(json.dumps(snapshot(Path.cwd(), os.environ['OSS_TASK_CACHE'], sys.argv[1])))
