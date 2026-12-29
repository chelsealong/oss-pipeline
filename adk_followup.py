"""Route ADK assignments without a judge. Only a normal fix can publish code."""
import json
import re
import time

import coordination
import execution_support
import pr_followup
import runtime as rt
import scan
import task_recovery

REPO = coordination.REPO
ME = 'chelsealong'
ASSIGNMENT = 'adk-assignment-v1'


def shared_grant(issue):
    """A second assignee alone is not permission. Require a collaborator's
    invitation paired with their latest live assignment of this account."""
    owners = [a.get('login', '').lower() for a in issue.get('assignees', [])]
    if len(set(owners)) != 2 or len(owners) != 2 or ME not in owners or '' in owners:
        return False
    if not issue.get('comments'):
        return False
    query = """query($n:Int!){repository(owner:"google",name:"adk-python"){
      issue(number:$n){state locked assignees(first:3){nodes{login}}
      timelineItems(last:1,itemTypes:[ASSIGNED_EVENT,UNASSIGNED_EVENT]){
        nodes{__typename ... on AssignedEvent{actor{login} assignee{...on User{login}} createdAt}}}
      comments(last:50){nodes{createdAt author{login} authorAssociation body}}
    }}}"""
    try:
        data = json.loads(scan.gh(['api','graphql','-f','query='+query,'-F',f"n={int(issue['number'])}"]))
        if data.get('errors'):
            raise ValueError('assignment history incomplete')
        live = data['data']['repository']['issue']
        if live['state'] != 'OPEN' or live['locked'] or sorted(
                a['login'].lower() for a in live['assignees']['nodes']) != sorted(owners):
            return False
        history = live['timelineItems']['nodes']
        if not history or history[0]['__typename'] != 'AssignedEvent':
            return False
        last = history[0]
        actor = (last['actor'] or {}).get('login', '').lower()
        if not actor or actor == ME or last['assignee'].get('login','').lower() != ME:
            return False
        from datetime import datetime
        def stamp(s):
            return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
        for c in live['comments']['nodes']:
            if ((c['author'] or {}).get('login','').lower() != actor
                    or c['authorAssociation'] not in ('COLLABORATOR','MEMBER','OWNER')
                    or abs(stamp(c['createdAt']) - stamp(last['createdAt'])) > 900):
                continue
            text = re.sub(r'^\s*>.*$', '', c['body'], flags=re.M)
            if (scan.ADK_MENTION.search(text)
                    and re.search(r'\b(?:feel free to|please|you (?:can|may)) (?:open|submit|send) (?:a |the )?(?:PR|pull request)\b|\bgo ahead\b',text,re.I)
                    and not re.search(r'(?<![\w@])@(?!chelsealong\b)[\w-]+', text, re.I)):
                return True
        return False
    except Exception as exc:
        raise rt.JudgeDeferred('ADK assignment verification unavailable') from exc


def assignment_skip(task, state):
    return (task['kind'] == 'fix' and task['repo'] == 'adk'
            and task['status'] == 'skipped' and task['attempts'] < 3
            and task['result'] == 'assigned to another contributor'
            and state.get('terminal') and not state.get('assignment_rechecked')
            and not state.get('publication_started') and not state.get('approval_resume')
            and state.get('last_execution_phase') == 'claimed')


def owned(issue):
    return (issue.get('state') == 'open' and not issue.get('pull_request')
            and not issue.get('locked')
            and ([a['login'].lower() for a in issue.get('assignees', [])] == [ME] or shared_grant(issue)))


def requires_assignment(task):
    state = rt.task_state(task['id'])
    return bool(task.get('note') == ASSIGNMENT or state.get('assignment_rechecked')
                or state.get('assignment_required'))


def baseline_failed(reason):
    # Do not turn "baseline passed, patch failed" into an automatic retry.
    base = r'(?:baseline|original source|unchanged (?:source|checkout)|unmodified (?:source|checkout))'
    if re.search(rf'\b(?:no|without|zero) (?:{base} )?failures?\b|'
                 rf'(?:{base} (?:is )?(?:pass|green|clean|succeed)|passed on (?:the )?{base}|'
                 rf'(?:not|never|cannot|could not) reproduce|only (?:on|with) (?:the )?patch)', reason, re.I):
        return False
    return bool(re.search(
        rf'\b{base} (?:also )?(?:fails?\b|failed\b)|'
        rf'\bfail(?:ed|s|ures?) (?:also )?(?:on|with) (?:the )?{base}\b|'
        rf'\b(?:failures?|tests?) (?:also )?reproduc(?:e|es|ed) (?:on|with) (?:the )?{base}\b',
        reason, re.I))


def retry_candidate(task, state):
    """An assignment may revisit one baseline tox failure, never an approval hold."""
    reason = task.get('result') or ''
    return bool(task['kind'] == 'fix' and task['repo'] == 'adk'
                and task['status'] in ('blocked', 'validation_wait')
                and task['attempts'] < 3 and state.get('last_execution_phase') == 'generation'
                and state.get('base') and state.get('patch_digest')
                and state.get('terminal') and not state.get('assignment_rechecked')
                and not state.get('publication_started') and not state.get('approval_resume')
                and re.search(r'\btox\b', reason, re.I) and re.search(r'fail', reason, re.I)
                and baseline_failed(reason)
                and not re.search(r'human|attestation|permission|\bCLA\b|refused|do not submit', reason, re.I))


def route(number, task):
    import codex_worker as worker
    if task:
        state = rt.task_state(task['id'])
        reassigned = assignment_skip(task, state)
        if not reassigned:
            if not retry_candidate(task, state):
                return 'held'
            progress = execution_support.retained_progress(task)
            if not progress or progress['bundle'] != f"{task['id']}-{task['attempts']}.json":
                return 'missing_evidence'
            if worker.api(f'repos/{REPO}/commits/main')['sha'] == state['base']:
                return 'waiting_for_main'
        elif state.get('generation_started'):
            progress = execution_support.retained_progress(task)
            if not progress or progress != state.get('resume_progress'):
                return 'missing_evidence'
        if not task_recovery.audited_unpublished(task, assigned_retry=True)[0]:
            return 'publication_hold'
    issue = worker.api(f'repos/{REPO}/issues/{number}')
    if issue.get('number') != number or not owned(issue) or not scan.coordination_allowed(REPO, issue):
        return 'ownership_hold'
    # A manual branch may not yet have a PR. Treat failed remote reads as holds.
    if worker.api(f'repos/{ME}/adk-python/git/matching-refs/heads/fix/{number}-'):
        return 'manual_branch'
    if scan.linked_prs(REPO, number):
        return 'linked_pr_or_unknown'
    # Worker repeats live eligibility, claims and caps before coding and publication.
    if task:
        if reassigned:
            if not rt.ready()[0] or not rt.dispatch_headroom('adk')[0]:
                return 'waiting_for_capacity'
            queued = task_recovery.requeue(task, 'adk_reassigned')
        else:
            queued = task_recovery.requeue(task, 'adk_assignment')
    else:
        queued = rt.enqueue('fix', 'adk', number, ASSIGNMENT, only_new=True)
    return 'queued' if queued else 'waiting_for_capacity'


def event(comment):
    return (comment.get('id') if 'author' in comment else comment['node_id']) + '@' + (
        comment.get('updatedAt') or comment.get('updated_at') or comment.get('createdAt', ''))


def after_reply(comments):
    """A new edit can require follow-up even when the original message predates us."""
    def login(c):
        return (c.get('author') or c.get('user') or {}).get('login', '').lower()
    own = max((c.get('createdAt') or c.get('created_at') or ''
               for c in comments if login(c) == ME), default='')
    pending = [c for c in comments if login(c) and login(c) != ME
               and not login(c).endswith(('[bot]', '-bot'))
               and (not own or event(c).split('@', 1)[1] > own)]
    return own, pending


def addressed(comment, assigned):
    body = comment.get('body') or ''
    if scan.ADK_MENTION.search(body):
        return True
    # An assigned contributor can receive a request without an explicit tag.
    # A message addressed to someone else is not ours to answer.
    role = comment.get('authorAssociation') or comment.get('author_association')
    return (assigned and role in ('MEMBER', 'COLLABORATOR', 'OWNER')
            and not re.search(r'(?<![\w@])@[\w-]+', body)
            and bool(re.search(r'\?|\b(?:please|could you|can you|would you|follow up|update the patch)\b', body, re.I)))


def reporter_invitation(comment, own, reporter):
    """Only draft a response to a recent request after our own participation."""
    if not own or not reporter:
        return False
    login = (comment.get('author') or comment.get('user') or {}).get('login','')
    body = re.sub(r'^\s*>.*$', '', comment.get('body') or '', flags=re.M)
    return (login.lower() == reporter.lower() and not re.search(r'(?<![\w@])@[\w-]+', body)
            and (comment.get('createdAt') or comment.get('created_at') or '') > own
            and bool(re.search(r'\b(?:you|your)\b', body, re.I))
            and bool(re.search(r'\b(?:review|test|reproduce|verify|try|validate|check)\b', body, re.I)))


def unhandled_linked(number, feedback):
    """Persist per-event admission across watcher resets and changes of PR head."""
    if not feedback:
        return []
    handled = set()
    with rt.db() as db:
        for row in db.execute("SELECT note FROM tasks WHERE kind='respond' AND repo=? AND number=?",
                              (REPO, number)):
            handled.update(json.loads(row['note'] or '{}').get('linked_feedback_events', []))
    return [item for item in feedback if item['id'] not in handled]


def linked_feedback(issue, pr):
    """A reviewer can ask for PR changes on its closing issue instead."""
    opened = pr.get('createdAt')
    if not opened or issue['number'] != pr_followup.linked_issue(pr.get('body')):
        return []
    _, pending = after_reply(issue['comments']['nodes'])
    result = []
    for c in pending:
        when = c.get('updatedAt') or c.get('createdAt')
        if not when or when < opened or not addressed(c, False):
            continue
        refs = set(re.findall(r'(?i)\b(?:PR|pull request)\s*#(\d+)', c.get('body') or ''))
        if refs and str(pr['number']) not in refs:
            continue
        if not (c.get('authorAssociation') in ('OWNER', 'MEMBER', 'COLLABORATOR')
                or re.search(rf"#{pr['number']}\b", c.get('body') or '')):
            continue
        result.append({'id': event(c), 'author': c['author']['login'], 'when': when,
                       'kind': 'linked_issue', 'issue': issue['number'],
                       'body': c['body'], 'assoc': c.get('authorAssociation') or ''})
    return result


def bind_linked(task, pr):
    # An unrelated push between discovery and checkout must not retire feedback.
    # Bind a private execution copy to the newly verified fork head. Publication
    # still requires this same head, closing issue and exact comment versions.
    note = json.loads(task['note'])
    note['head'] = pr['head']['sha']
    current = dict(task, note=json.dumps(note))
    requests = refresh_linked(current, pr)
    active = [event(c) for c in requests]
    stale = set(note['linked_feedback_events']) - set(active)
    for field in ('events', 'screening_events'):
        note[field] = [e for e in note.get(field, []) if e not in stale]
    note['linked_feedback_events'] = active
    return dict(task, note=json.dumps(note)), requests


def validate_linked(task, pr):
    note = json.loads(task.get('note') or '{}')
    if note.get('linked_feedback_events'):
        fresh = refresh_linked(task, pr)
        if {event(c) for c in fresh} != set(note['linked_feedback_events']):
            raise rt.Paused('Linked issue feedback changed; revalidate before publication')


def refresh_linked(task, pr):
    """Only pass exact, still-current requests for this PR to the executor."""
    note = json.loads(task.get('note') or '{}')
    number = note.get('linked_feedback_issue')
    if not number:
        return []
    if (task['repo'] != REPO or number != pr_followup.linked_issue(pr.get('body'))
            or pr.get('number') != task['number'] or note.get('head') != pr['head']['sha']):
        return []
    _, pending = after_reply(pr_followup.linked_comments(REPO, number))
    return [c for c in pending if addressed(c, False) and event(c) in note['linked_feedback_events']]


def enqueue_discussion(number, directed, *, external_pr=False):
    # Deduplicate individual comment versions even when a later batch overlaps.
    # The queue is durable across restarts, unlike an in-memory seen set.
    outstanding = set(directed)
    with rt.db() as db:
        for row in db.execute("SELECT note FROM tasks WHERE kind='respond' AND repo=? AND number=?",
                              (REPO, number)):
            old = json.loads(row['note'] or '{}')
            if old.get('adk_discussion') == 1:
                outstanding.difference_update(old['events'])
    if outstanding:
        note = {'is_issue': True, 'adk_discussion': 1, 'events': sorted(outstanding)}
        if external_pr:
            note['external_pr'] = True
        rt.enqueue('respond', REPO, number, json.dumps(note, sort_keys=True), only_new=True)


def observe(issue, seen, *, capture_only=False, routed=()):
    number = int(issue['number'])
    key = f'{REPO}#{number}'
    handoff = 'followup:' + key
    prior = rt.getmeta(handoff, {})
    assigned = [x['login'].lower() for x in issue['assignees']['nodes']]
    rec = seen.setdefault(key, {'ids': [], 'responses': {}})
    rec['judge_wait'] = {}
    own, pending = after_reply(issue['comments']['nodes'])
    # Capture shared assignments for live verification in route() and in the
    # worker. Discussion on another assignee's issue is read-only triage.
    external = issue.get('_external_pr', False)
    candidate = not external and ME in assigned
    reporter = (issue.get('author') or {}).get('login')
    since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time()-7*86400))
    directed = [event(c) for c in pending if event(c) not in routed and (
        addressed(c, not external and assigned == [ME])
        or (event(c).split('@', 1)[1] >= since and reporter_invitation(c, own, reporter)))]
    if not candidate and prior.get('assigned_to_us'):
        rt.setmeta(handoff, {**prior, 'status': 'reassigned', 'assigned_to_us': False})
    if external or (assigned and ME not in assigned):
        # Do not replay months of stale @mentions when enabling this path.
        directed = [e for e in directed if e.split('@', 1)[1] >= since]
    if candidate:
        with rt.db() as db:
            row = db.execute("SELECT * FROM tasks WHERE kind='fix' AND repo='adk' AND number=? "
                             "ORDER BY id DESC LIMIT 1", (number,)).fetchone()
        task = dict(row) if row else None
        if task:
            rt.task_state(task['id'], assignment_required=True)
        status = task['status'] if task else 'missing'
        signature = ['v3', sorted(assigned), task['id'] if task else None, status, own, [event(c) for c in pending],
                     sorted(x['name'] for x in issue['labels']['nodes'])]
        changed = not prior.get('assigned_to_us') or prior.get('signature') != signature
        url = f'https://github.com/{REPO}/issues/{number}'
        if changed:
            prior = {'status': 'pending', 'assigned_to_us': True, 'url': url, 'signature': signature,
                     'task': task['id'] if task else None, 'task_status': status, 'at': time.time()}
            rt.setmeta(handoff, prior)
        if changed or prior.get('next_check', float('inf')) <= time.time() or prior['status'] == 'pending':
            if status in ('queued', 'retry_wait', 'running', 'done'):
                result = status
            elif capture_only or scan.REPOS['adk'].get('paused') or not rt.room('fix', 'adk')[0]:
                result = 'waiting_for_capacity'
            else:
                result = route(number, task)
            retry = {'waiting_for_main': 3600, 'waiting_for_capacity': 120,
                     'linked_pr_or_unknown': 3600, 'manual_branch': 3600}
            prior.pop('next_check', None)
            if result in retry:
                prior['next_check'] = time.time() + retry[result]
            rt.setmeta(handoff, {**prior, 'status': result, 'reply_at': own or None})
            if result not in ('queued', 'running', 'done', 'manual_branch') and (
                    changed or prior['status'] != result):
                rt.setmeta(f'adk_alert:{number}', {'number': number, 'status': result})
            elif result in ('queued', 'running', 'done', 'manual_branch'):
                rt.setmeta(f'adk_alert:{number}', {})
            if changed and result not in ('queued', 'running', 'done', 'manual_branch'):
                print(f'::warning title=ADK assignment follow-up::Issue {number} ({status}, {result}) {url}', flush=True)
    # Admission never marks a public reply as sent.
    if not capture_only and directed and rt.config().get('codex_screening_fallback') and rt.room('respond', REPO)[0]:
        enqueue_discussion(number, directed, external_pr=external)


def review(task, note):
    """Read-only Codex triage. Keep drafts separate from PR publication and claims."""
    import codex_worker as worker
    import screening
    number = task['number']
    issue = worker.api(f'repos/{REPO}/issues/{number}')
    if issue.get('number') != number or issue.get('state') != 'open' or issue.get('locked'):
        return 'skipped', 'Issue closed, locked or unavailable'
    external = bool(note.get('external_pr'))
    reporter = (issue.get('user') or {}).get('login')
    if external != ('pull_request' in issue) or (external and (not reporter or reporter.lower() == ME)):
        return 'skipped', 'Discussion identity changed'
    assigned_here = not external and [a['login'].lower() for a in issue.get('assignees', [])] == [ME]
    own, pending = after_reply(pr_followup.comments(REPO, number))
    # If A is edited or deleted while A+B waits, B still needs a decision.
    active = [c for c in pending if event(c) in note['events'] and (
        addressed(c, assigned_here) or reporter_invitation(c, own, reporter))]
    messages = [c['body'] for c in active]
    if not messages:
        return 'skipped', 'Discussion changed or already answered'
    section = 'pull' if external else 'issues'
    context = {'title': issue['title'], 'external_pr': external, 'messages': messages, 'assignees': issue.get('assignees', []),
               'task_status': rt.getmeta(f'followup:{REPO}#{number}', {}).get('task_status')}
    result = screening.discussion(task, context)
    if result['needs'] != 'NOTHING':
        rt.setmeta(f"followup:discussion:{task['id']}", {'status': 'needs_human', 'events': [event(c) for c in active],
                   'url': f'https://github.com/{REPO}/{section}/{number}', 'draft': result['draft'][:1800],
                   'needs': result['needs']})
        rt.setmeta(f"adk_alert:draft:{task['id']}", {'number': number, 'status': 'draft', 'task': task['id'], 'external_pr': external})
        print(f'::warning::ADK issue #{number} needs follow-up, review draft for task {task["id"]}', flush=True)
        return 'blocked', 'ADK discussion needs review. Draft retained, nothing sent.'
    return 'done', 'No unanswered request in current ADK discussion'


def report():
    # Worker and watcher output goes to private log files. Emit controller-owned
    # links from the parent process so that Actions actually shows the warning.
    with rt.db() as db:
        for row in db.execute("SELECT key,value FROM meta WHERE key LIKE 'adk_alert:%' AND value!='{}'").fetchall():
            alert = json.loads(row['value'])
            number = int(alert['number'])
            detail = ('review draft for task ' + str(int(alert['task'])) if 'task' in alert
                      else 'check assigned fix')
            path = 'pull' if alert.get('external_pr') else 'issues'
            print(f'::warning title=ADK follow-up::{detail} https://github.com/{REPO}/{path}/{number}', flush=True)
            db.execute("DELETE FROM meta WHERE key=? AND value=?", (row['key'], row['value']))
