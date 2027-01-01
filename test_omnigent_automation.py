"""Offline automation gates plus an opt-in real Linux mount and tool probe."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import codex_worker as worker
import omnigent_env as env
import omnigent_followup as follow
import omnigent_refresh as renew
import pr_followup
import runtime as rt
import screenshot_evidence as images
from test_screenshot_evidence import PNG


class Automation(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(rt,'DATA',self.root))
        self.enterContext(patch.object(rt,'config',return_value={
            'backend':'codex-cloud','omnigent_review_followup':True,'public_pr_replies':True}))
        self.clock=self.enterContext(patch('time.time',return_value=datetime.fromisoformat(
            '2027-01-04T17:00:00+00:00').timestamp()))
        self.old='2026-12-20T10:00:00Z'
        self.head='a'*40
        self.commit=dict(oid=self.head,committedDate=self.old,messageHeadline=follow.TITLES[0])
        self.pr=dict(number=20,_repo=renew.OMNIGENT,updatedAt=self.old,isDraft=False,
            reviews=dict(nodes=[]),comments=dict(nodes=[]),labels=dict(nodes=[dict(name='waiting-for-review')]),
            reviewRequests=dict(nodes=[dict(requestedReviewer=dict(login='Alex'))]),
            commits=dict(nodes=[dict(commit=self.commit)],totalCount=2))
        self.failures=[dict(name=renew.READY,description=renew.STALE),dict(name=renew.APPROVAL)]
        self.task=dict(id=23,repo=renew.OMNIGENT,kind='respond',number=20,identity='test-contact',
                       note=json.dumps(dict(events=[follow.EVENT],head=self.head)))

    def test_demo_replaces_existing_block_in_place_without_changing_other_sections(self):
        target=self.root/'tool-cache'/'pr-evidence'
        target.mkdir(parents=True)
        for label in ('before','after'):(target/(label+'.png')).write_bytes(PNG)
        original='## Demo\n\nPreview\n\n## Test Plan\n\nPassed\n'
        for kind,key,repository in [('respond','pr_body',renew.OMNIGENT),('fix','body','omnigent')]:
            t=dict(kind=kind,repo=repository)
            first,_=images.prepare({key:original},t,self.root)
            again,_=images.prepare(first,t,self.root)
            self.assertEqual(first,again)
            self.assertEqual(first[key].count(images.START),1)
            self.assertLess(first[key].index(images.END),first[key].index('## Test Plan'))
            self.assertIn('![Before](https:',first[key])
            self.assertTrue(first[key].endswith('## Test Plan\n\nPassed\n'))
            with self.assertRaisesRegex(RuntimeError,'Demo'):
                images.prepare({key:'no heading'},t,self.root)

    def test_no_unsolicited_or_duplicate_nudge(self):
        self.assertTrue(follow.suggest(self.pr,self.failures))
        self.assertFalse(renew.feedback(self.pr,self.failures))
        for change in [dict(isDraft=True),dict(reviews={'nodes':[{}]}),
                       dict(comments={'nodes':[{'body':'<!-- review-sla-bot -->'}]}),
                       dict(reviewRequests={'nodes':[{},{}]}),dict(_repo='other/repo'),
                       dict(updatedAt='2027-01-01T10:00:00Z'),
                       dict(labels={'nodes':[{'name':'waiting-for-review'},{'name':'review-sla-escalated'}]})]:
            self.assertFalse(follow.suggest(self.pr|change,self.failures))
        self.assertFalse(follow.suggest(self.pr,self.failures+[dict(name='CI result')]))
        self.commit['messageHeadline']='normal code change'
        self.assertFalse(follow.suggest(self.pr,self.failures))
        rt.setmeta('omnigent-renewal:20',dict(head=self.head))
        self.assertTrue(follow.suggest(self.pr,self.failures))
        self.clock.return_value=datetime.fromisoformat('2027-01-03T17:00:00Z').timestamp()
        self.assertFalse(follow.suggest(self.pr,self.failures))

    def test_waiting_pr_not_marked_until_dispatched(self):
        self.assertTrue(follow.reserve_lane(self.pr))
        self.assertTrue(follow.reserve_lane(self.pr))
        follow.reserve_lane(self.pr,record=True)
        self.assertFalse(follow.reserve_lane(self.pr|{'number':31}))
        self.pr['reviewRequests']['nodes'][0]['requestedReviewer']['login']='Ben'
        self.assertTrue(follow.reserve_lane(self.pr))
        follow.reserve_lane(self.pr,record=True)
        self.pr['reviewRequests']['nodes'][0]['requestedReviewer']['login']='Carol'
        self.assertFalse(follow.reserve_lane(self.pr))
        self.clock.return_value+=86401
        self.assertTrue(follow.reserve_lane(self.pr))

    def test_reviewer_window_and_global_limit(self):
        rows=[dict(number=20,reviewer='alex',at=self.clock.return_value)]
        self.assertFalse(follow.allowed(rows,'frank',30))
        self.clock.return_value+=86401
        self.assertFalse(follow.allowed(rows,'alex',30))
        self.assertTrue(follow.allowed(rows,'frank',30))
        self.clock.return_value+=7*86400
        self.assertFalse(follow.allowed(rows,'frank',20))
        self.assertTrue(follow.allowed(rows,'alex',30))

    def test_post_checkpoint_new_review_cancels_contact(self):
        with patch.object(follow,'verify',side_effect=['alex',None]), \
             patch.object(worker,'response_context',return_value={'head':{'sha':self.head}}), \
             patch.object(pr_followup,'comments',return_value=[]),patch.object(rt,'checkpoint'), \
             patch.object(rt,'ready',return_value=(True,'')),patch('subprocess.run') as send:
            with self.assertRaisesRegex(rt.Paused,'review state changed'):
                follow.contact(self.task,self.head)
            send.assert_not_called()
        self.assertFalse(follow.suggest(self.pr,self.failures))

    def test_reviewer_changed_or_reviewed(self):
        pr=dict(number=20,updated_at=self.old,head={'ref':'x'},comments=0,review_comments=0,
                requested_reviewers=[dict(login='alex')],labels=[])
        commit=dict(parents=[{},{}],commit=dict(message=follow.TITLES[0],committer=dict(date=self.old)))
        event={'event':'review_requested','requested_reviewer':{'login':'alex'},'created_at':self.old}
        with patch.object(worker,'response_context',return_value=pr),patch.object(renew,'candidate',return_value=True), \
             patch.object(worker,'api',return_value=commit),patch.object(worker,'run',return_value=json.dumps([[event]])) as api, \
             patch.object(renew,'eligible',return_value=True) as eligible:
            self.assertEqual(follow.verify(self.task,self.head),'alex')
            eligible.return_value=False
            self.assertIsNone(follow.verify(self.task,self.head))
            eligible.return_value=True
            api.return_value=json.dumps([[dict(event,created_at='2027-01-04T12:00:00Z')]])
            self.assertIsNone(follow.verify(self.task,self.head))
            pr['comments']=1
            self.assertIsNone(follow.verify(self.task,self.head))

    def test_install_isolated_and_no_invalid_paths(self):
        w=self.root/'work'
        (w/'.git').mkdir(parents=True)
        for file in ('pyproject.toml','uv.lock'):(w/file).touch()
        with patch('shutil.which',return_value='/bin/tool'),patch('subprocess.run') as run:
            env.install(w,self.root)
            self.assertEqual(run.call_count,2)
            cmd=run.call_args_list[0]
            self.assertIn('--frozen',cmd.args[0])
            self.assertNotIn('GH_TOKEN',cmd.kwargs['env'])
            self.assertNotIn('CODEX_HOME',cmd.kwargs['env'])
            self.assertNotIn('/',cmd.args[0])
            (w/'.venv').symlink_to(self.root)
            with self.assertRaises(RuntimeError):env.install(w,self.root)
            self.assertEqual(run.call_count,2)

    @unittest.skipUnless(os.getenv('OSS_TEST_CREWAI_SANDBOX')=='1','Linux cloud sandbox')
    def test_real_uv_and_isolated_python(self):
        work=self.root/'work';cache=self.root/'tool-cache'
        (work/'.git').mkdir(parents=True);cache.mkdir()
        (work/'.git'/'hidden').touch();(self.root/'hidden').touch()
        cmd=env.command(work,cache,[sys.executable,'-I','-c',
            "import pathlib,subprocess,sys; p=pathlib.Path; assert not p('.git/hidden').exists() and not p('../hidden').exists(); p('work-test').touch();p(sys.argv[1]).touch();subprocess.run(['uv','--version'],check=True)",str(cache/'test')])
        subprocess.run(cmd,env={'PATH':sys.base_prefix+'/bin:/usr/bin:/bin'},check=True,timeout=30)
        self.assertTrue((cache/'test').exists() and (work/'work-test').exists())
