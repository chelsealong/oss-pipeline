"""Offline checks for two-confirmation detection, safe interruption and scheduling."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import candidate_budget
import codex_host
import codex_worker as worker
import competing_pr as race
import runtime as rt
import test_codex_host


class CompetitionChecks(unittest.TestCase):
    def test_scope(self):
        t = dict(kind='fix',repo='openclaw',number=7,attempts=1)
        self.assertEqual(race.target(t,'generation'),['openclaw',7])
        self.assertEqual(race.target(dict(t,repo='adk'),'generation'),['adk',7])
        for delta in [dict(kind='respond'),dict(kind='canary'),dict(attempts=2),dict(repo='hermes')]:
            self.assertIsNone(race.target(dict(t,**delta),'generation'))
        for phase in ('review','remediation','rereview','screening','probe'):
            self.assertIsNone(race.target(t,phase))

    def test_positive_closing_evidence_only_and_readonly_credentials(self):
        good = dict(number=11,state='OPEN',author={'login':'other'},repository={'nameWithOwner':'openclaw/openclaw'})
        prs = [good,dict(good,number=12,state='MERGED'),dict(good,number=13,state='CLOSED'),
               dict(good,number=14,author={'login':'ChelseaLong'}),dict(good,number=15,author=None),
               dict(good,number=16,repository={'nameWithOwner':'other/openclaw'})]
        payload = {'data':{'repository':{'issue':{'number':7,'closedByPullRequestsReferences':{'nodes':prs}}}}}
        def api(command,**kw):
            self.assertIn('closedByPullRequestsReferences',command[6])
            self.assertNotIn('timelineItems',command[6])
            self.assertEqual(kw['env']['GH_TOKEN'],'read-only')
            self.assertNotIn('OSS_ARTIFACT_KEY',kw['env'])
            self.assertTrue(Path(kw['env']['GH_CONFIG_DIR']).is_dir())
            return subprocess.CompletedProcess(command,0,stdout=json.dumps(payload))
        with patch.dict(os.environ,{'GH_TOKEN':'write','OSS_READONLY_GH_TOKEN':'read-only',
                                    'OSS_ARTIFACT_KEY':'secret'}),patch.object(race.subprocess,'run',side_effect=api):
            self.assertEqual(race.lookup('openclaw',7),{11,12})
            self.assertFalse(race.lookup('openclaw',8))
            payload['errors']=[{'type':'partial'}]
            self.assertFalse(race.lookup('openclaw',7))
            os.environ.pop('OSS_READONLY_GH_TOKEN')
            self.assertFalse(race.lookup('openclaw',7))

    def test_monitor_and_normal_worker_share_real_socket(self):
        host=test_codex_host.HostTests()
        host.setUp()
        self.addCleanup(host.tearDown)
        first=host.request(1,prompt='hang') | {'competition':['openclaw',7]}
        second=host.request(2)
        checks=iter([{5},set(),{5},{6},subprocess.TimeoutExpired('gh',10),{7},{7}])
        def lookup(*args):
            found=next(checks,set())
            if isinstance(found,Exception):raise found
            return found
        path=host.root/'generation.json'
        with patch.object(race,'INTERVAL',.01),patch.object(race,'CONFIRM_AFTER',.01), \
             patch.object(race,'lookup',side_effect=lookup) as query, concurrent.futures.ThreadPoolExecutor(2) as pool:
            stalled=pool.submit(codex_host.execute,first,path)
            ok=pool.submit(codex_host.execute,second,host.root/'other.json')
            with self.assertRaisesRegex(race.Superseded,'PR #7 confirmed twice'):
                stalled.result(timeout=5)
            self.assertEqual(json.loads(ok.result(timeout=5))['cwd'],second['work'])
            self.assertEqual(query.call_count,7)
        self.assertFalse(path.exists())
        self.assertIn('interrupted',path.with_suffix('.events.jsonl').read_text())
        self.assertIsNone(host.host.proc.poll())

    def test_interrupted_task_skips_without_granting_replacement(self):
        import contextlib
        import validation_setup
        t = dict(id=7,kind='fix',repo='openclaw',number=7,attempts=1)
        with patch.object(worker,'process_one',side_effect=race.Superseded('Competing PR #9')), \
             patch.object(validation_setup,'session',return_value=contextlib.nullcontext()), \
             patch.object(worker,'finish') as finish:
            worker.process(t)
            finish.assert_called_once_with(t,'skipped','Competing PR #9')
        self.assertIsNone(candidate_budget.evidence_proof(dict(t,status='skipped'),
            dict(dispatch_paid_date='2027-01-01',last_execution_phase='generation',base='a'),
            dict(task=7,execution={'terminal':True,'base':'a','attempt':1},head='a',diff='',files={})))


class AdaptiveStartTests(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(rt,'DATA',root))
        self.enterContext(patch.object(rt,'config',return_value={'candidate_capacity_precheck':True}))
        self.db=self.enterContext(rt.db())
        self.now=time.time()
        self.a=dict(id=700,repo='openclaw',kind='fix',attempts=0,created=self.now)
        self.b=dict(self.a,id=701,repo='adk')
        self.meta=dict(at=self.now,date=time.strftime('%Y-%m-%d',time.gmtime()),daily=2,open=2)
        self.schedule={}
        for key in ('openclaw','adk'):
            rt._putmeta(self.db,'pr_headroom:'+key,self.meta)

    def pick(self):
        return candidate_budget.prefer_fresh(self.db,[self.a,self.b],self.a,lambda t:t['id'],self.schedule)

    def test_fresh_headroom_and_forced_fair_rotation(self):
        self.assertEqual(self.pick(),self.a)
        rt._putmeta(self.db,'pr_headroom:openclaw',dict(self.meta,open=1))
        self.assertEqual(self.pick(),self.b)
        self.assertEqual(self.pick(),self.a)
        self.a['created']-=901
        self.assertEqual(self.pick(),self.a)

    def test_recent_yield_excludes_rejections_without_generation(self):
        for n in range(4):
            self.db.execute("INSERT INTO tasks(id,kind,repo,status,result,updated) VALUES(?,'fix','openclaw','skipped','',?)",(n,self.now))
        self.assertEqual(self.pick(),self.a)
        for n in range(4):rt._putmeta(self.db,'task:'+str(n),dict(generation_started=self.now-60))
        self.assertEqual(self.pick(),self.b)
        self.schedule.clear()
        rt._putmeta(self.db,'pr_headroom:adk',dict(self.meta,at=self.now-61))
        self.assertEqual(self.pick(),self.a)

    def test_no_bypass_of_started_work_or_reply_priority(self):
        rt._putmeta(self.db,'pr_headroom:openclaw',dict(self.meta,open=1))
        self.a['kind']='respond'
        self.assertEqual(self.pick(),self.a)
        self.a['kind']='fix'
        rt._putmeta(self.db,'task:700',dict(resume_progress=True))
        self.assertEqual(self.pick(),self.a)

    def test_visual_hold_precedes_claim_screening_and_generation(self):
        self.db.commit()
        t=dict(self.a,attempts=1,number=238336)
        with patch.object(worker,'initial_capacity',return_value=(True,'')), \
             patch.object(rt,'config',return_value={'cloud_environment':True}), \
             patch.object(worker,'api',return_value={'state':'open','title':'[Bug]: Android: chat shows an extra row','body':'In the Android app the row is visible.'}), \
             patch.object(worker.oc_validation,'visual_hold',return_value='VALIDATION_ENVIRONMENT: no device'), \
             patch.object(worker,'finish') as finish,patch.object(worker,'agent') as generate:
            worker.process_one(t)
            finish.assert_called_once_with(t,'validation_wait','VALIDATION_ENVIRONMENT: no device')
            self.assertIsNone(rt.getmeta('followup:task:700')['evidence_bundle'])
            generate.assert_not_called()
