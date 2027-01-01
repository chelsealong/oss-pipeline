"""Reviewed PR replies and bounded recovery of the pre-reply backlog.

Only the controller publishes. Ambiguous writes are reconciled, never retried.
"""
import hashlib
import json
import re
import time
import harness_access
import runtime as rt

POLICY_VERSION = '2026-10-08-replies-v1'
# This migration restores tasks from before reviewed replies were implemented
# (commit 27e7d245). It must not manufacture a second event for new PR feedback.
LEGACY_BACKLOG_BEFORE = 1791437219


def response_paused(cfg):
    # This old switch described denied *creation*, not an upstream ban on
    # maintaining existing PRs. Other repository pauses remain in force.
    return (bool(cfg.get('paused') and not cfg.get('respond_when_paused'))
            or not harness_access.pi_revalidated(cfg.get('upstream')))


def linked_issue(body):
    match = re.search(r'(?i)\b(?:closes|fixes|resolves)\s*:?\s*#(\d+)', body or '')
    return int(match.group(1)) if match else None


def linked_comments(repo, number):
    import scan
    raw = scan.gh(['api', f'repos/{repo}/issues/{number}/comments?per_page=100',
                   '--paginate', '--slurp'])
    pages = json.loads(raw)
    if not isinstance(pages, list) or not pages or not all(isinstance(p, list) for p in pages):
        raise ValueError('Invalid comment pages')
    return [c for page in pages for c in page]


def competing_claim(repo, number, opened):
    """Check all pages. A judge or GitHub outage cannot clear a claim."""
    import intent
    try:
        comments = linked_comments(repo, number)
        if not all(isinstance(c, dict) and isinstance(c.get('created_at'), str) and c['created_at']
                   and isinstance(c.get('body'), str) for c in comments):
            raise ValueError('Incomplete comment')
    except Exception as error:
        if rt.local():
            raise rt.JudgeDeferred('linked issue comments unavailable; retain PR feedback') from error
        return None
    for c in comments:
        if c['created_at'] <= opened or not c['body'].strip():
            continue
        user = c.get('user')
        author = user.get('login') if isinstance(user, dict) else None
        if not isinstance(author, str) or not author.strip():
            if rt.local():
                raise rt.JudgeDeferred('linked issue author unavailable; retain PR feedback')
            continue
        if author.lower() == 'chelsealong' or '[bot]' in author:
            continue
        text = re.sub(r'^\s*>.*$', '', c['body'] or '', flags=re.M)
        # #6672: a claim specifically about another issue must not stop our PR.
        refs = {int(n) for n in re.findall(r'#(\d{2,7})', text)}
        if refs and number not in refs:
            continue
        with rt.judging(repo):
            if intent.is_claim(text, author=author, default=False)[0]:
                return author
    return None


def deferred_claim(task, key, repo, pr):
    """Re-read the live issue in the budgeted worker before checkout."""
    note = json.loads(task.get('note') or '{}')
    if not note.get('claim_screening'):
        return False
    number = linked_issue(pr.get('body'))
    if not number or not pr.get('created_at'):
        raise rt.JudgeDeferred('linked issue reference unavailable; retain PR feedback')
    if number != note.get('claim_issue', number):
        rt.setmeta(f"followup:task:{task['id']}", {
            'status': 'needs_human', 'repo': repo, 'number': task['number'],
            'reason': 'Linked issue changed after feedback was queued.'})
        raise rt.JudgeDeferred('linked issue changed; manual assessment required')
    import screening
    with screening.worker(task, key):
        who = competing_claim(repo, number, pr['created_at'])
    if not who:
        return False
    rt.setmeta(f"followup:task:{task['id']}", {
        'status': 'needs_human', 'repo': repo, 'number': task['number'], 'issue': number,
        'reason': 'Competing claim on linked issue. PR left unchanged.'})
    return True


def comments(repo, number):
    import codex_worker as worker
    pages = worker.run(['gh', 'api', '--paginate', '--slurp',
                        f'repos/{repo}/issues/{number}/comments'])
    return [c for page in json.loads(pages) for c in page]


def verify_unsent(task, key, reserved):
    # Only this pre-send denial proves the request did not leave the runner.
    # Never release the marker on transport errors or an ambiguous response.
    try:
        harness_access.require_write(task['repo'])
    except rt.Paused:
        with rt.db() as db:
            db.execute('BEGIN IMMEDIATE')
            state = rt._meta(db, key, {})
            if (state.get('status') == 'posting' and state.get('task') == task['id']
                    and state.get('at') == reserved):
                rt._putmeta(db, key, {'status':'unsent', 'task':task['id'], 'at':reserved})
                if key.startswith('pr_reply:'):
                    ledger = rt._meta(db, 'pr_reply_ledger', [])
                    rt._putmeta(db, 'pr_reply_ledger', [r for r in ledger
                                if (r.get('key'), r['at']) != (key, reserved)])
        rt.checkpoint()
        raise


def update_body(task, current, proposed, original):
    """Update a reviewed PR description once, preserving concurrent edits."""
    if not proposed or proposed == (current.get('body') or ''):
        return
    if len(proposed)>60000 or original is None or (current.get('body') or '') != original:
        raise rt.Paused('PR description changed; revalidate before updating')
    if not harness_access.pi_revalidated(task['repo']):
        raise rt.Paused('Pi PR access could not be reverified before description update')
    key='pr_body:'+hashlib.sha256(task['identity'].encode()).hexdigest()[:24]
    if rt.getmeta(key,{}).get('status') in ('posting','sent'):
        raise rt.Paused('Prior PR description update needs reconciliation; no repeated PATCH')
    now = time.time()
    rt.setmeta(key,{'status':'posting','task':task['id'],'at':now,
        'body_sha256':hashlib.sha256(proposed.encode()).hexdigest()})
    rt.checkpoint()
    import subprocess
    verify_unsent(task, key, now)
    result=subprocess.run(['gh','api','-X','PATCH',f"repos/{task['repo']}/pulls/{task['number']}",'--input','-'],
        input=json.dumps({'body':proposed}),capture_output=True,text=True,timeout=90)
    if result.returncode:raise RuntimeError('PR description update failed or ambiguous; inspect before retry')
    rt.setmeta(key,{'status':'sent','task':task['id'],'at':time.time()})
    rt.checkpoint()


def publish(task, body, expected_head, *, pr_body='', original_body=None, before_post=None):
    """Publish at most one reviewed reply for this durable feedback identity."""
    import codex_worker as worker
    if not rt.config().get('public_pr_replies'):
        raise rt.Paused('Public PR replies disabled')
    if task['kind'] != 'respond' or json.loads(task['note'] or '{}').get('is_issue'):
        raise ValueError('PR replies only; issue claims/coordination stay separate')
    body = body.strip()
    if not body or len(body) > 12000:
        raise ValueError('Reply must be nonempty and bounded')
    repo, number = task['repo'], task['number']
    digest = hashlib.sha256(task['identity'].encode()).hexdigest()[:24]
    key = f'pr_reply:{digest}'
    marker = f'<!-- oss-followup:{digest} -->'
    state = rt.getmeta(key, {})
    if state.get('status') == 'sent':
        return state['url']
    for c in comments(repo, number):
        if c['user']['login'] == worker.ME and marker in c['body']:
            rt.setmeta(key, {'status': 'sent', 'task': task['id'], 'url': c['html_url'],
                            'at': time.time(), 'reconciled': True})
            rt.checkpoint()
            return c['html_url']
    if state.get('status') == 'posting':
        raise rt.Paused('Ambiguous PR reply publication; no duplicate POST')
    current = worker.response_context(repo, number)
    if current['head']['sha'] != expected_head:
        raise rt.Paused('PR head moved; revalidate the reply before publishing')
    if not rt.ready(check_budget=False)[0]:
        raise rt.Paused('Runtime is not ready for public replies')
    update_body(task,current,pr_body,original_body)
    if not harness_access.pi_revalidated(repo):
        raise rt.Paused('Pi PR access could not be reverified before reply')
    # Independent of model-call budgets and retained across runs. A changed
    # head or new reviewer message must not create an unlimited comment loop.
    now = time.time()
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        state = rt._meta(db, key, {})
        if state.get('status') in ('posting', 'sent'):
            raise rt.Paused('PR reply already reserved; reconcile before retry')
        ledger = rt._meta(db, 'pr_reply_ledger', [])
        ledger = [r for r in ledger if r['at'] > now - 86400]
        if (sum(r['repo'] == repo and r['number'] == number for r in ledger) >= 3
                or sum(r['at'] > now - 3600 for r in ledger) >= 12):
            raise rt.Paused('Public PR reply budget reached')
        ledger.append({'repo': repo, 'number': number, 'at': now, 'key': key})
        rt._putmeta(db, 'pr_reply_ledger', ledger)
        rt._putmeta(db, key, {'status': 'posting', 'task': task['id'], 'at': now,
                             'head': expected_head, 'body_sha256': hashlib.sha256(body.encode()).hexdigest()})
    rt.checkpoint()  # If persistence fails, POST must not happen.
    payload = json.dumps({'body': body + '\n\n' + marker})
    # Do not use worker.run's read retry path for a mutation.
    import subprocess
    if before_post is not None and not before_post():
        rt.setmeta(key, {'status':'unsent','task':task['id'],'at':now})
        rt.checkpoint()
        raise rt.Paused('Omnigent review state changed before notification')
    verify_unsent(task, key, now)
    result = subprocess.run(['gh', 'api', '-X', 'POST',
        f'repos/{repo}/issues/{number}/comments', '--input', '-'],
        input=payload, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError('PR reply POST failed or ambiguous; reconcile marker before any retry')
    posted = json.loads(result.stdout)
    rt.setmeta(key, {'status': 'sent', 'task': task['id'], 'at': time.time(), 'url': posted['html_url']})
    rt.task_state(task['id'], replied_at=time.time(), reply_url=posted['html_url'])
    rt.checkpoint()
    return posted['html_url']


def recover_backlog(limit=3):
    """Offer each old PR thread once under the new policy, with fresh context.

    This creates a new review task, never replays a push or restores old approval.
    The original event set and current head are preserved in its identity.
    """
    import codex_worker as worker
    if not rt.config().get('public_pr_replies') or not rt.ready()[0]:
        return []
    with rt.db() as db:
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM tasks WHERE kind='respond' ORDER BY updated DESC")]
    latest = {}
    for row in rows:
        latest.setdefault((row['repo'], row['number']), row)
    admitted = []
    checked = 0
    import repo_limits
    for (repo, number), task in latest.items():
        if repo_limits.disabled(repo):
            continue
        if task['created'] >= LEGACY_BACKLOG_BEFORE:
            continue
        if checked >= limit or not rt.room('respond')[0]:
            break
        key = f'pr_followup_upgrade:{repo}#{number}'
        if rt.getmeta(key):
            continue
        try:
            note = json.loads(task['note'] or '{}')
            if note.get('is_issue') or note.get('followup_policy') == POLICY_VERSION:
                continue
            actionable_skip = task['status']=='skipped' and re.search(
                r'maintainer decision|draft reply|draft response', task.get('result',''), re.I)
            if not actionable_skip and task['status'] not in ('blocked', 'error', 'human_wait', 'validation_wait', 'done'):
                continue
            _, cfg = worker.configs(task)
            if response_paused(cfg) or not rt.room('respond', repo)[0]:
                continue
            # Failed reads do not permanently suppress the backlog; cap reads
            # each pass and back off per thread without spending model calls.
            attempt_key = key + ':checked'
            if rt.getmeta(attempt_key, 0) > time.time() - 900:
                continue
            checked += 1
            rt.setmeta(attempt_key, time.time())
            pr = worker.response_context(repo, number)
            note.update(followup_policy=POLICY_VERSION, previous_task=task['id'],
                        head=pr['head']['sha'])
            if rt.enqueue('respond', repo, number, json.dumps(note, sort_keys=True), only_new=True):
                rt.setmeta(key, {'at': time.time(), 'previous_task': task['id'], 'head': pr['head']['sha']})
                admitted.append(f'{repo}#{number}')
        except Exception as error:
            rt.setmeta(key + ':error', {'at': time.time(), 'reason': str(error)[:350]})
    if admitted:
        rt.checkpoint()
    return admitted
