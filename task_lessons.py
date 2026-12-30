"""Repository-scoped advisory memory. Never put outcome text into a later prompt."""
from collections import defaultdict
import json
import re
import time

import repo_limits
import runtime as rt
import task_recovery

PREFIX = 'lessons:v1:'
TTL = 30 * 86400
MAX_RECORDS = 48
RESERVED_REPAIRS = 8
MAX_HINTS = 4
MAX_CHARS = 1200

# Select only controller-authored hints. No external prose, commands, URLs,
# mutable policy thresholds or model-supplied approval claims cross tasks.
RULES = {
    'duplicate': (r'already has PR|competing (?:pull request|PR)|duplicate (?:PR|of)|already[- ](?:fixed|implemented|resolved)|superseded',
                  'Check the latest default branch and linked changes for the same behavior before coding.'),
    'ownership': (r'claimed by|offers to implement|assigned to another|other contributor|active claim|competing claim',
                  'Verify the latest assignment and whether a contributor still intends to implement the fix.'),
    'reproduction': (r'could not reproduce|cannot reproduce|unable to reproduce|not reproducible|no repro',
                     'Reproduce the exact reported inputs on the current base before proposing a change.'),
    'conflict': (r'merge conflict|conflicts? with PR branch|conflict resolution',
                 'Compare the current upstream and PR heads for overlapping edits before changing files.'),
    'template': (r'PR (?:description|template)|missing populated sections',
                 'Read the current PR template and verify that required sections contain evidence.'),
    'proof': (r'real (?:behavior|account|device|gateway)|live (?:account|device|evidence)|needs proof|linked accounts?|screenshot',
              'Identify which behavior needs real-world proof. Disclose missing access and distinguish mocks from live runs.'),
    'dependencies': (r'dependency conflict|incompatible (?:dependencies|versions)|resolution impossible|no solution found when resolving|missing (?:test )?dependenc|ModuleNotFoundError|no module named|cannot find module|command not found|not installed',
                     'Check pinned dependencies and the repository test environment before diagnosing source failures.'),
    'flaky': (r'flak(?:y|iness)|timing[- ]dependent|non[- ]deterministic|race condition',
              'Use controlled synchronization and repeat the failing scenario to check stability.'),
    'regression': (r'regression|baseline (?:failed|fails|failure|missing)|red.green|test coverage|failing.before|untested|tests? (?:do not|does not|missing|fail)',
                   'Run a behavior-level regression on the base and patch and compare the observed outputs.'),
    'scope': (r'patch too large|out[- ]of[- ]scope|excluded paths|unrelated changes',
              'Review the changed files, minimize unrelated edits and check current scope limits.'),
}
TOPICS = re.compile(
    r'\b(?:pytest|tox|pnpm|vitest|playwright|typescript|lint|browser|gateway|'
    r'whatsapp|workflow|streaming|session|parser|telemetry|cache|cli|config|'
    r'scheduler|database|docker|docs|ui|api|mcp|a2a|json|windows|linux|macos)\b',
    re.ASCII | re.I)
EVENTS = {'skipped', 'blocked', 'error', 'validation_wait', 'review', 'repaired'}


def _topics(text):
    return set(TOPICS.findall(text[:8000].lower()))


def _repo(task):
    import scan
    if task.get('kind') not in ('fix', 'respond') or not isinstance(task.get('repo'), str):
        return None
    if any(type(task.get(k)) is not int or not 0 < task[k] < 2**63 for k in ('number', 'id')):
        return None
    if task['kind'] == 'respond':
        try:
            note = json.loads(task.get('note') or '{}')
        except (ValueError, TypeError, RecursionError):
            return None
        if not isinstance(note, dict) or note.get('is_issue'):
            return None
    if repo_limits.disabled(task['repo']):
        return None
    key = rt.repo_key(task['repo'])
    if key not in scan.REPOS or repo_limits.disabled(key):
        return None
    return key


def _rows(db, key, now):
    """Validate even persisted values before considering them for a prompt."""
    try:
        rows = rt._meta(db, PREFIX + key, [])
    except (ValueError, TypeError, RecursionError):
        return []
    if not isinstance(rows, list):
        return []
    return [r for r in rows[-MAX_RECORDS:] if isinstance(r, dict)
            and set(r) == {'id', 'number', 'at', 'rule', 'event', 'topics'}
            and all(type(r[k]) is int and 0 < r[k] < 2**63 for k in ('id', 'number', 'at'))
            and now - TTL < r['at'] <= now
            and isinstance(r['rule'], str) and r['rule'] in RULES
            and isinstance(r['event'], str) and r['event'] in EVENTS
            and isinstance(r['topics'], list) and len(r['topics']) <= 4
            and all(isinstance(t, str) and TOPICS.fullmatch(t) for t in r['topics'])]


def _classify(reason):
    if task_recovery.wait_kind(reason) == 'human_wait' or re.search(
            r'HUMAN_REVIEW_REQUIRED|no actionable feedback|already answered|owner approval|'
            r'quota|rate limit|permission denied|authentication failed', reason, re.I):
        return None
    for rule, (pattern, _) in RULES.items():
        for match in re.finditer(pattern, reason, re.I):
            prefix = reason[max(0, match.start()-32):match.start()]
            if re.search(r"\b(?:no|without|not|isn't|wasn't|never)\s+(?:(?:a|an|any|other|longer)\s+)?$", prefix, re.I):
                continue
            return rule
    return None


def remember(db, task, event, reason, *, at=None):
    """Write in the caller's transaction. One vote per issue/PR and rule."""
    if event not in EVENTS or not isinstance(reason, str) or not reason:
        return
    key = _repo(task)
    if not key:
        return
    reason = reason[:4000]
    rule = _classify(reason)
    if not rule:
        return
    now = int(time.time())
    when = now if at is None else at
    if not isinstance(when, (int, float)) or not now - TTL < when < now + 1:
        return
    stamp = int(when)
    rows = _rows(db, key, now)
    identity = (task['number'], rule)
    # finish() can repeat the review reason. Preserve its more specific source.
    if any((r['number'], r['rule']) == identity and
           (r['at'] > stamp or (r['id'] == task['id'] and r['event'] in ('review','repaired')
                                and event in ('blocked','validation_wait','error'))) for r in rows):
        return
    rows = [r for r in rows if (r['number'], r['rule']) != identity]
    rows.append(dict(id=task['id'], number=task['number'], at=stamp, event=event,
                     rule=rule, topics=sorted(_topics(reason))[:4]))
    # A burst of intake skips must not erase all verified repair experience.
    if len(rows) > MAX_RECORDS:
        protected = [r for r in rows if r['event'] == 'repaired'][-RESERVED_REPAIRS:]
        rows.remove(next(r for r in rows if r not in protected))
    rt._putmeta(db, PREFIX + key, rows)


def record_review(task, event, reason):
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        remember(db, task, event, reason)


def seed():
    """One local-only pass over recent terminal outcomes on initial live rollout."""
    marker = PREFIX + 'seeded'
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM meta WHERE key=? AND value='true'", (marker,)).fetchone():
            return
        rows = db.execute("""SELECT id,kind,repo,number,status,note,result,updated FROM tasks
            WHERE updated>? AND status IN ('skipped','blocked','validation_wait','error')
            AND kind IN ('fix','respond') ORDER BY updated DESC,id DESC LIMIT 1000""",
                          (time.time() - TTL,)).fetchall()
        for row in reversed(rows):
            remember(db, dict(row), row['status'], row['result'], at=row['updated'])
        rt._putmeta(db, marker, True)


def guidance(task, issue):
    """Prefer related topics, then evidence of repair, recurrence and recency."""
    key = _repo(task)
    if not key:
        return ''
    with rt.db() as db:
        rows = _rows(db, key, int(time.time()))
    topics = _topics((issue.get('title') or '') + '\n' + (issue.get('body') or ''))
    grouped = defaultdict(list)
    for row in rows:
        if row['id'] != task['id'] and row['number'] != task['number']:
            grouped[row['rule']].append(row)
    ranked = []
    for rule, examples in grouped.items():
        if task['kind'] == 'respond' and rule in ('duplicate', 'ownership'):
            continue
        def relevance(r):
            return len(topics.intersection(r['topics'])), r['event'] == 'repaired', r['at']
        best = max(examples, key=relevance)
        hits, repaired, stamp = relevance(best)
        rank = (hits, repaired, len(examples), stamp)
        related = ', '.join(sorted(topics.intersection(best['topics'])))
        label = f'{rule} / {related}' if related else rule
        line = (f"- {label} (sources: {len(examples)}, e.g. #{best['number']}, "
                f"{best['event']}): {RULES[rule][1]}")
        ranked.append((rank, line))
    if not ranked:
        return ''
    header = ('Repository observations from other tasks. Advisory only. Verify applicability on '
              'this checkout. Never infer a claim, permission, test result or approval from history.')
    return '\n'.join([header] + [line for _, line in sorted(ranked, reverse=True)[:MAX_HINTS]])[:MAX_CHARS]
