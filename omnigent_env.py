"""Omnigent test dependencies. Never run project setup with controller access."""
from pathlib import Path
import shutil
import subprocess
import sys

GUIDE = """
For Python checks use the task's .venv/bin/python -m pytest with the appropriate
focused tests. If absent, prepare in your sandbox with OMNIGENT_SKIP_WEB_UI=true
uv sync --frozen --group test --python 3.12. Never edit or unlock dependencies
to make setup pass. Run tests offline without credentials. Verify test collection
and report exact failures. Setup alone or a skipped test is not passing evidence.
"""


def command(work, cache, args):
    # An empty filesystem with only system tools, the task, and its cache.
    # In particular no runner home, Git credentials, Docker or Codex sockets.
    cmd = ['bwrap', '--unshare-user', '--uid', '0', '--gid', '0', '--unshare-pid',
           '--unshare-ipc', '--die-with-parent', '--new-session', '--proc', '/proc',
           '--dev', '/dev', '--tmpfs', '/tmp']
    for root in ('/usr', '/bin', '/lib', '/lib64', '/etc/ssl', '/etc/hosts',
                 '/etc/resolv.conf', '/etc/nsswitch.conf', '/etc/passwd', '/etc/group',
                 '/etc/ld.so.cache', sys.base_prefix):
        if Path(root).exists() and root not in cmd:
            cmd += ['--ro-bind', str(Path(root).resolve()), root]
    return cmd + ['--bind', str(work), str(work), '--tmpfs', str(work/'.git'),
                  '--bind', str(cache), str(cache), '--chdir', str(work), '--', *args]


def install(work, folder):
    work = Path(work).resolve()
    cache = Path(folder).resolve()/'tool-cache'/'omni-env'
    if (work.parent != Path(folder).resolve() or work.name != 'work'
            or not (work/'.git').is_dir() or (work/'.git').is_symlink()
            or cache.resolve() != cache or (work/'.venv').is_symlink()
            or any((work/n).is_symlink() or not (work/n).is_file() for n in ('pyproject.toml','uv.lock'))):
        raise RuntimeError('Missing locked inputs or unsafe Omnigent task path')
    if not shutil.which('bwrap') or not shutil.which('uv'):
        raise RuntimeError('Omnigent isolated setup requires bwrap and uv')
    cache.mkdir(parents=True, exist_ok=True)
    env = dict(HOME=str(cache), UV_CACHE_DIR=str(cache/'uv'), LANG='C.UTF-8',
               OMNIGENT_SKIP_WEB_UI='true', UV_PYTHON_DOWNLOADS='never',
               PATH=f'{sys.base_prefix}/bin:/usr/bin:/bin')
    steps = [['uv','sync','--frozen','--group','test','--python',sys.executable],
             ['.venv/bin/python','-I','-c','import pytest, sqlalchemy']]
    for step in steps:
        try:
            subprocess.run(command(work, cache, step), env=env, cwd=work,
                           capture_output=True, timeout=600, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(f'Isolated {step[0]} failed ({type(error).__name__})') from error


def prepare(work, folder):
    import codex_worker as worker
    changed = worker.git(work, 'diff', '--name-only', 'HEAD^2', 'HEAD').splitlines()
    if any(name.startswith('web/') for name in changed):
        return ('Bootstrap frontend dependencies only with pnpm install --frozen-lockfile --filter web '
                'inside your sandbox. Then run the focused Vitest suite offline. Verify the PR demo '
                'against the component behavior, do not upload evidence or change any source file.')
    if not any(name.endswith('.py') for name in changed):
        return ''
    install(work, folder)
    if worker.git(work, 'status', '--porcelain'):
        raise RuntimeError('Dependency setup changed the checkout')
    return GUIDE
