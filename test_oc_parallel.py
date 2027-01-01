"""Offline OpenClaw scheduler and publication race checks; no model or GitHub requests."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
from threading import Barrier
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import codex_worker as worker
import runner_resources
import runtime as rt

REPO = 'openclaw/openclaw'
GIB = 1024**3


def listing(count):
    return json.dumps([{'number': n+1, 'state': 'OPEN'} for n in range(count)])


class ParallelOpenClaw(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in [('ROOT',root), ('DATA',root/'data'), ('CONFIG',root/'runtime.json')]:
            self.enterContext(patch.object(rt,name,value))
        self.checkpoint = self.enterContext(patch.object(rt,'checkpoint'))
        self.run = self.enterContext(patch.object(worker,'run',side_effect=AssertionError('unexpected GitHub read')))
        self.api = self.enterContext(patch.object(worker,'api',side_effect=AssertionError('unexpected API read')))
        self.resources = self.enterContext(patch.object(runner_resources,'parallel_headroom',return_value=True))
        rt.CONFIG.write_text(json.dumps({'backend':'codex-local','enabled':True,'workers':2,
            'candidate_capacity_precheck':True,'codex_review_reservations':True,
            'max_pending':8,'max_pending_per_repo':3,'codex_sessions_per_5h':4}))
        now = time.time()
        self.slots = dict(at=now,date=time.strftime('%Y-%m-%d',time.gmtime(now)),daily=2,open=2)
        rt.setmeta('pr_headroom:openclaw',self.slots)
        with rt.db() as db:
            db.executemany('INSERT INTO tasks(id,kind,repo,number,status,attempts,created,updated) VALUES (?,?,?,?,?,?,?,?)',[
                (1,'fix','openclaw',100,'running',1,now-3,now-1),(2,'fix','openclaw',101,'queued',0,now,now)])
            db.execute("INSERT INTO calls VALUES (?,'codex')",(now,))
        rt.task_state(1,generation_started=now,phase='generation')
        rt.setmeta('codex_review_leases',{'1':{'remaining':1,'until':now+3600}})

    def choose(self, holds=None):
        with rt.db() as db:
            db.execute('BEGIN IMMEDIATE')
            return worker.next_queued(db,holds or {})

    def test_two_fresh_issues_recheck_after_claim_and_no_third_worker(self):
        task = self.choose()
        self.assertEqual(task['id'],2)
        self.assertTrue(task['_parallel_openclaw'])
        self.run.side_effect = [listing(3),listing(19)]
        self.assertFalse(worker.initial_capacity(task,'openclaw',REPO)[0])
        self.assertEqual(rt.getmeta('pr_headroom:openclaw')['open'],1)
        self.run.side_effect = [listing(3),listing(18)]
        self.assertTrue(worker.cap_ok('openclaw',REPO)[0])
        task = self.choose()
        self.run.side_effect = [listing(3),listing(18)]
        self.assertTrue(worker.initial_capacity(task,'openclaw',REPO)[0])
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='running',attempts=1 WHERE id=2")
            db.execute("INSERT INTO tasks (id,kind,repo,number,status) VALUES (3,'fix','openclaw',102,'queued')")
        self.assertIsNone(self.choose())

    def test_no_stale_capacity_resource_overdraft_or_permission_bypass(self):
        for change in [dict(at=time.time()-61),dict(date='2000-01-01'),dict(daily=1),dict(open=1),dict(open=None)]:
            rt.setmeta('pr_headroom:openclaw',self.slots|change)
            self.assertIsNone(self.choose(),change)
        rt.setmeta('pr_headroom:openclaw',self.slots)
        self.assertIsNone(self.choose({'openclaw':time.time()+60}))
        self.resources.return_value=False
        self.assertIsNone(self.choose())
        self.resources.return_value=True
        self.assertIsNotNone(self.choose())
        rt.setmeta('dispatch_budget',dict(date=self.slots['date'],used={'openclaw':1000}))
        self.assertIsNone(self.choose())
        rt.setmeta('dispatch_budget',dict(date=self.slots['date'],used={}))
        with rt.db() as db:
            db.execute("INSERT INTO calls VALUES (?,'codex')",(time.time(),))
        self.assertIsNone(self.choose())  # room for two calls, but one reserved for the first review

    def test_duplicate_response_retry_and_review_remain_exclusive(self):
        with rt.db() as db:
            db.execute('UPDATE tasks SET number=100 WHERE id=2')
        self.assertIsNone(self.choose())
        with rt.db() as db:
            db.execute("UPDATE tasks SET number=101,kind='respond',repo=? WHERE id=2",(REPO,))
        self.assertIsNone(self.choose())
        with rt.db() as db:
            db.execute("UPDATE tasks SET kind='fix',repo='openclaw',attempts=1 WHERE id=2")
        self.assertIsNone(self.choose())
        with rt.db() as db:
            db.execute("UPDATE tasks SET attempts=0 WHERE id=2")
            db.execute("UPDATE tasks SET kind='respond',repo=? WHERE id=1",(REPO,))
        self.assertIsNone(self.choose())
        with rt.db() as db:
            db.execute("UPDATE tasks SET kind='fix',repo='openclaw' WHERE id=1")
        rt.task_state(1,phase='review')
        self.assertIsNone(self.choose())
        rt.task_state(1,phase='generation')
        rt.task_state(2,resume_progress={'base':'abc'})
        self.assertIsNone(self.choose())

    def test_other_repos_first_and_never_share_non_openclaw(self):
        with rt.db() as db:
            db.execute("INSERT INTO tasks(id,kind,repo,number,status,created) VALUES(3,'fix','adk',99,'queued',?)",
                       (time.time()-5,))
        self.assertEqual(self.choose()['id'],3)
        with rt.db() as db:
            db.execute("UPDATE tasks SET repo='adk'")
        self.assertIsNone(self.choose())

    def test_two_publishers_one_remaining_slot_stale_search_one_create(self):
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='running',attempts=1")
            rows=[dict(r) for r in db.execute('SELECT * FROM tasks')]
        self.run.side_effect=[listing(4),listing(19),'https://github.com/openclaw/openclaw/pull/20',
                              listing(4),listing(19)]
        self.api.side_effect=[{'state':'open'}]
        start=Barrier(2)
        def publish(task):
            start.wait(timeout=10)
            with worker.publication_guard('openclaw','fix'):
                worker.publish_new_pr(task,'openclaw',REPO,'main',str(task['id']),'Test','unused.md')
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(publish,rows))
        with rt.db() as db:
            self.assertEqual(sorted(r[0] for r in db.execute('SELECT status FROM tasks')),['blocked','done'])
        self.assertEqual(sum(c.args[0][:3]==['gh','pr','create'] for c in self.run.call_args_list),1)

    def test_permission_denial_is_visible_before_publication_lock_release(self):
        with rt.db() as db:
            task=dict(db.execute('SELECT * FROM tasks WHERE id=1').fetchone())
        self.run.side_effect=[listing(2),listing(18),RuntimeError('missing correct permissions to execute CreatePullRequest')]
        with worker.publication_guard('openclaw','fix'):
            worker.publish_new_pr(task,'openclaw',REPO,'main','test','Test','unused.md')
            self.assertIn('openclaw',rt.publication_holds())
        with worker.publication_guard('openclaw','fix'):
            self.assertFalse(worker.cap_ok('openclaw',REPO)[0])
            self.assertEqual(self.run.call_count,3)

    def test_durable_receipt_and_exclusive_file_lock_even_if_github_search_lags(self):
        task = {'id':1}
        with worker.publication_guard('openclaw','fix'):
            with (rt.DATA/'openclaw-publication.lock').open('a') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other,fcntl.LOCK_EX | fcntl.LOCK_NB)
            worker.creation_receipt(task)
            self.checkpoint.assert_called_once()
            self.assertIsNone(rt.getmeta('pr_headroom:openclaw'))
            self.run.side_effect = [listing(4),listing(19)]
            self.assertEqual(worker.pr_headroom('openclaw',REPO),(0,0))
            worker.creation_receipt(task,'https://github.com/openclaw/openclaw/pull/20')
        with worker.publication_guard('openclaw','fix'):
            self.api.side_effect = [{'state':'open'},{'state':'closed'}]
            self.run.side_effect = [listing(4),listing(19),listing(3),listing(19),listing(3),listing(20)]
            self.assertEqual(worker.pr_headroom('openclaw',REPO),(0,0))
            self.assertEqual(worker.pr_headroom('openclaw',REPO),(1,1))
            self.assertEqual(worker.pr_headroom('openclaw',REPO),(1,0))
            self.run.side_effect = [listing(3),listing(19)]
            worker.creation_receipt(task,'https://github.com/openclaw/openclaw/pull/3')
            self.assertEqual(worker.pr_headroom('openclaw',REPO),(2,1))


class RunnerHeadroom(unittest.TestCase):
    def test_memory_disk_and_finite_cgroup_limit(self):
        path=Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(runner_resources,'sample') as probe:
            probe.return_value={'disk_free_bytes':10*GIB,'memory_bytes':{'MemAvailable':8*GIB}}
            self.assertTrue(runner_resources.parallel_headroom(path,path))
            (path/'memory.max').write_text(str(9*GIB))
            (path/'memory.current').write_text(str(2*GIB))
            self.assertFalse(runner_resources.parallel_headroom(path,path))
            (path/'memory.max').write_text('max')
            probe.return_value['disk_free_bytes']-=1
            self.assertFalse(runner_resources.parallel_headroom(path,path))
            probe.return_value.update(disk_free_bytes=20*GIB,memory_bytes=None)
            self.assertFalse(runner_resources.parallel_headroom(path,path))
            probe.side_effect=OSError()
            self.assertFalse(runner_resources.parallel_headroom(path,path))
