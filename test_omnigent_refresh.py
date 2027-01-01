"""Offline CI expiration and branch protection regressions."""
import importlib.util
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import codex_worker as worker
import omnigent_refresh as renewal
import pr_followup
import runtime as rt

spec = importlib.util.spec_from_file_location('omni_watch', Path(__file__).with_name('watch-prs.py'))
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
REPO = renewal.OMNIGENT
BRANCH = 'fix/codex-omnigent-18555'
FORK = 'chelsealong/omnigent'
URL = 'https://github.com/' + FORK + '.git'
CREATED = '2026-12-21T10:00:00Z'
MONDAY = '2026-12-28T10:00:00Z'


def at(stamp):
    return datetime.fromisoformat(stamp).timestamp()


class ExpirationTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(renewal, 'time'))
        self.clock.time.return_value = at(MONDAY)
        self.marker = self.enterContext(patch.object(rt, 'getmeta', return_value=None))
        self.commit = {'oid': 'a'*40, 'committedDate':CREATED, 'statusCheckRollup': {'state': 'FAILURE', 'contexts': {'nodes': [
            {'name': renewal.APPROVAL, 'conclusion': 'FAILURE'},
            {'context': renewal.READY, 'state': 'FAILURE', 'description': renewal.STALE}]}}}
        self.pr = {'_repo': REPO, 'number':18666, 'createdAt':CREATED, 'isDraft': False, 'labels': {'nodes': [{'name':'waiting-for-review'}]},
                   'reviews': {'nodes': []}, 'commits': {'totalCount':1, 'nodes':[{'commit':self.commit}]}}
        self.nodes = self.commit['statusCheckRollup']['contexts']['nodes']
        p = patch.object(rt, 'local', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def events(self):
        return [i['id'] for i in watch.feedback_items(self.pr) if i['kind'] == 'check']

    def test_only_exact_expiry_and_first_review(self):
        self.assertEqual(self.events(), [renewal.EVENT])
        self.pr['commits']['totalCount'] = renewal.MAX_COMMITS + 1
        self.assertEqual(self.events(), [])
        self.pr['commits']['totalCount'] = 1
        self.pr['reviews']['nodes'] = [{'id':'r','state':'APPROVED'}]
        self.assertEqual(self.events(), [])
        self.pr['reviews']['nodes'] = []
        self.nodes[1]['description'] = 'required checks failed'
        self.assertEqual(self.events(), [])
        self.nodes.pop()
        self.assertEqual(self.events(), [])

    def test_real_breakage_and_other_repos(self):
        self.nodes.append({'name':'pytest', 'conclusion':'FAILURE'})
        with patch.object(watch, 'broken_for_everyone', return_value=set()):
            self.assertEqual(self.events(), ['check:aaaaaaaaaaaa:pytest'])
            self.pr['_repo'] = 'org/elsewhere'
            self.assertEqual(len(self.events()), 3)

    def test_paginated_checks(self):
        self.nodes.extend([{}]*98)
        responses = [json.dumps({'n':renewal.APPROVAL, 'c':'failure'}),
                     json.dumps({'n':renewal.READY, 'c':'failure', 'd':renewal.STALE})]
        with patch.object(watch.scan,'gh',side_effect=responses) as gh:
            self.assertEqual(self.events(), [renewal.EVENT])
            self.assertIn('.description', gh.call_args.args[0][-1])

    def test_weekdays_and_both_clocks(self):
        self.assertEqual(self.events(), [renewal.EVENT])
        self.clock.time.return_value=at('2026-12-25T23:59:59Z')
        self.assertFalse(self.events())  # only four weekdays
        self.clock.time.return_value=at('2027-01-02T23:59:59Z')
        self.assertFalse(self.events())  # weekend even though older
        self.clock.time.return_value=at(MONDAY)
        for row, key in [(self.pr,'createdAt'),(self.commit,'committedDate')]:
            for value in (MONDAY, None, 'not-a-date', '2025-12-01'):
                with patch.dict(row,{key:value}):
                    self.assertFalse(self.events())

    def test_multi_commit_identity_and_publication_guard(self):
        self.pr['commits']['totalCount'] = 2
        first=renewal.event_id(self.pr)
        self.assertEqual(self.events(), [first])
        self.assertTrue(renewal.matches({'head':self.commit['oid'], 'events':[first]}))
        self.commit['oid']='b'*40
        second=renewal.event_id(self.pr)
        self.assertNotEqual(first, second)
        self.assertTrue(renewal.is_event(first))
        for events in ([first], [second, 'comment'], ['other'], []):
            self.assertFalse(renewal.matches({'head':self.commit['oid'],'events':events}))
        self.marker.return_value={'old':'a'*40}
        self.assertFalse(self.events())

    def test_author_work_precedes_renewal(self):
        for label in ['needs-demo','needs-issue','waiting-on-author']:
            with patch.dict(self.pr['labels'], {'nodes':[{'name':'waiting-for-review'},{'name':label}]}):
                self.assertFalse(self.events())


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {'GIT_AUTHOR_DATE':CREATED,'GIT_COMMITTER_DATE':CREATED}))
        self.clock = self.enterContext(patch.object(renewal, 'time'))
        self.clock.time.return_value = at(MONDAY)
        self.prepare = Mock(return_value='offline test commands')
        self.enterContext(patch.dict(sys.modules, {'omnigent_env':Mock(prepare=self.prepare)}))
        self.work = self.root/'work'
        self.work.mkdir()
        def mock(module, name, **kw):
            handle = patch.object(module, name, **kw)
            self.addCleanup(handle.stop)
            return handle.start()
        mock(rt,'task_state',return_value={})
        self.marker = mock(rt,'getmeta',return_value=None)
        self.mark = mock(rt,'setmeta')
        self.checkpoint = mock(rt,'checkpoint')
        mock(rt,'ready',return_value=(True,''))
        self.finish = mock(worker,'finish')
        self.review = mock(worker,'agent',return_value={'verdict':'APPROVE','tests_verified':True,'reason':'ok'})
        self.claim = mock(pr_followup,'competing_claim',return_value=None)
        def git(*args):
            return worker.git(self.work,*args)
        self.git=git
        git('init','-b','main')
        git('config','user.email',worker.EMAIL)
        git('config','user.name','Jialong Li')
        git('remote','add','origin', URL)
        self.commit('base')
        git('branch',BRANCH)
        self.base=self.commit('upstream')
        git('update-ref','refs/remotes/upstream/main',self.base)
        git('checkout',BRANCH)
        self.old=self.commit('fix')
        self.pr = {'state':'open','number':18666,'created_at':CREATED,'draft':False,'mergeable':True,
                   'user':{'login':'chelsealong'},'body':'Closes #18555','commits':1,
                   'requested_reviewers':[{'login':'reviewer'}],'assignees':[{'login':'reviewer'}],
                   'labels':[{'name':'waiting-for-review'}],
                   'head':{'repo':{'full_name':FORK},'ref':BRANCH,'sha':self.old},
                   'base':{'repo':{'full_name':REPO},'ref':'main'}}
        self.task={'id':123,'kind':'respond','repo':REPO,'number':18666,
                   'note':json.dumps({'head':self.old,'events':[renewal.EVENT]})}
        mock(worker,'response_context',return_value=self.pr)
        self.reviews=[]
        self.issue={'state':'open','assignees':[{'login':'reviewer'}]}
        self.runs=[{'name':'DCO','conclusion':'success','app':{'slug':'dco'}},
                   {'name':renewal.APPROVAL,'conclusion':'failure','app':{'slug':'github-actions'}}]
        def api(path):
            return {'commits/main':{'sha':self.base},'issues/18555':self.issue,
                    'pulls/18666':self.pr,'pulls/18666/reviews?per_page=1':self.reviews,
                    f'commits/{self.old}/status?per_page=100':{'total_count':1,'statuses':[
                        {'context':renewal.READY,'state':'failure','description':renewal.STALE}]}
                    }[path.removeprefix('repos/'+REPO+'/')]
        mock(worker,'api',side_effect=api)
        self.pushes=[]
        original=worker.run
        def run(cmd, **kwargs):
            if cmd[:2]==['git','push']:
                self.pushes.append(cmd)
                return ''
            if cmd[:4]==['gh','api','--paginate','--slurp']:
                return json.dumps([{'check_runs':self.runs,'total_count':len(self.runs)}])
            if cmd[0]!='git' or cmd[1] in ('fetch','clone'):
                self.fail('unexpected external call')
            return original(cmd, **kwargs)
        mock(worker,'run',side_effect=run)

    def commit(self,name,content=None):
        (self.work/name).write_text(content or name)
        self.git('add',name)
        self.git('commit','--signoff','-m',name)
        return self.git('rev-parse','HEAD')

    def advance_head(self):
        self.old = self.git('rev-parse','HEAD')
        self.pr['head']['sha'] = self.old
        self.pr['commits'] = int(self.git('rev-list','--count',self.base+'..HEAD'))
        self.task['note'] = json.dumps({'head':self.old,'events':[renewal.EVENT+':'+self.old]})

    def renew(self):
        renewal.renew(self.task,self.work,self.root,self.pr,URL)

    def test_signed_unchanged_fast_forward(self):
        self.renew()
        merged=self.git('rev-parse','HEAD')
        self.assertEqual(self.git('show','-s','--format=%P'), self.old+' '+self.base)
        self.assertEqual(self.git('show','-s','--format=%(trailers:key=Signed-off-by,valueonly)'),
                         f'Jialong Li <{worker.EMAIL}>')
        self.assertEqual(self.pushes,[['git','push','origin',merged+':refs/heads/'+BRANCH]])
        self.mark.assert_called_once()
        self.review.assert_called_once()
        self.finish.assert_called_once_with(self.task,'done',unittest.mock.ANY)

    def test_approval_during_checkpoint(self):
        self.checkpoint.side_effect=lambda: self.reviews.append({'state':'APPROVED'})
        self.renew()
        self.assertFalse(self.pushes)
        self.finish.assert_called_once_with(self.task,'blocked',unittest.mock.ANY)

    def test_multiple_signed_commits_renew_once(self):
        self.commit('regression-test')
        self.advance_head()
        self.renew()
        self.assertEqual(len(self.pushes),1)
        self.assertIn('offline test commands',self.review.call_args.args[0])
        self.marker.return_value = {'old':self.old}
        self.git('reset','--hard',self.old)
        self.renew()
        self.assertEqual(len(self.pushes),1)
        self.review.assert_called_once()

    def test_unsigned_earlier_commit_or_foreign_signatory_fails_closed(self):
        self.git('commit','--amend','-m','unsigned')
        self.commit('later')
        self.advance_head()
        self.renew()
        self.git('reset','--hard',self.old+'~2')
        self.git('config','user.name','Other Contributor')
        self.commit('foreign')
        self.git('config','user.name','Jialong Li')
        self.commit('later')
        self.advance_head()
        self.renew()
        self.review.assert_not_called()
        self.assertFalse(self.pushes)

    def test_historical_signed_renewal_without_marker_is_not_replayed(self):
        self.git('merge','--signoff','--no-ff','main','-m','Merge current upstream main for PR validation')
        self.advance_head()
        self.assertFalse(renewal.signed_history(self.work,self.old,2))
        self.renew()
        self.review.assert_not_called()
        self.assertFalse(self.pushes)

    def test_fresh_commit_or_late_dco_revocation(self):
        self.clock.time.return_value=at(CREATED)
        self.renew()
        self.review.assert_not_called()
        self.clock.time.return_value=at(MONDAY)
        self.checkpoint.side_effect=lambda: self.runs[0].update(conclusion='action_required')
        self.renew()
        self.review.assert_called_once()
        self.assertFalse(self.pushes)

    def test_setup_failure_preserves_original(self):
        self.prepare.side_effect=RuntimeError('missing locked dependencies')
        self.renew()
        self.review.assert_not_called()
        self.assertFalse(self.pushes)
        self.mark.assert_not_called()

    def test_independent_hunk_in_same_file_requires_exact_tree(self):
        start = ''.join(f'row {i}\n' for i in range(30))
        shared = self.commit('shared', start)
        self.base=self.commit('shared', start.replace('row 26','upstream'))
        self.git('update-ref','refs/remotes/upstream/main',self.base)
        self.git('reset','--hard',shared)
        self.commit('shared', start.replace('row 3','our change'))
        self.advance_head()
        self.renew()
        self.assertEqual(len(self.pushes),1)
        self.assertEqual((self.work/'shared').read_text(),
                         start.replace('row 26','upstream').replace('row 3','our change'))
        (self.work/'shared').write_text(start.replace('row 3','other change'))
        self.git('add','shared')
        self.git('commit','--amend','--no-edit')
        self.assertFalse(renewal.unchanged(self.work,self.old,self.base,self.git('rev-parse','HEAD')))

    def test_waiting_on_author_during_checkpoint(self):
        self.checkpoint.side_effect=lambda: self.pr['labels'].append({'name':'waiting-on-author'})
        self.renew()
        self.assertFalse(self.pushes)

    def test_no_spend_on_changed_conditions(self):
        for container, key, value in [(self.pr,'commits',2),(self.pr,'mergeable',None),
                (self.pr,'draft',True),(self.issue,'assignees',[{'login':'other'}]),
                (self.runs[0],'conclusion','failure'),(self.runs[1],'conclusion','success')]:
            with patch.dict(container,{key:value}):
                self.renew()
        self.reviews.append({'state':'COMMENTED'})
        self.renew()
        self.reviews.clear()
        self.claim.return_value='another-owner'
        self.renew()
        self.review.assert_not_called()
        self.assertFalse(self.pushes)

    def test_repairable_renewal_returns_to_normal_review_without_publication(self):
        self.task['attempts']=1
        self.pr.update(updated_at=CREATED,comments=0,review_comments=0)
        self.review.return_value={'verdict':'BLOCK','repairable':True,'tests_verified':False,'reason':'bug'}
        result=renewal.renew(self.task,self.work,self.root,self.pr,URL)
        self.assertIsInstance(result,renewal.Repair)
        self.assertEqual(result.reason,'bug')
        self.assertFalse(self.pushes)
        self.reviews.append({'state':'APPROVED'})
        self.assertFalse(renewal.repair_ready(self.task,self.pr,result))

    def test_failed_review(self):
        self.review.return_value={'verdict':'BLOCK','tests_verified':False,'reason':'test failed'}
        self.renew()
        self.assertFalse(self.pushes)
        self.mark.assert_not_called()

    def test_changed_patch(self):
        def changed(*a,**kw):
            (self.work/'fix').write_text('different')
            return {'verdict':'APPROVE','tests_verified':True}
        self.review.side_effect=changed
        self.renew()
        self.assertFalse(self.pushes)
        self.mark.assert_not_called()
