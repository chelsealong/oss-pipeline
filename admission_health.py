"""Operational admission status; no models, GitHub requests or external alerts."""
import collections
import json
import time
import runtime as rt
import repo_limits


def _pending_restrictions(db, by_repo, task_limits):
    """Explain discovery backlog without making live admission checks."""
    holds = rt.publication_holds()
    precheck = rt.config().get('candidate_capacity_precheck')
    restrictions = {}
    for key, count in by_repo.items():
        if not count:
            continue
        if holds.get(key, 0) > time.time():
            reason = 'ordinary PR creation remains held'
        elif key in task_limits:
            reason = 'daily viable-task budget reached'
        elif precheck:
            # Match candidate_budget.admission's 60s cache. Missing, stale or
            # failed lookups cannot establish a cap and must not hide a stall.
            cached = rt._meta(db, 'candidate_capacity:' + key, {})
            if not isinstance(cached, dict) or cached.get('allowed') is not False:
                continue
            at = cached.get('at')
            reason = cached.get('reason')
            if (type(at) not in (int, float) or not 0 <= time.time() - at < 60
                    or reason not in ('daily PR cap', f'{key} open PR cap ({repo_limits.open_pr_cap(key)})')):
                continue
        else:
            continue
        restrictions[key] = {'count': count, 'reason': reason}
    return restrictions


def status():
    import scan
    import watch
    import model_budget
    limit_5h,limit_24h=model_budget.screening_limits(rt.config())
    now=time.time()
    try:pending=watch.pending_vet()
    except (OSError,ValueError):pending={}
    reasons=collections.Counter();by_repo={}
    for key,items in pending.items():
        if repo_limits.disabled(key) or scan.REPOS.get(key,{}).get('paused'):continue
        by_repo[key]=len(items)
        for item in items.values():
            reason=item.get('reason','awaiting admission')
            category=('judge_unavailable' if 'judge unavailable' in reason or 'judge free quota exhausted' in reason
                      else 'judge_budget' if 'budget' in reason else 'long_context' if 'bounded context' in reason
                      else 'provisional_triage' if 'triage pending' in reason else 'awaiting_admission')
            reasons[category]+=1
    with rt.db() as db:
        active=db.execute("SELECT count(*) FROM tasks WHERE status IN ('queued','running','retry_wait')").fetchone()[0]
        running=db.execute("SELECT count(*) FROM tasks WHERE status='running'").fetchone()[0]
        queued=[dict(row) for row in db.execute("SELECT id FROM tasks WHERE status IN ('queued','retry_wait')")]
        import model_budget
        budget_wait=bool(queued and not running and all(
            not model_budget.queue_ready(db,rt._meta(db,f"task:{row['id']}",{})) for row in queued))
        calls_5h=db.execute("SELECT count(*) FROM calls WHERE kind='codex' AND at>?",(now-18000,)).fetchone()[0]
        latest=db.execute("SELECT max(at) FROM calls WHERE kind='codex'").fetchone()[0]
        waits=db.execute("SELECT count(*) FROM tasks WHERE status='triage_wait'").fetchone()[0]
        coordination=[]
        for row in db.execute("SELECT key,value FROM meta WHERE key LIKE 'coordination:%'"):
            value=json.loads(row['value'])
            if value.get('status')=='needs_human' and value.get('last_checked',0)>now-86400:
                coordination.append({'key':row['key'],**value})
        usage=rt._meta(db,'judge_usage',[])
        spent=sum(x['charged_tokens'] for x in usage if x['at']>now-86400)
        screening=rt._meta(db,'codex_screening_calls',[])
        screenings_5h=sum(x['at']>now-18000 for x in screening)
        screenings_day=sum(x['at']>now-86400 for x in screening)
        dispatch=rt._dispatch_budget(db)
        import candidate_budget
        replacements={key:{'used':dispatch.get('replacement_used',{}).get(key,0),
                           'remaining':candidate_budget.remaining(db,key,dispatch),'limit':maximum}
                      for key,maximum in rt.config().get('no_work_replacement_limits',{}).items()}
        task_limits={key:{'used':dispatch['used'].get(key,0),
                          'limit':watch.DISPATCH_BUDGET.get(key,watch.DEFAULT_BUDGET)}
                     for key,cfg in scan.REPOS.items()
                     if not repo_limits.disabled(key) and not cfg.get('paused')
                     and dispatch['used'].get(key,0)>=watch.DISPATCH_BUDGET.get(key,watch.DEFAULT_BUDGET)
                     and not candidate_budget.remaining(db,key,dispatch)}
        waits_24h=collections.Counter(row['status'] for row in db.execute(
            "SELECT repo,status FROM tasks WHERE updated>? AND status IN "
            "('human_wait','validation_wait','execution_wait','capacity_wait','publication_wait')",
            (now-86400,)) if not repo_limits.disabled(row['repo']))
        restrictions=_pending_restrictions(db,by_repo,task_limits)
    idle_seconds=max(0,now-latest) if latest else None
    unrestricted=sum(count for key,count in by_repo.items() if key not in restrictions)
    waiting=unrestricted+waits
    stalled=bool((waiting or queued) and not running and not budget_wait and (idle_seconds is None or idle_seconds>1800))
    held_idle=bool(not running and not queued and (task_limits or waits_24h or coordination))
    warning=('Candidates are waiting but no work is active; inspect admission budgets and handoffs.' if stalled else
             'No active tasks: repository task-start limits or unresolved handoffs remain; process health does not prove PR production.' if held_idle else '')
    return {'state':'budget_wait' if budget_wait else 'stalled' if stalled else 'active' if running else 'queued' if queued else 'waiting' if held_idle or restrictions else 'idle',
            'pending_candidates':sum(by_repo.values()),'pending_by_repo':by_repo,
            'unrestricted_pending_candidates':unrestricted,'pending_restrictions':restrictions,
            'pending_reasons':dict(reasons),'screening_wait_tasks':waits,'active_tasks':active,
            'running_tasks':running,'queued_tasks':len(queued),'codex_calls_5h':calls_5h,
            'codex_call_limit':rt.config().get('codex_sessions_per_5h',45),
            'seconds_since_codex_call':idle_seconds,'judge_tokens_spent_24h':spent,
            'screening_calls_5h':screenings_5h,'screening_calls_24h':screenings_day,
            'screening_limit_5h':limit_5h,'screening_limit_24h':limit_24h,
            'task_start_limits_reached':task_limits,'recent_wait_tasks_24h':dict(waits_24h),
            'no_work_replacements':replacements,
            'coordination_requests':coordination,
            'warning':warning}


def report(value):
    rt.setmeta('admission_health',{'at':time.time(),**value})
    if value['warning'] and time.time()-rt.getmeta('admission_warning_at',0)>1800:
        print('::warning title=Pipeline admission '+value['state']+'::'+value['warning'],flush=True)
        rt.setmeta('admission_warning_at',time.time())
