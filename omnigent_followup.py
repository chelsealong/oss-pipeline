"""One useful follow-up after a signed CI refresh has already expired."""
from datetime import datetime, timezone
import json
import re
import time

import omnigent_refresh as renewal
import pr_followup
import runtime as rt

EVENT = 'omnigent:review-after-renewal'
TITLES = ('Merge current upstream main for PR validation',
          'Merge main to revalidate browser disconnect handling')
LEDGER = 'omnigent-review-contacts'


def refreshed(pr, commit):
    marker = rt.getmeta(f"omnigent-renewal:{pr['number']}", {}) or {}
    return (marker.get('head') == commit['oid']
            or commit.get('messageHeadline') in TITLES)


def work_window():
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    return (now.weekday() < 5 and 16 <= now.hour < 21
            and (now.month, now.day) not in {(1, 1), (12, 25)})


def allowed(rows, reviewer, num):
    now = time.time()
    return not any(r['number']==num or now-r['at']<86400
                   or (r['reviewer']==reviewer and now-r['at']<7*86400) for r in rows)


def reserve_lane(pr, record=False):
    """One new renewal assessment per reviewer and at most two per rolling day.

    Called by the single production watcher. Only count an accepted enqueue.
    """
    requests = (pr.get('reviewRequests') or {}).get('nodes') or []
    if len(requests)!=1:
        return False
    login = (requests[0].get('requestedReviewer') or {}).get('login')
    if not login:
        return False
    key = 'omnigent-renewal-queue'
    now = time.time()
    recent = [row for row in rt.getmeta(key,[]) if row['at']>now-86400]
    if record:
        recent.append(dict(at=now,reviewer=login.lower(),number=pr['number']))
        rt.setmeta(key,recent)
    return len(recent)<2 and all(row['reviewer']!=login.lower() for row in recent)


def automatic():
    config = rt.config()
    return (config.get('backend') == 'codex-cloud' and config.get('public_pr_replies')
            and config.get('omnigent_review_followup') and work_window())


def suggest(pr, failures):
    # GraphQL is a cheap prefilter only. Recheck every gate from GitHub at send time.
    if (pr.get('_repo') != renewal.OMNIGENT or not automatic() or pr.get('isDraft', True)
            or {f['name'] for f in failures} != {renewal.READY, renewal.APPROVAL}
            or not any(f['name']==renewal.READY and f.get('description')==renewal.STALE for f in failures)
            or (pr.get('reviews') or {}).get('nodes') != []
            or (pr.get('comments') or {}).get('nodes') != []):
        return False
    labels = pr['labels']['nodes']
    if not renewal.awaiting(labels) or any(l['name']=='review-sla-escalated' for l in labels):
        return False
    commit = pr['commits']['nodes'][0]['commit']
    requests = (pr.get('reviewRequests') or {}).get('nodes') or []
    if len(requests)!=1 or not refreshed(pr, commit):
        return False
    reviewer = (requests[0].get('requestedReviewer') or {}).get('login')
    return (bool(reviewer) and renewal.due(pr['updatedAt'],commit['committedDate'])
            and allowed(rt.getmeta(LEDGER,[]),reviewer.lower(),pr['number']))


def verify(task, head):
    import codex_worker as w
    import screening
    num = task['number']
    if not automatic() or task['repo']!=renewal.OMNIGENT or task['kind']!='respond':
        return None
    pr = w.response_context(renewal.OMNIGENT,num)
    branch = pr['head']['ref']
    if (not renewal.candidate(pr, head, branch) or pr['number']!=num
            or pr['comments'] or pr['review_comments'] or pr.get('requested_teams')
            or len(pr['requested_reviewers'])!=1
            or any(l['name']=='review-sla-escalated' for l in pr['labels'])):
        return None
    reviewer = pr['requested_reviewers'][0]['login'].lower()
    if not re.fullmatch('[a-z0-9-]{1,39}', reviewer) or reviewer==renewal.LOGIN:
        return None
    prefix = f'repos/{renewal.OMNIGENT}'
    commit = w.api(f'{prefix}/commits/{head}')
    if (len(commit['parents'])!=2
            or not refreshed(pr,dict(oid=head,messageHeadline=commit['commit']['message'].splitlines()[0]))
            or not renewal.due(pr['updated_at'],commit['commit']['committer']['date'])):
        return None
    # Taking the most recent request avoids nudging a newly reassigned reviewer.
    events = json.loads(w.run(['gh','api','--paginate','--slurp',
        f'{prefix}/issues/{num}/events?per_page=100']))
    times = [event['created_at'] for page in events for event in page
             if event['event']=='review_requested'
             and (event.get('requested_reviewer') or {}).get('login','').lower()==reviewer]
    if not times or not renewal.due(max(times),pr['updated_at']):
        return None
    with screening.worker(task,'omnigent'):
        if not renewal.eligible(pr,head,branch):
            return None
    return reviewer


def contact(task, head):
    import codex_worker as w
    reviewer = verify(task,head)
    if not reviewer:
        return w.finish(task,'skipped','Omnigent reviewer or required checks changed')
    num = task['number']
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = rt._meta(db,LEDGER,[])
        permitted = allowed(rows,reviewer,num)
        if permitted:
            rows.append(dict(reviewer=reviewer,number=num,at=time.time()))
            rt._putmeta(db,LEDGER,rows)
    if not permitted:
        return w.finish(task,'skipped','Omnigent review reminder already covered')
    # A fixed, reviewed template. No model or user-controlled issue text, no
    # additional mentions. The normal reply ledger checkpoints before posting.
    text = (f'The CI window for `{head[:10]}` has expired since the last update from main. '
            'Could you take a look when you have a chance? I’m happy to coordinate a fresh '
            'run with your review so the checks are current at merge time. Thank you!')
    url = pr_followup.publish(task,text,head,before_post=lambda: verify(task,head)==reviewer)
    w.finish(task,'done','Followed up on expired CI '+url)
