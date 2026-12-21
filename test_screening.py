"""Production admission regressions; all model and network I/O is simulated."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import admission_health
import codex_worker
import intent
import local_service
import model_budget
import runtime as rt
import scan
import screening
import watch


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.cfg={'backend':'codex-local','enabled':True,'codex_review_reservations':True,
            'codex_sessions_per_5h':45,'codex_screening_fallback':True,
            'judge_issue_triage':True,'judge_tokens_per_day':100000,
            'judge_free_only_required':True,'judge_free_only_models':['fixture'],
            'judge_requests_per_hour':30,'judge_requests_per_day':150}
        self.stack=contextlib.ExitStack()
        for target,name,value in [(rt,'DATA',self.root/'data'),(rt,'ROOT',self.root),
                (intent,'CACHE',self.root/'intent.json'),(intent,'RETIRED',self.root/'retired.json'),
                (intent,'LOG',self.root/'intent.log'),(intent,'MODELS',['fixture']),
                (intent,'_down',{}),(watch,'PENDING_VET',self.root/'pending.json')]:
            self.stack.enter_context(patch.object(target,name,value))
        self.stack.enter_context(patch.object(rt,'config',return_value=self.cfg))
        self.stack.enter_context(patch.object(rt,'checkpoint'))
        self.stack.enter_context(patch.object(watch,'DEFERRED',self.root/'deferred.json'))
        self.stack.enter_context(patch.object(intent,'_load_key',return_value='fixture'))
        self.http=self.stack.enter_context(patch.object(intent.urllib.request,'urlopen',side_effect=AssertionError('No provider request allowed')))
        self.stack.enter_context(patch.object(watch,'log'))
        rt.setmeta('health',{'ok':True,'at':time.time()});rt.setmeta('worker_heartbeat',time.time())
        rt.setmeta('judge_usage',[{'at':time.time(),'charged_tokens':98964,'actual_tokens':98964,'status':'completed'}])
        now=time.time()
        with rt.db() as db:
            self.ident=db.execute("INSERT INTO tasks(identity,kind,repo,number,status,created,updated,attempts) VALUES ('fix:fixture:1:','fix','comfyui',1,'running',?,?,1)",(now,now)).lastrowid
        self.task={'id':self.ident,'kind':'fix','repo':'comfyui','number':1,'attempts':1,'note':''}
        self.issue={'number':1,'state':'open','title':'Reproducible failure','body':'I observed a reproducible bug. '*30,
            'user':{'login':'reporter'},'comments':0,'labels':[],'assignees':[],
            'created_at':'2026-10-01T00:00:00Z','html_url':'https://github.com/Comfy-Org/ComfyUI/issues/1'}
        self.stack.enter_context(patch.object(scan,'linked_prs',return_value=[]))
        self.real_claimants=scan.claimants
        self.stack.enter_context(patch.object(scan,'claimants',return_value=[]))
        self.stack.enter_context(patch.object(codex_worker,'api',side_effect=lambda _:self.issue))
        self.agent=self.stack.enter_context(patch.object(codex_worker,'agent',side_effect=self.fake_agent))

    def tearDown(self):
        self.stack.close();self.tmp.cleanup()

    def fake_agent(self,prompt,work,output,schema,**kwargs):
        self.assertTrue(kwargs['read_only']);self.assertEqual(kwargs['timeout'],180)
        task=kwargs['task']
        ok,why=rt.reserve_call('codex',task=task,phase=output.stem)
        if not ok:raise rt.Paused(why)
        rt.task_state(task['id'],phase=output.stem)
        if 'needs' in schema['properties']:
            result={'needs':'NOTHING','why':'Status only'}
        else:
            claimed='I have implemented the fix' in prompt
            result={'claim':claimed,'kind':'BUG','evidence':'I have implemented the fix' if claimed else '', 'why':'fixture judgement'}
            if 'kind' not in schema['properties']:result={k:result[k] for k in ('claim','why')}
        output.write_text(json.dumps(result));return result

    def eligible(self):
        return codex_worker.fix_eligible('comfyui',{'upstream':'Comfy-Org/ComfyUI'},1,self.task)

    def test_exhausted_judge_offers_candidate_but_worker_must_screen_before_coding(self):
        ok,_,extra=scan.vet_candidate({},'Comfy-Org/ComfyUI',self.issue)
        self.assertTrue(ok);self.assertTrue(extra['screening_required']);self.agent.assert_not_called()
        self.assertTrue(self.eligible()[0]);self.assertEqual(self.agent.call_count,1)
        self.assertTrue(self.eligible()[0]);self.assertEqual(self.agent.call_count,1)
        self.http.assert_not_called()
        with rt.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls WHERE kind='codex'").fetchone()[0],1)
        self.assertFalse(rt.task_state(self.ident).get('generation_started'))

    def test_claim_at_end_of_long_report_stops_before_checkout(self):
        self.issue['body']='I observe a ValueError in execution.py.\n'+'Reproduction details.\n'*900+'I have implemented the fix and will open a PR.'
        self.assertTrue(scan.vet_candidate({},'Comfy-Org/ComfyUI',self.issue)[0])
        with patch.object(codex_worker,'cap_ok',return_value=(True,'')),\
             patch.object(codex_worker,'finish') as finish,patch.object(codex_worker,'run') as run:
            codex_worker.process_one(self.task)
        self.assertEqual(finish.call_args.args[1],'skipped');run.assert_not_called()
        self.assertIn('I have implemented the fix',self.agent.call_args.args[0])
        self.http.assert_not_called()

    def test_competing_pr_never_enters_semantic_fallback(self):
        with patch.object(scan,'linked_prs',return_value=['closing-ref PR#2(OPEN)']):
            self.assertFalse(self.eligible()[0])
        self.agent.assert_not_called()

    def test_untriaged_wait_is_short_and_a_non_queueable_verdict_is_declined(self):
        cfg=scan.REPOS['openclaw'];self.cfg['judge_issue_triage']=False
        self.assertEqual(cfg['min_age_minutes'],15)
        with patch.object(intent,'is_claim',return_value=(False,'')):
            # No verdict yet: wait 15 minutes, then admit as before.
            with patch.object(scan,'age_hours',return_value=14/60):
                self.assertIn('waiting 15 min',scan.vet(cfg,cfg['upstream'],self.issue)[1])
            with patch.object(scan,'age_hours',return_value=16/60):
                self.assertTrue(scan.vet(cfg,cfg['upstream'],self.issue)[0])
                # ClawSweeper ruled without both positive labels: 0 PRs from 38 tasks.
                self.issue['labels']=[{'name':'clawsweeper:source-repro'}]
                self.assertEqual(scan.vet(cfg,cfg['upstream'],self.issue)[1],'upstream triage verdict is not queueable')
                self.issue['labels']=[{'name':name} for name in cfg['triage_ready_labels']]
                self.assertTrue(scan.vet(cfg,cfg['upstream'],self.issue)[0])
        # Repositories without a triage bot are unaffected.
        self.assertFalse(scan.triage_declined({},{'clawsweeper:source-repro'}))
        self.agent.assert_not_called()

    def test_positive_upstream_triage_ends_age_wait_but_preserves_claim_and_pr_checks(self):
        cfg=scan.REPOS['openclaw']
        self.issue['labels']=[{'name':name} for name in cfg['triage_ready_labels']]
        self.cfg['judge_issue_triage']=False
        with patch.object(scan,'age_hours',return_value=8/60),patch.object(intent,'is_claim',return_value=(False,'')):
            self.assertTrue(scan.vet(cfg,cfg['upstream'],self.issue)[0])
            with patch.object(scan,'linked_prs',return_value=['PR#2']):
                self.assertIn('already has PR',scan.vet(cfg,cfg['upstream'],self.issue)[1])
            with patch.object(scan,'claimants',return_value=['another-contributor']):
                self.assertIn('claimed by',scan.vet(cfg,cfg['upstream'],self.issue)[1])
            self.issue['labels'].append({'name':'clawsweeper:no-new-fix-pr'})
            self.assertIn('excluded label',scan.vet(cfg,cfg['upstream'],self.issue)[1])
            self.issue['labels']=[]
            self.assertIn(watch.MIN_AGE_MARK,scan.vet(cfg,cfg['upstream'],self.issue)[1])
        self.agent.assert_not_called();self.http.assert_not_called()

    def test_bot_discussion_does_not_inflate_or_invalidate_author_claim_check(self):
        self.cfg['judge_issue_triage']=False
        rt.setmeta('judge_usage',[])
        self.issue['comments']=1
        comments=[{'user':{'login':'triage[bot]'},'body':'Automated assessment. '*1200,
                   'created_at':'2026-10-10T00:00:00Z'}]
        def answer(request,**kwargs):
            payload=json.loads(request.data)
            self.assertNotIn('Automated assessment',payload['messages'][1]['content'])
            claim='I have implemented' in payload['messages'][1]['content']
            return io.BytesIO(json.dumps({'choices':[{'message':{'content':json.dumps(
                {'claim':claim,'why':'author claim' if claim else 'report only'})}}],
                'usage':{'total_tokens':400}}).encode())
        self.http.side_effect=answer
        with patch.object(scan,'claimants',side_effect=self.real_claimants),\
             patch.object(scan,'gh',side_effect=lambda *a,**k:json.dumps([comments])):
            self.assertTrue(self.eligible()[0])
            comments[0]['body']+=' New bot status.'
            self.assertTrue(self.eligible()[0]);self.assertEqual(self.http.call_count,1)
            comments.append({'user':{'login':'contributor'},'body':'I have implemented the fix.',
                             'created_at':'2026-10-10T00:00:00Z'})
            with patch.object(scan,'_claim_went_cold',return_value=False):
                self.assertFalse(self.eligible()[0])
        self.assertEqual(self.http.call_count,2);self.agent.assert_not_called()

    def test_lightweight_admission_still_blocks_tail_claims(self):
        self.cfg['judge_issue_triage']=False
        self.test_claim_at_end_of_long_report_stops_before_checkout()

    def test_classifier_wait_migration_preserves_spending_and_other_holds(self):
        self.cfg['judge_issue_triage']=False
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='triage_wait',result='screening budget reached; retain pending work'")
            db.execute("INSERT INTO calls VALUES (?,'codex')",(time.time(),))
        rt.task_state(self.ident,retry_after=time.time()+900,screening_requests={'old':1})
        watch.retain_for_vetting('comfyui',{'number':1,'createdAt':'2026-10-01T00:00:00Z'})
        rows=watch.pending_vet();rows['comfyui']['1'].update(reason='judge triage pending: QUESTION',retry_after=9999999999)
        rows['comfyui']['2']={'reason':'judge authentication unavailable','retry_after':9999999999}
        watch.save_pending_vet(rows)
        watch.migrate_issue_classification_waits()
        state=rt.task_state(self.ident)
        self.assertEqual(state['retry_after'],0);self.assertEqual(state['screening_requests'],{'old':1})
        self.assertEqual(watch.pending_vet()['comfyui']['1']['retry_after'],0)
        self.assertEqual(watch.pending_vet()['comfyui']['2']['retry_after'],9999999999)
        with rt.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT status FROM tasks').fetchone()[0],'triage_wait')
        rt.task_state(self.ident,retry_after=12345)
        watch.migrate_issue_classification_waits()
        self.assertEqual(rt.task_state(self.ident)['retry_after'],12345)

    def test_auth_unavailability_does_not_become_an_admission_approval(self):
        with patch.object(intent,'_ask_remote',side_effect=rt.JudgeDeferred('judge authentication unavailable')):
            with self.assertRaises(rt.JudgeDeferred):self.eligible()
        self.agent.assert_not_called()

    def test_provider_free_quota_exhaustion_requires_worker_screening_and_keeps_claims(self):
        intent.RETIRED.write_text(json.dumps({'fixture':{
            'retired':True,'why':'HTTP 403 Free quota exhausted'}}))
        ok,_,extra=scan.vet_candidate({},'Comfy-Org/ComfyUI',self.issue)
        self.assertTrue(ok);self.assertTrue(extra['screening_required'])
        self.agent.assert_not_called();self.http.assert_not_called()
        self.assertTrue(self.eligible()[0]);self.assertEqual(self.agent.call_count,1)
        self.issue['body']+=' I have implemented the fix and will open a PR.'
        self.assertFalse(self.eligible()[0]);self.assertEqual(self.agent.call_count,2)
        self.http.assert_not_called()
        self.assertFalse(rt.task_state(self.ident).get('generation_started'))

    def test_other_retirement_and_missing_free_protection_do_not_enable_fallback(self):
        for reason in ['HTTP 404 ModelNotFound','ValueError','HTTP 403 Free quota exhausted']:
            intent.RETIRED.write_text(json.dumps({'fixture':{'retired':True,'why':reason}}))
            with self.subTest(reason=reason):
                protection=[] if 'Free quota' in reason else ['fixture']
                with patch.object(model_budget,'free_models',return_value=protection):
                    with self.assertRaises(rt.JudgeDeferred):self.eligible()
        self.agent.assert_not_called();self.http.assert_not_called()

    def test_provider_exhaustion_does_not_override_authentication_cooldown(self):
        intent.RETIRED.write_text(json.dumps({'fixture':{
            'retired':True,'why':'HTTP 403 Free quota exhausted'}}))
        rt.setmeta('judge_auth_until',time.time()+900)
        with self.assertRaisesRegex(rt.JudgeDeferred,'authentication cooldown'):self.eligible()
        self.agent.assert_not_called();self.http.assert_not_called()

    def test_old_generic_outage_rechecks_once_preserving_other_holds_and_spending(self):
        old='judge unavailable after bounded attempts; retain pending work'
        rows={'comfyui':{'1':{'reason':old,'retry_after':9999999999},
                         '2':{'reason':'judge authentication unavailable','retry_after':9999999999}},
              'firecrawl':{'3':{'reason':old,'retry_after':9999999999}}}
        watch.save_pending_vet(rows)
        with rt.db() as db:db.execute("INSERT INTO calls VALUES (?,'codex')",(time.time(),))
        watch.migrate_free_quota_waits()
        current=watch.pending_vet()
        self.assertEqual(current['comfyui']['1']['retry_after'],0)
        self.assertEqual(current['comfyui']['2'],rows['comfyui']['2'])
        self.assertEqual(current['firecrawl'],rows['firecrawl'])
        current['comfyui']['1']['retry_after']=12345;watch.save_pending_vet(current)
        watch.migrate_free_quota_waits()
        self.assertEqual(watch.pending_vet()['comfyui']['1']['retry_after'],12345)
        with rt.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT status FROM tasks').fetchone()[0],'running')

    def test_unavailable_judge_is_visible_in_admission_health(self):
        watch.save_pending_vet({'comfyui':{'1':{
            'reason':'judge unavailable after bounded attempts; retain pending work'}}})
        self.assertEqual(admission_health.status()['pending_reasons'],{'judge_unavailable':1})

    def test_screening_obeys_shared_and_own_budgets_without_charging_generation(self):
        self.cfg['codex_screening_per_5h']=1
        self.assertTrue(self.eligible()[0])
        self.issue['body']+=' Newly reported detail.'
        with self.assertRaisesRegex(rt.JudgeDeferred,'screening budget'):self.eligible()
        self.assertEqual(len(rt.getmeta('codex_screening_calls')),1)
        self.assertFalse(rt.task_state(self.ident).get('generation_started'))
        with rt.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)

    def test_screening_reserves_room_for_code_and_independent_review(self):
        self.cfg['codex_sessions_per_5h']=3
        with rt.db() as db:db.execute("INSERT INTO calls VALUES (?,'codex')",(time.time(),))
        with self.assertRaisesRegex(rt.JudgeDeferred,'reserved for coding'):self.eligible()
        with rt.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],1)

    def test_disabled_repo_cannot_spend_fallback_calls(self):
        self.task['repo']='firecrawl'
        with screening.worker(self.task,'firecrawl'):
            with self.assertRaisesRegex(rt.JudgeDeferred,'quota disabled'):
                screening.ask(intent.SYSTEM,'I am working on the fix',rt.JudgeDeferred('judge token budget reached'))
        with rt.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM calls').fetchone()[0],0)

    def test_duplicate_discovery_preserves_backoff_and_concurrent_new_record(self):
        watch.retain_for_vetting('comfyui',{'number':1,'createdAt':'2026-10-01T00:00:00Z'})
        old=watch.pending_vet();old['comfyui']['1']['retry_after']=9999999999;watch.save_pending_vet(old)
        before=watch.pending_vet();changed=json.loads(json.dumps(before));del changed['comfyui']['1']
        watch.retain_for_vetting('comfyui',{'number':1,'createdAt':'2026-10-01T00:00:00Z'})
        self.assertEqual(watch.pending_vet()['comfyui']['1']['retry_after'],9999999999)
        watch.retain_for_vetting('comfyui',{'number':2,'createdAt':'2026-10-02T00:00:00Z'})
        watch.save_pending_vet(changed,before)
        self.assertEqual(set(watch.pending_vet()['comfyui']),{'2'})

    def test_discovery_runs_while_coding_is_unavailable_and_never_judges(self):
        with patch.object(rt,'lock',return_value=contextlib.nullcontext()),\
             patch.object(rt,'ready',side_effect=AssertionError('Discovery must not depend on coding health')),\
             patch.object(watch,'load_seen',return_value={'comfyui':[1]}),patch.object(watch,'save_seen'),\
             patch.object(watch,'sweep') as sweep:
            local_service.discover(once=True)
        self.assertFalse(sweep.call_args.kwargs['vetting']);self.agent.assert_not_called()

    def test_stalled_health_distinguishes_live_process_from_admission(self):
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='skipped'")
            db.execute("INSERT INTO calls VALUES (?,'codex')",(time.time()-7200,))
        watch.retain_for_vetting('comfyui',{'number':2,'createdAt':'2026-10-02T00:00:00Z'})
        self.assertTrue(rt.ready()[0]);self.assertEqual(admission_health.status()['state'],'stalled')
    def test_queued_budget_wait_is_not_reported_as_active_production(self):
        with rt.db() as db:
            db.execute("UPDATE tasks SET status='queued'")
            db.executemany("INSERT INTO calls VALUES (?,'codex')",[(time.time(),)]*44)
        with patch.object(model_budget,'queue_ready',return_value=False):
            health=admission_health.status()
        self.assertEqual(health['state'],'budget_wait');self.assertEqual(health['running_tasks'],0)
        self.assertGreater(health['queued_tasks'],0);self.assertEqual(health['codex_calls_5h'],44)

    def test_empty_queue_exposes_exhausted_repo_budget_without_spending_or_reset(self):
        with rt.db() as db:db.execute("UPDATE tasks SET status='skipped'")
        budget={'date':time.strftime('%Y-%m-%d',time.gmtime()),'used':{'openclaw':10,'hermes':16}}
        rt.setmeta('dispatch_budget',budget)
        health=admission_health.status()
        self.assertEqual(health['state'],'waiting');self.assertEqual(health['running_tasks'],0)
        self.assertEqual(health['task_start_limits_reached'],
                         {'openclaw':{'used':10,'limit':10},'hermes':{'used':16,'limit':16}})
        self.assertTrue(health['warning']);self.assertEqual(rt.getmeta('dispatch_budget'),budget)
        self.agent.assert_not_called();self.http.assert_not_called()

    def test_unresolved_recent_handoff_is_visible_with_empty_queue(self):
        with rt.db() as db:db.execute("UPDATE tasks SET status='validation_wait'")
        health=admission_health.status()
        self.assertEqual(health['state'],'waiting')
        self.assertEqual(health['recent_wait_tasks_24h'],{'validation_wait':1})
        with rt.db() as db:db.execute("UPDATE tasks SET repo='firecrawl'")
        self.assertEqual(admission_health.status()['state'],'idle')

    def test_adk_approval_with_technical_limit_retains_vetoes(self):
        issue = dict(self.issue, comments=1, assignees=[{'login':'chelsealong'}])
        approval = {'id':42, 'author_association':'COLLABORATOR',
                    'body':"@chelsealong, go ahead. Please don't add a `models/…` pattern."}
        with patch.object(scan,'gh',return_value=json.dumps([[approval]])):
            self.assertTrue(scan.coordination_allowed('google/adk-python',issue))
            self.assertFalse(scan.coordination_allowed('google/adk-python',dict(issue,assignees=[])))
        for refusal in ["do not submit", "don't open a PR", "please wait", "already in review internally"]:
            veto = dict(approval,body='@chelsealong '+refusal)
            with patch.object(scan,'gh',return_value=json.dumps([[approval,veto]])):
                self.assertFalse(scan.coordination_allowed('google/adk-python',issue))

    def test_adk_assignee_search_without_comment_and_assignment_required_through_publish(self):
        import adk_followup as adk
        spec=importlib.util.spec_from_file_location('assignment_search',Path(__file__).with_name('watch-prs.py'))
        watcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(watcher)
        item={'repository':{'nameWithOwner':adk.REPO}, 'number':8618,
              'assignees':{'nodes':[{'login':'chelsealong'}]}, 'comments':{'nodes':[]},'labels':{'nodes':[]}}
        def search(args):
            nodes = [item] if 'assignee:chelsealong' in args[-1] else []
            return json.dumps({'data':{'search':{'nodes':nodes}}})
        self.issue.update(number=8618,assignees=item['assignees']['nodes'])
        with patch.object(watcher,'upstreams',return_value=[adk.REPO]),patch.object(scan,'gh',side_effect=search):
            issues=watcher.claimed_issues()
            self.assertEqual(len(issues),1)
        with patch.object(codex_worker,'api',side_effect=lambda p:[] if 'matching-refs' in p else self.issue):
            # An older offer to help without any previous task is not a completed fix.
            issues[0]['comments']['nodes'] = [{'id':'offer','author':{'login':'chelsealong'},
                'createdAt':'2026-12-01T12:00:00Z','body':'May I work on this?'}]
            adk.observe(issues[0],{})
            adk.observe(issues[0],{})
        with rt.db() as db:
            tasks=db.execute("SELECT * FROM tasks WHERE repo='adk'").fetchall()
        self.assertEqual(len(tasks),1)
        self.assertEqual(tasks[0]['status'],'queued')
        for users in ([],[{'login':'somebody'}],[{'login':'chelsealong'},{'login':'someone'}]):
            self.issue['assignees']=users
            self.assertEqual(codex_worker.fix_eligible('adk',scan.REPOS['adk'],8618,dict(tasks[0])),
                             (False,'ADK assignment changed'))
        self.agent.assert_not_called()

    def test_assigned_tox_continuation_is_once_only_and_fails_closed(self):
        import adk_followup as adk
        import task_recovery
        self.issue.update(number=8618,assignees=[{'login':'chelsealong'}])
        with rt.db() as db:
            db.execute("UPDATE tasks SET repo='adk',number=8618,status='blocked',result=? WHERE id=?",
                       ('tox failed on original source', self.ident))
            task=dict(db.execute("SELECT * FROM tasks WHERE id=?",(self.ident,)).fetchone())
        state=rt.task_state(self.ident,terminal=True,base='a'*40,attempt=1,patch_digest='b'*64,
                            phase='blocked',last_execution_phase='generation')
        for change in (dict(status='human_wait'),dict(result='tox failed on baseline, human review required'),
                       dict(result='tox failed'),dict(repo='hermes')):
            self.assertFalse(adk.retry_candidate({**task,**change},state))
        evidence=rt.DATA/'evidence'
        evidence.mkdir()
        bundle=evidence/f'{self.ident}-1.json'
        self.assertEqual(adk.route(8618,task),'missing_evidence')
        bundle.write_text(json.dumps({'execution':state,'diff':'retained'}))
        with patch.object(task_recovery,'optional_api',return_value=None) as remote, \
             patch.object(codex_worker,'prs_for_branch',return_value=[]) as prs, \
             patch.object(scan,'linked_prs',return_value=[]) as links, \
             patch.object(codex_worker,'api') as api:
            api.return_value={'sha':'a'*40}
            self.assertEqual(adk.route(8618,task),'waiting_for_main')
            api.side_effect=lambda path: ({'sha':'c'*40} if 'commits/main' in path else
                    [] if 'matching-refs' in path else self.issue)
            remote.return_value={'ref':'exists'}
            self.assertEqual(adk.route(8618,task),'publication_hold')
            remote.return_value=None
            prs.return_value=[{'number':7}]
            self.assertEqual(adk.route(8618,task),'publication_hold')
            prs.return_value=[]
            for duplicate in (['?unknown:timeout'],['PR#42']):
                links.return_value=duplicate
                self.assertEqual(adk.route(8618,task),'linked_pr_or_unknown')
            links.return_value=[]
            self.assertEqual(adk.route(8618,task),'queued')
            self.assertEqual(adk.route(8618,task),'held')
            self.assertEqual(rt.task_state(self.ident)['resume_progress']['base'],'a'*40)
            self.assertTrue(adk.requires_assignment(task))
            with rt.db() as db:
                row=db.execute("SELECT status,attempts FROM tasks WHERE id=?",(self.ident,)).fetchone()
                self.assertEqual(tuple(row),('queued',1))
        self.agent.assert_not_called()
        self.http.assert_not_called()

    def test_mentioned_issue_uses_read_only_codex_once_and_never_pr_publisher(self):
        import adk_followup as adk
        now='2026-12-12T01:10:23Z'
        self.issue.update(number=8618)
        body='@chelsealong are you still working on this?'
        c={'id':'evt','author':{'login':'person'},'body':body,'updatedAt':now}
        item={'number':8618,'assignees':{'nodes':[]},'comments':{'nodes':[c]}}
        adk.observe(item,{})
        adk.observe(item,{})
        with rt.db() as db:
            rows=db.execute("SELECT * FROM tasks WHERE kind='respond'").fetchall()
        self.assertEqual(len(rows),1)
        task=dict(rows[0])
        remote={'node_id':'evt','user':{'login':'person'},'updated_at':now,'body':body}
        with patch('pr_followup.comments',return_value=[remote]),patch('pr_followup.publish') as publish, \
             patch.object(codex_worker,'finish') as finish:
            remote['updated_at']='later'
            codex_worker.process_one(task)
            self.agent.assert_not_called()
            remote['updated_at']=now
            self.agent.side_effect=None
            self.agent.return_value={'needs':'REPLY','draft':'Thanks for checking.'}
            with patch('builtins.print') as warning:
                codex_worker.process_one(task)
                warning.assert_called_once()
            self.assertTrue(self.agent.call_args.kwargs['read_only'])
            self.assertEqual(finish.call_args.args[1],'blocked')
            self.assertEqual(rt.getmeta(f"followup:discussion:{task['id']}")['draft'],'Thanks for checking.')
            publish.assert_not_called()
        self.http.assert_not_called()

    def test_capture_only_retains_assignment_without_work_and_reports_in_parent(self):
        import adk_followup as adk
        item={'number':8618,'assignees':{'nodes':[{'login':'chelsealong'}]},'labels':{'nodes':[]},
              'comments':{'nodes':[{'id':'evt','updatedAt':'b','body':'@chelsealong ?','author':{'login':'person'}}]}}
        with patch.object(rt,'room',side_effect=AssertionError('no work while paused')),patch('builtins.print') as emit:
            adk.observe(item,{},capture_only=True)
            emit.reset_mock()
            adk.report()
            adk.report()
            emit.assert_called_once()
            self.assertIn('https://github.com/google/adk-python/issues/8618',emit.call_args.args[0])
        self.agent.assert_not_called()
        self.http.assert_not_called()

    def test_assignment_bypasses_judge_and_slots_without_publication(self):
        spec=importlib.util.spec_from_file_location('assignment_watcher',Path(__file__).with_name('watch-prs.py'))
        watcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(watcher)
        issue={'_repo':'google/adk-python','_is_issue':True,'number':8618,
               'assignees':{'nodes':[{'login':'chelsealong'}]},
               'labels':{'nodes':[{'name':'stale'}]},
               'comments':{'nodes':[{'id':'event','author':{'login':'maintainer'},'updatedAt':'a'}]}}
        key='google/adk-python#8618'
        seen={key:{'ids':[],'responses':{},'judge_wait':{'event@a':{'retry_after':time.time()+3600}}}}
        with rt.db() as db:
            db.execute("UPDATE tasks SET repo='adk',number=8618,status='blocked' WHERE id=?",(self.ident,))
        with patch.object(watcher,'open_prs',return_value=[]),patch.object(watcher,'claimed_issues',return_value=[issue]), \
             patch.object(rt,'room',return_value=(False,'queue full')),patch.object(watcher,'dispatch') as dispatch, \
             patch.object(watcher,'actionable',side_effect=AssertionError('no model call')), \
             patch('builtins.print') as emit:
            self.assertEqual(watcher.one_pass(seen),0)
            watcher.one_pass(seen)
            emit.assert_called_once()
            self.assertEqual(rt.getmeta('followup:'+key)['task_status'],'blocked')
            self.assertEqual(seen[key]['judge_wait'],{})
            issue['comments']['nodes'][0]['updatedAt']='b'
            watcher.one_pass(seen)
            self.assertEqual(emit.call_count,2)
            issue['assignees']['nodes']=[{'login':'another'}]
            watcher.one_pass(seen)
            self.assertEqual(rt.getmeta('followup:'+key)['status'],'reassigned')
            dispatch.assert_not_called()
        self.agent.assert_not_called()
        self.http.assert_not_called()

    def test_adk_duplicate_does_not_generate_coordination_request(self):
        with patch.object(scan,'linked_prs',return_value=['PR#2']),patch.object(scan,'coordination_allowed') as coordinate:
            self.assertFalse(scan.vet({'announce_before_work':True},'google/adk-python',self.issue)[0])
        coordinate.assert_not_called()
        self.assertEqual(rt.getmeta('coordination:google/adk-python#1')['status'],'not_needed')

    def test_adk_valid_coordination_is_visible_and_never_sent(self):
        self.assertFalse(scan.vet({'announce_before_work':True},'google/adk-python',self.issue)[0])
        requests=admission_health.status()['coordination_requests']
        self.assertEqual(len(requests),1);self.assertEqual(requests[0]['delivery'],'not_sent')
        self.assertIn('May I work',requests[0]['draft']);self.agent.assert_not_called()

    def test_deferred_feedback_refreshes_source_and_skips_status_before_checkout(self):
        self.task.update(kind='respond',repo='openclaw/openclaw',note=json.dumps({'events':['IC_1@date'],'screening_events':['IC_1@date']}))
        response={'data':{'node':{'body':'I have started the automated review.','issue':{'number':1,'repository':{'nameWithOwner':'openclaw/openclaw'}}}}}
        with patch.object(codex_worker,'run',return_value=json.dumps(response)):
            self.assertFalse(screening.feedback(self.task,'openclaw','openclaw/openclaw'))
        self.assertTrue(self.agent.call_args.kwargs['read_only'])

    def test_deleted_feedback_comment_is_skipped_not_a_task_error(self):
        self.task.update(kind='respond',repo='openclaw/openclaw',note=json.dumps({'events':['IC_1@date'],'screening_events':['IC_1@date']}))
        # gh exits 1 on the NOT_FOUND GraphQL error (recorded from tasks 772 and 1684).
        gone=RuntimeError("gh failed (1): gh: Could not resolve to a node with the global id of 'IC_1'.\n")
        with patch.object(codex_worker,'run',side_effect=gone):
            self.assertFalse(screening.feedback(self.task,'openclaw','openclaw/openclaw'))
        self.agent.assert_not_called()
        with patch.object(codex_worker,'run',side_effect=RuntimeError('gh failed (1): HTTP 502')):
            with self.assertRaisesRegex(RuntimeError,'HTTP 502'):
                screening.feedback(self.task,'openclaw','openclaw/openclaw')

    def test_failed_screening_response_is_not_repeated_forever(self):
        def fail(*args,**kwargs):
            self.fake_agent(*args,**kwargs)
            raise RuntimeError('Lost model response')
        self.agent.side_effect=fail
        with self.assertRaisesRegex(RuntimeError,'Lost model response'):self.eligible()
        self.agent.side_effect=self.fake_agent
        with self.assertRaisesRegex(rt.JudgeDeferred,'manual assessment'):self.eligible()
        self.assertEqual(self.agent.call_count,1)


if __name__=='__main__':unittest.main()
