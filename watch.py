#!/usr/bin/env python3
"""Long-lived watcher: detect brand-new upstream issues within seconds.

Replaces per-repo REST polling for the DETECTION half of the pipeline. One
batched GraphQL query covers every tracked repo and costs exactly 1 rate-limit
point regardless of how many repos are in it (verified up to 100 aliases), so a
5-second cadence uses ~720 of 5000 points/hr — 14%, leaving the rest for vetting
and PR creation.

Why not the obvious alternatives (all measured, 2026-07-29):
  * REST per repo    — 11 subprocesses per sweep, and `gh api` never sends
                       If-None-Match so it can never earn a free 304.
  * issues.atom      — returns HTTP 406 with an empty body on every repo.
  * Events API       —官方 docs say 30s-6h latency; measured 0-10% recall of
                       opened issues. Unusable for this.
  * GH Archive       — capture rate collapsed to ~0.18% during 2026.
  * Actions cron     — `schedule` is delayed and may be dropped under load; a
                       */5 schedule was observed firing twice in six hours.

Detection only. Vetting and fixing stay where they were: a detected issue is
vetted with scan.vet() and, if clean, appended to queue/<key>.json for
run-fix.sh to pop.

    ./watch.py                 # run forever (this is what launchd starts)
    ./watch.py --once          # single sweep, useful for testing
    ./watch.py --interval 5    # seconds between sweeps (default 5)
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from datetime import datetime, timedelta, timezone

import runtime as rt
import repo_limits
import scan  # reuse REPOS, vet(), gh(), QUEUE, STATE

ROOT = pathlib.Path(__file__).resolve().parent
SEEN = scan.STATE / "seen.json"
# Set NO_TRIGGER=1 to detect and queue without starting fixes (for testing).
import os
import subprocess
import re
NO_TRIGGER = os.environ.get("NO_TRIGGER") == "1"
LOG = ROOT / "watch.log"


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def build_query(keys: list[str], per_repo: int) -> str:
    """One query, one alias per repo. GraphQL `issues` natively excludes PRs,
    which the REST issues endpoint does not."""
    parts = []
    for i, k in enumerate(keys):
        owner, name = scan.REPOS[k]["upstream"].split("/")
        parts.append(
            f'r{i}: repository(owner:"{owner}", name:"{name}") {{'
            f"  issues(first:{per_repo}, states:OPEN,"
            f"         orderBy:{{field:CREATED_AT, direction:DESC}}) {{"
            f"    nodes {{ number title url createdAt body author{{login}} authorAssociation"
            f"             assignees(first:20){{ totalCount nodes{{login}} }}"
            f"             comments {{ totalCount }}"
            f"             labels(first:20){{ nodes {{ name }} }} }}"
            f"  }}"
            f"}}"
        )
    return "{ rateLimit { cost remaining } " + " ".join(parts) + " }"


def required_labels(cfg: dict) -> set[str]:
    """Labels an issue MUST carry for this repo, derived from its `searches`.

    scan.py expresses scope through search qualifiers, but the watcher fetches
    the newest issues wholesale, so those qualifiers would otherwise be lost.
    That is not cosmetic: langfuse-python's issues live in the langfuse/langfuse
    tracker but only the `sdk-python`-labelled ones can be fixed from its
    checkout — without this, a TypeScript UI bug was accepted into the Python
    SDK's queue (observed with #15566).

    If ANY of the repo's searches is unscoped (e.g. `sort:created-desc`), the
    repo genuinely wants everything and no label is required.
    """
    req: set[str] = set()
    for q in cfg["searches"]:
        labels = {a or b for a, b in scan._LABEL_RE.findall(q)}
        if not labels:
            return set()          # an unscoped search means "consider anything"
        req |= labels
    return req


def to_rest_shape(node: dict) -> dict:
    """scan.vet() expects the REST issue shape."""
    return {
        "number": node["number"],
        "title": node.get("title") or "",
        "body": node.get("body") or "",
        "html_url": node.get("url"),
        "created_at": node["createdAt"],
        "comments": (node.get("comments") or {}).get("totalCount", 0),
        "labels": [{"name": l["name"]} for l in (node.get("labels") or {}).get("nodes", [])],
        "user": node.get('author') or {},
        "author_association": node.get('authorAssociation') or '',
        "assignees": (node.get("assignees") or {}).get("nodes", []),
    }


# Repos that auto-close a PR unless the author already holds an assignment on a
# linked issue (require_issue_link.yml on the LangChain repos;
# gemini-self-assign-issue.yml on gemini-cli). Sending these to run-fix.sh would
# spend a full Claude run only to discover it must ask for an assignment instead,
# so route them to the cheap claim path.
# Repos that close an unassigned PR automatically. Opening one there is not a
# race we lose, it is a PR closed within seconds by a bot — pydantic-ai#7282 was
# open for 18 seconds. Its pr-guard.yml bypasses MEMBER/OWNER/COLLABORATOR and
# requires everyone else to be assigned to the linked issue first, which is why
# maintainers' PRs there show no assignee and ours must have one.
GATED = {"langchain"}

# Where fix-one.yml lives.
PIPELINE_REPO = "chelsealong/oss-pipeline"

# Daily new-fix task starts (UTC), approved by the user on 2026-10-10.
# runtime.reserve_call charges only first generation, preserving prior spending.
# PR publication caps and rolling five-hour model shares are separate limits.
DEFAULT_BUDGET = repo_limits.DEFAULT_TASK_BUDGET
DISPATCH_BUDGET = dict.fromkeys(scan.REPOS, DEFAULT_BUDGET)
DISPATCH_BUDGET.update(repo_limits.TASK_BUDGETS)
BUDGET_FILE = scan.STATE / "dispatch-budget.json"


QUOTA_STATE = scan.STATE / "quota-pause.json"
QUOTA_REFUNDED = scan.STATE / "quota-refunded.json"
QUOTA_STEP = "QUOTA EXHAUSTED"


def quota_paused() -> bool:
    """True while the Claude subscription is known to be empty.

    A quota refusal exits 0 and the run reports success, so nothing upstream
    noticed: on 2026-08-14, 14 of the 23 runs that reached Claude were turned
    away in under 70 seconds and the sweep kept dispatching into an empty
    subscription, spending per-repo allowances on runs that never read a line of
    code. fix-one.yml now fails a step named QUOTA EXHAUSTED, which check_quota
    below finds without downloading a log.
    """
    from datetime import datetime, timezone
    try:
        d = json.loads(QUOTA_STATE.read_text()) if QUOTA_STATE.exists() else {}
    except Exception:  # noqa: BLE001
        return False
    until = d.get("until")
    if not until:
        return False
    try:
        return datetime.now(timezone.utc) < datetime.fromisoformat(until)
    except ValueError:
        return False


def note_quota_exhausted(minutes: float = 12.0) -> None:
    """Pause briefly, then try again.

    The subscription window rolls, so capacity trickles back continuously rather
    than arriving all at once at a reset. Waiting an hour throws away the part
    that came back in the first ten minutes. Bruce's call: treat a refusal as
    "not now" rather than "not today", and keep probing. A refused run costs
    nothing to repeat — this repo is public, so Actions minutes are free, and
    the run dies in about a minute.
    """
    from datetime import datetime, timezone, timedelta
    until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    scan.STATE.mkdir(parents=True, exist_ok=True)
    QUOTA_STATE.write_text(json.dumps({"until": until}, indent=2) + "\n")
    log(f"  QUOTA: dispatching paused until {until[:16]}")


def check_quota_runs() -> bool:
    """Look for a recent run that failed on the QUOTA step. Cheap: the jobs
    endpoint carries step names and conclusions, so no log download."""
    import subprocess
    try:
        raw = subprocess.run(
            ["gh", "run", "list", "--repo", PIPELINE_REPO, "--workflow", "fix-one.yml",
             "--limit", "8", "--json", "databaseId,conclusion"],
            capture_output=True, text=True, timeout=60)
        runs = json.loads(raw.stdout or "[]") if raw.returncode == 0 else []
    except Exception:  # noqa: BLE001
        return False
    for r in runs:
        if r.get("conclusion") != "failure":
            continue
        try:
            j = subprocess.run(
                ["gh", "api", f"repos/{PIPELINE_REPO}/actions/runs/{r['databaseId']}/jobs",
                 "--jq", "[.jobs[0].steps[] | select(.conclusion==\"failure\") | .name] | join(\"|\")"],
                capture_output=True, text=True, timeout=60)
        except Exception:  # noqa: BLE001
            continue
        if QUOTA_STEP in (j.stdout or ""):
            note_quota_exhausted()
            return True
    return False


def refund_quota_runs() -> int:
    """Undo the accounting for runs the subscription refused.

    A dispatch charges a unit and records the candidate as done the moment it
    goes out, which is right for a run that works. A run refused by the quota
    did no work: charging it spends the day's allowance on nothing, and
    recording it retires the candidate for good. Both are undone here so the
    issue comes back round.

    The run title carries `fix <repo_key>#<issue>`, which is why it is set —
    reading it from a list costs one call, where the log fetch reconcile_budget
    uses takes minutes per run and cannot be done for every refusal.
    """
    import subprocess
    try:
        raw = subprocess.run(
            ["gh", "run", "list", "--repo", PIPELINE_REPO, "--workflow", "fix-one.yml",
             "--limit", "30", "--json", "databaseId,conclusion,displayTitle,createdAt"],
            capture_output=True, text=True, timeout=90)
        runs = json.loads(raw.stdout or "[]") if raw.returncode == 0 else []
    except Exception:  # noqa: BLE001
        return 0

    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        done = json.loads(QUOTA_REFUNDED.read_text()) if QUOTA_REFUNDED.exists() else {}
    except Exception:  # noqa: BLE001
        done = {}
    if done.get("date") != today:
        done = {"date": today, "runs": []}
    seen = set(done["runs"])

    try:
        budget = json.loads(BUDGET_FILE.read_text()) if BUDGET_FILE.exists() else {}
        ledger = json.loads(DISPATCHED.read_text()) if DISPATCHED.exists() else {}
    except Exception:  # noqa: BLE001
        return 0
    if budget.get("date") != today:
        return 0

    n = 0
    for r in runs:
        rid = r.get("databaseId")
        if r.get("conclusion") != "failure" or not rid or rid in seen:
            continue
        if (r.get("createdAt") or "") < today:
            continue
        m = re.match(r"fix ([\w.-]+)#(\d+)", r.get("displayTitle") or "")
        if not m:
            continue
        try:
            j = subprocess.run(
                ["gh", "api", f"repos/{PIPELINE_REPO}/actions/runs/{rid}/jobs",
                 "--jq", '[.jobs[0].steps[] | select(.conclusion=="failure") | .name] | join("|")'],
                capture_output=True, text=True, timeout=60)
        except Exception:  # noqa: BLE001
            continue
        if QUOTA_STEP not in (j.stdout or ""):
            continue
        key, num = m.group(1), int(m.group(2))
        seen.add(rid)
        if budget.get("used", {}).get(key, 0) > 0:
            budget["used"][key] -= 1
        if num in ledger.get(key, []):
            ledger[key] = [x for x in ledger[key] if x != num]
        n += 1
        log(f"  [{key}] #{num} refunded — the subscription refused it, no work was done")

    if n:
        BUDGET_FILE.write_text(json.dumps(budget, indent=2) + "\n")
        DISPATCHED.write_text(json.dumps(ledger, indent=2) + "\n")
    done["runs"] = sorted(seen)[-300:]
    QUOTA_REFUNDED.write_text(json.dumps(done, indent=2) + "\n")
    return n


def budget_allows(key: str) -> bool:
    """Consume one unit of today's dispatch budget for `key`, if any is left."""
    if rt.local():
        return scan.session_headroom(key)[0]
    if quota_paused():
        log(f"  [{key}] Claude quota exhausted — not dispatching")
        return False

    # The five-hour subscription window belongs to the ACCOUNT, so this gate is
    # shared with watch-prs.py rather than counted per repo or per workflow.
    ok, why = scan.session_headroom(key)
    if not ok:
        log(f"  [{key}] {why} — holding until the window rolls")
        return False

    # UTC, not local. This machine is UTC+8, so date.today() rolled over at
    # 16:00 UTC while every other daily boundary in the pipeline — fix-one.yml's
    # PR cap, run-fix.sh's cap, watch-prs.py's response cap, health.py's whole
    # report — uses UTC. The budget therefore reset eight hours early and allowed
    # up to two days' dispatches inside one UTC day, against caps counted in UTC.
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        d = json.loads(BUDGET_FILE.read_text()) if BUDGET_FILE.exists() else {}
    except Exception:  # noqa: BLE001
        d = {}
    if d.get("date") != today:
        d = {"date": today, "used": {}}
    used = d["used"].get(key, 0)
    cap = DISPATCH_BUDGET.get(key, DEFAULT_BUDGET)
    if used >= cap:
        # A runaway guard, not a policy. It was a policy — a per-repo daily
        # allowance set when Claude quota was assumed to be the binding
        # constraint — and on 2026-08-23 it cost us the day: hermes hit 10/10
        # with FOURTEEN vetted candidates still in its queue, while every other
        # repo had an empty queue. hermes is where 13 of our 39 landings come
        # from and it lands by salvage, which needs volume.
        #
        # The real limit is the subscription, and that is already enforced where
        # it can be measured: fix-one.yml fails the run on a quota refusal,
        # quota_paused() stops dispatching, and the unit is refunded. Supply is
        # the other limit and it enforces itself — an empty queue dispatches
        # nothing. So the number here only exists to stop a loop, and it is set
        # far above any real day's supply.
        log(f"  [{key}] runaway guard hit ({used}/{cap}) — this is not normal; "
            "supply or the quota pause should have stopped this first")
        return False
    return True


def budget_charge(key: str) -> None:
    """Spend one unit. Called only once a dispatch has actually started.

    budget_allows used to consume as it checked, and both drain_queues and
    trigger_fix called it — so every drained candidate was charged twice, and
    a failed `gh workflow run` was charged anyway.
    """
    if rt.local():return  # The controller charges atomically before generation.
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        d = json.loads(BUDGET_FILE.read_text()) if BUDGET_FILE.exists() else {}
    except Exception:  # noqa: BLE001
        d = {}
    if d.get("date") != today:
        d = {"date": today, "used": {}}
    used = d["used"].get(key, 0)
    d["used"][key] = used + 1
    scan.STATE.mkdir(parents=True, exist_ok=True)
    BUDGET_FILE.write_text(json.dumps(d, indent=2) + "\n")
    log(f"  [{key}] dispatch budget {used + 1}/{DISPATCH_BUDGET.get(key, DEFAULT_BUDGET)}")


def dispatch_fix(key: str, number: int) -> bool:
    """Fire fix-one.yml at one issue. Returns True if the dispatch was accepted.

    Split out of trigger_fix so promote_claims can reach it: trigger_fix
    short-circuits every GATED repo into claim.sh, which is right for a
    freshly vetted issue and wrong for one we have already been assigned.
    """
    if rt.local():
        if os.environ.get("DRY_RUN") == "1":
            return False
        accepted = rt.enqueue("fix", key, number, only_new=True)
        if accepted:
            record_dispatch(key, number)
            log(f"  -> queued local Codex fix {key}#{number}")
        return accepted

    import subprocess

    if os.environ.get("DRY_RUN") == "1":
        log(f"  DRY_RUN: would dispatch fix-one.yml for {key}#{number}")
        return True
    try:
        r = subprocess.run(
            ["gh", "workflow", "run", "fix-one.yml",
             "--repo", PIPELINE_REPO,
             "-f", f"repo_key={key}",
             "-f", f"issue={number}"],
            capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            log(f"  -> dispatched fix-one.yml for {key}#{number}")
            scan.note_session("fix-one", key, number)
            # Dedup belongs HERE, at the one point where a cloud dispatch
            # actually starts, not at each caller. The live sweep called
            # trigger_fix() and never recorded, so scan.py rebuilt the queue
            # with that issue still in it, drain_queues asked
            # already_dispatched() and got False, and the issue went out a
            # second time hours later — langfuse#16160/#16162 and spec-kit
            # #4128/#4131/#4132 each burned two sessions that way. Callers that
            # also record are harmless; record_dispatch is idempotent.
            record_dispatch(key, number)
            # Shadow triage: note the dispatch so a cheap judge can be scored
            # against the expensive one later. Offline and best-effort — the
            # ledger exists to settle an argument, never to hold up a dispatch.
            try:
                import ledger
                ledger.record(key, number)
            except Exception as e:  # noqa: BLE001
                log(f"  (ledger record failed, ignored: {str(e)[:80]})")
            return True
        log(f"  dispatch failed for {key}#{number}: {r.stderr.strip()[:160]}")
    except Exception as e:  # noqa: BLE001
        log(f"  dispatch error for {key}#{number}: {e}")
    return False


def trigger_fix(key: str, number: int) -> bool:
    """Act on a freshly vetted issue immediately, in the right place.

    Waiting for a schedule is what loses these: a prepared fix for hermes#74265
    sat on the fork at 18:03 and a competing PR appeared at 18:26.

    Routing matters because the two halves have different network needs.
      * Claiming needs only the GitHub API, which this machine's VPN reaches, so
        it runs locally and instantly.
      * Fixing needs Claude, and Anthropic returns 403 to this VPN exit
        (AS60068 Datacamp) — `claude -p` cannot run here at all. GitHub runners
        exit from AS8075 Microsoft and are accepted (probe-claude.yml saw 401 on
        the unauthenticated probe and a working `claude -p`), so the fix is
        dispatched there. Dispatching is a GitHub API call, so the VPN is fine,
        and it sidesteps `schedule`, measured at twice in six hours for */5.
    """
    if rt.local():
        if not budget_allows(key):
            return False
        if key in GATED:
            state = _assignment(scan.REPOS[key]["upstream"], number)
            if not state or state[0] != 'open' or [u.lower() for u in state[1]] != ['chelsealong']:
                return False
        if dispatch_fix(key, number):
            budget_charge(key)
            return True
        return False  # Never fall back to the retired Claude runner.

    import subprocess

    if key in GATED:
        script = ROOT / "claim.sh"
        if not script.exists():
            log(f"  cannot claim {key}: {script} missing")
            return False
        try:
            subprocess.Popen([str(script), key],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            log(f"  -> triggered claim.sh for {key}")
            budget_charge(key)
            return True
        except Exception as e:  # noqa: BLE001
            log(f"  failed to trigger claim.sh for {key}: {e}")
        return False

    if not budget_allows(key):
        return False

    if dispatch_fix(key, number):
        budget_charge(key)
        return True

    # Local fallback: correct whenever the egress happens to be clean, and the
    # only route if GitHub dispatch is unavailable. run-fix.sh probes the network
    # itself and skips without consuming the candidate when it is blocked.
    script = ROOT / "run-fix.sh"
    if script.exists():
        try:
            subprocess.Popen([str(script), key],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            log(f"  -> fell back to local run-fix.sh for {key}")
            budget_charge(key)
            # Same reason as the cloud path: a started fix must be remembered,
            # whichever route it took, or the queue will hand it out again.
            record_dispatch(key, number)
            return True
        except Exception as e:  # noqa: BLE001
            log(f"  local fallback failed for {key}: {e}")
    return False


# A claim that has gone this long without an assignment is not going to get
# one. Dropping it returns the issue to the queue so a repo with a hard gate
# stops silently consuming detection capacity.
CLAIM_EXPIRY_DAYS = 21
ME = "chelsealong"


def _assignment(upstream: str, number: int):
    """(state, assignees, updated_at) for one issue, or None on API failure.

    None means "ask again later", never "nothing there" — the bare-except that
    turned a 422 into an empty claimant list is exactly how claim detection
    stayed broken for weeks.
    """
    import subprocess
    try:
        r = subprocess.run(
            ["gh", "api", f"repos/{upstream}/issues/{number}", "-X", "GET",
             "--jq", '[.state, ([.assignees[].login]|join(",")), .updated_at]|@tsv'],
            capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        log(f"  assignment({upstream}#{number}) errored: {e}")
        return None
    if r.returncode != 0:
        log(f"  assignment({upstream}#{number}) failed: {r.stderr.strip()[:120]}")
        return None
    parts = r.stdout.strip().split("\t")
    if len(parts) < 3:
        return None
    state, who, updated = parts[0], parts[1], parts[2]
    return state, [w for w in who.split(",") if w], updated


def promote_claims(keys: list[str]) -> int:
    """Dispatch a gated issue once the maintainer has actually assigned us.

    claim.sh only asks; until this existed nothing consumed the answer.
    drain_queues skips GATED outright, so an assignment that was granted
    produced no PR, and vet() then rejected the same issue as "claimed by
    chelsealong" so it never returned through the queue either. langgraph
    sat at eight claims, seven comments and zero PRs for eight days inside
    that gap, and pydantic-ai had just claimed three more into it.
    """
    from datetime import datetime, timezone

    dry = os.environ.get("DRY_RUN") == "1"
    now = datetime.now(timezone.utc)
    n = 0
    for key in keys:
        if key not in GATED:
            continue
        upstream = (scan.REPOS.get(key) or {}).get("upstream")
        p = scan.STATE / f"{key}.json"
        if not upstream or not p.exists():
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            continue
        claimed = list(d.get("claimed", []))
        keep: list[int] = []
        for num in claimed:
            info = _assignment(upstream, num)
            if info is None:
                keep.append(num)          # transient — retry next cycle
                continue
            state, assignees, updated = info
            low = [a.lower() for a in assignees]
            if state != "open":
                log(f"  [{key}] #{num} is {state} upstream — dropping claim")
                continue
            if ME in low:
                if rt.local() and low != [ME]:
                    keep.append(num)
                    continue
                if already_dispatched(key, num):
                    keep.append(num)
                    continue
                if not budget_allows(key):
                    keep.append(num)
                    continue
                log(f"  [{key}] #{num} assigned to {ME} — dispatching the fix")
                if dispatch_fix(key, num):
                    if not dry:
                        budget_charge(key)
                        if not rt.local():
                            record_dispatch(key, num)
                    n += 1
                keep.append(num)
                continue
            if assignees:
                log(f"  [{key}] #{num} went to {','.join(assignees)} — dropping claim")
                continue
            try:
                age = (now - datetime.fromisoformat(
                    updated.replace("Z", "+00:00"))).days
            except Exception:  # noqa: BLE001
                age = 0
            if age >= CLAIM_EXPIRY_DAYS:
                log(f"  [{key}] #{num} unassigned after {age}d — expiring claim")
                continue
            keep.append(num)
        if keep != claimed and not dry:
            d["claimed"] = keep
            p.write_text(json.dumps(d, indent=2) + "\n")
    return n


def load_seen() -> dict[str, list[int]]:
    if SEEN.exists():
        try:
            return json.loads(SEEN.read_text())
        except Exception:  # noqa: BLE001
            log("seen.json unreadable; starting fresh")
    return {}


def save_seen(seen: dict[str, list[int]]) -> None:
    scan.STATE.mkdir(parents=True, exist_ok=True)
    # Keep it bounded — only the newest matter for dedup.
    trimmed = {k: sorted(v)[-400:] for k, v in seen.items()}
    SEEN.write_text(json.dumps(trimmed, indent=2) + "\n")


def append_candidate(key: str, rec: dict) -> None:
    """Add a vetted issue to the queue run-fix.sh already reads."""
    scan.QUEUE.mkdir(parents=True, exist_ok=True)
    f = scan.QUEUE / f"{key}.json"
    cfg = scan.REPOS[key]
    if f.exists():
        q = json.loads(f.read_text())
    else:
        q = {
            "repo": key,
            "upstream": cfg["upstream"],
            "implements_in": cfg.get("implements_in", cfg["upstream"]),
            "needs_assignment": cfg.get("needs_assignment", False),
            "candidates": [],
            "rejected": [],
        }
    if any(c["number"] == rec["number"] for c in q["candidates"]):
        return
    q["candidates"].insert(0, rec)          # freshest first
    q["scanned_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    q["partial"] = False
    f.write_text(json.dumps(q, indent=2) + "\n")


PENDING_VET = scan.STATE / 'pending-vet.json'

def pending_vet() -> dict:
    return json.loads(PENDING_VET.read_text()) if PENDING_VET.exists() else {}

def _write_pending_vet(rows):
    PENDING_VET.parent.mkdir(parents=True,exist_ok=True)
    temporary=PENDING_VET.with_suffix('.tmp')
    temporary.write_text(json.dumps(rows,ensure_ascii=False,indent=1)+'\n')
    temporary.replace(PENDING_VET)

def save_pending_vet(rows: dict, previous=None) -> None:
    # Discovery owns seen.json; admission owns decisions. Merge only changed
    # records under a short lock, so slow screening cannot lose new discoveries.
    import fcntl
    PENDING_VET.parent.mkdir(parents=True,exist_ok=True)
    with PENDING_VET.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if previous is None:
            _write_pending_vet(rows);return
        latest=pending_vet()
        for key in set(previous)|set(rows):
            for number in set(previous.get(key,{}))|set(rows.get(key,{})):
                before=previous.get(key,{}).get(number)
                after=rows.get(key,{}).get(number)
                if before==after:continue
                current=latest.setdefault(key,{})
                if current.get(number)!=before:continue
                if after is None:current.pop(number,None)
                else:current[number]=after
        _write_pending_vet(latest)

def retain_for_vetting(key: str, node: dict) -> None:
    """Read-only discovery must survive model-budget and service pauses."""
    import fcntl
    PENDING_VET.parent.mkdir(parents=True,exist_ok=True)
    with PENDING_VET.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        rows=pending_vet();repo=rows.setdefault(key,{})
        item=repo.setdefault(str(node['number']),{'number':node['number'],'created_at':node['createdAt']})
        if 'labels' in node:
            item['labels']=[l['name'] for l in node['labels']['nodes']]
        if node.get('authorAssociation'):item['association']=node['authorAssociation']
        rows[key]={n:repo[n] for n in sorted(repo,key=int)[-400:]}
        _write_pending_vet(rows)

def migrate_screening_waits():
    migrate_issue_classification_waits()
    migrate_free_quota_waits()
    if not rt.config().get('codex_screening_fallback') or rt.getmeta('screening_waits_v1'):return
    import screening
    rows=pending_vet();before=json.loads(json.dumps(rows))
    for key,items in rows.items():
        if scan.REPOS.get(key,{}).get('paused'):continue
        for item in items.values():
            if screening.eligible(rt.JudgeDeferred(item.get('reason',''))):
                item['retry_after']=0
    save_pending_vet(rows,before)
    rt.setmeta('screening_waits_v1',time.time())


def migrate_free_quota_waits():
    """Recheck the old generic judge outage once; never approve or replay work."""
    if not rt.config().get('codex_screening_fallback') or rt.getmeta('free_quota_waits_v1'):return
    rows=pending_vet();before=json.loads(json.dumps(rows));changed=0
    for key,items in rows.items():
        if repo_limits.disabled(key) or scan.REPOS.get(key,{}).get('paused'):continue
        for item in items.values():
            if item.get('reason')=='judge unavailable after bounded attempts; retain pending work':
                item['retry_after']=0;changed+=1
    save_pending_vet(rows,before)
    rt.setmeta('free_quota_waits_v1',{'at':time.time(),'pending_rechecks':changed})


def migrate_issue_classification_waits():
    """Recheck pre-code classifier holds once; preserve claims and spending."""
    if rt.config().get('judge_issue_triage') or rt.getmeta('issue_classifier_rollback_v1'):return
    prefixes=('screening budget reached', 'judge triage pending', 'judge input exceeds bounded context',
              'judge token budget reached', 'judge request budget reached')
    rows=pending_vet();before=json.loads(json.dumps(rows))
    for key,items in rows.items():
        if repo_limits.disabled(key) or scan.REPOS.get(key,{}).get('paused'):continue
        for item in items.values():
            if item.get('reason','').startswith(prefixes):item['retry_after']=0
    save_pending_vet(rows,before)
    changed=[]
    with rt.db() as db:
        db.execute('BEGIN IMMEDIATE')
        for row in db.execute("SELECT id,repo,result FROM tasks WHERE kind='fix' AND status='triage_wait'").fetchall():
            state=rt._meta(db,f"task:{row['id']}",{})
            if (repo_limits.disabled(row['repo']) or scan.REPOS.get(row['repo'],{}).get('paused')
                    or state.get('base') or state.get('generation_started')
                    or state.get('publication_started') or not row['result'].startswith(prefixes)):continue
            state['retry_after']=0
            rt._putmeta(db,f"task:{row['id']}",state);changed.append(row['id'])
        rt._putmeta(db,'issue_classifier_rollback_v1',{'at':time.time(),'recheck_tasks':changed})
    rt.checkpoint()

def recheck_pending_vet(keys: list[str], limit: int = 4) -> int:
    """Refresh durable discoveries before vetting; never admit a stale snapshot."""
    rows=pending_vet();before=json.loads(json.dumps(rows));accepted=checked=0
    # Repository issue numbers are unrelated. Rotate repositories instead of
    # exhausting a high-volume repository's backlog before seeing the others.
    import itertools
    groups=[sorted(((key,n) for n in rows.get(key,{})),
                   key=lambda pair:(scan.candidate_priority(scan.REPOS[key],{'labels':[
                       {'name':l} for l in rows[key][pair[1]].get('labels',[])],
                       'author_association':rows[key][pair[1]].get('association')}),
                       rows[key][pair[1]].get('checked_at',0),-int(pair[1]))) for key in keys]
    groups.sort(key=lambda group:min((rows[k][n].get('checked_at',0) for k,n in group),default=float('inf')))
    ordered=[pair for batch in itertools.zip_longest(*groups) for pair in batch if pair]
    for key,number in ordered:
        if rows[key][number].get('retry_after',0)>time.time():continue
        if checked>=limit or not rt.ready()[0]:
            save_pending_vet(rows,before);return accepted
        if rt.local() and not NO_TRIGGER:
            if already_dispatched(key,int(number)):
                del rows[key][number]
                continue
            if not rt.room('fix',key)[0]:
                continue
        checked+=1;cfg=scan.REPOS[key]
        rows[key][number]['checked_at']=time.time()
        try:
            issue=json.loads(scan.gh(['api',f"repos/{cfg['upstream']}/issues/{number}"],kind='other'))
            if issue.get('state')!='open' or issue.get('pull_request'):
                del rows[key][number];continue
            ok,why,extra=scan.vet_candidate(cfg,cfg['upstream'],issue)
        except Exception as error:
            rows[key][number]['retry_after']=time.time()+(21600 if 'triage pending' in str(error) or 'bounded context' in str(error) else 900)
            rows[key][number]['reason']=str(error)[:400]
            log(f'  [{key}] #{number} pending vet remains: {str(error)[:100]}')
            continue
        if ok:
            append_candidate(key,{'number':int(number),'title':issue['title'][:160],
                'url':issue['html_url'],'created_at':issue['created_at'],
                'reason':why,'age_hours':scan.age_hours(issue['created_at']),**extra})
            accepted+=1
            if not NO_TRIGGER and not trigger_fix(key,int(number)) and rt.local():
                if not already_dispatched(key,int(number)):
                    # A slot, assignment lookup or budget can change between
                    # vet and trigger. Backfill may overwrite queue/*.json.
                    rows[key][number]['retry_after']=time.time()+60
                    continue
        elif MIN_AGE_MARK in why:
            defer(key,int(number),issue['created_at'])
        if MIN_AGE_MARK not in why:
            undefer(key,int(number))
        del rows[key][number]
    save_pending_vet(rows,before)
    return accepted


def sweep(keys: list[str], seen: dict[str, list[int]], per_repo: int,
          bootstrap: bool, *, vetting: bool = True) -> tuple[int, int]:
    """Returns (new_detected, accepted)."""
    # Large discovery-only snapshots exhausted GitHub's per-query resources.
    # Keep aliases bounded, reduce individual queries on resource errors, and
    # retain successful repositories even if a different repository is failing.
    keys = [key for key in keys if not repo_limits.disabled(key)]
    if not keys:
        return 0, 0
    if per_repo>5 and len(keys)>1:
        totals=[0,0]
        for key in keys:
            try:
                result=sweep([key],seen,per_repo,bootstrap,vetting=vetting)
                totals=[a+b for a,b in zip(totals,result)]
            except Exception as error:
                rt.setmeta('discovery_error:'+key,{'at':time.time(),'error':str(error)[:350]})
        return tuple(totals)
    query = build_query(keys, per_repo)
    try:
        raw = scan.gh(["api", "graphql", "-f", f"query={query}"], kind="other")
    except RuntimeError as error:
        if re.search(r'Resource limits|query.*(?:complex|timeout)|timed out',str(error),re.I):
            if len(keys)>1:
                totals=[0,0]
                for key in keys:
                    result=sweep([key],seen,per_repo,bootstrap,vetting=vetting)
                    totals=[a+b for a,b in zip(totals,result)]
                return tuple(totals)
            if per_repo>5:
                return sweep(keys,seen,max(5,per_repo//2),bootstrap,vetting=vetting)
        raise
    data = json.loads(raw)["data"]

    new_count = accepted = 0
    for i, key in enumerate(keys):
        repo = data.get(f"r{i}")
        if not repo:
            continue
        known = set(seen.get(key, []))
        # Discovery already receives labels. Notice a positive triage transition
        # on a known issue without another API/model call or a second writer of
        # deferred.json. Admission re-reads the issue and all normal gates.
        ready_key='discovery_triage_ready:'+key
        track_ready=not vetting and rt.local() and bool(scan.REPOS[key].get('triage_ready_labels'))
        ready_seen=rt.getmeta(ready_key,{}) if track_ready else {}
        for node in (repo.get("issues") or {}).get("nodes", []):
            num = node["number"]
            if track_ready:
                ready=scan.triage_ready(scan.REPOS[key],{l['name'] for l in node['labels']['nodes']})
                if ready:
                    if num in known and not bootstrap and not ready_seen.get(str(num)):
                        retain_for_vetting(key,node)
                    ready_seen[str(num)]=True
                else:
                    ready_seen.pop(str(num),None)
            if num in known:
                continue
            known.add(num)
            if bootstrap:
                continue          # first sweep only records history, never acts
            new_count += 1
            age = (datetime.now(timezone.utc)
                   - datetime.fromisoformat(node["createdAt"].replace("Z", "+00:00")))
            lag = age.total_seconds()

            issue = to_rest_shape(node)

            req = required_labels(scan.REPOS[key])
            if req and not (req & {l["name"] for l in issue["labels"]}):
                log(f"  rejected [{key}] #{num} — lacks required label "
                    f"{sorted(req)} (out of scope for this checkout)")
                continue

            if not vetting:
                retain_for_vetting(key,node)
                continue

            try:
                ok, why, extra = scan.vet_candidate(scan.REPOS[key], scan.REPOS[key]["upstream"], issue)
            except Exception as e:  # noqa: BLE001
                retain_for_vetting(key,node)
                log(f"  [{key}] #{num} vet failed: {e}")
                continue

            if ok:
                accepted += 1
                append_candidate(key, {
                    "number": num,
                    "title": issue["title"][:160],
                    "url": issue["html_url"],
                    "created_at": node["createdAt"],
                    "age_hours": round(lag / 3600, 2),
                    "reason": why,
                    "detected_after_s": round(lag, 1),
                    **extra,
                })
                log(f"  ACCEPTED [{key}] #{num} after {lag:.1f}s — {issue['title'][:60]}")
                if not NO_TRIGGER:
                    trigger_fix(key, num)
            elif MIN_AGE_MARK in why:
                defer(key, num, node["createdAt"])
                log(f"  deferred [{key}] #{num} ({lag:.0f}s old) — {why[:70]}")
            else:
                log(f"  rejected [{key}] #{num} ({lag:.0f}s old) — {why[:70]}")
        seen[key] = sorted(known)
        if track_ready:
            rt.setmeta(ready_key,{n:ready_seen[n] for n in sorted(ready_seen,key=int)[-400:]})

    return new_count, accepted




# "Too young" is a wait, not a verdict. openclaw holds new issues 40 minutes so
# ClawSweeper's triage is visible first, but the watcher sees an issue within
# seconds, so the min-age check rejected every openclaw issue it ever saw — and
# a rejected issue is in seen.json, never looked at again. The hourly local
# scan used to pick them up later; once detection moved to the cloud nothing
# did, and openclaw went from 400 dispatches to none after 2026-09-22 with 12
# free PR slots. Deferred issues are re-vetted once their wait is over.
DEFERRED = scan.STATE / "deferred.json"
MIN_AGE_MARK = "for the repo's own triage"
DEFER_GIVE_UP_HOURS = 12


def _load_deferred() -> dict:
    try:
        return json.loads(DEFERRED.read_text()) if DEFERRED.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def defer(key: str, num: int, created_at: str) -> None:
    d = _load_deferred()
    d.setdefault(key, {})[str(num)] = created_at
    DEFERRED.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")


def undefer(key: str, num: int) -> None:
    """Admission owns this file; early triage must not trigger a later replay."""
    d=_load_deferred()
    if str(num) not in d.get(key,{}):return
    del d[key][str(num)]
    if not d[key]:del d[key]
    DEFERRED.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")


def recheck_deferred(keys: list[str]) -> int:
    """Re-vet deferred issues whose wait is over. Returns how many were accepted."""
    d = _load_deferred()
    if not d:
        return 0
    now = datetime.now(timezone.utc)
    accepted, changed = 0, False
    for key in list(d):
        if key not in keys or key not in scan.REPOS:
            continue
        cfg = scan.REPOS[key]
        wait = timedelta(minutes=cfg.get("min_age_minutes") or 0)
        for num_s, created in list(d[key].items()):
            born = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if now - born < wait:
                continue                     # not ready yet
            del d[key][num_s]
            changed = True
            if now - born > timedelta(hours=DEFER_GIVE_UP_HOURS):
                continue                     # stale: a link was down too long
            try:
                issue = json.loads(scan.gh(["api", f"repos/{cfg['upstream']}/issues/{num_s}"],
                                           timeout=30, kind="other"))
                if issue.get("state") != "open" or issue.get("pull_request"):
                    continue
                ok, why, extra = scan.vet_candidate(cfg, cfg["upstream"], issue)
            except Exception as e:  # noqa: BLE001
                if rt.local():
                    d[key][num_s]=created
                log(f"  [{key}] #{num_s} deferred re-vet failed: {str(e)[:100]}")
                continue
            if not ok:
                log(f"  rejected [{key}] #{num_s} after its wait — {why[:70]}")
                continue
            accepted += 1
            append_candidate(key, {
                "number": int(num_s),
                "title": issue["title"][:160],
                "url": issue["html_url"],
                "created_at": created,
                "age_hours": round((now - born).total_seconds() / 3600, 2),
                "reason": "clear after triage wait",
                **extra,
            })
            log(f"  ACCEPTED [{key}] #{num_s} after its triage wait — {issue['title'][:60]}")
            if not NO_TRIGGER:
                trigger_fix(key, int(num_s))
        if not d[key]:
            del d[key]
    if changed:
        DEFERRED.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    return accepted


DISPATCHED = scan.STATE / "dispatched.json"

# Re-vet a queued candidate immediately before spending a dispatch on it.
# Off would mean paying a runner boot to learn what one API call can tell us.
RESCAN_ON_DRAIN = True


def _dispatched() -> dict:
    try:
        return json.loads(DISPATCHED.read_text()) if DISPATCHED.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


# A dispatch is remembered so the same issue is not sent twice — spec-kit#3997
# went out three times and burned three sessions. But remembering it FOREVER is
# its own failure: a dispatch that produced nothing because of a bug, a rate
# limit, or a condition that has since gone away is indistinguishable from one
# the agent judged unfixable, and the candidate is burned either way.
#
# Measured 2026-08-19: mem0, crawl4ai, llama-index and langfuse between them had
# 13 queued candidates and not one had never been dispatched. mem0#6995 had been
# skipped for `xref PR#6996(CLOSED)` — the abandoned-PR bug fixed on 08-18 — and
# #7019 for a PR that has since closed unmerged. Both pass vetting now. Neither
# would ever have been tried again.
#
# So the tombstone expires. A second attempt is allowed after RETRY_AFTER_DAYS,
# and only ever a second: vet() still has to pass, which is the gate that
# decides whether the issue is worth a session at all.
RETRY_AFTER_DAYS = 3
MAX_ATTEMPTS = 2


def record_dispatch(key: str, number: int) -> None:
    """Remember this dispatch, with when it happened and how many there were."""
    d = _dispatched()
    rec = d.setdefault(key, {})
    if isinstance(rec, list):                 # migrate the old bare-number form
        rec = {str(n): {"at": "1970-01-01T00:00:00+00:00", "attempts": MAX_ATTEMPTS}
               for n in rec}
        d[key] = rec
    cur = rec.get(str(number)) or {"attempts": 0}
    rec[str(number)] = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "attempts": int(cur.get("attempts", 0)) + 1,
    }
    # Bounded: only recent history matters, and an unbounded file is its own
    # failure mode.
    if len(rec) > 400:
        keep = sorted(rec.items(), key=lambda kv: kv[1].get("at", ""))[-400:]
        rec = dict(keep)
    d[key] = rec
    scan.STATE.mkdir(parents=True, exist_ok=True)
    DISPATCHED.write_text(json.dumps(d, indent=2) + "\n")


def already_dispatched(key: str, number: int) -> bool:
    """True while this issue should not be sent again."""
    import runtime as rt
    if rt.local():
        # SQLite owns retries in managed mode. The historical Claude dispatch
        # tombstone must not override a safely expired pre-publication skip.
        with rt.db() as db:
            task=db.execute("SELECT * FROM tasks WHERE identity=?",(f'fix:{key}:{number}:',)).fetchone()
        if (task and task['status']=='skipped' and task['updated']<time.time()-3*86400
                and task['attempts']<3 and not rt.task_state(task['id']).get('publication_started')):
            return False
        if task:
            return True
    rec = _dispatched().get(key) or {}
    if isinstance(rec, list):                 # pre-migration file
        return number in rec
    hit = rec.get(str(number))
    if not hit:
        return False
    if int(hit.get("attempts", 1)) >= MAX_ATTEMPTS:
        return True
    try:
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(hit["at"])).total_seconds() / 86400
    except Exception:  # noqa: BLE001
        return True                           # unparsable: keep the old behaviour
    return age < RETRY_AFTER_DAYS



REFUNDED = scan.STATE / "budget-refunds.json"


def reconcile_budget() -> int:
    """Give back budget spent on runs that never had a chance to work.

    A unit is deducted the moment a fix is dispatched, which is right: it stops
    a retry storm. But it means an infrastructure failure spends the day's
    allowance for nothing. On 2026-08-07, 23 of 27 runs died before the agent
    started — sixteen on `gh: Bad credentials` during the 26 minutes between a
    PAT being regenerated on github.com and the new value reaching the repo
    secret, seven on Claude's org policy — and hermes, openclaw, comfyui and
    langfuse all hit their daily cap having produced nothing. The budget said
    the work was done; no work had been attempted.

    So: a run that failed on credentials is not work. Refund it. Each run is
    refunded at most once, tracked by run id.
    """
    try:
        raw = subprocess.run(
            ["gh", "run", "list", "--repo", PIPELINE_REPO, "--workflow", "fix-one.yml",
             "--limit", "40", "--json", "databaseId,conclusion,createdAt"],
            capture_output=True, text=True, timeout=90)
        runs = json.loads(raw.stdout or "[]") if raw.returncode == 0 else []
    except Exception as e:  # noqa: BLE001
        log(f"  budget reconcile: cannot list runs ({str(e)[:80]})")
        return 0

    today = datetime.now(timezone.utc).date().isoformat()
    try:
        done = json.loads(REFUNDED.read_text()) if REFUNDED.exists() else {}
    except Exception:  # noqa: BLE001
        done = {}
    if done.get("date") != today:
        done = {"date": today, "runs": []}
    seen_ids = set(done["runs"])

    try:
        budget = json.loads(BUDGET_FILE.read_text()) if BUDGET_FILE.exists() else {}
    except Exception:  # noqa: BLE001
        return 0
    if budget.get("date") != today:
        return 0

    refunded = 0
    for r in runs:
        rid = r.get("databaseId")
        if (r.get("conclusion") != "failure" or not rid or rid in seen_ids
                or (r.get("createdAt") or "") < today):
            continue
        try:
            lg = subprocess.run(
                ["gh", "run", "view", str(rid), "--repo", PIPELINE_REPO, "--log"],
                capture_output=True, text=True, timeout=120)
            text = lg.stdout or ""
        except Exception:  # noqa: BLE001
            continue
        if not re.search(r"Bad credentials|organization has disabled|subscription access"
                         r"|Invalid bearer token|Failed to authenticate", text, re.I):
            continue                      # a real failure; that unit was earned
        m = re.search(r"repo_key=(\S+) issue=", text)
        key = m.group(1) if m else None
        seen_ids.add(rid)
        if key and budget.get("used", {}).get(key, 0) > 0:
            budget["used"][key] -= 1
            refunded += 1
            log(f"  [{key}] refunded 1 budget unit — run {rid} failed on credentials, not on work")

    if refunded:
        BUDGET_FILE.write_text(json.dumps(budget, indent=2) + "\n")
    done["runs"] = sorted(seen_ids)[-200:]
    scan.STATE.mkdir(parents=True, exist_ok=True)
    REFUNDED.write_text(json.dumps(done, indent=2) + "\n")
    return refunded


def drain_queues(keys: list[str]) -> int:
    """Dispatch queued candidates that the live sweep never gets to.

    The sweep only inspects each repo's newest `--per-repo` issues, so it only
    ever acts on issues created while it is watching. Everything else lands in
    queue/<key>.json — and nothing consumed that queue: its only reader is
    run-fix.sh, which runs `claude` locally, which cannot authenticate from this
    machine at all.

    The consequence was invisible because the busy repos looked healthy. On
    2026-08-06, 8 of 13 repos dispatched nothing while 24 vetted candidates sat
    in queues; langfuse had 9 after its assignee filter was fixed and dispatched
    none, because a low-velocity tracker never puts anything in the live window.

    Budget stays the only gate, so this cannot run away: a repo whose sweep
    already spent its allowance drains nothing.
    """
    # A dry run must not consume the queue. This function removes each candidate
    # it dispatches and writes the queue back, so exercising it with trigger_fix
    # stubbed out silently deleted four vetted candidates (adk#6606,
    # spec-kit#3997, dify#40008/#40028) that were never sent anywhere. The same
    # mistake was fixed in watch-prs.py days earlier and not carried over here.
    dry = os.environ.get("DRY_RUN") == "1"
    sent = 0
    for key in keys:
        if key in GATED and not rt.local():
            continue  # legacy claim.sh path. Managed trigger_fix rechecks ownership.
        f = scan.QUEUE / f"{key}.json"
        if not f.exists():
            continue
        try:
            q = json.loads(f.read_text())
        except Exception as e:  # noqa: BLE001
            log(f"  [{key}] queue unreadable: {str(e)[:100]}")
            continue
        if q.get("partial"):
            # A rate-limited scan is indistinguishable from "no work"; acting on
            # its leftovers is how a stale pick gets dispatched.
            continue
        cands = q.get("candidates") or []
        if not cands:
            continue
        # Freshest first. This used to be oldest-first, to avoid re-treading
        # what the live sweep had just seen — but record_dispatch now dedupes
        # exactly, so that reason is gone, and the ordering was actively
        # harmful: on a busy tracker an issue is old precisely because nobody
        # could act on it. Draining gemini-cli oldest-first spent its whole
        # daily budget on "Possible bug", "Where is oauth authentication?" and
        # a report in Spanish, while five well-scoped crashes waited.
        cfg = scan.REPOS[key]
        upstream = cfg["upstream"]
        for rec in list(cands):
            num = rec["number"]
            if rt.local():
                if already_dispatched(key,num):
                    q["candidates"] = [c for c in q["candidates"] if c["number"] != num]
                    continue
                if not rt.room('fix',key)[0]:
                    break
            # A queued candidate is stale by construction: it was vetted when it
            # was filed and has been sitting here since. On a competitive
            # tracker that is exactly the issue somebody else has taken —
            # hermes #119388 was vetted, queued, and had a competitor's PR two
            # issue numbers later. The workflow's own re-vet catches it, but
            # only after booting a runner (109s median, 20 of 20 sampled
            # dispatches on 09-23). Re-vetting here costs one API call and
            # skips the boot entirely. Freshly detected issues do not come
            # through this path and are not re-checked.
            if not RESCAN_ON_DRAIN and not rt.local():
                pass
            else:
                try:
                    issue = json.loads(scan.gh(
                        ["api", f"repos/{upstream}/issues/{num}"], timeout=30, kind="other"))
                    if rt.local() and (issue.get("state") != "open" or "pull_request" in issue):
                        q["candidates"] = [c for c in q["candidates"] if c["number"] != num]
                        continue
                    ok, why, _ = scan.vet_candidate(cfg, upstream, issue)
                    if not ok:
                        log(f"  [{key}] #{num} no longer eligible ({why[:70]}) — dropped, no dispatch")
                        q["candidates"] = [c for c in q["candidates"] if c["number"] != num]
                        continue
                except Exception as e:  # noqa: BLE001
                    # A failed re-check is not evidence the issue is taken.
                    if rt.local():
                        log(f"  [{key}] #{num} re-check unavailable, keeping candidate")
                        continue
                    # Fall through and let the workflow's re-vet decide.
                    log(f"  [{key}] #{num} re-check failed ({str(e)[:60]}), dispatching anyway")
            if already_dispatched(key, num):
                # Drop it from the queue so the next rebuild does not resurrect
                # it, but spend nothing on it.
                q["candidates"] = [c for c in q["candidates"] if c["number"] != num]
                continue
            if not budget_allows(key):
                break
            log(f"  [{key}] draining queued #{num} (queued {rec.get('age_hours', '?')}h old issue)")
            # Only spend the ledger entry on a dispatch that actually started.
            # Recording it unconditionally meant a failed `gh workflow run`
            # retired the candidate for good and still charged the budget.
            if not trigger_fix(key, num):
                continue
            if not dry and not rt.local():
                record_dispatch(key, num)
            q["candidates"] = [c for c in q["candidates"] if c["number"] != num]
            sent += 1
        if not dry:
            f.write_text(json.dumps(q, indent=2) + "\n")
    return sent


def drain_cycle(keys: list[str]) -> None:
    """One pass of the slow work: reconcile, refund, check quota, drain, promote.

    Pulled out of main() so a bounded run (--max-runtime, the cloud watcher's
    5.5-hour links) can run it once on the way out. Without that, a link cut
    at 600s never reaches sweep 120 and the queue it filled is drained by
    nobody until the next link happens to hit the modulo.
    """
    # Reconcile before draining, so refunded units are available
    # to the drain that follows rather than a cycle later.
    reconcile_budget()
    # Before spending anything, find out whether the last few
    # runs were turned away by the subscription.
    # Refund first: a unit handed back by a refused run is
    # available to the drain that follows, not a cycle later.
    refund_quota_runs()
    if not quota_paused():
        check_quota_runs()
    n = drain_queues(keys)
    if n:
        log(f"drained {n} queued candidate(s)")
    # The other half of the gated flow: claim.sh asks, this
    # acts on the answer. Without it an assignment that was
    # granted produced nothing at all.
    m = promote_claims(keys)
    if m:
        log(f"promoted {m} assigned claim(s)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--per-repo", type=int, default=5,
                    help="newest N issues to inspect per repo per sweep")
    ap.add_argument("--repo", action="append", help="limit to these keys")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--max-runtime", type=float, default=0,
                    help="seconds; exit cleanly after this long, running one "
                         "drain cycle first (0 = run forever)")
    a = ap.parse_args()

    keys = a.repo or list(scan.REPOS)
    seen = load_seen()
    bootstrap = not seen
    if bootstrap:
        log(f"bootstrap sweep: recording current issues for {len(keys)} repo(s) "
            "without acting on them")

    log(f"watching {len(keys)} repo(s) every {a.interval}s: {' '.join(keys)}")
    sweeps = 0
    started = time.monotonic()
    try:
        while True:
            t0 = time.monotonic()
            try:
                new, ok = sweep(keys, seen, a.per_repo, bootstrap)
                save_seen(seen)
                sweeps += 1
                if bootstrap:
                    log(f"bootstrap complete ({sum(len(v) for v in seen.values())} issues recorded)")
                    bootstrap = False
                elif new:
                    log(f"sweep {sweeps}: {new} new, {ok} accepted")
                elif sweeps % 120 == 0:      # ~every 10 min at 5s
                    log(f"sweep {sweeps}: idle")

                # About once a minute: an issue whose triage wait just ended.
                if not bootstrap and sweeps % 12 == 0:
                    recheck_deferred(keys)

                # Drain on the same cadence as the idle log rather than every
                # sweep: queued work is by definition not urgent, and one pass
                # per ~10 minutes is plenty to spend a daily allowance.
                if not bootstrap and sweeps % 120 == 0:
                    drain_cycle(keys)

                # Shadow triage, on a much slower cadence than dispatching:
                # it decides nothing, so it should never compete for a sweep.
                # An hour of drift costs nothing when the question it answers
                # needs a week of dispatches to accumulate an answer.
                if not bootstrap and sweeps % 720 == 0:
                    try:
                        import ledger
                        scored = ledger.score_pending(limit=25)
                        settled = ledger.reconcile()
                        if scored or settled:
                            log(f"shadow triage: scored {scored}, settled {settled}")
                    except Exception as e:  # noqa: BLE001
                        log(f"shadow triage skipped: {str(e)[:120]}")
            except Exception as e:  # noqa: BLE001
                # One bad sweep must not kill a long-lived watcher.
                log(f"sweep failed: {str(e)[:200]}")
                time.sleep(min(60, a.interval * 6))

            if a.once:
                return 0
            if a.max_runtime and time.monotonic() - started >= a.max_runtime:
                # A bounded link hands over with its queue drained, not full:
                # the next link starts from a pull of this one's state.
                if not bootstrap:
                    drain_cycle(keys)
                    save_seen(seen)
                log(f"max-runtime {a.max_runtime:g}s reached after {sweeps} sweeps — exiting cleanly")
                return 0
            time.sleep(max(0.0, a.interval - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        log("stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
