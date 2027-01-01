# January 1, 2027 Omnigent follow-up

Wait five UTC weekdays after opening or updating a PR before its single
CI renewal. Recheck the current signed history, approval state and DCO.
Allow up to two renewal assessments in 24 hours, one per assigned reviewer.
An earlier signed validation merge also counts. For a repairable defect found
during renewal, use the full generation, testing and independent review gates
and limit changes to that PR's existing files. Keep renewal evidence separate.
Put reviewed UI screenshots inside the Demo section. Use frozen dependencies
and isolate Omnigent Python setup from credentials and other jobs.
Only on an already renewed, expired, otherwise healthy PR without any
discussion, after five further working days, allow one factual review request
in the original thread. Respect reassignment, upstream reminders, reviews
and new activity. Never duplicate a reminder, mention extra users, or send
more than one per day overall or one per reviewer per seven days.

# January 1, 2027 cloud intake and validation

OpenClaw may run two independent new fixes only with two available daily and
open PR slots and enough runner resources. Serialize publication and reserve
capacity across GitHub indexing delays. Prefer recent yield and available slots
only among eligible fresh fixes, alternating with fair scheduling. Keep all
existing review, repository and spending limits.
During initial OpenClaw and ADK generation, require two positive checks of
the same other contributor's same-repository closing PR before interrupting
that turn. Require server confirmation. Keep normal final eligibility checks.
Hold Android visual fixes without a target before generation. For OpenClaw
upgrade proof, use a disposable remote-free snapshot only in the task cache.
The snapshot alone never proves a test passed.

# December 22 cloud screening budget

The user approved 15 subscription screening calls per rolling five hours and
45 per rolling 24 hours. These are sublimits within the shared 60 calls per
five hours. Preserve spending across deployments, independent review slots,
free-only API restrictions, repository caps and ADK coordination limits.

# December 22 intake recovery

On Omnigent, a single non-reporter maintainer routed by GitHub Actions on
a triaged, help-wanted Bug may be a triage contact. Verify the current roster,
labels and latest assignment at each gate. Keep all claim and linked PR checks.
Managed LangChain fixes require a current sole assignment to chelsealong.

# December 19 harness coverage

Disable all issue scanning, work, replies and PR maintenance for LlamaIndex,
Dify, LiteLLM, Firecrawl, Crawl4AI, vLLM and AutoGPT. Preserve existing PRs
and queue evidence. Only omnigent-ai/omnigent has the user's DCO authorization.
Both new harnesses have limits of three new PRs per UTC day and eight open.
At each live start, discover recent Pi issues and verify the authenticated
account's explicit pr capability. Never create Pi issues. Until approval,
limit Pi to read-only discovery without model calls. Check access again before
publishing and retain Pi patches for author review under its contribution rules.

# November 30 permanent cloud call budget

The user authorized increasing the cloud's shared rolling five-hour Codex call
ceiling from 45 to 60. This is the normal cloud setting, not the earlier temporary
grant. It counts coding, review, repair and subscription screening calls together;
it is not a PR quota or an increase to the ChatGPT account's provider allowance.
Preserve existing spending, independent-review reservations, subscription usage
thresholds, phase shares, Qwen limits and repository quotas. The phase
shares remain soft allocations and may borrow idle capacity under existing rules.
Deploy through same-commit preflight and concurrent canaries with a graceful cloud
handover; do not interrupt an active task or introduce paid API fallback.

# November 28 validation and capacity recovery

The user subsequently authorized a one-time call-budget increase to unblock this
deployment. CODEX_TEMP_BUDGET may grant 60 calls/5h for five hours, with absolute
issued/expiry timestamps (maximum six-hour grant). Re-evaluate expiry on each
admission and restore the existing 45 ceiling automatically. Never erase calls,
raise repository caps, disable provider quota gates, or enable paid APIs.

ADK #7335's exact-commit full tox run 46141439001 took 3444 seconds. Give
ADK generation (including retained-patch continuation) 4800 seconds instead of
the generic 2400/1200 second limits. Preserve model-call/spending budgets and
the 9000-second drain. Review verifies exact-current-patch raw full-matrix logs
plus independent focused checks; old summaries or changed patches are not proof.
Task 2127 attempt 3 actually hit the 1200-second deadline on base bee78e7c.
Only its exact preserved patch may resume once after remote reconciliation under
the repaired deadline. Keep attempt IDs, prior spending, eligibility and review.

Real CrewAI Core 1.15.45 ignores XDG for token storage and hardcodes the home
credential path. On ephemeral GitHub runners only, map that path to the current
ADK task cache with a controller-owned symlink. Refuse existing account stores,
redirected parents and cache paths outside owned jobs. Never modify desktop HOME,
dependency source, or broaden the writable sandbox to the whole home directory.
The actual upstream TokenManager regression must pass. The earlier XDG-only
repair did not resolve task 2127; its exact retained patch may retry once with
this storage repair, preserving attempts/spending and fresh eligibility/review.

ADK tox filters task environment variables. Forward only the four controller-owned
XDG directory variables with additive TOX_OVERRIDE pass_env; keep upstream commands,
dependencies and the full interpreter matrix unchanged. The five audited CrewAI
read-only-home failures may resume once from complete retained evidence, after
remote branch/PR reconciliation, with attempts/spending preserved and fresh review.
Other validation or human holds are not waived. Hermes now has an explicit pipeline
cap of five concurrently open PRs, including drafts; OpenClaw remains at twenty.
A historical Hermes creation denial needs real ordinary-PR evidence to clear;
read access and an available slot alone do not prove creation permission.
PR reply review permits one read-only wording/attribution correction and fresh
independent review, without relaxing evidence requirements. Audited OpenClaw task
1988 may retry once only from complete empty-patch evidence and an unchanged
remote head, if no newer follow-up exists. Preserve attempts and spending.
Recovery now exposes bounded, decoded historical command-result records, tagged
with source bundle hash, base and patch digest, separately from advisory summaries.
Never treat old approval or summary prose as raw proof. Incomplete evidence must
be reproduced. Task 1988's second attempt may resume once only if matching retained
commands.list output actually exists; all remote/publication safeguards still apply.

# November 26 ADK coordination restoration

The user explicitly requested fixing the diagnosed missing coordination-to-execution
step. This supersedes the older ADK-only instructions below to leave every request
unsent. With adk_coordination_enabled, the controller may post an issue-specific
ask-before-work request for a fully screened, unclaimed ADK issue less than 72 hours
old, only from its running fix task with available coding/publication capacity.
Limit requests to one per rolling hour and five per rolling day. Reserve and
checkpoint before sending, reconcile ambiguous writes without reposting, and never
mass-send the historical draft backlog. Re-read issue, claims and refusals before
coding and publication. No authorization to close PRs, delete comments, waive
upstream rules, or send outreach to unrelated repositories is added.

# OSS pipeline takeover

## Current operating state

On 2026-10-01 the user explicitly authorized restoring the OSS pipeline with
Codex after the earlier full stop. Production moved to GitHub-hosted Codex on
2026-10-02 after cloud canary run 36958589558 passed. All three local launchd
services are unloaded and the local config is disabled. `state/runtime.json`
is deployment-only; missing,
invalid or disabled configuration fails closed.

`codex_host.py` owns one authenticated Codex app-server process. Two bounded
`codex_worker.py` controllers use separate ephemeral threads and isolated
checkouts, durable SQLite tasks, separate generation/review phases and
controller-only publication. Never run two independent CLI authentication
owners on the same refreshable login. Task claims and budgets are atomic;
at most one task per upstream repository runs at a time except for the
bounded OpenClaw case above.
`local_service.py discover` owns issue detection; `local_service.py watch` owns
candidate screening and periodic reconciliation;
`local_service.py prwatch` handles PR feedback. The legacy Claude GitHub Actions
workflows remain disabled and cloud `state/watcher.json` stays off. Never start
them alongside the local worker. Do not upload the existing desktop Codex
credentials to GitHub.

The user subsequently requested cloud restoration and explicitly selected
ChatGPT/Codex subscription usage. `codex-cloud.yml` is the new cloud backend,
with production gated by the `CODEX_CLOUD_ENABLED` repository variable. Cloud
authentication uses a NEW, independent ChatGPT login, stored in the
`CODEX_AUTH_JSON` encrypted Secret; never copy the existing desktop auth cache.
Device authorization failed; an isolated local browser login succeeded instead.
Its initial local cache is not the current token source after cloud refreshes.
Keep production off until the cloud canary passes and the local services have
stopped. Seed `codex-state` from the final local snapshot before enabling it.
The cloud runner checkpoints task transitions and call reservations before
model requests/publication, rotates refreshed login credentials, drains work
before handover, and chains its successor. Never run both backends live.

The user selected `gpt-6-sol` for pipeline coding and review on 2026-10-01.
Use it for both backends and probes; do not fall back to Astra or inherit the
interactive IDE's model. Continue using the ChatGPT subscription, not API billing.

Qwen/DashScope is used only for the cached claim/feedback and light issue judge. Every
actual request is capped (including fallback requests) and requires a healthy
worker. Authentication/quota failures and unavailable worker heartbeat pause
model calls. Ordinary read-network failures retry only the affected task, at
most three attempts; publication ambiguity is never automatically replayed.
On 2026-10-10 the user confirmed provider-side free-quota-only protection for
all current models. Require the `QWEN_FREE_ONLY_MODELS` allowlist; never enable
paid spillover or infer remaining provider balance.
On October 11 the user selected the two remaining free models for subsequent
use: `qwen3.8-27b` first (expires November 17), then `deepseek-v4.1-flash`
(expires December 13). The November 8 instruction adds `kimi-k3.1-pro` and
`deepseek-v4.1-flash-1017` ahead of those two; the user explicitly confirmed
provider-side free-quota-only protection for both new models. The November 9
billing audit narrowed the deployment allowlist to only these two new models,
with both provider free-only switches observed enabled. Preserve retirement and spending
records. When all approved models have confirmed free-tier exhaustion, use the
existing bounded read-only Codex subscription screening before coding. This
does not waive authentication/configuration holds or upstream eligibility;
model selection does not reset spending or waive answer validation.
Enforce 30 requests/hour, 150/rolling 24h, 100,000 input+output tokens/rolling
24h and two model attempts.
Reserve conservatively before HTTP and preserve unknown/failed spending. Keep
deferred judgments durable without marking feedback handled. The October 11
admission repair permits provisional candidates for worker screening when the
local judge token/request budget or 12 KB input ceiling is reached. This is
not eligibility approval. Before checkout/coding, the existing worker must
complete full-text semantic screening through the same subscription host in
read-only mode, then recheck all upstream/claim/duplicate rules. Cap fallback
at 15 calls/rolling five hours and 45/rolling day, inside the shared 60-call
limit, retaining capacity for coding and independent review. Never truncate
claims or objections. Context over 128 KB needs a visible manual handoff.
Authentication failures, disabled repos and creation holds are not bypasses.
Discovery is a separate GitHub-only five-second loop; pending-file writes are
merged under short locks so slow screening cannot lose new issues. Startup
rechecks prior budget/length holds once, preserving other waits and spending.
Report admission starvation separately from process/auth health. ADK requests
remain unsent, visible human follow-ups; check duplicates before requesting
coordination. No new authority to post issue comments is implied.
The October 12 audit found mandatory full-issue/discussion classification was
duplicating coding scope assessment and repeatedly reclassifying bot updates.
Production now disables `judge_issue_triage`; retain full author-body and human
comment claim checks, assignments, competing PRs and all publication gates.
Do not increase budgets to pay for that redundant classification. Recheck only
pre-code classifier/budget holds once, without resetting attempts or spending.
Codex generation reserves independent review capacity within the existing
45-turn/5h cap. Use the same authenticated host for read-only quota status;
85% usage stops new generation and 95% stops ordinary model admission. Preserve
call history and reviewed publication; no additional auth owner or paid fallback.
The user confirmed on December 6 that Mem0, LiteLLM, Firecrawl, Gemini CLI,
Pydantic AI, vLLM, Crawl4AI and Langfuse Python SDK have zero quota. Exclude
them from issue discovery, screening, new fixes, automatic PR replies and
maintenance. The main Langfuse repository keeps its existing allocation. Keep their pending
work in `quota_wait`, preserving patches, attempts and past spending. This
supersedes LiteLLM's older maintenance exception below. Pydantic AI and vLLM
remain untracked and explicitly denied; never admit them through default budgets.
New PR caps per UTC day: Hermes 8, OpenClaw 5, Google ADK 5, every other active
repo 3. OpenClaw also has a pipeline cap of 20 concurrently open PRs, including
drafts. Recheck these caps before publication; never close PRs to create space.
The user also approved daily new-fix task-start budgets: Hermes 16, OpenClaw 10,
Google ADK 10, every other active repo 6. Charge at first generation, not precheck
skips or subsequent reviews/retries of the same task. Preserve today's spending
when lowering caps; existing five-hour shares and global model limits remain.
The user's subsequent October 10 instruction stops all Hermes automation until
explicitly resumed: discovery, model judgments, new fixes, automatic replies and
existing-PR maintenance. Hermes now has zero quotas, overriding the 8 PR / 16
task limits above. Preserve its existing PRs, pending tasks and spending history.
Repository-level PR creation denials place queued fixes in `publication_wait`
without consuming other repositories' queue space. Existing-PR responses remain
eligible. Creation-denial holds do not expire merely with time. A bounded
read-only check can clear one only after verifying that this account created
a newer ordinary PR in the same repository; a later denial invalidates that
clearance. Cleared holds restore tasks only when queue capacity permits. A draft
PR test does not prove ordinary PR creation permission. GitHub excluded drafts
when the October 5 probe ran; since October 8 administrators can also count
drafts toward the limit. Never bypass upstream limits or close production
PRs merely to free capacity. The preflight's optional temporary PR probe is off
by default and requires an explicit user request, including its immediate cleanup.
On 2026-10-05 the cloud GitHub PAT was synchronized with the local GitHub
credential (not the desktop Codex login). The encrypted preflight comparison
confirmed equality, but ordinary Hermes PR creation still failed both locally
and in cloud probe 37251066168. The earlier successful PR #132982 was a draft.
There were 137 open non-draft Hermes PRs; a concurrent PR cap is a supported
explanation, not a confirmed exact limit (only repository admins can read it).
Retain the repository hold; a new token or successful draft is not clearance.
On 2026-10-08 the user explicitly authorized restoring PR replies and continuing
necessary follow-up updates to existing PRs. The controller may publish concise,
independently verified replies, including honest validation/approval blockers.
No automatic issue-claim comments or PR closures: record those for human follow-up.
Code fixes may create/update PRs after independent review,
within upstream policy and the existing repository caps.

Stop cloud admission by setting `CODEX_CLOUD_ENABLED=false`; the runner drains
active work before exiting. Cancel its workflow for an immediate stop. Do not
restart local services until the cloud runner has stopped and its latest state
has been reconciled. Never replay interrupted jobs without inspecting local and remote
work: a process may have pushed before its last database update.

Original stop backup: `/Users/jialong/.local/share/oss-scanner/takeover/20261001T045103Z`.
Restart backup: `/Users/jialong/.local/share/oss-scanner/takeover/restart-20261001T071556Z`.
Cloud cutover backup: `/Users/jialong/.local/share/oss-scanner/takeover/cloud-20261002T031157Z`.
The seed retained 50 historical tasks and 6 queued tasks. Task 41 was stopped
during a read-only clone, before generation, and remains held as an error.
Four cloud canary coding sessions were added to the retained spending ledger.
The live queue and budgets are now in GitHub branch `codex-state`; the local DB
is a historical snapshot and must not be used as the current queue.

## November 2 recovery update

November 3: the user explicitly requested one real new Hermes PR for a current
issue. `recover-hermes` is an isolated, manually dispatched attempt using the
same cloud owner after ordinary production has drained. It imports and retains
the live queue/budgets, runs exactly one new issue through the existing executor
and independent reviewer, and preserves the historical creation hold until a
real ordinary PR proves clearance. It does not restart normal workers/discovery,
create temporary probe PRs, waive upstream rules or reset spending. A repeated
run or an issue that already has a durable task requires reconciliation first.

The user's November 2 request to recover Hermes supersedes the October 10 full
Hermes pause. Restore its 8 new PRs/day and 16 first-generation task starts/day,
issue discovery and existing-PR replies/maintenance. Preserve the seven other
zero-quota repositories, all spending and existing exact-patch human gates.
The historical Hermes ordinary-PR creation denial remains held until the
existing read-only clearance proves a newer ordinary PR; draft success and
repository read permissions are insufficient. Do not spend coding calls on new
Hermes fixes while that hold remains. Restored quota-wait work retains its prior
human/validation waits; it is not automatically approved.

The OpenClaw runtime is now pinned to Node 24.22.1, matching current upstream
requirements. Historical live-service examples are not a universal submission
requirement: determine exact checks from current upstream policy and the touched
path, preserve real hardware/live-evidence requirements and disclose gaps. Two
precisely identified retained proof-policy waits may be reassessed once after
remote reconciliation; no old approval is reused. Response partial clones now
use both upstream and the owning fork as blob sources. Positively identified
pre-model promisor failures may resume once after the unchanged PR head is
verified and no newer response task/publication exists.

## Recovery and validation

November 13: validate populated OpenClaw PR-template sections from the current
checkout before expensive review. Permit at most one read-only description-only
correction per review sequence, with immutable patch/HEAD checks, normal spending
and a reserved independent review. It does not replace tests or authorize extra
code remediation. Generation and remediation receive the same template contract.
For code responses, the controller appends the actual full commit URL after the
approved patch is committed and pushed; generators must not invent a future SHA
or block solely because it has not yet been created. Reply-only work creates no
commit. Only audited attempts 1758, 1772 and 1787 may resume once under this repair,
with matching base/patch evidence, no publication, current remote reconciliation,
and no newer response task. Restore source into a fresh checkout, never retained
ignored dist locks; do not delete uncertain ownership locks or waive checks.

On November 10 the user authorized fixing candidate selection and exhausted
task-start admission. Do not refund model calls or reset the ordinary daily
start ledger. OpenClaw may use at most three replacement starts per UTC day,
each backed by a distinct same-day terminal SKIP with matching encrypted
generation output, unchanged HEAD/base, empty tracked/untracked patch, no
publication marker and no restored progress. Missing/truncated evidence grants
nothing. Replacement tasks cannot supply further replacements. Require a fresh
upstream invitation or source-reproduced triage before a replacement starts.
All model, review, upstream, daily-PR and 20-open-PR gates still apply. Cache
read-only admission capacity for at most 60 seconds; generation and publication
always recheck current capacity. Reject upstream out-of-scope labels before
judging, prioritize source-confirmed issues, and keep discovery running while
admission waits. Never infer that public read access proves PR creation is allowed.

The October 18 audit found that the one-time PR reply migration also re-offered
new feedback already processed under the current reply policy. Restrict that
migration to tasks created before the October 8 implementation; new feedback
continues through the normal event/head watcher. Do not reinterpret a platform
validation wait as permission to rerun the same event or waive the check.
An empty queue must still expose exhausted repository task-start budgets and
recent human/validation handoffs. Process/auth health and spare model capacity
do not prove that new PR production is active. Preserve actual spent task starts.
OpenClaw's 40-minute age wait is for untriaged issues. Its current queueable-fix
and source-repro labels end that wait; exclusion labels, claims, competing PRs,
scope, validation and all budgets still apply. Discovery notices that label
transition on already-seen issues and wakes normal fresh admission once, using
the existing GraphQL response without model calls. Admission clears the older
deferred entry so it does not replay the same discovery after 40 minutes.

The October 15 audit found an obsolete 18-open-PR stop in OpenClaw's historical
lessons despite the controller's authoritative 20-PR cap. Executor instructions
now render limits from repo_limits.py. Never restore that historical buffer.
Pure pre-publication PR_CAP failures from that supplied threshold may resume
once after current capacity and remote branch/PR reconciliation; preserve all
spending and attempt counters. Mixed reasons still need separate investigation.
Screenshot uploads now reconcile temporarily missing readbacks with bounded
read-only retries; a mismatching blob remains a hard failure. The identified
unpublished readback failure may resume once only after remote image hashes and
retained patch evidence are verified, followed by fresh tests and independent
review. A successful upload alone is not evidence that a PR was published.
The cloud concurrency lock belongs to the admitted runtime job. A disabled
scheduled/live job must skip without replacing a pending deployment canary;
all admitted jobs still share one authentication/state owner group.

The 2026-10-05 repair charges repository dispatch budgets only when an eligible
task starts generation, not for precheck skips. Existing daily PR caps and
repository shares remain in force. Feedback event identity includes the PR
head SHA, so unchanged feedback is not regenerated daily. Fix and response
queues reserve space for each other and rotate across repositories.

Validation can install ignored dependencies inside the checkout and use the
task's writable Cargo/Rustup, Node and Python caches. Dependency manifests and
lockfiles cannot be published as incidental changes. Documentation fixes use
appropriate documentation checks. Baseline failure evidence cannot waive
mandatory upstream checks. A repairable review rejection permits one correction
followed by a fresh independent review; publication still requires approval.
This includes locally producible validation evidence and PR-description omissions.
Where upstream requires UI evidence, the agent captures actual before/after PNGs
using synthetic data in its task cache. The independent reviewer verifies their
visual content and exact-patch provenance. Only approved, hash-locked images are
published to the user's pr-assets branch before the PR is sent; logs/caches and
private data never go there. The encrypted recovery bundle retains these two
images separately without feeding base64 image data into resumed text prompts.
The identified October 13 screenshot-delivery block may resume once from its
unpublished retained patch after remote reconciliation. Preserve attempts and
spending, and require new evidence and fresh independent approval.

Per-attempt patches, untracked source files and bounded logs are encrypted with
`OSS_ARTIFACT_KEY` before entering the public `codex-state` branch or Actions
artifacts. Preserve this key; rotating it without re-encrypting history destroys
recovery. Never upload plaintext agent logs, auth caches or tool caches.
Actions recovery artifacts expire after 14 days; state-branch evidence persists.

Explicit maintainer permission can satisfy ADK coordination. Otherwise record
the issue URL and proposed request for human follow-up; never post automatically.
An existing explicit request by this account also satisfies ADK's ask-before-work
rule unless a maintainer has asked us to wait. Do not require special approval
wording where upstream requires only asking first.
Check `runtime.status()` for active phases, 24-hour outcomes and human follow-ups.
Run `verify_codex.py` with PyYAML and cryptography, then the cloud preflight and
two concurrent canaries before restoring production after runtime changes.
Offline tests must isolate runtime paths and leave the checkout's real database
unchanged. The gate verifies this: leaked fixture metadata can prevent the live
checkpoint from restoring even when canaries pass. Never bypass the import
overwrite guard or discard live state to make a deployment start.
Each canary also verifies full-text read-only screening, including a tail claim
after 12 KB; reserve all six turns before starting the shared auth owner.

The 2026-10-10 repair separates model deadlines from read-network retries.
A deadline may continue once from a complete retained patch; otherwise it enters
execution_wait without consuming another coding turn. Claims clear old attempt
paths before checkpointing. Usage records persist separately from attempt logs.
The October 13 correction removes the controller's mandatory OpenClaw
check:changed prerequisite: upstream CONTRIBUTING.md and openclaw-testing state
that targeted pre-PR checks precede submission and PR CI supplies broad proof.
check:changed remains an explicit sandboxed rehearsal diagnostic. Independently
verify focused regression and applicable lint/type checks, disclose observed
baseline failures, and enforce actual upstream submission requirements. Do not
apply maintainer landing gates to PR creation or claim an optional failure passed.
Existing PR maintenance keeps the original PR head unless GitHub reports a real
merge conflict. For an Omnigent fix with 1–5 signed commits awaiting its first review,
the exact 24-hour CI expiry can trigger one signed main update after tests
and independent review of an unchanged diff. Never refresh after approval.
Advancing main alone does not trigger integration. Publication
remains a reviewed fast-forward. Cleanup failures remain task-local.
The response history check must also prove there are no shallow boundaries
above its candidate merge bases: finding any common ancestor is insufficient.
The real October 13 history rehearsal also reproduced a 900-second unshallow
timeout. New response checkouts now clone a complete commit graph with deferred
blobs directly from upstream, retaining upstream as the authoritative promisor
and adding the fork only as the publishing remote. Fetch the full PR head without
depth limits and verify its SHA before checkout. Never mix partial fetches with
shallow graph updates; real source conflicts remain held. New fixes still use
shallow, full-blob checkouts. Timed-out Git processes
must terminate their owned helper process group before checkout reuse. Known
pre-merge depth/shallow-file failures may retry only after unpublished evidence
and the unchanged remote PR head are verified. Real conflicts remain blocked.
The initial October 10 repair missed this case. Its exact pre-model false-conflict
checkout error may resume once after verifying the unchanged remote head and
unpublished empty-attempt evidence. Preserve attempt IDs and all prior spending;
never turn real merge conflicts or ambiguous publication into a retry.
The October 13 recovery retries positively identified optional-gate blocks and
empty pre-model shallow-file failures once, after checking retained evidence and
remote publication/head state. Preserve attempt IDs, patches and spending;
recheck eligibility and obtain fresh independent review. No prior approval carries
over. A control-switch read failure after startup now stops admission and drains
active workers; unknown initial control state still cannot start production.
Resumed model turns receive bounded structured findings and inspect the restored
diff. Do not ask them to read entire base64 evidence bundles or previous event
transcripts; complete encrypted evidence remains retained for audit. Past test
claims and approvals are never sufficient for a changed/current patch.
If advanced upstream renamed/changed a retained patch's targets, a failed
git apply --check now keeps the checkout untouched and supplies the saved source
for semantic adaptation. Revalidate eligibility and current tests, then obtain
fresh independent review; never force an obsolete patch onto current code.
An October 13 live runner was terminated without its cleanup steps or a Python
exception. Do not assert an OOM cause without evidence. Numeric RAM, cgroup OOM
counts and free-disk telemetry now accompany live runs and checkpoints so a
runner loss can be distinguished from model and task failures.
The next October 13 run recorded exhausted RAM/swap followed by checkpoint Git
push timeouts during concurrent Langfuse validation. The task-owned XDG state
directory now carries pnpm concurrency locks; ordinary Node heaps are bounded to
4 GiB and heavy validation runs sequentially with unchanged test coverage. Live
full-web lint proved 4 GiB insufficient for Langfuse: it now receives 8 GiB and
exclusive use of the shared worker runner while its synthetic services are active.
The zero-model validation rehearsal must run full web lint/typecheck with that
stack. Use Langfuse web-scoped commands for web-only work. Checkpoint Git
disables useless encrypted-blob delta searches and auto-GC, limits packing to
one thread, and terminates its entire owned process group on timeout. Numeric
per-process RSS diagnostics exclude arguments and environment variables.
An unpublished retained Langfuse validation task interrupted by this specific
checkpoint timeout may resume once with its counters preserved and new checks.
The identified full-web heap-limit blocks and Chromium crashpad startup block
may likewise resume once, from verified unpublished patches. All agent phases
now receive a writable task-owned XDG_CONFIG_HOME; browser rehearsal must prove
Chromium renders and captures with read-only HOME. Hardware/signoff waits remain.
Queue admission always reserves two calls for resumed generation plus new review;
one-call admission caused repeated checkouts followed by budget rejection.
Admission reporting distinguishes running work, queued work and model-budget
waits; a nonempty queue alone is not evidence of active PR production.
The queue and actual generation use the same 85% start-reserve threshold even
for retained patches. A local start-reserve refusal must not open an account
circuit that prevents another task's already-reserved independent review.
Fresh generation/review threads share their checkout but not shell activation.
The controller carries an existing ignored .venv into the next thread's PATH
and prompt, with an explicit interpreter path for login shells. A system-Python
import failure alone is not proof that task-local validation is unavailable.
Both concurrent canaries must verify a dependency created only in generation's
virtual environment from the fresh independent review thread.
Uncited, metadata-only human-attestation blocks receive one fresh policy review,
never an automatic approval. The matching historical backlog resumes once from
retained patches after remote reconciliation; cited upstream requirements and
explicit human-review holds remain enforced.

The 2026-10-07 repair distinguishes `capacity_wait`, `human_wait` and
`validation_wait`. Waits do not occupy active queue slots or call budgets.
`task_recovery.py` rechecks capacity and verifies remote branches/PRs before
resuming positively identified pre-publication interruptions, at most three
attempts. Preserve ambiguous/published tasks for manual reconciliation.
Expired skips may reuse their durable task after three days, bounded by three
attempts; the historical watcher ledger must not permanently suppress these.

Human handoffs retain encrypted patches, tests, base SHAs and patch digests.
On 2026-10-09 an audit found the review prompt had turned optional attestation
into an unconditional requirement. A human gate must cite an applicable explicit
upstream requirement or an exact-patch review hold; a missing optional record
alone is not a gate. Cloud canaries exercise both publication with no human gate
and refusal where their fixture explicitly requires human review. Never waive
a real upstream requirement or represent automated review as human review.
The human review workflow requires a named human's explicit exact-patch
attestation. Never dispatch it as an agent, fabricate approval, or use this
task's general repair authorization as patch-specific human review. A changed
base or patch invalidates that review and publication still needs independent
technical review and normal upstream eligibility. PR follow-up replies are now
authorized; issue claims, unsolicited outreach and PR closures remain separate.

PR replies use durable publication markers, checkpoint-before-POST, and bounded
daily/hourly budgets. Never retry an ambiguous comment write; reconcile it first.
The old blocked response backlog is re-offered once with fresh remote context;
never replay an old push or treat an old approval as approval of a changed patch.
Existing PRs with actionable feedback remain eligible beyond age-based merge
windows. LiteLLM's creation-only pause does not prohibit existing-PR maintenance.
The user reports that Langfuse CLA is already signed. Verify the current
`license/cla` status; pending bot state may need rechecking, never fabricate a
successful legal/identity check or sign an agreement as the user.

Langfuse validation uses disposable synthetic Docker services and a secretless
bubblewrap process. No host socket, production data or external volume mounts
enter upstream scripts. Stop the web process and remove only the owned project
and its synthetic volumes when the task ends. Browser checks must actually run.
The preflight's `validation_canary` exercises database/web/Chromium setup without
model calls or publication. Never report unavailable validation as passing.

Cloud successors may follow service failures only after every auth owner stops
and state plus refreshed tokens are persisted. Three automatic failure restarts
per hour open a cooldown; scheduled runs retain this ledger. A failed final
checkpoint cannot dispatch an immediate successor. Preserve all spending.
Cloud canaries import only the live call ledger, never production tasks, and
append their actual reservations back to that ledger after stopping the auth
owner. Failed canaries retain spending too; repeated accounting is idempotent.
Canaries wait in cloud for all six free turns before starting the host; waiting
does not consume model quota. Manual `resume_after_canary=true` explicitly
requests deployment: only a successful canary and successful preflight at the
unchanged main commit can re-enable production. Cancel that deployment run to
withdraw a pending restart. The default canary never changes the production switch.

## Locations and sources of truth

- Versioned pipeline: `/Users/jialong/.local/share/oss-pipeline`.
- Deployed local scripts and live historical state:
  `/Users/jialong/.local/share/oss-scanner`. These differ in places from the
  versioned checkout. Inspect differences before replacing either copy.
- Contribution clones: `/Users/jialong/Desktop/oss-contributions` and
  `/Users/jialong/Desktop/langfuse`.
- Evidence document: `/Users/jialong/Desktop/research/niw-oss-evidence.md`.
- Takeover audit: `/Users/jialong/Desktop/research/niw-evidence-data/pr-audit-2026-10-01`.

The old README and Desktop CLAUDE.md describe historical configurations and are
not authoritative about current execution. In particular, local and cloud
watchers were both running despite a comment saying the local one was stopped.

## Audit rules

Use `audit_pr_landings.py` for a read-only, paginated GitHub snapshot. It does not
import `scan` or `intent` and makes no model calls. Retain raw responses, capture
repository default-branch heads, and expose failed requests as incomplete data.

Never equate closed-unmerged PRs with rejected contributions: Google ADK uses
Copybara and Hermes maintainers cherry-pick into their own PRs. Count source PRs
separately from authored default-branch commits and maintainer salvage PRs.
Match explicit provenance and verified commits; title similarity alone is only
a candidate match. Preserve partial acceptance and credited-only cases.

Do not rerun `landings.py --quotes` or `quotes()` for an audit: quote judgement
calls the external model chain. The old `landings.py` PR counter has a 200-result
cap per repository and is unsuitable for a complete PR inventory.

Preserve existing branches, worktrees, attribution, and upstream contribution
rules. Never force-push, merge our own upstream PRs, or publish routine comments
as part of a read-only audit. Migration to Codex must keep existing duplicate,
assignment, scope, and rate-limit protections and accurate AI disclosure.
