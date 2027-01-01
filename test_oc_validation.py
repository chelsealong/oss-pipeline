"""No remote access, model calls, builds, or execution of upstream scripts."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import oc_validation as oc


class OpenClawPreflightTest(unittest.TestCase):
    issue = {'title': '[Bug]: Android: a new chat shows tool activity from the chat you just left',
             'body': 'In the Android app, start a new chat. A "Tool activity" row shows old calls.'}

    def test_missing_device_visual_proof(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'HOME': root}, clear=True):
            self.assertTrue(oc.visual_hold(self.issue).startswith('VALIDATION_ENVIRONMENT:'))
            for title in ('Android: chat crashes after login', 'Android: server shows old chat',
                          'Android: CLI displays a spinner', 'Android: API displays wrong values',
                          'Android: chat memory leak', 'Web: screen shows old data'):
                self.assertEqual(oc.visual_hold(dict(self.issue, title=title)), '')
            for body in (None, 'Android app has a connection problem', 'The button is clipped'):
                self.assertEqual(oc.visual_hold(dict(self.issue, body=body)), '')
            os.environ['ANDROID_SERIAL'] = 'test-target'
            self.assertEqual(oc.visual_hold(self.issue), '')

    def test_sdk_without_avd_and_configured_emulator(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'HOME': root}, clear=True):
            os.environ['ANDROID_HOME'] = root
            (Path(root)/'emulator').mkdir()
            (Path(root)/'emulator'/'emulator').touch()
            self.assertTrue(oc.visual_hold(self.issue))
            os.environ['ANDROID_AVD_HOME'] = root
            (Path(root)/'Pixel.ini').touch()
            self.assertEqual(oc.visual_hold(self.issue), '')
            os.environ.pop('ANDROID_AVD_HOME')
            avd = Path(root)/'.android/avd/Pixel.avd'
            avd.mkdir(parents=True)
            (avd/'config.ini').touch()
            self.assertEqual(oc.visual_hold(self.issue), '')

    def test_generation_prompt_scope(self):
        base = 'a' * 40
        self.assertEqual(oc.prompt('', 'adk', 'fix', base), '')
        self.assertEqual(oc.prompt('', 'openclaw', 'respond', base), '')
        text = oc.prompt('', 'openclaw', 'fix', base)
        for part in ('oc_validation.py', base, 'VALIDATION_ENVIRONMENT:', 'Never commit', 'raw'):
            self.assertIn(part, text)


class OpenClawSnapshotTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.work, self.cache = root/'work', root/'tool-cache'
        self.cache.mkdir()
        upstream = root/'fixture'
        upstream.mkdir()
        oc._git(upstream, 'init', '-q', '--template=')
        (upstream/'tracked').write_text('old\n')
        (upstream/'removed').write_text('delete me\n')
        (upstream/'.gitignore').write_text('node_modules/\n.env\n')
        oc._git(upstream, 'add', '.')
        oc._git(upstream, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                'commit', '-qm', 'fixture')
        oc._git(root, 'clone', '-q', '--depth=1', '--template=', upstream.as_uri(), 'work')
        self.base = oc._git(self.work, 'rev-parse', 'HEAD').decode().strip()

    def test_snapshot_preserves_exact_edits_and_original_index(self):
        work = self.work
        (work/'tracked').write_text('staged\n')
        oc._git(work, 'add', 'tracked')
        (work/'tracked').write_text('tested\n')
        (work/'removed').unlink()
        (work/'-new file').write_text('added\n')
        (work/'node_modules').mkdir()
        (work/'node_modules'/'local').write_text('cache')
        (work/'.env').write_text('ignored')
        index = (work/'.git/index').read_bytes()
        status = oc._git(work, 'status', '--porcelain')
        remote = oc._git(work, 'remote', '-v')
        result = oc.snapshot(work, self.cache, self.base)
        proof = Path(result['directory'])
        self.assertEqual(proof.parent, self.cache)
        self.assertEqual(oc._git(proof, 'rev-parse', 'HEAD').decode().strip(), result['sha'])
        self.assertEqual(oc._git(proof, 'rev-parse', 'HEAD^').decode().strip(), self.base)
        self.assertEqual(oc._git(proof, 'rev-parse', 'HEAD^{tree}').decode().strip(), result['tree'])
        self.assertEqual(oc._git(proof, 'status', '--porcelain=v1', '--untracked-files=no'), b'')
        self.assertEqual(oc._git(proof, 'remote'), b'')
        self.assertEqual((proof/'tracked').read_text(), 'tested\n')
        self.assertEqual((proof/'-new file').read_text(), 'added\n')
        for path in ('removed', '.env', 'node_modules'):
            self.assertFalse((proof/path).exists())
        self.assertEqual(oc._git(work, 'rev-parse', 'HEAD').decode().strip(), self.base)
        self.assertEqual((work/'.git/index').read_bytes(), index)
        self.assertEqual(oc._git(work, 'status', '--porcelain'), status)
        self.assertEqual(oc._git(work, 'remote', '-v'), remote)
        (work/'tracked').write_text('different\n')
        second = oc.snapshot(work, self.cache, self.base)
        self.assertNotEqual(second['tree'], result['tree'])
        self.assertEqual((proof/'tracked').read_text(), 'tested\n')

    def test_reject_invalid_or_empty_patch(self):
        for base in (self.base, 'f' * 40, '--help'):
            with self.assertRaises(ValueError):
                oc.snapshot(self.work, self.cache, base)
        (self.work/'unsafe').symlink_to(self.work.parent)
        with self.assertRaises(ValueError):
            oc.snapshot(self.work, self.cache, self.base)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_reject_redirected_cache(self):
        (self.work/'tracked').write_text('modified\n')
        self.cache.rmdir()
        self.cache.symlink_to(self.work)
        with self.assertRaises(ValueError):
            oc.snapshot(self.work, self.cache, self.base)

    def test_sandbox_denial_does_not_leave_partial_checkout(self):
        (self.work/'tracked').write_text('modified\n')
        original = oc._git

        def deny(directory, *args, **kwargs):
            if 'commit-tree' in args:
                raise PermissionError('sandbox denied')
            return original(directory, *args, **kwargs)

        with patch.object(oc, '_git', side_effect=deny), self.assertRaises(PermissionError):
            oc.snapshot(self.work, self.cache, self.base)
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual((self.work/'tracked').read_text(), 'modified\n')


if __name__ == '__main__':
    unittest.main()
