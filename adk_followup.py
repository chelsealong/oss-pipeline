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


def owned(issue):
    return (issue.get('state') == 'open' and not issue.get('pull_request')
            and not issue.get('locked')
            and [a['login'].lower() for a in issue.get('assignees', [])] == [ME])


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
        if not retry_candidate(task, state):
            return 'held'
        progress = execution_support.retained_progress(task)
        if not progress or progress['bundle'] != f"{task['id']}-{task['attempts']}.json":
            return 'missing_evidence'
        if worker.api(f'repos/{REPO}/commits/main')['sha'] == state['base']:
            return 'waiting_for_main'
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


def enqueue_discussion(number, directed):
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
        rt.enqueue('respond', REPO, number, json.dumps(note, sort_keys=True), only_new=True)


def observe(issue, seen, *, capture_only=False):
    number = int(issue['number'])
    key = f'{REPO}#{number}'
    handoff = 'followup:' + key
    prior = rt.getmeta(handoff, {})
    assigned = [x['login'].lower() for x in issue['assignees']['nodes']]
    rec = seen.setdefault(key, {'ids': [], 'responses': {}})
    rec['judge_wait'] = {}
    own, pending = after_reply(issue['comments']['nodes'])
    directed = [event(c) for c in pending if addressed(c, assigned == [ME])]
    if assigned != [ME] and prior.get('assigned_to_us'):
        rt.setmeta(handoff, {**prior, 'status': 'reassigned', 'assigned_to_us': False})
    if assigned and assigned != [ME]:
        return
    if assigned == [ME]:
        with rt.db() as db:
            row = db.execute("SELECT * FROM tasks WHERE kind='fix' AND repo='adk' AND number=? "
                             "ORDER BY id DESC LIMIT 1", (number,)).fetchone()
        task = dict(row) if row else None
        if task:
            rt.task_state(task['id'], assignment_required=True)
        status = task['status'] if task else 'missing'
        signature = ['v2', task['id'] if task else None, status, own, [event(c) for c in pending],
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
        enqueue_discussion(number, directed)


def review(task, note):
    """Read-only Codex triage. Keep drafts separate from PR publication and claims."""
    import codex_worker as worker
    import screening
    number = task['number']
    issue = worker.api(f'repos/{REPO}/issues/{number}')
    if issue.get('number') != number or issue.get('state') != 'open' or issue.get('locked') or 'pull_request' in issue:
        return 'skipped', 'Issue closed, locked or unavailable'
    if issue.get('assignees') and not owned(issue):
        return 'skipped', 'Assigned elsewhere'
    _, pending = after_reply(pr_followup.comments(REPO, number))
    # If A is edited or deleted while A+B waits, B still needs a decision.
    active = [c for c in pending if event(c) in note['events'] and addressed(c, owned(issue))]
    messages = [c['body'] for c in active]
    if not messages:
        return 'skipped', 'Discussion changed or already answered'
    context = {'title': issue['title'], 'messages': messages,
               'task_status': rt.getmeta(f'followup:{REPO}#{number}', {}).get('task_status')}
    result = screening.discussion(task, context)
    if result['needs'] != 'NOTHING':
        rt.setmeta(f"followup:discussion:{task['id']}", {'status': 'needs_human', 'events': [event(c) for c in active],
                   'url': f'https://github.com/{REPO}/issues/{number}', 'draft': result['draft'][:1800],
                   'needs': result['needs']})
        rt.setmeta(f"adk_alert:draft:{task['id']}", {'number': number, 'status': 'draft', 'task': task['id']})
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
            print(f'::warning title=ADK follow-up::{detail} https://github.com/{REPO}/issues/{number}', flush=True)
            db.execute("DELETE FROM meta WHERE key=? AND value=?", (row['key'], row['value']))
