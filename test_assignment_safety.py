"""Offline regressions for assignments that arrive after work has already begun."""
import base64
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adk_followup as followup
import codex_worker as worker
import runtime as rt
import scan
import work_evidence


class AssignmentSafetyTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(contextlib.ExitStack())
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(rt, 'DATA', folder))
        stack.enter_context(patch.object(rt, 'config', return_value={
            'backend': 'codex-local', 'enabled': True, 'adk_coordination_enabled': True}))
        stack.enter_context(patch.object(rt, 'ready', return_value=(True, '')))
        stack.enter_context(patch.object(rt, 'dispatch_headroom', return_value=(True, '')))
        stack.enter_context(patch('candidate_budget.requires_replacement', return_value=False))
        stack.enter_context(patch('intent.is_claim', return_value=(False, '')))
        stack.enter_context(patch.object(scan, 'claimants', return_value=[]))
        stack.enter_context(patch.object(scan, 'linked_prs', return_value=[]))
        stack.enter_context(patch.object(scan, 'gh', side_effect=lambda args: json.dumps([self.comments])))
        stack.enter_context(patch.object(worker, 'api', side_effect=self.read))
        stack.enter_context(patch('subprocess.run', side_effect=AssertionError('Unexpected external call')))
        stack.enter_context(patch('builtins.print'))
        self.users = [{'login': followup.ME}]
        self.comments = []
        self.comment('@chelsealong go ahead.')
        self.manual = []
        self.seen = {}
        # Ordinary discovery created this task before a maintainer assigned it.
        with rt.db() as db:
            db.execute("INSERT INTO tasks(identity,kind,repo,number,status,created,updated,attempts) "
                       "VALUES ('fix:adk:8618:', 'fix', 'adk', 8618, 'running', 1, 2, 1)")

    def comment(self, body, author='maintainer'):
        index = len(self.comments) + 1
        stamp = f'2026-12-12T00:00:{index:02d}Z'
        self.comments.append({'user': {'login': author}, 'body': body, 'id': index,
                              'author_association': 'MEMBER' if author == 'maintainer' else 'CONTRIBUTOR',
                              'node_id': str(index), 'created_at': stamp, 'updated_at': stamp})

    def read(self, path):
        if path.endswith('/issues/8618'):
            return {'number': 8618, 'state': 'open', 'title': 'Registry lookup fails',
                    'body': 'The registry fails to resolve the Gemini API model name. ' * 3,
                    'user': {'login': 'reporter'}, 'labels': [], 'created_at': '2026-12-01T12:00:00Z',
                    'comments': len(self.comments), 'assignees': self.users}
        if path.endswith('/commits/main'):
            return {'sha': 'b' * 40}
        if '/matching-refs/' in path:
            return self.manual
        if '/git/ref/' in path:
            raise RuntimeError('HTTP 404')
        if '/pulls?' in path:
            return []
        self.fail(f'Unexpected endpoint {path}')

    def task(self):
        with rt.db() as db:
            rows = db.execute("SELECT * FROM tasks WHERE kind='fix' AND number=8618").fetchall()
        self.assertEqual(len(rows), 1)
        return dict(rows[0])

    def eligible(self):
        return worker.fix_eligible('adk', scan.REPOS['adk'], 8618, self.task())[0]

    def observe(self):
        nodes = [{'id': c['node_id'], 'author': c['user'], 'body': c['body'],
                  'createdAt': c['created_at'], 'updatedAt': c['updated_at']} for c in self.comments]
        followup.observe({'number': 8618, 'assignees': {'nodes': self.users},
                          'comments': {'nodes': nodes}, 'labels': {'nodes': []}}, self.seen)

    def blocked(self, reason='tox failed on original source'):
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='blocked', result=?", (reason,))
        diff = b'--- a/test.py\n+++ b/test.py\n@@ -1 +1 @@\n-old\n+new\n'
        ident = self.task()['id']
        state = rt.task_state(ident, terminal=True, base='a' * 40, attempt=1,
                              patch_digest=work_evidence.patch_digest(diff, {}),
                              phase='blocked', last_execution_phase='generation')
        evidence = rt.DATA / 'evidence'
        evidence.mkdir()
        (evidence / f'{ident}-1.json').write_text(json.dumps({
            'task': ident, 'execution': state, 'diff': base64.b64encode(diff).decode()}))

    def shared(self):
        self.users.append({'login':'triager'})
        self.comments[0]['body'] = 'Thanks @chelsealong! Feel free to open a PR with tests.'
        self.grant = {'__typename':'AssignedEvent','actor':{'login':'maintainer'},
                      'assignee':{'login':'chelsealong'},'createdAt':'2026-12-12T00:00:10Z'}
        def gh(args):
            if 'graphql' not in args:
                return json.dumps([self.comments])
            return json.dumps({'data':{'repository':{'issue':{
                'assignees':{'nodes':self.users},'locked':False,'state':'OPEN',
                'timelineItems':{'nodes':[self.grant]},
                'comments':{'nodes':[{'body':c['body'],'author':c['user'],
                             'authorAssociation':c['author_association'],'createdAt':c['created_at']}
                            for c in self.comments]}}}}})
        scan.gh.side_effect = gh

    def test_shared_requires_live_grant_and_honors_untagged_veto(self):
        self.shared()
        self.assertTrue(self.eligible())
        self.comment('Please stop work on this issue.')
        self.assertFalse(self.eligible())
        self.comments.pop()
        self.grant['actor']['login']='other'
        self.assertFalse(self.eligible())
        self.grant['actor']['login']='maintainer'
        self.grant['createdAt']='2026-12-15T01:00:00Z'
        self.assertFalse(self.eligible())

    def test_shared_does_not_accept_self_assignment_or_another_contributor(self):
        self.shared()
        self.grant['actor']['login']='chelsealong'
        self.assertFalse(self.eligible())
        self.grant['actor']['login']='maintainer'
        self.comments[0]['author_association']='NONE'
        self.assertFalse(self.eligible())
        self.comments[0]['author_association']='MEMBER'
        self.users.append({'login':'another'})
        self.assertFalse(self.eligible())

    def test_late_assignment_restores_precheck_skip_once(self):
        self.shared()
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='skipped',result='assigned to another contributor'")
        ident = self.task()['id']
        rt.task_state(ident, terminal=True,last_execution_phase='claimed')
        self.observe()
        self.assertEqual(self.task()['status'],'queued')
        self.assertEqual(self.task()['attempts'],1)
        self.assertTrue(rt.task_state(ident)['assignment_rechecked'])
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='skipped'")
        rt.task_state(ident,terminal=True)
        self.observe()
        self.assertEqual(self.task()['status'],'skipped')

    def test_watcher_observes_late_assignment_then_removal(self):
        self.observe()
        self.users = []
        self.observe()
        self.assertFalse(self.eligible())

    def test_worker_observes_late_assignment_then_removal_between_checks(self):
        self.assertTrue(self.eligible())
        self.users = []
        self.assertFalse(self.eligible())

    def test_maintainer_withdraws_permission_despite_unchanged_assignment(self):
        self.comment('@chelsealong Please stop work on this issue, we have taken it over internally.')
        self.assertFalse(self.eligible())

    def test_approval_for_other_login_does_not_override_wait(self):
        self.comment('@chelsealong please wait')
        self.comment('@chelsealong-other go ahead.')
        self.assertFalse(self.eligible())

    def test_status_reply_does_not_retire_retained_baseline_failure(self):
        self.blocked()
        self.comment('I am still working on this issue.', followup.ME)
        self.observe()
        self.observe()
        self.assertEqual(self.task()['status'], 'queued')
        self.assertEqual(self.task()['attempts'], 1)

    def test_known_manual_branch_after_reply_still_holds_automatic_work(self):
        self.blocked()
        self.comment('I am still working on this issue.', followup.ME)
        self.manual = [{'ref': 'refs/heads/fix/8618-manual'}]
        self.observe()
        self.assertEqual(self.task()['status'], 'blocked')

    def test_patch_only_failure_does_not_resume(self):
        self.blocked('tox passed on baseline. My patched test failed, needs debugging.')
        self.observe()
        self.assertEqual(self.task()['status'], 'blocked')

    def test_full_matrix_failures_also_reproduced_on_original_source(self):
        self.blocked('The required tox matrix failed. Each lane failed the same five workflow '
                     'rehydration tests; those failures also reproduce with the original source.')
        self.observe()
        self.assertEqual(self.task()['status'], 'queued')

    def test_confirmed_baseline_failure_resumes_once_after_main_advances(self):
        self.blocked()
        self.observe()
        self.observe()
        self.assertEqual(self.task()['status'], 'queued')
        self.assertEqual(self.task()['attempts'], 1)

    def test_assigned_maintainer_stop_without_tag(self):
        self.comment('Please stop work on this issue, we have taken it over internally.')
        self.assertFalse(self.eligible())

    def test_unrelated_maintainer_stop_for_a_different_contributor(self):
        self.comment('@other-contributor please stop work on this issue.')
        self.assertTrue(self.eligible())

    def test_untagged_approval_for_another_contributor_cannot_lift_explicit_hold(self):
        self.comment('@chelsealong please wait.')
        self.comment('Go ahead.')
        self.assertFalse(self.eligible())

    def test_negative_baseline_failure_assertion(self):
        self.blocked('tox failed on my patch. There is no baseline failure.')
        self.observe()
        self.assertEqual(self.task()['status'], 'blocked')

    def test_quoted_approval_cannot_override_hold(self):
        self.comment('@chelsealong please wait.')
        self.comment('> @chelsealong go ahead.\n\nThis is no longer accurate.')
        self.assertFalse(self.eligible())

    def test_no_baseline_failure_when_only_patch_fails(self):
        self.blocked('tox failed on my change. No failures reproduce on baseline.')
        self.observe()
        self.assertEqual(self.task()['status'], 'blocked')
