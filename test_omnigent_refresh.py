"""Offline CI expiration and branch protection regressions."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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


class ExpirationTests(unittest.TestCase):
    def setUp(self):
        self.commit = {'oid': 'a'*40, 'statusCheckRollup': {'state': 'FAILURE', 'contexts': {'nodes': [
            {'name': renewal.APPROVAL, 'conclusion': 'FAILURE'},
            {'context': renewal.READY, 'state': 'FAILURE', 'description': renewal.STALE}]}}}
        self.pr = {'_repo': REPO, 'isDraft': False, 'labels': {'nodes': [{'name':'waiting-for-review'}]},
                   'reviews': {'nodes': []}, 'commits': {'totalCount':1, 'nodes':[{'commit':self.commit}]}}
        self.nodes = self.commit['statusCheckRollup']['contexts']['nodes']
        p = patch.object(rt, 'local', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def events(self):
        return [i['id'] for i in watch.feedback_items(self.pr) if i['kind'] == 'check']

    def test_only_exact_expiry_and_first_review(self):
        self.assertEqual(self.events(), [renewal.EVENT])
        self.pr['commits']['totalCount'] = 2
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


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root/'work'
        self.work.mkdir()
        def mock(module, name, **kw):
            handle = patch.object(module, name, **kw)
            self.addCleanup(handle.stop)
            return handle.start()
        mock(rt,'task_state',return_value={})
        mock(rt,'getmeta',return_value=None)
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
        git('config','user.email','test@example.org')
        git('config','user.name','Test')
        git('remote','add','origin', URL)
        self.commit('base')
        git('branch',BRANCH)
        self.base=self.commit('upstream')
        git('update-ref','refs/remotes/upstream/main',self.base)
        git('checkout',BRANCH)
        self.old=self.commit('fix')
        self.pr = {'state':'open','number':18666,'created_at':'2026-12-19','draft':False,'mergeable':True,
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

    def commit(self,name):
        (self.work/name).write_text(name)
        self.git('add',name)
        self.git('commit','-m',name)
        return self.git('rev-parse','HEAD')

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
