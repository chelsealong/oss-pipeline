"""Bounded resumption, remote reconciliation and exact-patch human handoff.

No model calls or public comments. A wait never waives upstream requirements.
"""
import base64
import hashlib
import json
from pathlib import Path
import re
import time
import runtime as rt
import repo_limits

WAIT_STATES=('capacity_wait','human_wait','validation_wait','execution_wait')

def publication_contract_regression(task, state):
    """Only the three audited unpublished attempts; no generic retry of blocks."""
    evidence = {
        1758: ('fix', 'openclaw', 197015, 'c5d53d03802bb9aa6562c222aa0668ee138b2f9c',
               '7f2ff44b83a8655599151250f9a7075241747c4dfa1fcda67d911014b84ad353', 'rereview'),
        1772: ('respond', 'github/spec-kit', 5391, '9ddb34e34a1c760c4a19c2f1d8510801d5bd7ed3',
               '4fe941f9761d7c805b686c0f14d68074129e92774dc46d8f1d318e3c3378b353', 'generation'),
        1787: ('fix', 'openclaw', 197532, '36afa92b2370c23bfd64d3f4a6f1b3aab68fd300',
               'bd40ca61ddb7ed55a9c37a77fe8173979073dde3865013201fb6fb00f5930bb3', 'rereview'),
    }
    expected = evidence.get(task.get('id'))
    return bool(expected and task['status']=='blocked' and task['attempts']==1
        and not state.get('publication_contract_repaired') and not state.get('publication_started')
        and (task['kind'],task['repo'],task['number'],state.get('base'),state.get('patch_digest'),
             state.get('last_execution_phase',state.get('phase')))==expected)

def adk_tox_regression(task, state):
    """Only the five audited CrewAI/XDG failures, once, with exact evidence."""
    evidence = {
        2116: (8376, 2, '03725e8c67ca27b2c07569797a0c18e867e0b217',
               '30809ecf1858634f60504bb356d0ddd9703c6606238c6cc8821faefc5b726a14'),
        2123: (8384, 1, '03725e8c67ca27b2c07569797a0c18e867e0b217',
               'a483997bfacfffc782800b1bd45e59cba6c069e02f8d203f7acb7ed19ab6d6dc'),
        2127: (8398, 1, '03725e8c67ca27b2c07569797a0c18e867e0b217',
               '0c597cda709c688e3816efa10d4c0fbab5298e29e57d9a6975d769e3475673e6'),
        2134: (8419, 1, '03725e8c67ca27b2c07569797a0c18e867e0b217',
               'c2b7e4ef9984b83bc4c00f42377391a2263cd3e2ee96df152c820935b80dfb03'),
        2135: (8417, 1, '03725e8c67ca27b2c07569797a0c18e867e0b217',
               '67c9287f29b42d1482f85acb506cb62d415fa19227342fbd6703f6d172656228'),
    }
    expected = evidence.get(task.get('id'))
    return bool(expected and task['kind']=='fix' and task['repo']=='adk'
        and task['status']=='validation_wait'
        and not state.get('adk_tox_repaired') and not state.get('publication_started')
        and state.get('last_execution_phase',state.get('phase'))=='generation'
        and (task['number'],task['attempts'],state.get('base'),state.get('patch_digest'))==expected
        and 'CrewAI' in task.get('result','')
        and '/home/runner/.local/share' in task.get('result',''))


def submission_regression(task,state):
    """Identify audited controller regressions, never approve work."""
    if state.get('publication_started'):return None
    if adk_deadline_regression(task,state):return 'adk_matrix_deadline'
    if publication_contract_regression(task,state):return 'publication_contract'
    if adk_crewai_regression(task,state):return 'adk_crewai_storage'
    if adk_tox_regression(task,state):return 'adk_tox_environment'
    if reply_wording_regression(task,state):return 'reply_wording'
    if reply_evidence_regression(task,state):return 'reply_command_evidence'
    phase=state.get('last_execution_phase',state.get('phase'))
    reason=task.get('result','')
    if (task.get('id')==2116 and task['kind']=='fix' and task['repo']=='adk'
            and task['number']==8376 and task['status']=='human_wait' and task['attempts']==1
            and phase=='generation' and not state.get('coordination_policy_rechecked')
            and state.get('base')=='03725e8c67ca27b2c07569797a0c18e867e0b217'
            and state.get('patch_digest')=='af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc'
            and state.get('coordination_url')=='https://github.com/google/adk-python/issues/8376#issuecomment-7192825551'
            and reason=='HUMAN_REVIEW_REQUIRED: CONTRIBUTING.md says to ask before contributing to issues without a `good first issue` or `help wanted` label. #8376 has neither label. A request was posted on the issue, but no maintainer has answered it. The reported `json.dumps` behavior is still present; no source changes were made while coordination is pending.'):
        # One fresh policy assessment of the observed empty attempt, not an
        # approval and never a generic replay of human-review holds.
        return 'adk_coordination_policy'
    failure=rt.getmeta('runner_failure',{})
    if (task['kind']=='fix' and task['repo']=='openclaw' and task['status']=='validation_wait'
            and phase=='generation' and task['attempts']<3 and state.get('base')
            and not state.get('submission_proof_rechecked')
            and (reason.startswith('VALIDATION_ENVIRONMENT: The isolated runner has no available model credentials or endpoint, so the repository-required live Gateway and model proof')
                 or reason.startswith('VALIDATION_ENVIRONMENT: The isolated CLI proof could not run. `pnpm openclaw sessions cleanup --dry-run --fix-dm-scope --json` stopped during runtime artifact publication because this runner has no systemd user bus.'))):
        # Reassess these precise historical universal-proof assumptions, not
        # actual hardware/signoff requirements. No approval or passing check is
        # inferred; retained patch, eligibility, tests and new review still apply.
        return 'submission_proof_policy'
    if (task['kind']=='fix' and task['repo']=='openclaw' and task['status']=='blocked'
            and phase=='generation' and task['attempts']<3 and state.get('base')
            and not state.get('stale_cap_repaired') and reason.startswith('PR_CAP:')
            and re.search(r'\b18\b',reason) and re.search(r'supplied|assignment',reason,re.I)
            and not re.search(r'\balso\b|lacks|unavailable|permission|CONTRIBUTING|https?://',reason,re.I)):
        return 'stale_prompt_cap'
    if (task['kind']=='fix' and task['status']=='error' and phase in ('review','rereview')
            and task['attempts']<3 and state.get('base') and state.get('reviewed_screenshots')
            and not state.get('screenshot_readback_repaired')
            and reason in ('Published screenshot content does not match independent review',
                           'Published screenshot is not yet readable after bounded reconciliation')):
        return 'screenshot_readback'
    if (task['status']=='validation_wait' and task['repo']=='openclaw' and task['attempts']<=3
            and state.get('base') and not state.get('browser_config_repaired')
            and 'Both system and Playwright Chromium aborted before rendering' in reason):
        return 'browser_config_directory'
    if (task['status']=='validation_wait' and task['repo']=='langfuse' and task['attempts']<=4
            and state.get('base') and not state.get('validation_memory_repaired')
            and 'full web lint' in reason.lower() and '4 GiB Node heap' in reason):
        return 'langfuse_static_memory'
    if (task['status']=='interrupted' and task['repo']=='langfuse' and task['attempts']<=3
            and phase=='validation' and state.get('base') and not state.get('checkpoint_repaired')
            and failure.get('type')=='TimeoutExpired'
            and "'HEAD:refs/heads/codex-state'" in failure.get('reason','')
            and failure.get('at',0)>=state.get('started',float('inf'))):
        return 'checkpoint_resource_failure'
    if (task['kind']=='fix' and task['repo']=='openclaw' and task['status']=='blocked'
            and phase in ('review','rereview') and task['attempts']<=3
            and not state.get('ui_evidence_repaired')
            and 'before/after screenshots' in reason and 'checks found no defect' in reason
            and 'missing submission gate' in reason):
        return 'ui_screenshot_delivery'
    if state.get('submission_repaired'):return None
    if (task['kind']=='fix' and task['repo']=='openclaw' and task['status']=='blocked'
            and phase in ('review','rereview') and task['attempts']<3
            and reason.startswith('review: The mandatory')
            and re.search(r'dead[- ]export',reason,re.I)):
        return 'optional_broad_check'
    if (task['kind']=='respond' and task['status']=='error' and task['attempts']<=3
            and phase=='checkout' and state.get('remote_base') and not state.get('base')
            and reason.strip()=='git failed (128): fatal: shallow file has changed since we read it'):
        return 'unnecessary_main_merge'
    return None


def adk_deadline_regression(task,state):
    """One observed 20-minute timeout after the CrewAI storage repair."""
    return bool(task.get('id')==2127 and task['kind']=='fix' and task['repo']=='adk'
        and task['number']==8398 and task['attempts']==3 and task['status']=='execution_wait'
        and task['result']=="Command 'Codex generation' timed out after 1200 seconds"
        and not state.get('adk_deadline_repaired') and not state.get('publication_started')
        and state.get('adk_crewai_repaired')
        and state.get('last_execution_phase')=='generation'
        and state.get('base')=='bee78e7ce1bc1bfd16cccb0d0f8190ca6d401871'
        and state.get('patch_digest')=='0c597cda709c688e3816efa10d4c0fbab5298e29e57d9a6975d769e3475673e6')


def adk_crewai_regression(task,state):
    original={2116:2,2123:1,2127:1,2134:1,2135:1}.get(task.get('id'))
    if original is None or state.get('adk_crewai_repaired'):return False
    if task['attempts'] not in (original,original+1):return False
    return adk_tox_regression({**task,'attempts':original},
        {k:v for k,v in state.items() if k!='adk_tox_repaired'})


def reply_wording_regression(task,state):
    """One audited text-only dead end; never waive proof or replay publication."""
    return bool(task.get('id')==1988 and task['kind']=='respond'
        and task['repo']=='openclaw/openclaw' and task['number']==202424
        and task['status']=='blocked' and task['attempts']==1
        and not state.get('reply_wording_repaired') and not state.get('publication_started')
        and state.get('last_execution_phase')=='reply-review'
        and state.get('base')==state.get('remote_base')=='b87a161b96050626fac5eb920b08871fcf7b7d7b'
        and state.get('patch_digest')=='af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc')


def reply_evidence_regression(task,state):
    if task.get('attempts')!=2 or state.get('reply_command_evidence_repaired'):return False
    return reply_wording_regression({**task,'attempts':1},
        {k:v for k,v in state.items() if k!='reply_wording_repaired'})


def recover_submission_regressions():
    """One audited retry; preserve patches, attempts, spending and fresh review."""
    from execution_support import retained_progress
    resumed=[]
    with rt.db() as db:
        tasks=[dict(r) for r in db.execute("SELECT * FROM tasks WHERE status IN ('blocked','error','interrupted','validation_wait') OR (id=2116 AND status='human_wait') OR (id=2127 AND status='execution_wait') ORDER BY updated")]
    for task in tasks:
        if repo_limits.disabled(task['repo']):continue
        state=rt.task_state(task['id']);repair=submission_regression(task,state)
        if not repair:continue
        if task['kind']=='fix' and rt.publication_holds().get(task['repo'],0)>time.time():continue
        if state.get('recovery_checked_at',0)>time.time()-900:continue
        path=latest_bundle(task['id'])
        if not path:continue
        payload=json.loads(path.read_text())
        if payload['execution'].get('attempt')!=task['attempts']:continue
        if repair in ('reply_wording','reply_command_evidence'):
            if payload.get('diff') or payload.get('untracked') or payload.get('omitted'):continue
            matcher=reply_wording_regression if repair=='reply_wording' else reply_evidence_regression
            if not matcher(task,payload['execution']):continue
            with rt.db() as db:
                if db.execute('SELECT 1 FROM tasks WHERE kind=? AND repo=? AND number=? AND id>?',
                              ('respond',task['repo'],task['number'],task['id'])).fetchone():continue
            if repair=='reply_command_evidence':
                import work_evidence
                proof=work_evidence.prior_command_evidence(task['id'],task['attempts']+1)
                if not any(c['base']==state['base'] and c['patch_digest']==state['patch_digest']
                           and c['exit_code']==0 and c['output'].strip()
                           and 'commands.list' in c['command']+'\n'+c['output'] for c in proof['commands']):continue
        if repair=='adk_coordination_policy':
            if payload.get('diff') or payload.get('untracked'):continue
            if submission_regression(task,payload['execution'])!=repair:continue
        if repair=='adk_tox_environment':
            if not retained_progress(task) or not adk_tox_regression(task,payload['execution']):continue
        if repair=='adk_crewai_storage':
            if not retained_progress(task) or not adk_crewai_regression(task,payload['execution']):continue
        if repair=='adk_matrix_deadline':
            if not retained_progress(task) or not adk_deadline_regression(task,payload['execution']):continue
        if repair=='publication_contract':
            # Resume only complete source evidence in a fresh checkout. Ignored
            # build artifacts/retained dist locks are not restored or deleted.
            if not retained_progress(task):continue
            if not publication_contract_regression(task,payload['execution']):continue
            if task['kind']=='respond':
                with rt.db() as db:
                    if db.execute('SELECT 1 FROM tasks WHERE kind=? AND repo=? AND number=? AND id>?',
                                  ('respond',task['repo'],task['number'],task['id'])).fetchone():continue
        if repair in ('optional_broad_check','ui_screenshot_delivery','checkpoint_resource_failure','langfuse_static_memory','browser_config_directory','screenshot_readback','submission_proof_policy') and not retained_progress(task):continue
        if repair=='unnecessary_main_merge':
            if payload.get('diff') or payload.get('untracked') or payload.get('files') or payload['execution'].get('base'):continue
            with rt.db() as db:
                if db.execute('SELECT 1 FROM tasks WHERE kind=? AND repo=? AND number=? AND id>?',
                              ('respond',task['repo'],task['number'],task['id'])).fetchone():continue
        rt.task_state(task['id'],recovery_checked_at=time.time())
        try:
            if repair=='stale_prompt_cap':
                import codex_worker as worker
                key,cfg=worker.configs(task)
                if not worker.cap_ok(key,cfg.get('implements_in') or cfg['upstream'])[0]:continue
            if repair=='screenshot_readback':
                import screenshot_evidence
                for item in state['reviewed_screenshots']:
                    screenshot_evidence.read_uploaded(item)
            ok,why=audited_unpublished(task)
            rt.setmeta(f"recovery_audit:{task['id']}",{'at':time.time(),'safe':ok,'reason':why,'repair':repair})
            if ok and requeue(task,repair=repair):resumed.append(task['id'])
        except Exception as error:
            rt.setmeta(f"submission_recovery:{task['id']}",{'at':time.time(),'error':str(error)[:350]})
    if resumed:rt.checkpoint()
    return resumed

def recover_shallow_merge_errors():
    """Once-only recovery of the pre-model false-conflict checkout regression."""
    import codex_worker as worker
    changed=[]
    old_error='Current upstream conflicts with PR branch; manual conflict resolution required'
    with rt.db() as db:
        tasks=[dict(r) for r in db.execute("SELECT * FROM tasks WHERE kind='respond' AND status='error' AND result=?",(old_error,))]
    for task in tasks:
        if repo_limits.disabled(task['repo']):continue
        state=rt.task_state(task['id'])
        if (state.get('merge_history_repaired') or state.get('publication_started') or state.get('base')
                or state.get('last_execution_phase')!='checkout'):continue
        paths=sorted((rt.DATA/'evidence').glob(f"{task['id']}-*.json"),key=lambda p:int(p.stem.split('-')[-1]))
        bundles=[(p,json.loads(p.read_text())) for p in paths]
        if not bundles or any(b['execution'].get('publication_started') for _,b in bundles):continue
        current=bundles[-1][1]
        if (current['execution'].get('attempt')!=task['attempts'] or current.get('files')
                or current.get('diff') or current.get('untracked') or current['execution'].get('base')):continue
        previous=[b for _,b in bundles[:-1] if b['execution'].get('base')]
        if not previous:continue
        expected=previous[-1]['execution'].get('remote_base') or previous[-1]['execution']['base']
        with rt.db() as db:
            if db.execute('SELECT 1 FROM tasks WHERE kind=? AND repo=? AND number=? AND id>?',
                          ('respond',task['repo'],task['number'],task['id'])).fetchone():continue
        try:
            _,cfg=worker.configs(task);pr=worker.response_context(cfg.get('implements_in') or cfg['upstream'],task['number'])
            if pr['head']['sha']!=expected:continue
            with rt.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if not rt._room(db,'respond',task['repo'])[0]:continue
                live=db.execute('SELECT * FROM tasks WHERE id=?',(task['id'],)).fetchone()
                if live['status']!='error' or live['updated']!=task['updated']:continue
                state.update(merge_history_repaired={'at':time.time(),'checkout_attempt':task['attempts'],
                    'verified_head':expected},remote_base=expected,phase='queued',terminal=False,retry_after=0)
                rt._putmeta(db,f"task:{task['id']}",state)
                # Keep attempt IDs and the entire spending ledger. The failed
                # checkout made no model call; this allows one actual retry,
                # not a reset of prior coding attempts or publication markers.
                db.execute("UPDATE tasks SET status='queued',updated=? WHERE id=?",(time.time(),task['id']))
            changed.append(task['id'])
        except Exception as error:
            rt.setmeta(f"merge_history_recovery:{task['id']}",{'at':time.time(),'error':str(error)[:350]})
    if changed:rt.checkpoint()
    return changed


def migrate_model_retries():
    """Apply the deadline repair to retries left queued by the old deployment."""
    import execution_support
    changed=[]
    with rt.db() as db:
        tasks=[dict(row) for row in db.execute("SELECT * FROM tasks WHERE status='retry_wait'")]
    for task in tasks:
        state=rt.task_state(task['id'])
        if state.get('publication_started') or state.get('timeout_continuations'):continue
        if not re.search(r"Command 'Codex .*' timed out",task.get('result','')):continue
        progress=execution_support.retained_progress(task)
        if progress and task['attempts']<3:
            rt.task_state(task['id'],resume_progress=progress,timeout_continuations=1)
        else:
            with rt.db() as db:
                db.execute("UPDATE tasks SET status='execution_wait' WHERE id=? AND status='retry_wait'",(task['id'],))
            handoff(task)
        changed.append(task['id'])
    if changed:rt.checkpoint()
    return changed

def refresh_publication_holds():
    """Read-only clearance: a newer ordinary PR, never a draft or expired timer."""
    import datetime
    import scan
    import codex_worker as worker
    changed=[]
    for repo in rt.publication_holds():
        if repo_limits.disabled(repo):continue
        with rt.db() as db:
            row=db.execute("""SELECT MAX(updated) AS denied_at FROM tasks WHERE repo=?
                AND kind='fix' AND status='error'
                AND result LIKE '%correct permissions to execute%CreatePullRequest%'""",(repo,)).fetchone()
        denied=row['denied_at'];key='publication_check:'+repo
        last=rt.getmeta(key,{})
        if last.get('denied_at')==denied and last.get('at',0)>time.time()-900:continue
        rt.setmeta(key,{'at':time.time(),'denied_at':denied,'status':'checking'})
        cfg=scan.REPOS.get(repo,{})
        impl=cfg.get('implements_in') or cfg.get('upstream')
        if not impl:continue
        try:
            date=time.strftime('%Y-%m-%d',time.gmtime(denied))
            prs=json.loads(worker.run(['gh','pr','list','--repo',impl,'--author',worker.ME,
                '--state','all','--limit','100','--search','created:>='+date,
                '--json','number,createdAt,isDraft,url']))
            candidates=[pr for pr in prs if pr['isDraft'] is False and
                datetime.datetime.fromisoformat(pr['createdAt'].replace('Z','+00:00')).timestamp()>denied]
            proof=None
            for pr in candidates[:3]:
                pages=json.loads(worker.run(['gh','api','--paginate','--slurp',
                    f'repos/{impl}/issues/{pr["number"]}/timeline']))
                events=[event for page in pages for event in page]
                # A formerly draft PR is not proof that ordinary creation works.
                if any(event.get('event') in ('ready_for_review','converted_to_draft') for event in events):continue
                proof=pr;break
            if proof:
                rt.setmeta('publication_clearance:'+repo,{'at':time.time(),'denied_at':denied,
                    'proof':proof,'method':'newer ordinary PR created by this account'})
                changed.append(repo)
            rt.setmeta(key,{'at':time.time(),'denied_at':denied,'status':'cleared' if proof else 'held'})
        except Exception as error:
            rt.setmeta(key,{'at':time.time(),'denied_at':denied,'status':'held',
                'error':str(error)[:350]})
    if changed:rt.checkpoint()
    return changed

def failed_read(reason):
    # A connection reset alone could have happened during an old push whose
    # publication marker was lost. Require positive clone/fetch evidence.
    from execution_support import github_throttle
    return github_throttle(reason) or bool(re.search(r'Cloning into|\[.*git.*(?:fetch|clone).*timed out',reason,re.I))

def repaired_infrastructure(task,state):
    if state.get('publication_started'):return False
    if (task['status']=='human_wait' and not state.get('policy_gate_rechecked')
            and attestation_only_gate(task.get('result',''))):return True
    reason=task.get('result','')
    phase=state.get('last_execution_phase',state.get('phase'))
    if (task['kind']=='respond' and phase=='checkout' and state.get('remote_base')
            and not state.get('base') and not state.get('response_promisor_repaired')
            and 'could not fetch' in reason and 'from promisor remote' in reason
            and 'upload-pack: not our ref' in reason):
        return True
    if (task['kind']=='fix' and phase=='checkout' and state.get('base') and state.get('resume_progress')
            and reason.startswith('git failed (1): error:')
            and re.search(r'No such file or directory|patch does not apply|patch failed|already exists',reason)):
        return True
    if (task['kind']=='respond' and phase=='checkout' and state.get('remote_base')
            and not state.get('base') and (reason=='PR history exceeds bounded merge-base fetch; retained for follow-up'
                or reason.strip()=='git failed (128): fatal: shallow file has changed since we read it')):
        return True
    if (phase in ('checkout','generation','review','remediation','description-remediation','rereview')
            and re.search(r"No such file or directory: .*?/jobs/\d+/attempt-\d+/work/\.aws",reason)):
        return True
    return (task['kind']=='respond' and bool(state.get('base'))
        and bool(re.search(r'shallow.*(?:merge base|rebas)|rebas.*shallow',reason,re.I|re.S)))

def attestation_only_gate(reason):
    """Request a fresh policy review, never waive a cited upstream requirement."""
    return (bool(re.search(r'HUMAN_REVIEW_REQUIRED:.*context\.json (?:has|contains) no',reason,re.I|re.S))
        and not re.search(r'CONTRIBUTING|AGENTS\.md|README|https?://|policy|requires? human|duplicate|already (?:open|fix)|recovery gap|also |could not|not independently',reason,re.I))

def wait_kind(reason):
    if re.search(r'HUMAN_REVIEW_REQUIRED:|human (?:oversight|verification|review|signoff|sign-off)|maintainer (?:approval|permission)|coordination required',reason,re.I):
        return 'human_wait'
    if re.search(r'VALIDATION_ENVIRONMENT:|browser signoff|browser verification|web app.*(?:not running|down)|Postgres.*unreachable|ClickHouse.*unreachable',reason,re.I):
        return 'validation_wait'
    return 'blocked'

def optional_api(path):
    import codex_worker as worker
    try:return worker.api(path)
    except RuntimeError as error:
        if re.search(r'HTTP 404\b',str(error)):return None
        raise

def latest_bundle(task_id):
    paths=list((rt.DATA/'evidence').glob(f'{task_id}-*.json'))
    return max(paths,key=lambda p:int(p.stem.split('-')[-1])) if paths else None

def approval_for(task_id):
    return rt.getmeta(f'human_approval:{task_id}',{})

def handoff(task):
    """Make an older retained patch reviewable without regenerating or publishing."""
    path=latest_bundle(task['id']);state=rt.task_state(task['id'])
    if path and not state.get('patch_digest'):
        payload=json.loads(path.read_text())
        if payload.get('diff') or payload.get('untracked'):
            import work_evidence
            files={name:base64.b64decode(raw) for name,raw in payload.get('untracked',{}).items()}
            if files and not payload.get('untracked_modes'):
                # Older evidence never captured mode. The reviewable reconstruction
                # explicitly uses non-executable files and requires fresh checks.
                payload['untracked_modes']={name:0o644 for name in files}
                payload['legacy_mode_note']='Original modes unavailable; review reconstructed non-executable files and re-run checks.'
            digest=work_evidence.patch_digest(base64.b64decode(payload.get('diff','')),files,payload.get('untracked_modes'))
            state=rt.task_state(task['id'],patch_digest=digest)
            payload['execution']['patch_digest']=digest
            import work_evidence
            work_evidence.atomic(path,json.dumps(payload,sort_keys=True).encode())
    rt.setmeta(f"followup:task:{task['id']}",{'status':'needs_human','task':task['id'],
        'repo':task['repo'],'number':task['number'],'reason':task['result'],
        'base':state.get('base'),'patch_digest':state.get('patch_digest'),
        'evidence_bundle':path.name+'.enc' if path else None})

def record_approval(task_id,base,digest,reviewer):
    """Called by an explicitly human-triggered control action after patch review."""
    if not reviewer or '[bot]' in reviewer:raise ValueError('A named human reviewer is required')
    with rt.db() as db:
        task=db.execute('SELECT status FROM tasks WHERE id=?',(task_id,)).fetchone()
    if not task or task['status']!='human_wait' or rt.task_state(task_id).get('publication_started'):
        raise ValueError('Only an unpublished task awaiting human review can be approved')
    path=latest_bundle(task_id)
    if path is None:raise ValueError('Retained patch evidence is unavailable')
    payload=json.loads(path.read_text());execution=payload['execution']
    if execution.get('base')!=base or execution.get('patch_digest')!=digest:
        raise ValueError('Approval does not match the retained exact patch')
    if not re.fullmatch(r'[0-9a-f]{40}',base) or not re.fullmatch(r'[0-9a-f]{64}',digest):
        raise ValueError('Invalid base or patch digest')
    if not payload.get('diff') and not payload.get('untracked'):raise ValueError('No patch to review')
    if payload.get('omitted'):raise ValueError('Incomplete patch evidence cannot be approved')
    import work_evidence
    retained=work_evidence.patch_digest(base64.b64decode(payload.get('diff','')),
        {name:base64.b64decode(raw) for name,raw in payload.get('untracked',{}).items()},payload.get('untracked_modes'))
    if retained!=digest:raise ValueError('Retained evidence does not reproduce the reviewed exact patch')
    rt.setmeta(f'human_approval:{task_id}',{'base':base,'patch_digest':digest,
        'bundle':path.name,'bundle_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
        'reviewer':reviewer,'reviewed_at':time.time()})

def restore_approved(task,work,base):
    """Reapply only the exact human-reviewed patch onto its unchanged base."""
    import codex_worker as worker
    approval=approval_for(task['id'])
    if not approval:return None
    if approval['base']!=base:return None
    path=rt.DATA/'evidence'/approval['bundle']
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=approval['bundle_sha256']:
        raise ValueError('Human-reviewed evidence changed')
    payload=json.loads(path.read_text())
    for name in payload.get('untracked',{}):
        target=work/name
        if '.git' in Path(name).parts or not target.resolve().is_relative_to(work.resolve()) or target.exists():
            raise ValueError('Unsafe or conflicting retained file')
    diff=base64.b64decode(payload.get('diff',''))
    if diff:
        patch=work.parent/'human-reviewed.patch';patch.write_bytes(diff)
        worker.git(work,'apply','--check',str(patch));worker.git(work,'apply',str(patch))
    for name,raw in payload.get('untracked',{}).items():
        mode=payload.get('untracked_modes',{}).get(name,0o644)
        if mode not in (0o644,0o755):raise ValueError('Unsafe retained file mode')
        target=work/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(base64.b64decode(raw));target.chmod(mode)
    if worker.fingerprint(work)!=approval['patch_digest']:
        raise ValueError('Restored patch differs from human-reviewed patch')
    return approval

def audited_unpublished(task, *, assigned_retry=False):
    """A failed read/known pre-publication phase and absent remote branch are required."""
    import codex_worker as worker
    state=rt.task_state(task['id'])
    if state.get('publication_started'):return False,'Publication may already have happened'
    paths=list((rt.DATA/'evidence').glob(f"{task['id']}-*.json"))
    if any(json.loads(p.read_text())['execution'].get('publication_started') for p in paths):
        return False,'A prior attempt may already have published'
    read_failure=failed_read(task.get('result',''))
    phase=state.get('last_execution_phase',state.get('phase'))
    known_phase=phase in ('checkout','generation','review','remediation','description-remediation','rereview','validation')
    if assigned_retry:
        import adk_followup
        if not (adk_followup.retry_candidate(task,state) or adk_followup.assignment_skip(task,state)):
            return False,'Missing retained ADK validation failure'
    elif not read_failure and not repaired_infrastructure(task,state) and not submission_regression(task,state) and not (task['status']=='interrupted' and known_phase):
        return False,'No positive evidence of a pre-publication interruption'
    key,cfg=worker.configs(task);impl=cfg.get('implements_in') or cfg['upstream']
    if task['kind']=='respond':
        pr=worker.response_context(impl,task['number'])
        remote_base=state.get('remote_base') or state.get('base')
        return bool(remote_base and pr['head']['sha']==remote_base),'Current PR head must match the retained base'
    branch=f"fix/codex-{key}-{task['number']}"
    remote=optional_api(f'repos/{worker.ME}/{impl.split("/")[1]}/git/ref/heads/{branch}')
    if remote:return False,'Remote branch exists; inspect publication before resuming'
    prs=worker.prs_for_branch(impl,branch)
    if prs:return False,'A remote PR already uses this task branch'
    return True,'Verified pre-publication failure and no remote branch/PR'

def requeue(task,repair=None):
    from execution_support import retained_progress
    progress=retained_progress(task)
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        current=db.execute('SELECT * FROM tasks WHERE id=?',(task['id'],)).fetchone()
        if not current or current['status']!=task['status'] or current['updated']!=task['updated']:return False
        if not rt._room(db,current['kind'],current['repo'])[0]:return False
        state=rt._meta(db,f"task:{task['id']}",{})
        if state.get('publication_started'):return False
        if repair=='adk_reassigned':
            import adk_followup
            if not adk_followup.assignment_skip(current,state):return False
            if state.get('generation_started') and (not progress or progress != state.get('resume_progress')):
                return False
            state['assignment_required']=True
        if repair=='adk_assignment' and (not progress or state.get('assignment_rechecked')
                or progress['base']!=state.get('base') or progress['phase']!='generation'):
            return False
        if current['status']=='human_wait' and repair!='adk_coordination_policy' and not attestation_only_gate(current['result']):
            state['approval_resume']=True
        else:
            if progress:state['resume_progress']=progress
            if current['status']=='human_wait':state['policy_gate_rechecked']=True
        state.update(phase='queued',terminal=False,retry_after=0)
        if repair:
            marker={'ui_screenshot_delivery':'ui_evidence_repaired','checkpoint_resource_failure':'checkpoint_repaired',
                    'adk_coordination_policy':'coordination_policy_rechecked',
                    'adk_assignment':'assignment_rechecked','adk_reassigned':'assignment_rechecked',
                    'adk_tox_environment':'adk_tox_repaired',
                    'adk_crewai_storage':'adk_crewai_repaired',
                    'adk_matrix_deadline':'adk_deadline_repaired',
                    'reply_wording':'reply_wording_repaired',
                    'reply_command_evidence':'reply_command_evidence_repaired',
                    'langfuse_static_memory':'validation_memory_repaired',
                    'browser_config_directory':'browser_config_repaired',
                    'stale_prompt_cap':'stale_cap_repaired',
                    'response_promisor':'response_promisor_repaired',
                    'submission_proof_policy':'submission_proof_rechecked',
                    'publication_contract':'publication_contract_repaired',
                    'screenshot_readback':'screenshot_readback_repaired'}.get(repair,'submission_repaired')
            state[marker]={'at':time.time(),'repair':repair,'attempt':current['attempts']}
        rt._putmeta(db,f"task:{task['id']}",state)
        db.execute("UPDATE tasks SET status='queued',updated=? WHERE id=?",(time.time(),task['id']))
        rt._putmeta(db,f"followup:task:{task['id']}",{'status':'resumed','task':task['id']})
    return True

def reconcile(limit=8):
    """Reconcile outside SQLite transactions; waits consume no queue/model budget."""
    import codex_worker as worker
    resumed=[]
    with rt.db() as db:
        tasks=[dict(r) for r in db.execute("SELECT * FROM tasks WHERE status IN ('capacity_wait','human_wait','validation_wait','error','interrupted','skipped','blocked') ORDER BY updated")]
    checked=0
    for task in tasks:
        if repo_limits.disabled(task['repo']):continue
        state=rt.task_state(task['id']);status=task['status'];reason=task.get('result','')
        # Upgrade historical transient cap skips without generating again.
        if task['kind']=='fix' and status in ('skipped','blocked') and re.search(r'open PR cap|daily PR cap',reason):
            if not state.get('publication_started'):
                with rt.db() as db:db.execute("UPDATE tasks SET status='capacity_wait' WHERE id=? AND status=?",(task['id'],status))
                task['status']=status='capacity_wait'
        if status=='blocked' and wait_kind(reason) in ('human_wait','validation_wait'):
            new=wait_kind(reason)
            with rt.db() as db:db.execute('UPDATE tasks SET status=? WHERE id=? AND status=?',(new,task['id'],status))
            task['status']=status=new
            handoff(task)
        if state.get('recovery_checked_at',0)>time.time()-900:continue
        if status=='human_wait' and not repaired_infrastructure(task,state):
            approval=approval_for(task['id'])
            if not approval or approval.get('base')!=state.get('base') or approval.get('patch_digest')!=state.get('patch_digest'):continue
        if status=='validation_wait':
            # A new validation bootstrap can rescue an old environment block once.
            if task['repo']!='langfuse' or state.get('validation_bootstrap_version')=='1':continue
        repaired=repaired_infrastructure(task,state)
        if repaired and task['kind']=='respond':
            with rt.db() as db:
                newer=db.execute('SELECT 1 FROM tasks WHERE kind=? AND repo=? AND number=? AND id>? LIMIT 1',
                    ('respond',task['repo'],task['number'],task['id'])).fetchone()
            if newer:continue
        if status=='execution_wait':continue
        if status in ('error','interrupted') or repaired:
            if task['attempts']>=3 or state.get('publication_started'):continue
            phase=state.get('last_execution_phase',state.get('phase'))
            if status=='error' and not failed_read(reason) and not repaired:continue
            if status=='interrupted' and phase not in ('checkout','generation','review','remediation','description-remediation','rereview','validation'):continue
        elif status not in WAIT_STATES:continue
        if checked>=limit:break
        checked+=1;rt.task_state(task['id'],recovery_checked_at=time.time())
        try:
            if task['kind']=='fix' and rt.publication_holds().get(task['repo'],0)>time.time():continue
            if status=='capacity_wait':
                key,cfg=worker.configs(task)
                if not worker.cap_ok(key,cfg.get('implements_in') or cfg['upstream'])[0]:continue
            elif status in ('error','interrupted') or repaired:
                ok,why=audited_unpublished(task)
                rt.setmeta(f"recovery_audit:{task['id']}",{'at':time.time(),'safe':ok,'reason':why})
                if not ok:continue
            repair=('response_promisor' if repaired and task['kind']=='respond'
                    and 'from promisor remote' in reason else None)
            if requeue(task,repair=repair):resumed.append(task['id'])
        except Exception as error:
            rt.setmeta(f"followup:task:{task['id']}",{'status':'needs_human','task':task['id'],
                'reason':'Recovery check failed: '+str(error)[:350]})
    if resumed:rt.checkpoint()
    return resumed
