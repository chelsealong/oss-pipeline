"""Offline tests for triage routing, delayed grants and queue recovery."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import codex_worker
import harness_access
import local_service
import runtime as rt
import scan
import watch


class IntakeTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.mock = lambda *args, **kw: stack.enter_context(patch(*args, **kw))
        for obj, attr, value in [
            (rt, 'DATA', self.tmp/'data'), (rt, 'ROOT', self.tmp), (rt, 'CONFIG', self.tmp/'cfg'),
            (watch, 'PENDING_VET', self.tmp/'pending.json'), (watch, 'DEFERRED', self.tmp/'deferred.json'),
            (scan, 'QUEUE', self.tmp), (watch, 'NO_TRIGGER', False),
        ]:
            stack.enter_context(patch.object(obj, attr, value))
        rt.CONFIG.write_text('{"enabled":true,"backend":"codex-cloud","decouple_discovery":true}')
        self.mock('runtime.checkpoint')
        self.mock('watch.log')
        self.mock('runtime.ready', return_value=(True, ''))
        self.mock('watch.already_dispatched', return_value=False)
        self.mock('watch.record_dispatch')
        self.mock('watch.budget_allows', return_value=True)
        self.mock('watch.budget_charge')
        self.enqueue = self.mock('runtime.enqueue', return_value=True)
        self.api = self.mock('scan.gh', side_effect=AssertionError('unexpected network request'))
        self.linked = self.mock('scan.linked_prs', return_value=[])
        self.claimants = self.mock('scan.claimants', return_value=[])
        self.mock('intent.is_claim', return_value=(False, ''))
        self.mock('candidate_budget.requires_replacement', return_value=False)
        self.cfg = scan.REPOS['omnigent']
        self.labels = [{'name':x} for x in ['help wanted','triaged','Bug']]
        self.issue = dict(number=123, state='open', assignees=[{'login':'triager'}],
                          title='Test regression', body='Detailed reproduction. '*10,
                          user={'login':'reporter'}, labels=self.labels, comments=0,
                          created_at='2026-12-20T00:00:00Z', html_url='url')
        self.event = dict(__typename='AssignedEvent', actor={'__typename':'Bot','login':'github-actions'},
                          assignee={'login':'triager'})
        self.live = dict(state='OPEN', author={'login':'reporter'},
                         labels=dict(totalCount=3,nodes=list(self.labels)),
                         assignees=dict(totalCount=1,nodes=[{'login':'triager'}]),
                         timelineItems=dict(nodes=[self.event]))
        self.repo = dict(object=dict(text='triager\nother',isTruncated=False), issue=self.live)

    def graphql(self):
        return json.dumps({'data':{'repository':self.repo}})

    def eligible(self):
        self.api.side_effect = [self.graphql()]
        return scan.vet(self.cfg, self.cfg['upstream'], self.issue)[0]

    def test_discovery_rechecks_new_invitation_once(self):
        node = dict(number=123,labels={'nodes':[]},createdAt=self.issue['created_at'])
        def sweep():
            self.api.side_effect = [json.dumps({'data':{'r0':{'issues':{'nodes':[node]}}}})]
            watch.sweep(['omnigent'],{'omnigent':[123]},5,False,vetting=False)
        with patch('watch.retain_for_vetting') as retain:
            sweep()
            retain.assert_not_called()
            node['labels']['nodes'] = self.labels
            sweep()
            sweep()
            retain.assert_called_once_with('omnigent',node)

    def test_bot_routing_survives_backfill_but_competing_work_still_blocks(self):
        self.api.side_effect = [json.dumps([self.issue,dict(self.issue,labels=self.labels[:2]),
                                            dict(self.issue,pull_request={})])]
        self.assertEqual(scan.search_issues(self.cfg['upstream'],'label:Bug',30),[self.issue])
        self.assertTrue(self.eligible())
        self.claimants.return_value = ['someone']
        self.assertFalse(self.eligible())
        self.claimants.return_value = []
        self.linked.return_value = ['#124']
        self.assertFalse(self.eligible())

    def test_worker_rechecks_assignment_before_publication(self):
        self.mock('codex_worker.api',return_value=self.issue)
        before = self.graphql()
        self.event['actor']['__typename'] = 'User'
        self.api.side_effect = [before,self.graphql()]
        self.assertTrue(codex_worker.fix_eligible('omnigent',self.cfg,123)[0])
        self.assertFalse(codex_worker.fix_eligible('omnigent',self.cfg,123)[0])

    def test_only_single_non_author_maintainer_with_invitation(self):
        for target, changes in [
            (self.event,{'__typename':'UnassignedEvent'}), (self.event,{'assignee':{'login':'other'}}),
            (self.event,{'actor':{'__typename':'Bot','login':'other'}}),
            (self.live,{'state':'CLOSED'}),
            (self.repo['object'],{'text':'someone'}), (self.live['assignees'],{'totalCount':2}),
            (self.issue,{'labels':self.labels[1:]}), (self.issue,{'labels':self.labels+[{'name':'security'}]}),
            (self.issue,{'assignees':[{'login':'triager'},{'login':'other'}]})
        ]:
            with self.subTest(changes=changes), patch.dict(target,changes):
                self.assertFalse(self.eligible())
        self.live['author'] = self.issue['user'] = {'login':'triager'}
        self.assertFalse(self.eligible())
        self.linked.assert_not_called()

    def test_partial_or_changed_metadata_never_becomes_provisional(self):
        rt.CONFIG.write_text('{"backend":"codex-cloud","codex_screening_fallback":true}')
        with patch.dict(self.live,author=None), self.assertRaises(rt.JudgeDeferred):
            self.eligible()
        self.live['labels']['nodes'].pop()
        for failure in [self.graphql(), '{"errors":[{}]}', RuntimeError('timeout')]:
            self.api.side_effect = [failure]
            with self.assertRaises(rt.JudgeDeferred):
                scan.vet_candidate(self.cfg,self.cfg['upstream'],self.issue)
        self.linked.assert_not_called()

    def test_langchain_backfill_and_final_live_grant(self):
        cfg = scan.REPOS['langchain']
        self.issue['assignees'] = []
        self.assertFalse(scan.vet(cfg,cfg['upstream'],self.issue)[0])
        self.linked.assert_not_called()
        self.issue['assignees'] = [{'login':'chelsealong'}]
        self.api.side_effect = [json.dumps([self.issue])]
        self.assertEqual(scan.search_issues(cfg['upstream'],'label:bug',30),[self.issue])
        self.assertIn('assignee=chelsealong',self.api.call_args.args[0])
        queue = self.tmp/'langchain.json'
        queue.write_text(json.dumps({'candidates':[{'number':123}]}))
        grant = self.mock('watch._assignment')
        for state in [None,('closed',['chelsealong'],''),('open',['chelsealong','other'],''),
                      ('open',[],''),('open',['chelsealong'],'')]:
            grant.return_value = state
            self.api.side_effect = [json.dumps(self.issue)]
            self.assertEqual(watch.drain_queues(['langchain']),int(state==('open',['chelsealong'],'')))
        self.enqueue.assert_called_once_with('fix','langchain',123,only_new=True)

    def test_unavailable_queue_recheck_keeps_item_without_dispatch(self):
        queue = self.tmp/'omnigent.json'
        queue.write_text(json.dumps({'candidates':[{'number':123}]}))
        self.api.side_effect = RuntimeError('unavailable')
        self.assertEqual(watch.drain_queues(['omnigent']),0)
        self.assertTrue(json.loads(queue.read_text())['candidates'])
        self.enqueue.assert_not_called()

    def test_room_lost_during_dispatch_retains_discovery(self):
        watch.retain_for_vetting('omnigent',dict(number=123,createdAt=self.issue['created_at']))
        self.mock('runtime.room',side_effect=[(False,''),(True,''),(False,'')])
        self.mock('watch.trigger_fix',return_value=False)
        self.mock('watch.append_candidate')
        self.api.side_effect = [json.dumps(self.issue),self.graphql()]
        watch.recheck_pending_vet(['omnigent'])
        self.api.assert_not_called()
        watch.recheck_pending_vet(['omnigent'])
        self.assertIn('retry_after',watch.pending_vet()['omnigent']['123'])

    def test_partial_scan_preserves_prior_queue_and_rechecks_good_rows(self):
        queue = self.tmp/'omnigent.json'
        queue.write_text('{}')
        self.mock('sys.argv',['local_service.py','watch','--once'])
        self.mock('runtime.lock',return_value=contextlib.nullcontext())
        self.mock('runtime.room',return_value=(False,''))
        self.mock('runtime.publication_holds',return_value={})
        self.mock('watch.load_seen',return_value={})
        self.mock('watch.migrate_screening_waits')
        self.mock('watch.recheck_pending_vet')
        refresh = self.mock('task_recovery.refresh_publication_holds')
        self.mock('scan.scan_repo',return_value={'partial':True,'candidates':[self.issue]})
        with patch.dict(scan.REPOS,{'omnigent':self.cfg},clear=True):
            local_service.main()
        refresh.assert_called_once()
        self.assertEqual(queue.read_text(),'{}')
        self.assertIn('123',watch.pending_vet()['omnigent'])
        self.enqueue.assert_not_called()

    def test_unknown_duplicates_and_temporary_outages_keep_work(self):
        from datetime import datetime, timedelta, timezone
        self.linked.return_value = ['?unknown:timeout']
        self.api.side_effect = [json.dumps(self.issue),self.graphql()]
        watch.retain_for_vetting('omnigent',dict(number=123,createdAt=self.issue['created_at']))
        self.assertEqual(watch.recheck_pending_vet(['omnigent']),0)
        self.assertIn('123',watch.pending_vet()['omnigent'])
        created = (datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        watch.defer('openclaw',124,created)
        self.api.side_effect = RuntimeError('HTTP 503')
        watch.recheck_deferred(['openclaw'])
        self.assertEqual(watch._load_deferred()['openclaw']['124'],created)
        self.enqueue.assert_not_called()

    def test_mixed_assignment_waits_then_records_one_dispatch(self):
        with patch.object(scan,'STATE',self.tmp):
            (self.tmp/'langchain.json').write_text('{"claimed":[123]}')
            grant = self.mock('watch._assignment',return_value=('open',['chelsealong','other'],''))
            self.assertEqual(watch.promote_claims(['langchain']),0)
            grant.return_value = ('open',['chelsealong'],'')
            self.assertEqual(watch.promote_claims(['langchain']),1)
            watch.record_dispatch.assert_called_once_with('langchain',123)
