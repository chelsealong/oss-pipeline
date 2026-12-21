"""Offline boundary and zero-spending tests for repository allocation."""
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import codex_worker as worker
import repo_limits as limits
import runtime as rt
import task_recovery
import scan
import watch


class RepoLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.patches=[patch.object(rt,'ROOT',self.root),patch.object(rt,'DATA',self.root/'data'),
                      patch.object(rt,'CONFIG',self.root/'runtime.json')]
        for p in self.patches:p.start()
        rt.CONFIG.write_text(json.dumps({'backend':'codex-local','enabled':True,
            'codex_sessions_per_5h':45,'max_pending':8}))
        rt.setmeta('health',{'ok':True,'at':time.time()});rt.setmeta('worker_heartbeat',time.time())
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def test_size_ceiling_is_stated_to_the_executor_it_is_enforced_on(self):
        self.assertEqual(limits.MAX_ADDED_LINES,{'openclaw':120,'comfyui':150,'litellm':150})
        for repo,maximum in limits.MAX_ADDED_LINES.items():
            self.assertIn(f'more than {maximum} lines in total, counting new tests',limits.executor_policy(repo))
        self.assertEqual(limits.size_policy('adk'),'')
        self.assertNotIn('lines in total',limits.executor_policy('adk'))
        # Enforcement and the remediation prompt read the same table.
        source=Path(worker.__file__).read_text()
        self.assertIn('added>repo_limits.MAX_ADDED_LINES.get(key,100000)',source)
        self.assertIn('repo_limits.size_policy(key)',source)
    def test_disabled_aliases_reject_new_and_old_tasks_before_spending(self):
        for key,upstream in limits.DISABLED_REPOS.items():
            self.assertEqual(watch.DISPATCH_BUDGET[key],0)
            self.assertEqual(scan.session_share(key),0)
            if key in scan.REPOS:
                self.assertTrue(scan.REPOS[key]['paused'])
                self.assertFalse(scan.REPOS[key]['respond_when_paused'])
            for name in (key,upstream,upstream.upper()):
                for kind in ('fix','respond'):
                    self.assertFalse(rt.enqueue(kind,name,1))
                    task={'id':1,'repo':name,'kind':kind}
                    self.assertFalse(rt.reserve_call('codex',task=task,phase='generation')[0])
                    with self.assertRaises(rt.Paused):worker.configs(task)
        with rt.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)
    def test_disabled_publication_cap_makes_no_github_call(self):
        with patch.object(worker,'run',side_effect=AssertionError('unnecessary GitHub read')):
            for key,upstream in limits.DISABLED_REPOS.items():
                self.assertFalse(worker.cap_ok(key,upstream)[0])
    def test_disabled_repo_is_not_polled_for_permission_clearance(self):
        with patch.object(rt,'publication_holds',return_value={'litellm':time.time()+86400}), \
             patch.object(worker,'run',side_effect=AssertionError('disabled repo was polled')):
            self.assertEqual(task_recovery.refresh_publication_holds(),[])
    def test_historical_backlog_held_without_losing_evidence_or_call_history(self):
        now=time.time()
        with rt.db() as db:
            db.executemany('INSERT INTO tasks(id,kind,repo,number,status,created,updated,attempts) VALUES (?,?,?,?,?,?,?,?)',[
                (1,'fix','firecrawl',100,'queued',now,now,2),
                (2,'respond','BerriAI/litellm',200,'retry_wait',now,now,1),
                (3,'respond','firecrawl/firecrawl',201,'validation_wait',now,now,2)])
            db.execute('INSERT INTO calls VALUES (?,?)',(now,'codex'))
        rt.task_state(1,folder='retained',patch_digest='exact-patch')
        self.assertTrue(rt.enqueue('fix','spec-kit',300))
        with rt.db() as db:
            db.execute('BEGIN IMMEDIATE')
            chosen=worker.next_queued(db,{})
            self.assertEqual(chosen['repo'],'spec-kit')
            rows=[tuple(r) for r in db.execute('SELECT id,status,attempts FROM tasks WHERE id<=2 ORDER BY id')]
            self.assertEqual(rows,[(1,'quota_wait',2),(2,'quota_wait',1)])
            self.assertEqual(tuple(db.execute('SELECT status,attempts FROM tasks WHERE id=3').fetchone()),
                             ('quota_wait',2))
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)
        self.assertEqual(rt.task_state(1)['patch_digest'],'exact-patch')
        self.assertEqual(rt.task_state(1)['folder'],'retained')
    def test_daily_caps_at_requested_boundaries_for_every_active_repo(self):
        for key,cfg in scan.REPOS.items():
            if limits.disabled(key):continue
            maximum={'hermes':8,'openclaw':5,'adk':5}.get(key,3)
            impl=cfg.get('implements_in') or cfg['upstream']
            with patch.object(worker,'run',return_value=json.dumps([{}]*maximum)):
                self.assertEqual(worker.cap_ok(key,impl),(False,'daily PR cap'))
            replies=[json.dumps([{}]*(maximum-1)),json.dumps([{}]*(limits.open_pr_cap(key)-1))]
            with patch.object(worker,'run',side_effect=replies):
                self.assertTrue(worker.cap_ok(key,impl)[0])
    def test_every_repository_has_an_open_pr_cap(self):
        # ComfyUI had no cap and reached 80 open PRs against 7 merged.
        self.assertEqual(limits.open_pr_cap('comfyui'),20);self.assertEqual(limits.open_pr_cap('hermes'),5)
        with patch.object(worker,'run',side_effect=['[]',json.dumps([{}]*80)]):
            self.assertEqual(worker.cap_ok('comfyui','Comfy-Org/ComfyUI'),(False,'comfyui open PR cap (20)'))
        with patch.object(worker,'run',side_effect=['[]',json.dumps([{}]*19)]):
            self.assertTrue(worker.cap_ok('comfyui','Comfy-Org/ComfyUI')[0])
        self.assertIn('20 simultaneously open PRs, including drafts',limits.executor_policy('comfyui'))
    def test_openclaw_twenty_open_blocks_even_below_daily_cap(self):
        with patch.object(worker,'run',side_effect=['[]',json.dumps([{}]*20)]) as read:
            self.assertEqual(worker.cap_ok('openclaw','openclaw/openclaw'),(False,'openclaw open PR cap (20)'))
            query=read.call_args.args[0]
            self.assertEqual(query[query.index('--state')+1],'open')
            self.assertNotIn('--draft',query)

    def test_hermes_five_open_blocks_but_four_keeps_one_slot(self):
        for count,allowed in [(4,True),(5,False),(6,False)]:
            with patch.object(worker,'run',side_effect=['[]',json.dumps([{}]*count)]):
                self.assertEqual(worker.cap_ok('hermes','NousResearch/hermes-agent')[0],allowed)

    def test_generation_receives_current_caps_and_no_obsolete_lesson_threshold(self):
        source=Path(__file__).parent
        (self.root/'lessons').mkdir()
        (self.root/'lessons/openclaw.md').write_text((source/'lessons/openclaw.md').read_text())
        self.assertTrue(rt.enqueue('fix','openclaw',901))
        with rt.db() as db:task=dict(db.execute('SELECT * FROM tasks').fetchone())
        task['attempts']=1
        class PromptCaptured(Exception):pass
        def agent(prompt,*args,**kwargs):
            self.assertIn('5 new PRs per UTC day; 20 simultaneously open PRs, including drafts',prompt)
            self.assertNotIn('≥18 open PRs',prompt)
            self.assertIn('stricter CURRENT upstream requirement',prompt)
            raise PromptCaptured
        def api(path):
            if path.endswith('/forks'):return {'clone_url':'https://example.invalid/fork.git'}
            return {'clone_url':'https://example.invalid/fork.git','default_branch':'main','state':'open',
                    'parent':{'full_name':'openclaw/openclaw'}}
        with patch.object(worker,'cap_ok',return_value=(True,'')), \
             patch.object(worker,'fix_eligible',return_value=(True,'')), \
             patch.object(worker,'api',side_effect=api), \
             patch.object(worker,'run',return_value='[]'), \
             patch.object(worker,'git',side_effect=lambda work,*args:'' if args[0]=='ls-remote' else 'a'*40), \
             patch.object(worker,'agent',side_effect=agent):
            with self.assertRaises(PromptCaptured):worker.process_one(task)
    def test_last_daily_task_slot_keeps_review_and_retry_available(self):
        today=time.strftime('%Y-%m-%d',time.gmtime())
        for key in scan.REPOS:
            if limits.disabled(key):continue
            with self.subTest(repo=key):
                maximum={'hermes':16,'openclaw':10,'adk':10}.get(key,6)
                rt.setmeta('dispatch_budget',{'date':today,'used':{key:maximum-1}})
                self.assertTrue(rt.enqueue('fix',key,901))
                self.assertTrue(rt.enqueue('fix',key,902))
                with rt.db() as db:
                    tasks=[dict(row) for row in db.execute(
                        'SELECT * FROM tasks WHERE repo=? ORDER BY number',(key,))]
                    before=db.execute('SELECT count(*) FROM calls').fetchone()[0]
                self.assertTrue(rt.reserve_call('codex',task=tasks[0],phase='generation')[0])
                self.assertEqual(rt.dispatch_headroom(key),(False,'daily viable-task budget reached'))
                self.assertFalse(rt.enqueue('fix',key,903))
                self.assertEqual(rt.reserve_call('codex',task=tasks[1],phase='generation'),
                                 (False,'daily viable-task budget reached'))
                self.assertFalse(rt.task_state(tasks[1]['id']).get('generation_started'))
                self.assertTrue(rt.reserve_call('codex',task=tasks[0],phase='review')[0])
                self.assertTrue(rt.reserve_call('codex',task=tasks[0],phase='generation')[0])
                self.assertEqual(rt.getmeta('dispatch_budget')['used'][key],maximum)
                with rt.db() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],before+3)
                    db.execute("UPDATE tasks SET status='done' WHERE repo=?",(key,))
    def test_lowered_cap_preserves_already_spent_daily_budget(self):
        budget={'date':time.strftime('%Y-%m-%d',time.gmtime()),'used':{'openclaw':25,'adk':12}}
        rt.setmeta('dispatch_budget',budget)
        self.assertFalse(rt.dispatch_headroom('openclaw')[0])
        self.assertFalse(rt.enqueue('fix','openclaw',903))
        self.assertFalse(rt.reserve_call('codex',
            task={'id':999,'kind':'fix','repo':'openclaw'},phase='generation')[0])
        self.assertEqual(rt.getmeta('dispatch_budget'),budget)
        with rt.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)
    def test_retired_repositories_do_not_scan(self):
        retired = ['llama-index', 'dify', 'litellm', 'firecrawl', 'crawl4ai', 'vllm', 'autogpt']
        with patch.object(scan, 'gh', side_effect=AssertionError('disabled scan')) as gh:
            for key in retired:
                self.assertTrue(limits.disabled(key))
                if key in scan.REPOS:
                    self.assertEqual(scan.scan_repo(key, 10, 3)['candidates'], [])
            self.assertEqual(watch.sweep(retired, {}, 5, False), (0, 0))
            gh.assert_not_called()

    def test_pi_requires_exact_viewer_and_pr_grant_on_every_runner(self):
        import harness_access as access
        import subprocess
        blob = {'text':'# chelsealong pr\nchelsealong issue\nother pr', 'isTruncated':False}
        viewer = {'login':'chelsealong'}
        repo = {'object':blob, 'issues':{'nodes':[{'number':42,'assignees':{'totalCount':0}}]}}
        with patch.object(access.subprocess, 'run') as query:
            for login, text, truncated, allowed in [
                    ('chelsealong', blob['text'],False,False),
                    ('chelsealong','ChelseaLong pr',False,True),
                    ('other','chelsealong pr',False,False),
                    ('chelsealong','chelsealong pr',True,False)]:
                viewer['login']=login
                blob.update(text=text, isTruncated=truncated)
                query.return_value.stdout=json.dumps({'data':{'viewer':viewer,'repository':repo}})
                access.initialize_pi()
                self.assertEqual(limits.disabled('pi'), not allowed)
                self.assertEqual(limits.disabled(access.PI), not allowed)
            query.side_effect=subprocess.TimeoutExpired('gh',25)
            access.initialize_pi()
            self.assertEqual(rt.getmeta('pi_discovery')['access'], 'unknown')
            self.assertFalse(rt.enqueue('fix','pi',42))
            self.assertFalse(rt.enqueue('respond',access.PI,42))
            self.assertFalse(rt.reserve_call('codex',task={'repo':'pi'},phase='generation')[0])
            self.assertFalse(limits.disabled('omnigent'))
            self.assertTrue(rt.enqueue('fix','omnigent',7))
            for key in ('omnigent','pi'):
                self.assertEqual(limits.open_pr_cap(key),8)
        self.assertEqual(watch.required_labels(scan.REPOS['omnigent']), {'Bug','help wanted'})
        self.assertFalse(scan.vet(scan.REPOS['omnigent'],access.OMNIGENT,
                         {'number':7,'assignees':[{'login':'other'}]})[0])

    def test_pi_grants_match_upstream_last_valid_two_field_rule(self):
        from harness_access import pi_approved
        for text, expected in [
            ('chelsealong pr # revoked', False),
            ('# chelsealong pr\nchelsealong issue', False),
            ('chelsealong pr\nChelseaLong issue', False),
            ('chelsealong issue\n  ChelseaLong   PR  ', True),
            ('ChelseaLong pr\nchelsealong invalid\nother issue', True),
        ]:
            with self.subTest(text=text):
                self.assertEqual(pi_approved(text), expected)

    def approved_pi_runner(self):
        # Simulate a process launched after a positive startup snapshot.
        import harness_access
        rt.CONFIG.write_text(json.dumps({**rt.config(), 'pi_pr_access': True,
                                         'public_pr_replies': True}))
        cfg = scan.REPOS['pi'].copy()
        cfg.pop('paused', None)
        self.enterContext(patch.dict(scan.REPOS, pi=cfg))
        return self.enterContext(patch.object(harness_access, 'pi_snapshot',
                                               return_value={'access': 'read_only'}))

    def test_pi_downgrade_and_unavailable_read_prevent_model_spending(self):
        import harness_access
        import pr_followup
        current = self.approved_pi_runner()
        task = {'kind':'fix','repo':'pi','id':1,'number':23}
        reply = {'kind':'respond','repo':harness_access.PI,'id':2,'number':24}
        issue = {'number':23, 'title':'Recording fails', 'labels':[{'name':'bug'}],
                 'body':'The recording fails reproducibly on the second attempt. '*3}
        with patch.object(scan, 'linked_prs', side_effect=AssertionError('unexpected vetting')), \
             patch('subprocess.run', side_effect=AssertionError('no external calls')):
            for permission in ('unknown', 'read_only'):
                current.return_value={'access':permission}
                self.assertFalse(scan.vet(scan.REPOS['pi'], harness_access.PI, issue)[0])
                self.assertTrue(pr_followup.response_paused(scan.REPOS['pi']))
                with self.assertRaises(rt.Paused):
                    worker.configs(reply)
                for item,phase in [(task,'generation'),(reply,'screening-feedback'),(task,'review')]:
                    self.assertFalse(rt.reserve_call('codex',task=item,phase=phase)[0])
            self.assertFalse(rt.task_state(1).get('generation_started'))
            with rt.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)
            current.return_value={'access':'pr'}
            self.assertTrue(rt.reserve_call('codex',task=task,phase='generation')[0])
            self.assertFalse(pr_followup.response_paused(scan.REPOS['pi']))

    def test_pi_access_rechecked_for_description_and_reply_writes(self):
        from types import SimpleNamespace
        import harness_access
        import pr_followup
        current = self.approved_pi_runner()
        task={'id':1,'repo':harness_access.PI,'kind':'respond','number':23,
              'identity':'respond:earendil-works/pi:23:foo','note':'{}'}
        head={'head':{'sha':'a'*40},'body':'old'}
        with patch.object(pr_followup,'comments',return_value=[]), \
             patch.object(worker,'response_context',return_value=head), \
             patch('subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='{}')) as writes:
            for proposed in ('', 'new'):
                with self.assertRaises(rt.Paused):
                    pr_followup.publish(task,'Verified answer.','a'*40,pr_body=proposed,original_body='old')
                writes.assert_not_called()
            current.side_effect=[{'access':'pr'}, {'access':'pr'}, {'access':'read_only'}]
            with self.assertRaises(rt.Paused):
                pr_followup.publish(task,'Verified answer.','a'*40,pr_body='new',original_body='old')
            writes.assert_called_once()
            self.assertIn('PATCH',writes.call_args.args[0])
            self.assertEqual(rt.getmeta('pr_reply_ledger',[]),[])

    def test_pi_revoked_while_reading_issue_blocks_every_judge_attempt(self):
        import harness_access
        import intent
        current = self.approved_pi_runner()
        current.return_value = {'access':'pr'}
        issue = {'title':'Recording fails','number':23,'user':{'login':'reporter'},
                 'body':'The recording fails reproducibly on the second attempt. '*3,
                 'labels':[{'name':'bug'}]}
        def revoke(*args):
            current.return_value = {'access':'read_only'}
            return []
        def judge(*args, **kwargs):
            return intent._ask_one('fixture','system','user','fixture',author='reporter')
        with patch.object(scan,'linked_prs',side_effect=revoke), patch.object(scan,'claimants',return_value=[]), \
             patch.object(intent,'is_claim',side_effect=judge), patch.object(intent,'issue_intent',side_effect=judge), \
             patch('urllib.request.urlopen',side_effect=AssertionError('unexpected model call')):
            with self.assertRaisesRegex(rt.JudgeDeferred,'Pi PR access'):
                scan.vet(scan.REPOS['pi'],harness_access.PI,issue)
            self.assertIsNone(rt._judge_repo.get())
            with rt.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)

    def test_pi_revoke_during_reply_checkpoint_prevents_post(self):
        import harness_access
        import pr_followup
        current = self.approved_pi_runner()
        current.return_value = {'access':'pr'}
        task={'id':1,'repo':harness_access.PI,'kind':'respond','number':23,
              'identity':'respond:earendil-works/pi:23:foo','note':'{}'}
        head={'head':{'sha':'a'*40},'body':'old'}
        def revoke():
            current.return_value = {'access':'read_only'}
        with patch.object(pr_followup,'comments',return_value=[]), patch.object(rt,'checkpoint',side_effect=revoke), \
             patch.object(worker,'response_context',return_value=head), patch('subprocess.run') as writes:
            for description in ('new',''):
                current.return_value = {'access':'pr'}
                with self.assertRaisesRegex(rt.Paused,'Pi PR access'):
                    pr_followup.publish(task,'Verified answer.','a'*40,pr_body=description,original_body='old')
                writes.assert_not_called()
                self.assertEqual(rt.getmeta('pr_reply_ledger',[]),[])
            current.return_value = {'access':'pr'}
            writes.return_value.returncode = 0
            writes.return_value.stdout = '{"html_url":"https://example.invalid/posted"}'
            with patch.object(rt,'checkpoint'):
                pr_followup.publish(task,'Verified answer.','a'*40,pr_body='new',original_body='old')
            self.assertEqual(writes.call_count,2)
            self.assertEqual(len(rt.getmeta('pr_reply_ledger',[])),1)

    def test_pi_revisit_only_once_when_known_issue_clears_triage(self):
        import harness_access
        self.approved_pi_runner().return_value={'access':'pr'}
        labels=[{'name':'untriaged'}]
        node={'number':23,'title':'Fixture','createdAt':'2026-12-21T01:00:00Z','labels':{'nodes':labels}}
        seen={}
        def read(*args,**kwargs):
            return json.dumps({'data':{'r0':{'issues':{'nodes':[node]}}}})
        with patch.object(scan,'gh',side_effect=read),patch.object(watch,'log'), \
             patch.object(watch,'retain_for_vetting') as retain:
            watch.sweep(['pi'],seen,5,False,vetting=False)
            labels.append({'name':'bug'})
            watch.sweep(['pi'],seen,5,False,vetting=False)
            retain.assert_not_called()
            labels.pop(0)
            watch.sweep(['pi'],seen,5,False,vetting=False)
            watch.sweep(['pi'],seen,5,False,vetting=False)
            retain.assert_called_once_with('pi',node)
            labels.clear()
            self.assertFalse(scan.vet(scan.REPOS['pi'],harness_access.PI,watch.to_rest_shape(node))[0])

    def test_pi_scope_excludes_tracked_and_untracked_changelogs(self):
        for changes in [('packages/ai/CHANGELOG.md',''), ('src/code.ts','CHANGELOG.md')]:
            with patch.object(worker,'git',side_effect=changes):
                with self.assertRaisesRegex(RuntimeError,'CHANGELOG'):
                    worker.scope_check(self.root,'pi')
        with patch.object(worker,'git',side_effect=['CHANGELOG.md','']):
            worker.scope_check(self.root,'omnigent')

    def test_only_omnigent_signs_off_commits_and_merges(self):
        from harness_access import OMNIGENT
        work=self.root/'repo'
        work.mkdir()
        def git(*args):return worker.git(work,*args)
        def commit(key, upstream, filename):
            (work/filename).write_text('test')
            git('add',filename)
            worker.commit_reviewed(work,key,upstream,'Test change')
        git('init','-b','main')
        commit('adk','google/adk-python','plain')
        self.assertNotIn('Signed-off-by:',git('log','-1','--format=%B'))
        self.assertEqual(git('log','-1','--format=%an'),worker.ME)
        git('checkout','-b','topic')
        commit('omnigent',OMNIGENT,'topic')
        trailer=f'Signed-off-by: Jialong Li <{worker.EMAIL}>'
        self.assertIn(trailer,git('log','-1','--format=%B'))
        git('checkout','main')
        commit('omnigent',OMNIGENT,'base')
        worker.commit_reviewed(work,'omnigent',OMNIGENT,'Update base',merge_ref='topic')
        self.assertEqual(git('log','-1','--format=%B').count(trailer),1)
        with self.assertRaises(RuntimeError):
            worker.commit_reviewed(work,'omnigent','other/omnigent','Wrong fork')

    def test_omnigent_template_and_issue_reference(self):
        from publication_contract import missing_description
        directory=self.root/'.github'
        directory.mkdir()
        (directory/'pull_request_template.md').write_text(
            '## Related issue\n## Summary\n## Coverage notes\n## Release notes\n## Changelog\n')
        task={'number':7,'kind':'fix'}
        def missing(body):return missing_description(self.root,'omnigent',task,body)
        body='## Related issue\nCloses #7\n## Summary\nFix\n## Release notes\n- [x] No'
        self.assertEqual(missing(body),[])
        self.assertTrue(missing(body.replace('#7','#70')))
        self.assertTrue(missing(body+'\nCloses #8'))
        self.assertTrue(missing(body+'\n- [x] Yes'))
        self.assertTrue(missing(body.replace('Closes #7','<!-- Closes #7 -->')))

    def test_disabled_pr_feedback_never_reaches_judge(self):
        spec=importlib.util.spec_from_file_location('quota_prwatch',Path(__file__).with_name('watch-prs.py'))
        watcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(watcher)
        self.assertFalse(set(limits.DISABLED_REPOS.values()) & set(watcher.upstreams()))
        self.assertIn('omnigent-ai/omnigent',watcher.upstreams())
        self.assertNotIn('earendil-works/pi',watcher.upstreams())
        self.assertIn('NousResearch/hermes-agent',watcher.upstreams())
        self.assertIn('openclaw/openclaw',watcher.upstreams())
        self.assertIn('langfuse/langfuse',watcher.upstreams())
        self.assertNotIn('langfuse/langfuse-python',watcher.upstreams())
        with patch.object(watcher,'upstreams',return_value=[]), \
             patch.object(watcher.scan,'gh',side_effect=AssertionError('unscoped feedback scan')):
            self.assertEqual(watcher.open_prs(),[])
            self.assertEqual(watcher.claimed_issues(),[])
        prs=[{'_repo':repo,'number':1} for repo in limits.DISABLED_REPOS.values()]
        with patch.object(watcher,'open_prs',return_value=prs),patch.object(watcher,'claimed_issues',return_value=[]),\
             patch.object(watcher,'last_commit_author',side_effect=AssertionError('feedback examined')),\
             patch.object(watcher,'feedback_items',side_effect=AssertionError('judge context fetched')):
            self.assertEqual(watcher.one_pass({}),0)


if __name__=='__main__':unittest.main()
