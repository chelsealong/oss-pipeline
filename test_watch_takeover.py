"""Offline discovery, subscription fallback, and delivery of private ADK drafts."""
import contextlib
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import adk_followup as adk
import codex_worker as worker
import intent
import pr_followup
import runtime as rt
import scan
import screening


def comment(ident, body, day=18, author='maintainer', role='MEMBER'):
    timestamp = f'2026-12-{day}T03:04:05Z'
    return {'id': ident, 'author': {'login': author}, 'authorAssociation': role,
            'body': body, 'createdAt': timestamp, 'updatedAt': timestamp}


def rest(c):
    return {'node_id': c['id'], 'user': c['author'], 'author_association': c['authorAssociation'],
            'body': c['body'], 'updated_at': c['updatedAt'], 'created_at': c['createdAt']}


class WatchTakeoverTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        mock = stack.enter_context
        cfg = {'backend': 'codex-cloud', 'enabled': True, 'codex_screening_fallback': True,
               'codex_sessions_per_5h': 60, 'codex_screening_per_5h': 15,
               'codex_screening_per_day': 45, 'codex_review_reservations': True,
               'maintain_existing_prs': True, 'max_pending_per_repo': 3}
        mock(patch.object(rt, 'config', return_value=cfg))
        mock(patch.object(rt, 'ROOT', root))
        mock(patch.object(rt, 'DATA', root / 'runtime'))
        mock(patch.object(rt, 'checkpoint'))
        mock(patch.object(intent, 'CACHE', root / 'intent.json'))
        mock(patch.object(intent, 'LOG', root / 'intent.log'))
        mock(patch.object(intent, '_ask_remote', side_effect=rt.JudgeDeferred(
            'judge free quota exhausted; use subscription screening')))
        for name in ('subprocess.run', 'urllib.request.urlopen', 'pr_followup.publish',
                     'codex_worker.agent', 'codex_worker.run'):
            guard = mock(patch(name, side_effect=AssertionError(f'Unexpected call to {name}')))
            self.addCleanup(guard.assert_not_called)
        spec = importlib.util.spec_from_file_location('watch_takeover', Path(__file__).with_name('watch-prs.py'))
        self.watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.watch)
        mock(patch.object(self.watch, 'log'))
        mock(patch.object(self.watch, 'DRY_RUN', False))
        mock(patch.object(self.watch, 'RESEED', False))
        self.prs = mock(patch.object(self.watch, 'open_prs', return_value=[]))
        self.original_search = self.watch.claimed_issues
        self.issues = mock(patch.object(self.watch, 'claimed_issues', return_value=[]))
        self.gh = mock(patch.object(scan, 'gh', return_value='[]'))
        self.users = [{'login': 'chelsealong'}]
        self.messages = [comment('ask', 'May I work on this?', 17, 'chelsealong', 'CONTRIBUTOR')]
        self.issue = {'_repo': adk.REPO, '_is_issue': True, 'number': 8618, 'title': 'Model resolution',
                      'assignees': {'nodes': self.users}, 'labels': {'nodes': []},
                      'comments': {'nodes': self.messages}}
        mock(patch.object(worker, 'api', return_value={'state': 'open', 'number': 8618,
                   'title': self.issue['title'], 'assignees': self.users}))
        mock(patch.object(pr_followup, 'comments', side_effect=lambda *a: list(map(rest, self.messages))))
        self.classify = mock(patch.object(screening, 'discussion', return_value={
            'needs': 'REPLY', 'draft': 'Thank you for checking.'}))
        rt.setmeta('health', {'ok': True, 'at': time.time()})
        rt.setmeta('worker_heartbeat', time.time())
        with rt.db() as db:
            db.execute("INSERT INTO tasks(identity,kind,repo,number,status,created,updated,attempts)"
                       " VALUES ('fix:adk:8618:','fix','adk',8618,'done',?,?,1)", (time.time(), time.time()))

    def responses(self):
        with rt.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM tasks WHERE kind='respond' ORDER BY id")]

    def test_clawsweeper_receipt_is_not_a_second_review(self):
        pr={'_repo':'openclaw/openclaw'}
        receipt='<!-- clawsweeper-command-ack:123 -->\n<!-- clawsweeper-command-status:1:re_review:command-123 -->'
        item={'kind':'comment','author':'clawsweeper','body':receipt}
        with patch.object(intent,'feedback_needs',return_value=('CODE','review')) as judge:
            self.assertFalse(self.watch.actionable(item,pr)[0])
            done = (receipt + '\n🦞👀\n<!-- clawsweeper-command-progress:start -->\nRe-review progress:'
                    '\n- State: Complete\n- Detail: Handoff completed.'
                    '\n- Run: https://github.com/openclaw/clawsweeper/actions/runs/123'
                    '\n- Updated: 2026-12-29T15:58:20.744Z\n<!-- clawsweeper-command-progress:end -->')
            self.assertFalse(self.watch.actionable(dict(item,body=done),pr)[0])
            judge.assert_not_called()
            for body in (receipt+'\nState: Failed', 'Fix the account selector', receipt+' @chelsealong',
                         done.replace('Complete','Cancelled'), done+'\nFix the tests.',
                         done.replace('Handoff completed.', 'Please update the patch.')):
                self.assertTrue(self.watch.actionable(dict(item,body=body),pr)[0])

    def test_recent_mention_without_prior_comment_routes_only_to_private_review(self):
        self.users[:] = [{'login':'other'}]
        self.messages[:] = [comment('ask', '@chelsealong can you test the existing PR?')]
        self.messages[0]['createdAt'] = self.messages[0]['updatedAt'] = time.strftime(
            '%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        item = dict(self.issue, repository={'nameWithOwner':adk.REPO})
        def search(args):
            nodes = [item] if 'mentions:chelsealong repo:google/adk-python updated:>=' in args[-1] else []
            return json.dumps({'data':{'search':{'nodes':nodes}}})
        with patch.object(self.watch, 'upstreams', return_value=[adk.REPO]), patch.object(scan,'gh', side_effect=search):
            issues = self.original_search()
        self.assertEqual(len(issues), 1)
        self.issues.return_value = issues
        self.watch.one_pass({})
        self.watch.one_pass({})
        task, = self.responses()
        note = json.loads(task['note'])
        self.assertTrue(note['is_issue'])
        self.assertEqual(note['adk_discussion'], 1)
        adk.review(task, note)
        self.classify.assert_called_once()

    def test_invitation_on_another_authors_pr_cannot_be_claimed_or_published(self):
        self.messages[:] = [comment('invite', '@chelsealong please verify this PR')]
        self.messages[0]['createdAt'] = self.messages[0]['updatedAt'] = time.strftime(
            '%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        item = dict(self.issue, repository={'nameWithOwner':adk.REPO}, author={'login':'reporter'})
        def search(args):
            nodes = [item] if 'is:pr is:open mentions:chelsealong' in args[-1] and 'on PullRequest{' in args[-1] else []
            return json.dumps({'data':{'search':{'nodes':nodes}}})
        with patch.object(self.watch, 'upstreams', return_value=[adk.REPO]), patch.object(scan,'gh', side_effect=search):
            self.issues.return_value = self.original_search()
        with patch.object(adk,'route',side_effect=AssertionError('Unexpected assignment')):
            self.watch.one_pass({})
        task, = self.responses()
        note = json.loads(task['note'])
        self.assertTrue(note['external_pr'])
        self.assertTrue(note['is_issue'])
        self.assertEqual(adk.review(task,note)[0], 'skipped')
        with patch.object(worker,'api',return_value={'number':8618,'state':'open','pull_request':{},
                          'title':'Their PR','user':{'login':'reporter'}}), patch('builtins.print'):
            self.assertEqual(adk.review(task,note)[0],'blocked')
        self.classify.assert_called_once()
        self.assertTrue(self.classify.call_args.args[1]['external_pr'])
        self.assertIn('/pull/8618',rt.getmeta(f"followup:discussion:{task['id']}")['url'])

    def test_untagged_reporter_request_after_our_offer_is_draft_only(self):
        self.users.clear()
        self.issue['author'] = {'login':'reporter'}
        def request(author,body):
            c=comment(author,body,author=author,role='NONE')
            c['createdAt']=c['updatedAt']=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())
            return c
        self.messages.extend([request('other','Could you check?'), request('reporter','Could you test @another?')])
        adk.observe(self.issue,{})
        self.assertFalse(self.responses())
        self.messages.append(request('reporter',"I'll implement this myself. Can you reproduce it on MySQL?"))
        adk.observe(self.issue,{})
        task,=self.responses()
        with patch.object(worker,'api',return_value={'number':8618,'state':'open',
                          'title':'Retries','user':{'login':'reporter'}}),patch('builtins.print'):
            adk.review(task,json.loads(task['note']))
        self.assertEqual(self.classify.call_args.args[1]['messages'],[self.messages[-1]['body']])

    def test_linked_issue_review_goes_to_existing_pr_once_even_if_assigned_elsewhere(self):
        self.users[:] = [{'login':'maintainer'}]
        self.messages.append(comment('request','@chelsealong could you fix the JSON case in #8815?'))
        self.issues.return_value = [self.issue]
        self.prs.return_value = [{'number':8815, '_repo':adk.REPO, 'body':'Closes: #8618',
            'createdAt':'2026-12-17T04:00:00Z', 'commits':{'nodes':[{'commit':{'oid':'abc'}}]}}]
        self.gh.return_value = json.dumps([list(map(rest,self.messages))])
        seen = {}
        with patch.object(self.watch,'feedback_items',return_value=[]):
            self.watch.one_pass(seen)
            self.watch.one_pass(seen)
        task, = self.responses()
        self.assertEqual(task['number'],8815)
        note=json.loads(task['note'])
        self.assertEqual(note['linked_feedback_issue'],8618)
        self.assertFalse(note['is_issue'])
        pr={'number':8815,'body':'Closes: #8618','head':{'sha':'abc'}}
        self.assertEqual(adk.refresh_linked(task,pr), [rest(self.messages[-1])])
        adk.validate_linked(task,pr)
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='done' WHERE id=?", (task['id'],))
        self.prs.return_value[0]['commits']['nodes'][0]['commit']['oid']='def'
        with patch.object(self.watch,'feedback_items',return_value=[]):
            self.watch.one_pass({})
        self.assertEqual(len(self.responses()),1)
        self.assertFalse(adk.refresh_linked(task,dict(pr,body='Fixes #8')))
        newer = dict(pr,head={'sha':'def'})
        self.assertFalse(adk.refresh_linked(task,newer))
        rebound, pending = adk.bind_linked(task,newer)
        self.assertEqual(pending,[rest(self.messages[-1])])
        adk.validate_linked(rebound,newer)
        with self.assertRaises(rt.Paused):
            adk.validate_linked(rebound,pr)
        self.assertEqual(json.loads(task['note'])['head'],'abc')
        self.messages[-1]['updatedAt']='2026-12-19T01:00:00Z'
        self.gh.return_value = json.dumps([list(map(rest,self.messages))])
        self.assertFalse(adk.refresh_linked(task,pr))
        with self.assertRaises(rt.Paused):
            adk.validate_linked(task,pr)

    def test_removed_issue_request_cannot_block_another_screening_after_a_push(self):
        a,b = [comment(c, '@chelsealong can you test #8815?',18,c,'NONE') for c in ('a','b')]
        events = [adk.event(a), adk.event(b)]
        note = dict(linked_feedback_issue=8618,linked_feedback_events=events,head='old',
                    screening_events=events,events=events)
        task = dict(identity='keep',repo=adk.REPO,number=8815,note=json.dumps(note))
        self.gh.return_value = json.dumps([[rest(b)]])
        newer = dict(number=8815,body='Closes: #8618',head={'sha':'new'})
        bound, requests = adk.bind_linked(task,newer)
        self.assertEqual(requests,[rest(b)])
        self.assertEqual(bound['identity'],task['identity'])
        for field in ('linked_feedback_events','events','screening_events'):
            self.assertEqual(json.loads(bound['note'])[field],[adk.event(b)])
        adk.validate_linked(bound,newer)
        self.assertEqual(json.loads(task['note']),note)

    def test_linked_message_must_be_current_direct_and_for_the_correct_pr(self):
        pr={'number':8815,'body':'Fixes #8618','createdAt':'2026-12-17T04:00:00Z'}
        self.messages.extend([comment('a','@somebody can you update?',18),
                              comment('b','@chelsealong update #7766?',18,'someone','NONE'),
                              comment('c','@chelsealong update?',16),
                              comment('p','@chelsealong can you review PR #7766?',18)])
        self.assertFalse(adk.linked_feedback(self.issue,pr))
        self.messages.append(comment('d','@chelsealong fix #8815',19))
        self.assertEqual(len(adk.linked_feedback(self.issue,pr)),1)
        self.messages.append(comment('e','Done',20,'chelsealong','CONTRIBUTOR'))
        self.assertFalse(adk.linked_feedback(self.issue,pr))

    def test_linked_claim_wait_cannot_starve_pr_checks(self):
        self.prs.return_value = [{'number': 8815, '_repo': adk.REPO,
                                   'createdAt': '2026-12-10T00:00:00Z', 'body': 'Closes #8618'}]
        self.gh.return_value = json.dumps([[rest(comment('a', 'I can reproduce this issue now.'))]])
        check = {'kind': 'check', 'id': 'check:abc:pytest', 'author': 'ci', 'ours': True, 'body': 'failed'}
        with patch.object(self.watch, 'feedback_items', return_value=[check]):
            self.watch.one_pass({})
        tasks = self.responses()
        self.assertEqual(len(tasks), 1)
        note = json.loads(tasks[0]['note'])
        self.assertTrue(note['claim_screening'])
        self.assertEqual(note['claim_issue'], 8618)
        self.assertEqual(note['events'], [check['id']])

    def test_worker_rechecks_claim_on_later_page_before_checkout(self):
        self.gh.return_value = json.dumps([[rest(comment('a', 'No update.'))],
                                           [rest(comment('b', 'I will take this issue.'))]])
        task = {'repo':adk.REPO, 'id':100, 'number':8815, 'kind':'respond',
                'note':json.dumps({'claim_screening':True})}
        pr = {'created_at':'2026-12-10T00:00:00Z', 'body':'Closes #8618'}
        with patch.object(worker, 'response_context', return_value=pr), \
             patch.object(worker, 'finish') as finish, \
             patch.object(screening, 'ask', return_value={'claim':True,'why':'taking issue'}) as model:
            worker.process_one(task)
        self.assertEqual(finish.call_args.args[1], 'blocked')
        self.assertTrue(model.called)
        self.assertIn('--slurp', self.gh.call_args.args[0])
        self.assertNotIn('--jq', self.gh.call_args.args[0])
        self.assertEqual(rt.getmeta('followup:task:100')['issue'],8618)

    def test_worker_claim_refresh_never_treats_missing_pages_as_clear(self):
        task = {'note':json.dumps({'claim_screening':True})}
        pr = {'created_at':'2026-12-10T00:00:00Z', 'body':'Closes #8618'}
        self.gh.return_value = '[]\n[]'
        with self.assertRaises(rt.JudgeDeferred):
            pr_followup.deferred_claim(task,'adk',adk.REPO,pr)
        self.gh.return_value = json.dumps([[rest(comment('a', 'I will take #9999.'))]])
        self.assertFalse(pr_followup.deferred_claim(task,'adk',adk.REPO,pr))

    def test_deferred_claim_requires_original_issue_and_known_comment_authors(self):
        task = {'id':5, 'number':8815, 'note':json.dumps({'claim_screening':True, 'claim_issue':8618})}
        pr = {'created_at':'2026-12-10T00:00:00Z', 'body':'Closes #8618'}
        for body in (None, '', 'Closes #8699'):
            with self.assertRaises(rt.JudgeDeferred):
                pr_followup.deferred_claim(task, 'adk', adk.REPO, dict(pr, body=body))
        unknown = dict(rest(comment('x','I will take this.')), user={})
        omitted = {k:v for k,v in unknown.items() if k != 'user'}
        for raw in ('[]', json.dumps([[unknown]]), json.dumps([[omitted]]),
                    json.dumps([[dict(unknown, user='unavailable')]])):
            self.gh.return_value = raw
            with self.assertRaises(rt.JudgeDeferred):
                pr_followup.deferred_claim(task,'adk',adk.REPO,pr)
        self.gh.return_value = '[[]]'
        self.assertFalse(pr_followup.deferred_claim(task,'adk',adk.REPO,pr))

    def test_edited_message_does_not_suppress_another_pending_request(self):
        self.messages.extend([comment('a', '@chelsealong what about A?'),
                              comment('b', '@chelsealong what about B?')])
        adk.observe(self.issue, {})
        task, = self.responses()
        self.messages.pop()
        with patch('builtins.print'):
            adk.review(task, json.loads(task['note']))
        self.assertEqual(self.classify.call_args.args[1]['messages'], ['@chelsealong what about A?'])

    def test_untagged_maintainer_question_survives_discovery_and_worker_refresh(self):
        self.messages.append(comment('q', 'Could you update the patch as requested?'))
        self.issues.return_value = [self.issue]
        self.watch.one_pass({})
        tasks = self.responses()
        self.assertEqual(len(tasks), 1)
        with patch('builtins.print'):
            adk.review(tasks[0], json.loads(tasks[0]['note']))
        self.classify.assert_called_once()

    def test_pending_draft_alert_survives_assignment_refresh(self):
        self.messages.append(comment('q', '@chelsealong are you still working on this?'))
        seen = {}
        adk.observe(self.issue, seen)
        task, = self.responses()
        with patch('builtins.print'):
            adk.review(task, json.loads(task['note']))
            self.issue['labels']['nodes'].append({'name': 'stale'})
            adk.observe(self.issue, seen)
        with patch('builtins.print') as emit:
            adk.report()
            adk.report()
        alerts = [c for c in emit.call_args_list if 'draft' in c.args[0] and '8618' in c.args[0]]
        self.assertEqual(len(alerts), 1)

    def test_new_mention_does_not_requeue_previously_admitted_event(self):
        self.messages.append(comment('first', '@chelsealong what did the tests show?'))
        seen = {}
        adk.observe(self.issue, seen)
        adk.observe(self.issue, seen)
        self.assertEqual(len(self.responses()), 1)
        self.messages.append(comment('second', '@chelsealong can you check Python 3.14?', 19))
        adk.observe(self.issue, seen)
        events = [event for task in self.responses() for event in json.loads(task['note'])['events']]
        self.assertCountEqual(events, ['first@2026-12-18T03:04:05Z', 'second@2026-12-19T03:04:05Z'])


if __name__ == '__main__':
    unittest.main()
