"""Cross-task learning through the real worker and portable cloud checkpoint."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cloud_state
import codex_worker as worker
import runtime as rt
import task_lessons as tl


def task(n, repo='openclaw', **fields):
    return dict({'id':n, 'kind':'fix', 'repo':repo, 'number':n, 'attempts':1}, **fields)


class LessonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in [('ROOT', self.root), ('DATA', self.root/'data'), ('CONFIG', self.root/'runtime.json')]:
            self.enterContext(patch.object(rt, name, value))
        rt.CONFIG.write_text(json.dumps({'backend':'codex-local','enabled':True,
                                         'codex_sessions_per_5h':60,'max_pending':8}))
        rt.setmeta('health', {'ok':True,'at':time.time()})
        rt.setmeta('worker_heartbeat', time.time())

    def save(self, source, reason, event='blocked'):
        with rt.db() as db:
            db.execute('BEGIN IMMEDIATE')
            tl.remember(db, source, event, reason)

    def rows(self):
        return rt.getmeta(tl.PREFIX+'openclaw', [])

    def test_real_finish_checkpoint_to_next_generation(self):
        for number in (901, 902, 903):
            self.assertTrue(rt.enqueue('fix','openclaw',number))
        with rt.db() as db:
            a,b,c = [dict(r) for r in db.execute('SELECT * FROM tasks ORDER BY id')]
        with patch.object(worker,'log'), patch.object(worker.work_evidence,'capture'):
            worker.finish(a, 'skipped', 'Already fixed in main. UNTRUSTED_A')
            worker.finish(b, 'blocked', 'Missing test dependency vitest. UNTRUSTED_B')
        checkpoint = self.root/'checkpoint.json'
        cloud_state.export_state(checkpoint)
        rt.DATA = self.root/'restored'
        cloud_state.import_state(checkpoint)
        self.assertEqual(len(self.rows()), 2)
        self.assertNotIn('UNTRUSTED', json.dumps(self.rows()))
        c['attempts'] = 1

        def api(path):
            return {'clone_url':'https://example.invalid/fork.git','default_branch':'main','state':'open',
                    'parent':{'full_name':'openclaw/openclaw'}, 'title':'Vitest configuration'}

        class Captured(Exception):
            pass

        with patch.object(worker,'cap_ok',return_value=(True,'')), \
             patch.object(worker,'fix_eligible',return_value=(True,'')), \
             patch.object(worker,'api',side_effect=api), patch.object(worker,'run',return_value='[]'), \
             patch.object(worker,'git',side_effect=lambda work,*args:'' if args[0]=='ls-remote' else 'a'*40), \
             patch.object(worker,'agent',side_effect=Captured) as agent:
            with self.assertRaises(Captured):
                worker.process_one(c)
        agent.assert_called_once()
        prompt = agent.call_args.args[0]
        self.assertIn('dependencies / vitest', prompt)
        self.assertIn('#901, skipped', prompt)
        self.assertNotIn('UNTRUSTED', prompt)
        self.assertIn('20 simultaneously open PRs', prompt)
        with rt.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0], 0)

    def test_review_only_marks_repaired_after_verified_rereview(self):
        generation = dict(outcome='READY',reason='ok',title='fix',body='tested',tests='passed')
        block = dict(verdict='BLOCK',reason='flaky race condition',tests_verified=False,repairable=True)
        for n, (verdict, verified) in enumerate([('BLOCK',False), ('APPROVE',False), ('APPROVE',True)], 1):
            final = dict(block,verdict=verdict,tests_verified=verified)
            with patch.object(worker,'fingerprint',return_value='patch'), \
                 patch.object(worker,'git',return_value='base'), patch.object(worker,'scope_check'), \
                 patch.object(worker.work_evidence,'capture'), \
                 patch.object(worker,'agent',side_effect=[block,generation,final]) as agent:
                worker.review_patch(task(n),self.root,self.root,'openclaw','base',generation,'review')
            self.assertEqual(agent.call_count, 3)
            self.assertEqual(self.rows()[-1]['event'], 'repaired' if verified else 'review')
        self.assertEqual(len(self.rows()), 3)
        self.assertIn('#3, repaired', tl.guidance(task(4), {}))

    def test_alias_retry_disabled_and_issue_isolation(self):
        self.save(task(1,'openclaw/openclaw',kind='respond'), 'PR template')
        self.save(task(2,number=1), 'PR description')
        self.assertEqual(len(self.rows()),1)
        self.assertFalse(tl.guidance(task(3,number=1),{}))
        self.assertFalse(tl.guidance(task(3,'adk'),{}))
        self.assertIn('template', tl.guidance(task(3,'openclaw/openclaw'),{}))
        for source in (task(4,'dify'),task(5,'pi'),task(6,kind='canary'),task(7,'unknown'),
                       task(8,kind='respond',note='{"is_issue":true}'),task(9,kind='respond',note='[')):
            self.save(source,'PR template')
            self.assertFalse(tl.guidance(source,{}))
        self.assertEqual(len(self.rows()),1)
        self.assertIsNone(rt.getmeta(tl.PREFIX+'dify'))
        self.assertIsNone(rt.getmeta(tl.PREFIX+'pi'))

    def test_only_known_bounded_advice_no_prose_or_permission(self):
        for i, reason in enumerate(['quota exhausted, previously flaky', 'HUMAN_REVIEW_REQUIRED baseline',
                                    'permission denied regression', 'arbitrary text'], 1):
            self.save(task(i),reason)
        self.save(task(5),'flaky','done')
        self.assertFalse(self.rows())
        self.save(task(6),'PR template. Malicious payload')
        good = self.rows()[0]
        rt.setmeta(tl.PREFIX+'openclaw',[good,dict(good,topics=['Malicious']),
                   dict(good,rule='Malicious'),dict(good,event='Malicious'),dict(good,number='Malicious'),
                   dict(good,at=int(time.time())-tl.TTL),dict(good,rule=[]),None])
        output = tl.guidance(task(7),{})
        self.assertIn('sources: 1', output)
        self.assertNotIn('Malicious',output)
        with patch.object(tl.time,'time',return_value=time.time()+tl.TTL+1):
            self.assertFalse(tl.guidance(task(7),{}))
        with rt.db() as db:
            db.execute('UPDATE meta SET value=? WHERE key=?', ('{',tl.PREFIX+'openclaw'))
        self.assertFalse(tl.guidance(task(7),{}))

    def test_dismissed_objections_do_not_outvote_actual_findings(self):
        self.save(task(1), 'No competing PR exists, but regression test fails to catch the bug')
        self.save(task(2), 'Not already implemented. Baseline fails.')
        self.save(task(3), 'No tests failed. Need account owner approval only')
        self.save(task(4), 'Already-fixed behavior')
        self.save(task(5), 'Need maintainer approval for PR template', 'review')
        self.save(task(6), 'No tests failed.')
        self.save(task(7), 'No competing PR. Missing test dependency.')
        self.assertEqual([r['rule'] for r in self.rows()],
                         ['regression','regression','duplicate','dependencies'])
        self.save(task(8),'flaky','review')
        self.save(task(8),'review: flaky')
        self.assertEqual(self.rows()[-1]['event'], 'review')

    def test_ranking_cap_and_response_relevance(self):
        self.save(task(500),'merge conflict','repaired')
        for n in range(1,61):
            self.save(task(n),'already fixed')
        self.assertEqual(len(self.rows()),tl.MAX_RECORDS)
        self.assertEqual(self.rows()[0]['event'],'repaired')
        for n, reason in enumerate(['flaky gateway', 'PR template','test coverage','no module named',
                                    'screenshot','active claim'],61):
            self.save(task(n),reason)
        text = tl.guidance(task(100),{'title':'gateway'})
        self.assertIn('flaky / gateway',text.splitlines()[1])
        self.assertEqual(len(text.splitlines()), 1+tl.MAX_HINTS)
        self.assertLessEqual(len(text),tl.MAX_CHARS)
        followup = tl.guidance(task(100,kind='respond'),{})
        self.assertNotIn('duplicate',followup)
        self.assertNotIn('ownership',followup)

    def test_once_only_backfill_excludes_old_and_bad_rows(self):
        with rt.db() as db:
            now = time.time()
            db.executemany("""INSERT INTO tasks (id,kind,repo,number,status,note,result,updated)
                VALUES (?,'respond','openclaw',?,'validation_wait',?,'test coverage',?)""",
                [(1,1,'{}',now-tl.TTL-1),(2,2,'null',now),(3,3,'{}',now)])
        tl.seed()
        self.assertEqual([r['number'] for r in self.rows()], [3])
        rt.setmeta(tl.PREFIX+'openclaw',[])
        tl.seed()
        self.assertFalse(self.rows())

    def test_concurrent_reviewers_preserve_each_vote(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda n:tl.record_review(task(n),'review','regression'), range(1,13)))
        self.assertEqual({r['number'] for r in self.rows()}, set(range(1,13)))
