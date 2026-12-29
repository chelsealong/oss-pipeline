#!/usr/bin/env python3
"""Pre-scan tracked OSS repos for genuinely unclaimed, well-scoped issues.

Runs often (GitHub API plus cached semantic claim checks; no clones) so the expensive fix job can
skip triage entirely and just pop a vetted candidate.

    ./scan.py                 # scan all repos, write queue/
    ./scan.py --repo langfuse # scan one
    ./scan.py --pop adk       # print the best unclaimed candidate as JSON
    ./scan.py --pop adk --claim   # ...and mark it claimed so a second run skips it

Vetting mirrors the rules already encoded in the routine prompts: unassigned,
no linked PR by three independent signals, not swarmed, no excluded labels.
"""

from __future__ import annotations

import argparse
import runtime as rt
import repo_limits
import harness_access
import json
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parent
QUEUE = ROOT / "queue"
STATE = ROOT / "state"

# Per-repo rules. `search` fragments are GitHub issue-search qualifiers.
REPOS: dict[str, dict] = {
    "omnigent": {
        "upstream": harness_access.OMNIGENT,
        "triage_ready_labels": {"help wanted", "triaged", "Bug"},
        "searches": ['label:Bug sort:created-desc', 'label:"help wanted" sort:created-desc'],
        "exclude_labels": {"duplicate", "wontfix", "invalid", "security", "needs-info",
                           "validated:already_fixed", "validated:needs_more_info"},
        "max_vet": 15,
    },
    "pi": {
        "upstream": harness_access.PI,
        "searches": ["label:bug sort:created-desc"],
        # Newly reported issues start untriaged. Revisit the same number
        # when the maintainers classify it as a bug and clear that hold.
        "triage_ready_labels": {"bug"},
        "exclude_labels": {"duplicate", "wontfix", "invalid", "needs-info", "inprogress",
                           "fix-available", "no-action", "to-discuss", "untriaged"},
        "max_vet": 15,
    },
    "adk": {
        "upstream": "google/adk-python",
        "searches": ['label:"good first issue"', 'label:"help wanted"', "sort:created-desc"],
        "exclude_labels": {"spam", "needs review"},
        "exclude_title": r"^\s*(question|how do i|help)\b",
        # adk's CONTRIBUTING.md: "For other issues, please kindly ask before
        # contributing to avoid duplication." Its good-first-issue pool is
        # empty and help-wanted has 2, so effectively every candidate we take
        # falls under that sentence — and we had opened 10 PRs there without a
        # word. We announce before starting instead of waiting for a reply:
        # the wait would cost the 6-40 minute lead that is our whole advantage,
        # and the announcement still does the duplication work it is for —
        # uuzzrm opened a second PR on #6647 a full day after ours.
        "announce_before_work": True,
    },
    "langfuse": {
        "upstream": "langfuse/langfuse",
        # Widened 2026-08-17. The old pair saw almost nothing: langfuse has 302
        # open issues, 202 carry `bug`, and exactly ONE carries `good first
        # issue` — so one search was dead and the other skipped every issue
        # labelled `unconfirmed-bug`, `documentation` or `feature`. Five real
        # candidates were invisible that way, including #16036, whose title
        # literally begins "bug:" while its label is `unconfirmed-bug`.
        #
        # Features are in scope here, unlike adk. langfuse merged 50 of 57
        # external closed PRs (88%), and `feat` lands at 90% against `fix` at
        # 88%, so filtering by kind would only cost candidates. adk is the
        # opposite — feat 18% against fix 52% over 64 PRs — and is left as is.
        "searches": ["label:bug sort:created-desc", "sort:created-desc"],
        "exclude_labels": set(),
        # issues whose fix lives in a different repo
        "exclude_labels_scope": {"sdk-python", "sdk-js"},
        # langfuse assigns a maintainer to essentially every issue as triage:
        # 79 of 80 open `bug` issues have one (hassiebp 24, nimarb 21,
        # marliessophie 15). Reading an assignee as "someone is already writing
        # this fix" reduced the repo's entire supply to a single candidate.
        # vet() still rejects anything with a linked PR or a comment claimant,
        # which is what actually indicates work in progress.
        "ignore_assignees": True,
        "max_vet": 40,
    },
    "langfuse-python": {
        "upstream": "langfuse/langfuse",  # tracker lives here, fix lands in langfuse-python
        "searches": ["label:sdk-python", "label:integration-langchain", "label:integration-openai"],
        "exclude_labels": set(),
        "implements_in": "langfuse/langfuse-python",
        "max_vet": 40,
    },
    # spec-kit re-enabled 2026-08-14 on Bruce's instruction, at 3 PRs/day.
    # It was removed on 08-13 after its maintainer asked three times that we stop
    # opening PRs for catalog submissions. The exclusions below are the whole
    # reason it can come back — they were written on 08-12 and went away with the
    # config block, so restoring the repo without them would repeat the offence
    # exactly. verify check 19 asserts they stay.
    # Added 2026-08-15 after screening 15 repos on four criteria: OSI licence,
    # no "ask first and wait" rule in CONTRIBUTING, a language we can actually
    # run tests in, and a real external-merge record. Of 14 recently merged PRs
    # sampled, 14 were by non-members merged by someone else — the highest rate
    # of anything measured, ours included. Median +33 lines, which matches what
    # we produce. Median 227h to merge, so do not judge it inside a week.
    "llama-index": {
        "upstream": "run-llama/llama_index",
        "searches": ['label:bug sort:created-desc', "sort:created-desc"],
        # `triage` is not an exclusion here. Its description is "Issue needs to be
        # triaged/prioritized" and it sits on about half the open issues — the
        # same shape as adk's `needs review`, but adk's untriaged pool was old
        # feature requests, whereas this repo merges 14 of 14 sampled external
        # PRs. Dropping half the supply of the most permeable repo we found to
        # avoid a maintainer saying "not a bug" is the wrong trade.
        "exclude_labels": set(),
        "max_vet": 40,
    },
    # 11 of 14 sampled merges were genuine external contributions, median 56h,
    # median +42 lines. Its labels are emoji-prefixed, which the REST `labels`
    # filter matches literally — hence the exact strings below rather than "bug".
    "crawl4ai": {
        "upstream": "unclecode/crawl4ai",
        # The label name contains a space, so it must be quoted — _LABEL_RE stops
        # at whitespace otherwise and "\U0001F41E Bug" arrives as just the emoji.
        "searches": ['label:"\U0001F41E Bug" sort:created-desc'],
        "exclude_labels": {"\u2699\uFE0F In-progress", "\u2699 Done",
                           "\u2753 Question"},
        "max_vet": 40,
    },
    # Added 2026-08-15. I eliminated this on the first pass for a NOASSERTION
    # licence, which was wrong: everything outside `enterprise/` is MIT, and
    # that is one directory to avoid rather than n8n's `.ee.` files scattered
    # through the tree with unlicensed branches on top. 5 of 16 sampled merges
    # were genuine external contributions, median 26h, and all 35 open issues on
    # the first page are unassigned. Median merge is +223, so the size ceiling
    # in fix-one.yml matters here more than the merge rate does.
    # PAUSED 2026-08-22. BerriAI/litellm refuses PR creation from this account:
    #
    #   GraphQL: chelsealong does not have the correct permissions
    #   to execute `CreatePullRequest`
    #
    # Reproduced deliberately with a branch that was already pushed, rebased and
    # reviewed. It is NOT an account block — writes to our own existing PRs
    # there still succeed, and we opened PRs on three other repos the same day.
    # It is a repository-level restriction on creating pull requests, most likely
    # a GitHub interaction limit, which is invisible to the restricted account
    # and expires on its own. Last successful create 08-19 02:19; first refusal
    # 08-20 00:39 — the same window in which litellm merged 345 PRs, so a
    # temporary limit during a flood is the plausible reading.
    #
    # Five dispatches since then each ran generation and adversarial review to
    # completion — about 40 minutes of Claude apiece — and were refused at the
    # final step. Those five branches are still on the fork with good content;
    # if the limit lifts they can be opened by hand without regenerating.
    #
    # To resume: try `gh pr create` on one of those branches. If it succeeds,
    # delete this comment and the `paused` flag.
    "litellm": {
        "upstream": "BerriAI/litellm",
        "paused": "cannot create PRs — repo-level restriction, see comment above",
        "respond_when_paused": True,
        "searches": ['label:bug sort:created-desc', "sort:created-desc"],
        "exclude_labels": set(),
        # enterprise/ is under a separate licence; nothing there is ours to fix.
        "exclude_title": r"(enterprise|/enterprise)",
        "max_vet": 40,
    },
    # Added 2026-08-15, also a corrected rejection. Its CONTRIBUTING says "for
    # anything beyond a trivial fix, wait for a maintainer to confirm the
    # approach" — scoped to significant work, not the blanket "ask and wait
    # before you pick it up" that keeps n8n out. Apache-2.0, median +32 which is
    # exactly our size. The reservation is the merge rate: 1 of 16 sampled, the
    # same 6% as hermes, so this is on trial and judged on landed commits.
    "mem0": {
        "upstream": "mem0ai/mem0",
        "searches": ['label:bug sort:created-desc'],
        "exclude_labels": {"enhancement"},   # those are the "wait first" class
        "max_vet": 40,
    },
    "spec-kit": {
        "upstream": "github/spec-kit",
        "searches": ["label:bug sort:created-desc", "sort:created-desc"],
        # Catalog submissions go through spec-kit's OWN agentic workflow, which
        # does the validation and opens the PR itself. mnriem asked us to stop
        # three times — #4027/#4025 on 08-10, #4043 on 08-11, then #4060/#4061/
        # #4062 on 08-12: "Please instruct your agents to update its
        # configuration to NOT open PRs against extension submissions." Seven of
        # our PRs there were closed for exactly this. Every spec-kit PR of ours
        # that merged (#3929 #4012 #4016 #4045) is a plain code fix.
        "exclude_labels": {"extension-submission", "preset-submission",
                           "triage-out-of-scope",
                           "bundle-submission",
                           # `agentic-workflows` marks auto-filed reports that
                           # spec-kit's OWN workflows failed — #4077 is the
                           # catalog submission workflow reporting its own break,
                           # and its body says "Assign this issue to an agent",
                           # meaning theirs. Debugging their submission machinery
                           # is the same intrusion mnriem asked us to stop, one
                           # layer down.
                           "agentic-workflows"},
        # slash-command changes need manual agent-testing evidence pasted into the PR;
        # matched narrowly so ordinary CLI bugs that merely mention templates still
        # qualify. The bracketed prefixes catch a submission before its label lands —
        # #4068 was titled "[Extension]: Add specjudge" with only `enhancement` on it.
        "exclude_title": r"(/speckit|slash[- ]command|^\[(extension|preset|bundle|aw)\])",
    },
    "gemini-cli": {
        "upstream": "google-gemini/gemini-cli",
        # PAUSED 2026-09-05. 13 PRs opened, ZERO landed, and the repository
        # says why in its own bot messages. Three walls, none about quality:
        #
        #  1. gemini-cli[bot] closes any PR "open for 14 days without a
        #     'help wanted' designation", and nudges at day 8 that they "only
        #     guarantee review and consideration" of those. Five of ours died
        #     on exactly that clock: 08-08, 08-12, 08-15, 08-17, 08-18, each
        #     closed 14-15 days later untouched by a human.
        #  2. github-actions[bot] refuses a new PR past seven open: "You
        #     already have 7 pull requests open. Please work on getting
        #     existing PRs merged before opening more." #29206 was closed the
        #     same day it opened. We sit at exactly 7.
        #  3. Supply. 575 open issues, of which 25 carry 'help wanted' -- and
        #     those are the ones every other contributor is also told to take.
        #
        # Two of our three searches (good first issue, kind/bug) can only
        # produce PRs the 14-day rule will close. Narrowing to 'help wanted'
        # alone would be defensible, but 25 contested issues behind a 7-PR gate
        # is not worth a Claude session each. Reopen only with that narrowing.
        "paused": "0 landed from 13 PRs — the repo auto-closes anything not on a 'help wanted' issue after 14 days, and caps us at 7 open",
        # help wanted is 29/30 self-assigned already — its /assign bot works too
        # well. The untapped supply is kind/bug (99 unassigned) and good first
        # issue; neither can be self-assigned, and neither needs to be.
        "searches": ['label:"help wanted"', 'label:"good first issue"',
                     "label:kind/bug sort:created-desc"],
        "max_vet": 40,
        # kind/bug on this tracker also carries auto-filed release-CI reports and
        # end-user support threads. Neither is a code defect we can fix from this
        # checkout, and a session spent on one produces nothing.
        "exclude_title": r"(nightly release failed|release failed for|geminicli\.com feedback|feedback: \[|high memory usage detected|blocking my custom domain|was deleted)",
        "exclude_labels": {"🔒Maintainers only"},
        # Corrected 2026-08-08: there is no require_issue_link workflow here and
        # nothing auto-closes. 891 PRs carrying status/need-issue have merged,
        # and 18 of the 25 most recent merges are from non-members.
        "needs_assignment": False
    },
    # langgraph REMOVED 2026-08-07. Measured, not guessed:
    #   * require_issue_link.yml (live since 2026-03-24) closes every PR
    #     labelled `external` unless the author is assigned to the linked
    #     issue. Since then: 1 external PR merged, 522 closed unmerged.
    #   * That one, #7544, got in because a maintainer manually removed the
    #     label — the override path, not the assignment path. NO PR has ever
    #     passed via `reopen_on_assignment.yml`, which is the route we were
    #     waiting on.
    #   * Of 232 people who publicly asked to take an issue, exactly one ever
    #     merged anything (YassinNouh21) and all five of his merges predate
    #     the gate; his post-gate code PRs were not merged.
    #   * Our own record: 8 claims, 7 comments since 2026-07-30, zero
    #     assignments — and no assign event ever occurred on any of them.
    # Its 2 dispatch units went to hermes, which turns 6 PRs into 5 landed
    # commits. Re-adding it needs a route through the override, not a longer
    # wait for an assignment that does not come.
    "langchain": {
        "upstream": "langchain-ai/langchain",
        # new-contributor is a PR label, not an issue label — it matched nothing.
        # The issues that actually get assigned and merged carry bug + external:
        # ccurme and hwchase17 assigned three external contributors in two days.
        "searches": ['label:"help wanted"', "label:bug sort:created-desc"],
        "max_vet": 40,
        "exclude_labels": {"open-swe", "codex"},
        "needs_assignment": True,
        # Most partner integrations are released from their own repos, so an
        # issue about one cannot be fixed from libs/ here.
        "exclude_title": r"(langchain[- ](google|aws|openai|anthropic|community|mongodb|pinecone|weaviate|chroma|qdrant)|langsmith|langserve|sitemapload|sitemap loader|recursiveurlload|webbaseload|seleniumurlload|playwrightload)",
    },
    "openclaw": {
        "upstream": "openclaw/openclaw",
        "searches": ["label:clawsweeper:queueable-fix", "sort:created-desc"],
        # Wait for ClawSweeper before taking an untriaged issue. Measured on the
        # 182 issues queued in the three weeks to 2026-11-28: its first label
        # arrived at about 3 minutes and both positive labels within 10 (p90),
        # while the median competing PR opened at 38. The earlier 40-minute
        # wait conceded those races without seeing any more triage.
        "min_age_minutes": 15,
        "triage_ready_labels": {"clawsweeper:queueable-fix", "clawsweeper:source-repro"},
        # A ClawSweeper verdict without both positive labels: 0 PRs from 38 tasks.
        "triage_label_prefix": "clawsweeper:",
        "exclude_labels": {
            "clawsweeper:no-new-fix-pr",
            "clawsweeper:linked-pr-open",
            "clawsweeper:needs-maintainer-review",
            "clawsweeper:needs-product-decision",
            "clawsweeper:needs-security-review",
            "clawsweeper:needs-info",
            # ClawSweeper triages this repo itself and says plainly what it
            # wants. Racing it wastes sessions on issues it has already ruled
            # out: #124314 was filed at 00:09 and dispatched at 00:10, and the
            # agent spent a whole session to conclude "already fixed on main" —
            # which is precisely what `not-repro-on-main` means. The rest are
            # gates we cannot pass: we have no way to run a live repro, an
            # idea-archive entry is parked by design, and bulk-filed marks a
            # filing spree rather than a defect.
            "clawsweeper:not-repro-on-main",
            "clawsweeper:needs-live-repro",
            "clawsweeper:idea-archive",
            "clawsweeper:bulk-filed",
            "r: spam",
        },
    },
    "hermes": {
        "upstream": "NousResearch/hermes-agent",
        "searches": ["label:type/bug sort:created-desc", "sort:created-desc"],
        # The sweeper's labels are three families, and only one disqualifies:
        #   sweeper:cannot-reproduce / implemented-on-main / incoherent /
        #     not-planned   -> genuinely "do not fix"
        #   sweeper:risk-*   -> a risk annotation (compatibility, message
        #     delivery, windows, ...)
        #   sweeper:blast-*  -> blast radius
        # Excluding the whole `sweeper:` prefix therefore dropped 20 of the 33
        # open type/bug issues, including the exact class we have already fixed
        # and landed: #75790 carries sweeper:risk-compatibility and
        # sweeper:risk-platform-windows and its commits are on main.
        "exclude_labels": {
            "invalid", "needs-repro", "needs-decision", "duplicate",
            "sweeper:cannot-reproduce", "sweeper:implemented-on-main",
            "sweeper:incoherent", "sweeper:not-planned",
        },
        "max_vet": 40,
    },
    "firecrawl": {
        "upstream": "firecrawl/firecrawl",
        "searches": ["label:bug sort:created-desc", "sort:created-desc"],
        "exclude_labels": set(),
    },
    # Two inference engines added 2026-08-07. Both were measured against the
    # repos already here and are markedly more open to outsiders: over two weeks
    # vllm merged 74 of 100 sampled PRs from forks, by 60 distinct external
    # authors, median 21h and +28 lines; sglang 19 of 100 by 16 authors, median
    # 20h and +20 lines. Compare openclaw (8 external authors, +180 median) or
    # hermes (2). The small median patch size is the point: it is the size this
    # pipeline actually lands.
    #
    # Neither needs a GPU of ours. sglang runs its 1gpu/2gpu jobs on fork PRs
    # automatically and the logs are readable through the Actions API; vllm gates
    # CI behind a maintainer applying `ready`, observed 2.7-4.4h after opening.
    # So their CI is the test rig — which is also why the excludes below matter:
    # a kernel or quantisation change cannot be reasoned about without hardware,
    # and using someone's GPU cluster to iterate on a guess is rude.
    # vllm SUSPENDED 2026-08-13 on Bruce's instruction. Two PRs, zero landed:
    # its pre-run-check refuses to run CI for an author with fewer than 4 merged
    # PRs there unless a maintainer applies `verified`/`ready`/`ready-run-all-tests`,
    # so a first contribution shows red for a reason that has nothing to do with
    # the patch and can only be cleared by someone else. The DCO sign-off work
    # (git commit -s) stays in fix-one.yml for whenever this comes back.
    #
    # RE-CHECKED 2026-09-11 and the answer is unchanged. #51474 and #51623 have
    # sat open since the day they were filed — one month, not one maintainer
    # comment between them, and #51623 has since gone to merge conflict.
    # `pre-run-check` still reads `failure` on #51474's head. #52085 was closed
    # by benchislett for a real reason (the model shipped and unified the
    # parameter), not for quality. The aggregate "25% of external PRs merge" is
    # true and misleading: those merges belong to authors who already cleared
    # the gate. Do not re-propose vllm on that number alone.
    #
    # The wider finding from that re-check, recorded so the class is not
    # rediscovered: every infrastructure-grade repo worth adding is now closed
    # to this pipeline, and for four different reasons. pytorch/pytorch states
    # in AI_POLICY.md that it does "not accept contributions created by fully
    # autonomous agents" and separately requires a maintainer to mark an issue
    # `actionable` before a newcomer may open a PR at all. huggingface/
    # transformers asks "autonomous agents not to open any PRs or issues for
    # the moment". vllm and sglang gate on standing and on GPUs we do not have.
    # ray-project/ray has no such rule, but 7 of 8 sampled external merges came
    # from authors with 13-106 prior merges there. These are not coincidences:
    # the projects whose commits would carry the most weight are precisely the
    # ones that have built defences against high-volume outside contribution.
    # The set of repos this pipeline can work is saturated; adding another is
    # not the lever it looks like.
    # sglang REMOVED 2026-08-15 on Bruce's instruction. Added 2026-08-07 and it
    # never dispatched once in eight days: 19 of the 29 issues vetted already
    # carried a PR, the rest hit the kernel/CUDA/quantization exclusions that
    # exist because we cannot test GPU work. Zero PRs, zero commits. The repo is
    # not hostile — it is contested by people who can run the hardware, which we
    # cannot. vllm was suspended two days earlier for the adjacent reason.
    # Evaluated 2026-08-07 and deliberately NOT added, so it is not re-evaluated:
    #
    #   Arize-ai/phoenix — over six weeks, 300 sampled merges contained 5 PRs
    #     from forks, by 5 different people, none of them returning. And the
    #     licence is Elastic License 2.0, not an OSI licence: it forbids
    #     offering the software as a hosted service and forbids circumventing
    #     its licence-key functionality. Contributing to a commercial product
    #     under those terms is a decision for a person to make, not a default.
    #
    #   openai/openai-agents-python — the best merge machinery measured
    #     anywhere: 104 external PRs in six weeks, 4h median. But 12 open
    #     issues, most of them server-side faults we cannot touch, and its
    #     merged PRs reference no issue at all — contributors read the code and
    #     open a PR directly. This pipeline selects from issues, so the supply
    #     is empty for us. Revisit only if it learns to find work in code.
    #
    # Added 2026-08-07. The most favourable numbers measured so far for the
    # kind of change this pipeline produces: over two weeks 18 of 20 sampled
    # fork PRs were merged by someone other than their author, by 11 distinct
    # outside contributors, at a median of +19 added lines — the smallest median
    # of any repo here, and the size that actually lands. MIT, pure Python, no
    # hardware to reason about.
    #
    # It carries no "good first issue" or "help wanted" labels, so selection
    # runs off `bug` (66 open at the time of adding).
    # pydantic-ai REMOVED 2026-08-12: the org BLOCKED us. Cause is ours and is
    # not in dispute. claim.sh posted the identical line "I'd like to take this
    # one if it's still open — happy to put up a PR." on EIGHT of their issues
    # over five days (#7281 #7211 #7147 #7133 #7284 #7338 #7347 #7397) and
    # delivered zero PRs from any of them. The last went up 3 hours before the
    # block, onto an issue opened by dsfaccini — the maintainer who had, nine
    # hours earlier, apologised to us and asked us not to duplicate work. One
    # of the eight (#7211) their own triage bot had already marked
    # "not-a-bug, signal 3/10". From their side that is a bot squatting on a
    # tracker. Do not re-add.
    "dify": {
        "upstream": "langgenius/dify",
        "searches": ['label:"good first issue"', 'label:"🙏 help wanted"', "label:bug sort:created-desc"],
        "exclude_labels": set(),
        # The PR template asks agent-created PRs to end the description with
        # "From <Tool Name>", so this repo explicitly anticipates them.
        "max_vet": 40,
    },
    "autogpt": {
        "upstream": "Significant-Gravitas/AutoGPT",
        "searches": ['label:"good first issue"', 'label:"help wanted"', "label:bug sort:created-desc"],
        "exclude_labels": set(),
        "max_vet": 40,
    },
    "comfyui": {
        "upstream": "Comfy-Org/ComfyUI",
        "searches": ["sort:created-desc"],
        "exclude_labels": set(),
        # only CPU-verifiable areas are in scope for our pipeline
        "require_body": r"(Traceback|Error|Exception|folder_paths|execution\.py|server\.py|cli_args)",
    },
}

# The October 10 allocation supersedes older creation-only pauses. Zero means
# no automated issue triage, coding, PR replies or maintenance for these repos.
for _key,_cfg in REPOS.items():
    if repo_limits.disabled(_key):
        _cfg.update(paused=('Pi PR approval not verified' if _key=='pi' else repo_limits.DISABLED_REASON),
                    respond_when_paused=False)

# Missed "Hi, I'd like to work on this issue" on dify#39736 and dispatched a
# fixer at an issue someone had claimed three days earlier. The old pattern
# only covered "I'll take/work on"; people announce intent in many more ways,
# and GitHub's comment box turns ' into the Unicode right single quote, which
# `i'?ll` does not match. Both forms are accepted below.
_APOS = "['\u2019]?"
# scan.py is imported from workflow steps and from verify.sh with varying
# working directories, so a bare `import intent` resolves only by luck. Anchor
# it to this file's own directory.
if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import intent

CLAIM_PHRASES = re.compile(
    r"(i" + _APOS + r"(ll|d) (like to )?(take|work on|fix|pick|dig|handle|tackle|attempt|submit|open|raise|try(?:ing)?\s+to\s+\w+|look\s+into)"
    r"|i (would|want|wanna) (like )?to (work on|take|tackle|fix|try\s+to\s+\w+)"
    r"|let me (take|work on|handle|try\s+to\s+\w+)"
    r"|can i (work on|take|pick|be assigned)"
    r"|working on (this|it)|assign (this )?to me|/assign"
    r"|i(['’]ve got|\b[^.!?]{0,80}?\b(have|prepared)) (a|an|my)[\w\s-]{0,24}(fix|pr|pull request|patch|change)\b|opened a pr|raised a pr|pr is up|submitted a pr"
    r"|(i" + _APOS + r"ll|i will|will) (submit|open|raise|create|send) a (pr|pull request|patch)"
    r"|on it\b)",
    re.I,
)


class RateLimited(RuntimeError):
    """GitHub secondary rate limit — retryable after a pause."""


# GitHub's search API allows ~30 req/min and enforces a stricter burst ("secondary")
# limit; other REST endpoints are far more generous. Pace each class separately.
_LAST_CALL: dict[str, float] = {}
_MIN_GAP = {"search": 2.5, "other": 0.35}


def _pace(kind: str) -> None:
    import time

    gap = _MIN_GAP[kind]
    prev = _LAST_CALL.get(kind, 0.0)
    wait = gap - (time.monotonic() - prev)
    if wait > 0:
        time.sleep(wait)
    _LAST_CALL[kind] = time.monotonic()


def gh(args: list[str], timeout: int = 60, kind: str = "other", retries: int = 3) -> str:
    import time

    for attempt in range(retries + 1):
        _pace(kind)
        try:
            r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            # Only retry a known read: GraphQL uses POST even for queries.
            query = next((x[6:].lstrip() for x in args if x.startswith('query=')), '')
            method = next((args[i+1] for i,x in enumerate(args[:-1]) if x in ('-X','--method')), '')
            read = method == 'GET' or (args[:2] == ['api','graphql'] and query.startswith(('{','query ')))
            if not read or attempt == retries:
                raise
            time.sleep(2 * (attempt + 1))
            continue
        if r.returncode == 0:
            return r.stdout
        err = r.stderr.strip()
        if re.search(r'TLS handshake timeout|connection reset|unexpected EOF|i/o timeout|HTTP 50[234]', err, re.I) and attempt < retries:
            time.sleep(2 * (attempt + 1))
            continue
        if "secondary rate limit" in err.lower() or "rate limit" in err.lower():
            if attempt == retries:
                raise RateLimited(err[:200])
            back = 45 * (attempt + 1)
            print(f"    rate limited; sleeping {back}s (attempt {attempt + 1}/{retries})",
                  file=sys.stderr)
            time.sleep(back)
            continue
        raise RuntimeError(err[:400])
    raise RateLimited("exhausted retries")


_LABEL_RE = re.compile(r'label:"([^"]+)"|label:(\S+)')


def search_issues(upstream: str, qualifier: str, limit: int,
                  ignore_assignees: bool = False) -> list[dict]:
    """List candidate issues.

    Uses the plain REST issues endpoint (5000 req/hr) instead of the search API
    (30 req/min, and very quick to trip GitHub's *secondary* burst limit). On a
    shared Actions runner IP every search call 403'd and a full scan spent ~10
    minutes in pure backoff — longer than the 5-minute schedule. Switching cut a
    full scan to ~1 minute.

    Label qualifiers map onto the REST `labels` filter; anything the endpoint
    cannot express is applied client-side by vet().
    """
    # This endpoint returns pull requests mixed in with issues — on spec-kit four
    # of the five newest items were PRs — so over-fetch and let the filter below
    # cut it back to `limit` real issues.
    fetch = min(100, max(limit * 4, 30))
    params = ["-f", "state=open", "-f", "sort=created", "-f", "direction=desc",
              "-f", f"per_page={fetch}"]
    if upstream == 'langchain-ai/langchain' and rt.local():
        # Its upstream gate requires an assignment. Do not pre-screen the
        # entire unassigned backlog or lose grants made between rotations.
        params += ['-f', 'assignee=chelsealong']
    labels = [a or b for a, b in _LABEL_RE.findall(qualifier)]
    if labels:
        params += ["-f", f"labels={','.join(labels)}"]

    out = gh(["api", "-X", "GET", f"repos/{upstream}/issues", *params], kind="other")
    items = json.loads(out or "[]")
    # `no:assignee` is search-only, so that filter is applied here too.
    # `no:assignee` is search-only, so that filter is applied here too — but it
    # is a proxy for "someone is already on this", and on repos that assign a
    # triager to every issue the proxy is simply wrong. See langfuse's config.
    def in_scope(issue):
        owners = issue.get("assignees") or []
        if ignore_assignees or not owners:
            return True
        if len(owners) != 1:
            return False
        if owners[0].get("login", "").lower() == "chelsealong":
            return True
        # Only retain an invitation for verification. vet() must still check
        # the GitHub assignment actor and the live maintainer roster.
        return (upstream == harness_access.OMNIGENT
                and triage_ready(REPOS["omnigent"], {x["name"] for x in issue.get("labels", [])}))
    return [i for i in items if "pull_request" not in i and in_scope(i)][:limit]


def linked_prs(upstream: str, number: int) -> list[str]:
    """Linked PRs that actually disqualify the issue: OPEN or MERGED, never CLOSED.

    A closed, unmerged PR is somebody who tried and gave up. The issue is still
    open precisely because nobody finished it, which makes it a candidate rather
    than a taken one. Counting those cost us the four repos that produced
    nothing in nineteen days: a sample of the newest issues in autogpt,
    firecrawl, gemini-cli and langfuse-python found 12 issues blocked ONLY by
    closed PRs against 8 that were workable — the pool more than doubles.

    AutoGPT#11044 is the clearest case: two different people opened PRs for it
    (#12639, #12824), both closed unmerged, and the issue is still open. We
    treated that as "already has PR(s)" and skipped it for three weeks.

    MERGED still disqualifies. So does OPEN. Only abandonment is reopened.
    """
    hits: list[str] = []      # real evidence: a live or merged PR
    errs: list[str] = []      # lookups that could not be performed at all
    owner, name = upstream.split("/")

    # (1) structured closing references + cross-referenced PRs
    gql = (
        '{repository(owner:"%s",name:"%s"){issue(number:%d){'
        "createdAt "
        "closedByPullRequestsReferences(first:10,includeClosedPrs:true){pageInfo{hasNextPage} nodes{number state}}"
        "timelineItems(itemTypes:[CROSS_REFERENCED_EVENT],last:30){pageInfo{hasPreviousPage} nodes{"
        "... on CrossReferencedEvent{source{... on PullRequest{number state}}}}}"
        "}}}" % (owner, name, number)
    )
    issue_created = ""
    try:
        d = json.loads(gh(["api", "graphql", "-f", f"query={gql}"]))
        iss = d["data"]["repository"]["issue"] or {}
        if upstream == harness_access.OMNIGENT and rt.local():
            refs = iss['closedByPullRequestsReferences']
            xrefs = iss['timelineItems']
            if (d.get('errors') or not iss.get('createdAt')
                    or refs['pageInfo']['hasNextPage'] is not False
                    or xrefs['pageInfo']['hasPreviousPage'] is not False
                    or not isinstance(refs['nodes'],list) or not isinstance(xrefs['nodes'],list)):
                errs.append('partial Omnigent PR references')
        issue_created = iss.get("createdAt") or ""
        for n in (iss.get("closedByPullRequestsReferences") or {}).get("nodes", []) or []:
            if n.get("state") == "CLOSED":
                continue                     # opened, abandoned, still ours to take
            hits.append(f"closing-ref PR#{n['number']}({n['state']})")
        for n in (iss.get("timelineItems") or {}).get("nodes", []) or []:
            src = (n or {}).get("source") or {}
            if src.get("number") and src.get("state") != "CLOSED":
                hits.append(f"xref PR#{src['number']}({src.get('state')})")
    except Exception as e:  # noqa: BLE001
        # A lookup that failed is not evidence of a PR. Appending the error to
        # `hits` made "the network was down" indistinguishable from "somebody
        # already fixed this", and the `if hits` below then skipped the search
        # fallback — the one independent path that could still have answered.
        # 240 issues were rejected this way, 54 of them in the last week alone,
        # each logged as "already has PR(s)" which is a statement that was never
        # checked. Same shape as the closed-PR bug this docstring records.
        errs.append(f"graphql:{e}"[:90])

    if hits:  # genuinely disqualified; skip the expensive search call
        return hits

    # (2) PR full-text search by issue number
    try:
        # The search API reports a merged PR as state "closed" like any other,
        # so state alone cannot tell abandonment from success — `merged_at` can.
        q = f"repo:{upstream} is:pr {number}"
        out = gh(["api", "-X", "GET", "search/issues", "-f", f"q={q}", "-f", "per_page=10",
                  "--jq", "[.items[] | {n:.number,s:.state,m:.pull_request.merged_at,c:.created_at}]"],
                 kind="search")
        for it in json.loads(out or "[]"):
            if it["s"] == "closed" and not it.get("m"):
                continue                     # closed without merging — abandoned
            # This search is full text, so the issue number matches anything
            # that happens to contain those digits — a line number in a diff, a
            # lockfile hash, a log line. firecrawl#4316 (filed 2026-08-16) was
            # disqualified by PR#3713 from June and PR#2092 from a year before,
            # neither of which mentions it at all. A PR that fixes an issue is
            # opened after it exists; anything older is a coincidence.
            if issue_created and (it.get("c") or "") < issue_created:
                continue
            hits.append(f"search PR#{it['n']}({'merged' if it.get('m') else it['s']})")
    except RateLimited:
        raise
    except Exception as e:  # noqa: BLE001
        errs.append(f"search:{e}"[:90])

    # Both paths failed and neither found anything: we do not know whether this
    # issue has a PR. Say so. Callers treat a truthy answer conservatively —
    # vet refuses the issue this pass, claim expiry leaves the claim standing —
    # which is right for "unknown", but the reason they log has to be the truth
    # rather than a PR that was never seen.
    if not hits and errs and (len(errs) == 2 or (upstream == harness_access.OMNIGENT and rt.local())):
        return [f"?unknown: {'; '.join(errs)}"[:150]]

    return hits


def claimants(upstream: str, number: int) -> list[str]:
    # `-X GET` is not optional: `gh api -f` sends a POST, so this endpoint was
    # being asked to CREATE a comment and answered 422 ("body wasn't supplied").
    # The bare `except: return []` below turned that into "nobody has claimed
    # this issue" for every issue, silently, forever — claim detection had never
    # once fired. Any future failure is now logged rather than swallowed.
    try:
        out = gh(["api", "-X", "GET", "--paginate", "--slurp", f"repos/{upstream}/issues/{number}/comments",
                  "-f", "per_page=60"])
        comments = [{"u": c["user"]["login"], "b": c.get("body"), "at": c.get("created_at")}
                    for page in json.loads(out or "[]") for c in page]
    except Exception as e:  # noqa: BLE001
        print(f"    claimants({upstream}#{number}) failed: {str(e)[:120]}", file=sys.stderr)
        raise RuntimeError(f"claim lookup unavailable for {upstream}#{number}") from e
    who, judged = [], 0
    for c in comments:
        u = c["u"]
        if u in who:
            continue
        if "[bot]" in u:
            # Review bots are not claimants. OpenClaw's implementation bot is:
            # use its structured progress marker, and verify stale runs remotely.
            body=c.get('b') or ''
            if (u=='clawsweeper[bot]' and '<!-- clawsweeper-command-status:' in body
                    and re.search(r'^- State: (?:Building|Queued|Running)\b',body,re.M)):
                match=re.search(r'https://github.com/openclaw/clawsweeper/actions/runs/(\d+)',body)
                if match:
                    run=json.loads(gh(['api',f'repos/openclaw/clawsweeper/actions/runs/{match[1]}']))
                    if run.get('status') in ('queued','in_progress','waiting','pending','requested'):
                        who.append(u)
            continue
        # Strip quoted text: a maintainer replying to a claimant quotes their
        # "I'd like to work on this", which would otherwise count as a second
        # claimant and report the issue as "swarmed" for the wrong reason.
        body = re.sub(r"^\s*>.*$", "", c.get("b") or "", flags=re.M)
        # Our own comment is the pipeline's claim. Its wording is ours and never
        # ambiguous, so spend no judgement on it — vet() only needs to know it
        # is there, to set self_claimed.
        if u.lower() == "chelsealong":
            if CLAIM_PHRASES.search(body):
                who.append(u)
            continue
        if judged >= 15:
            if upstream == harness_access.OMNIGENT and rt.local():
                raise rt.JudgeDeferred('claim discussion exceeds bounded context; needs review')
            # A thread this long is a swarm by any reading; stop paying for it.
            break
        with rt.judging(upstream):
            claimed, why = intent.is_claim(body, author=u, default=True)
        judged += 1
        if claimed:
            if _claim_went_cold(upstream, number, u, c.get("at") or ""):
                continue
            who.append(u)
            if len([w for w in who if w.lower() != "chelsealong"]) >= 2:
                break
    return who


# A claim reserves the issue, but not indefinitely. adk#6877 was filed at 11:05
# by MarlzRana, who commented that he already had a PR ready; we detected it at
# 11:09 and stood down. Forty minutes later there was still no PR from anyone,
# and on #6878 — same author, same subject, filed 25 minutes later — the same
# thing happened: we reached it eleven seconds after it was opened, he claimed
# it a minute later, we withdrew, and no PR appeared.
#
# Standing down is right. Standing down forever is not: the issue then belongs
# to nobody, which serves the project least of all. So a claim expires unless it
# produces something.
#
# Deliberately long. The point is not to race a slow contributor — 48 hours is
# far past anyone's working session, and if they are still on it there will be a
# draft, a branch, or another comment by then.
CLAIM_COLD_HOURS = 48


def _claim_went_cold(upstream: str, number: int, who: str, at: str) -> bool:
    """True when a claim is old enough to have produced a PR and has not."""
    if not at:
        return False
    try:
        age = age_hours(at)
    except Exception:  # noqa: BLE001
        return False
    if age < CLAIM_COLD_HOURS:
        return False
    # Only expire it if nothing came of it. Any live PR against the issue — from
    # the claimant or anyone else — means the claim was honoured and linked_prs
    # will refuse the issue on its own anyway.
    try:
        if linked_prs(upstream, number):
            return False
    except Exception:  # noqa: BLE001
        return False        # unreadable: leave the claim standing
    print(f"    claim by {who} on {upstream}#{number} is {age:.0f}h old with no "
          f"PR — no longer treating it as reserved", file=sys.stderr)
    return True



# ---------------------------------------------------------------------------
# Claude session rate, shared by both dispatchers.
#
# The subscription resets on a five-hour window, and that window belongs to the
# ACCOUNT, not to a workflow: fix-one and respond-pr draw on the same
# allowance, and they record separately (dispatched.json vs nothing at all), so
# neither could see the other's spend. Per-repo daily caps do not help here —
# four repos at their restored caps allow 56 PRs a day, which is fine spread
# out and ruinous in one burst.
#
# The ceiling is set from measurement, not taste: across 13 five-hour windows
# the busiest ran 27 real Claude sessions (runs lasting >=90s; the rest were
# turned away by the daily cap before reaching Claude) and did not exhaust the
# subscription. 30 therefore sits just above anything we have actually done, so
# it never binds on a normal day and stops only a runaway.
#
# 2026-09-22: it binds every day. Every 5h peak from 09-15 on was exactly 30,
# watch.py logged 150-293 "holding until the window rolls" refusals a day, and
# session-limit hits stayed at 0 throughout — the subscription was never the
# limit, this constant was. Bruce upgraded the plan the same day. Raised to 45
# as a first step, not a guess at the new allowance: fix-one fails the run on a
# real refusal and watch.py pauses and refunds, so overshoot is self-detected.
# Raise again once two days show hits still at 0.
SESSION_LOG = STATE / "claude-sessions.json"
SESSION_WINDOW_HOURS = 5.0
SESSION_CEILING = 45


def note_session(kind: str, key: str, number: int | str = "") -> None:
    """Record that a Claude session was started. Cheap, append-and-prune."""
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    try:
        rows = json.loads(SESSION_LOG.read_text()) if SESSION_LOG.exists() else []
    except Exception:  # noqa: BLE001
        rows = []
    rows.append({"at": now.isoformat(timespec="seconds"), "kind": kind,
                 "key": key, "number": str(number)})
    cut = now - _dt.timedelta(hours=SESSION_WINDOW_HOURS * 4)
    rows = [r for r in rows if r.get("at", "") >= cut.isoformat(timespec="seconds")]
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        SESSION_LOG.write_text(json.dumps(rows, indent=1) + "\n")
    except Exception:  # noqa: BLE001
        pass


def sessions_in_window(hours: float = SESSION_WINDOW_HOURS) -> int:
    """How many Claude sessions have been started in the last `hours`."""
    import datetime as _dt
    cut = (_dt.datetime.now(_dt.timezone.utc)
           - _dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    try:
        rows = json.loads(SESSION_LOG.read_text()) if SESSION_LOG.exists() else []
    except Exception:  # noqa: BLE001
        return 0
    return sum(1 for r in rows if r.get("at", "") >= cut)


# No single repository may take more than this many of the shared window's
# sessions. The ceiling above is the account's; this stops one repo from being
# the account. On 2026-09-24 hermes, with a dispatch guard of 60 and fresh
# issues now dispatching immediately, took 42 of 45 sessions in five hours —
# nine of which reached Claude and produced no PR — while adk and ComfyUI,
# converting better that week, queued behind it. A third of the window keeps
# hermes the largest consumer and guarantees the others 30 between them. It is
# a ceiling, not a reservation: an idle repo's share is not held back.
SESSION_SHARE_PER_REPO = 5
# Per-repo shares. Bruce's allocation, 2026-09-24 — do not change without
# asking. The three repositories that produce nearly all landings get most of
# the window; everything else gets 5, which is enough to keep a small funnel
# moving and not enough to crowd the three. The shares sum to more than the
# account ceiling on purpose: they are ceilings, not reservations, and the 45
# is still what binds when several repositories are busy at once.
SESSION_SHARE_OVERRIDE = {"hermes": 30, "openclaw": 15, "adk": 15}


def session_share(key: str) -> int:
    if repo_limits.disabled(key):return 0
    return SESSION_SHARE_OVERRIDE.get(key, SESSION_SHARE_PER_REPO)


def _sessions_for(key: str, hours: float = SESSION_WINDOW_HOURS) -> int:
    import datetime as _dt
    cut = (_dt.datetime.now(_dt.timezone.utc)
           - _dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    try:
        rows = json.loads(SESSION_LOG.read_text()) if SESSION_LOG.exists() else []
    except Exception:  # noqa: BLE001
        return 0
    # fix-one only. A reply to a maintainer is worth more than a new PR, so
    # responses are never held back by a repo's share, and do not use it up:
    # watch-prs.py calls session_headroom() without a key and is bounded only
    # by the account ceiling.
    return sum(1 for r in rows
               if r.get("at", "") >= cut and r.get("key") == key and r.get("kind") == "fix-one")


def session_headroom(key: str | None = None) -> tuple[bool, str]:
    """(may dispatch, why not). The five-hour window is the account's, not ours.

    With `key`, the repository's own share of the window is checked as well.
    """
    if rt.local():
        if key:
            ok,why=rt.dispatch_headroom(key)
            if not ok:return ok,why
        return rt.room(repo=key)
    if key:
        mine = _sessions_for(key)
        share = session_share(key)
        if mine >= share:
            return False, (f"{key} has started {mine} of the last {SESSION_WINDOW_HOURS:g}h's "
                           f"sessions, its share is {share}")
    n = sessions_in_window()
    if n < SESSION_CEILING:
        return True, ""
    # About to refuse work. The count is built from dispatches, and a dispatch
    # that never reached Claude spent nothing — so before turning work away,
    # check the number is real. This is the only moment the difference matters,
    # which is why it is the only moment we pay for the API calls; verdicts are
    # cached per run, so a busy window does not re-fetch what it already knows.
    if reconcile_sessions():
        n = sessions_in_window()
        if n < SESSION_CEILING:
            return True, ""
    return False, (f"{n} Claude sessions started in the last "
                   f"{SESSION_WINDOW_HOURS:g}h, ceiling is {SESSION_CEILING}")

PIPELINE_REPO = "chelsealong/oss-pipeline"
SESSION_VERDICTS = STATE / "claude-session-verdicts.json"

# The step that actually spends a five-hour-window session, per workflow.
# Everything before it is cheap: config, caps, a clone, a re-vet, a ripgrep.
# If that step is `skipped`, no session was spent however the run concluded.
SESSION_SPEND_STEP = {
    "fix-one": ("fix-one.yml", "Generate fix and push branch (no PR yet)"),
    "respond-pr": ("respond-pr.yml", "Address the feedback"),
}
_RUN_TITLE = re.compile(r"^(?:fix|respond) (\S+)#(\d+)$")


def _runs_of(workflow: str, limit: int = 60) -> list[dict]:
    try:
        r = subprocess.run(
            ["gh", "run", "list", "--repo", PIPELINE_REPO, "--workflow", workflow,
             "--limit", str(limit), "--json",
             "databaseId,displayTitle,status,conclusion,createdAt"],
            capture_output=True, text=True, timeout=90)
        return json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except Exception:  # noqa: BLE001
        return []


def _run_spent_session(rid: str, step: str) -> bool | None:
    """True if the agent step ran, False if it did not, None if unknowable.

    `skipped` is the only conclusion that means no session: a step that FAILED
    still called Claude first, and the window was touched. That is deliberately
    a different test from the one health.check_session_waste uses — it counts
    sessions that finished cleanly, which is a question about productivity, not
    about whether the account's five-hour allowance was consumed.
    """
    try:
        r = subprocess.run(
            ["gh", "api", f"repos/{PIPELINE_REPO}/actions/runs/{rid}/jobs",
             "--jq", '[.jobs[].steps[] | "\\(.name)=\\(.conclusion)"] | join("|")'],
            capture_output=True, text=True, timeout=60)
    except Exception:  # noqa: BLE001
        return None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        return None            # transport, not evidence — ask again next pass
    if f"{step}=" not in out:
        return False           # the run died before ever reaching the step
    return f"{step}=skipped" not in out


def reconcile_sessions() -> int:
    """Give back session counts for dispatches that never reached Claude.

    note_session records at dispatch, which is the right moment: it is the only
    one the local watcher can see, and holding the count stops a retry storm.
    But a dispatch is not a session. On 2026-09-06 a 30-day PAT expired and
    forty fix-one runs died at `Re-vet before spending a session` on
    `gh: Bad credentials`; every one was charged against the account's
    five-hour ceiling, and the ceiling went on to block real work 237 times.
    The counter said the window was full while Claude had not been called once.

    So a dispatch record is a reservation, and this releases the ones that
    provably did not spend — the same shape as reconcile_budget. Each run is
    judged once and the verdict cached by run id, so a run costs one API call
    for its entire life. Runs still in flight are left alone: they may yet spend.
    """
    try:
        rows = json.loads(SESSION_LOG.read_text()) if SESSION_LOG.exists() else []
    except Exception:  # noqa: BLE001
        return 0
    if not rows:
        return 0
    try:
        judged = json.loads(SESSION_VERDICTS.read_text()) if SESSION_VERDICTS.exists() else {}
    except Exception:  # noqa: BLE001
        judged = {}

    # No point judging runs older than the log keeps rows for: they can no
    # longer match anything, and their verdicts would be dead weight.
    horizon = (datetime.now(timezone.utc)
               - timedelta(hours=SESSION_WINDOW_HOURS * 4)).isoformat(timespec="seconds")

    dropped = 0
    for kind, (workflow, step) in SESSION_SPEND_STEP.items():
        for r in _runs_of(workflow):
            rid = str(r.get("databaseId") or "")
            if not rid or (r.get("createdAt") or "") < horizon:
                continue
            if r.get("status") != "completed" or rid in judged:
                continue
            m = _RUN_TITLE.match((r.get("displayTitle") or "").strip())
            if not m:
                continue
            spent = _run_spent_session(rid, step)
            if spent is None:
                continue
            judged[rid] = spent
            if spent:
                continue
            key, number = m.group(1), m.group(2)
            # One unspent run releases exactly one reservation — retries of the
            # same issue each added their own row.
            for i, row in enumerate(rows):
                if (row.get("kind") == kind and row.get("key") == key
                        and str(row.get("number")) == number):
                    rows.pop(i)
                    dropped += 1
                    break

    try:
        STATE.mkdir(parents=True, exist_ok=True)
        if dropped:
            SESSION_LOG.write_text(json.dumps(rows, indent=1) + "\n")
        SESSION_VERDICTS.write_text(
            json.dumps(dict(list(judged.items())[-500:]), indent=1) + "\n")
    except Exception:  # noqa: BLE001
        pass
    return dropped


ADK_MENTION = re.compile(r'(?<![\w@])@chelsealong(?![\w-])', re.I)


def coordination_allowed(upstream, issue):
    """Honor ask-before-contributing; never send a claim without authorization."""
    labels={x['name'] for x in issue.get('labels',[])}
    assigned={x.get('login','').lower() for x in issue.get('assignees',[])}
    name=f"coordination:{upstream}#{issue['number']}"
    invited = 'chelsealong' in assigned or bool(labels & {'help wanted','good first issue'})
    # A bare acknowledgement, arbitrary user's claim, or old local announcement
    # is not maintainer permission. Re-read current comments on every eligibility check.
    if issue.get('comments',0):
        pages=json.loads(gh(['api','--paginate','--slurp',f"repos/{upstream}/issues/{issue['number']}/comments"]))
        decision=None;asked=None
        for comment in (c for page in pages for c in page):
            body=comment.get('body','')
            author=(comment.get('user') or {}).get('login','').lower()
            if author=='chelsealong' and re.search(
                    r'(?:may|can|could) I (?:work|take|submit)|I(?:\x27d| would) like to (?:work|take)|I(?:\x27ll| will| am going to) (?:work|take|submit)',body,re.I):
                asked=comment
            if comment.get('author_association') not in ('MEMBER','OWNER','COLLABORATOR'):
                continue
            body = re.sub(r'^\s*>.*$', '', body, flags=re.M)
            if not ADK_MENTION.search(body):
                # An explicit stop on an assigned task applies even
                # without a tag. Only a directed approval may lift a hold.
                if ('chelsealong' in assigned and not re.search(r'(?<![\w@])@[\w-]+', body)
                        and re.search(r"\b(?:stop|pause) (?:work|working|this)|hold off|"
                                      r"(?:taking|taken|take) (?:it |this )?over internally|"
                                      r"already in review internally|(?:do not|don['’]t) (?:submit|open a PR|work on)",
                                      body, re.I)):
                    decision = False
                continue
            approval = re.search(r'go ahead|please proceed|feel free to (?:work|take)|you (?:can|may) (?:work|take)|assigned (?:this )?to you',body,re.I)
            directive = body.replace('’', "'")
            if approval and assigned == {'chelsealong'}:
                # #8618: "go ahead" plus a restriction on the implementation.
                # Preserve separate refusals, including later comments.
                directive = re.sub(r"(?i)\b(?:do not|don't) add (?:a |an )?`[^`\n]+` pattern\b", '', directive)
            if re.search(r"do not|don't|please wait|hold off|not approved|someone else|already working|"
                         r"no need to (?:work|spend|open|submit)|already in review internally|"
                         r"\b(?:please )?(?:stop|pause) (?:work|working|this)|"
                         r"(?:taking|taken|take) (?:it |this )?over internally", directive, re.I):
                decision=False
            elif approval:
                decision=comment
        if decision is False:
            rt.setmeta(name,{'status':'refused','url':f"https://github.com/{upstream}/issues/{issue['number']}"})
            return False
        if isinstance(decision,dict):
            rt.setmeta(name,{'status':'approved','source':decision.get('html_url'),'comment_id':decision['id']})
            return True
        if asked and decision is not False:
            rt.setmeta(name,{'status':'asked','source':asked.get('html_url'),'comment_id':asked['id'],
                'rule':'Upstream requires asking before contributing, not a particular approval phrase.'})
            return True
    if invited:
        rt.setmeta(name,{'status':'approved','source':'current assignment/invitation label'})
        return True
    previous=rt.getmeta(name,{})
    import time
    rt.setmeta(name,{'status':'needs_human','url':f"https://github.com/{upstream}/issues/{issue['number']}",
        'title':issue.get('title',''), 'first_seen':previous.get('first_seen',time.time()),
        'last_checked':time.time(), 'delivery':'not_sent',
        'draft':'May I work on this issue and submit a focused, tested fix? Please let me know if someone is already handling it.'})
    return False

def triage_ready(cfg, labels):
    """Positive upstream triage ends only the age wait, never eligibility checks."""
    required=cfg.get('triage_ready_labels',set())
    return bool(required and set(required)<=labels and not labels & cfg.get('exclude_labels',set()))


def triage_declined(cfg, labels):
    """Upstream triage has ruled on the issue without marking it queueable."""
    prefix=cfg.get('triage_label_prefix')
    return bool(prefix and not triage_ready(cfg,labels) and any(l.startswith(prefix) for l in labels))


def candidate_priority(cfg, issue):
    """Upstream-confirmed source bugs first; recency breaks ties only."""
    labels={l['name'] for l in issue.get('labels',[])}
    return (not triage_ready(cfg,labels),
            'clawsweeper:fix-shape-clear' not in labels,
            not bool(labels & {'help wanted','good first issue'}),
            # Past contributors opened their own closing PR on 36% of 174 issues
            # (9% for first-time reporters), so their reports go last, not out.
            issue.get('author_association')=='CONTRIBUTOR')


def vet(cfg: dict, upstream: str, issue: dict, *, allow_coordination=False) -> tuple[bool, str, dict]:
    # First, and before any API call. A paused repo is one we have established
    # cannot accept our work — spending a scan on it, let alone a session, is
    # pure waste. litellm burned five full generate-and-review cycles being
    # refused at `gh pr create`.
    if why := cfg.get("paused"):
        return False, f"repo paused: {why}", {}
    labels = {l["name"] for l in issue.get("labels", [])}
    num, title = issue["number"], issue.get("title", "")
    assignees = {a.get('login','').lower() for a in issue.get('assignees',[]) if isinstance(a,dict)}
    if cfg.get('needs_assignment') and rt.local() and 'chelsealong' not in assignees:
        return False, 'awaiting upstream assignment', {}
    if not cfg.get('ignore_assignees') and assignees-{'chelsealong'}:
        adk_grant = False
        if upstream == 'google/adk-python' and rt.local() and 'chelsealong' in assignees:
            import adk_followup
            adk_grant = adk_followup.owned(issue)
        if not adk_grant and not (upstream == harness_access.OMNIGENT and triage_ready(cfg, labels)
                and harness_access.omnigent_intake(issue, gh)):
            return False, 'assigned to another contributor', {}
    if labels & cfg.get("exclude_labels", set()):
        return False, f"excluded label {sorted(labels & cfg['exclude_labels'])}", {}
    pfx = cfg.get("exclude_label_prefix")
    if pfx and any(l.startswith(pfx) for l in labels):
        return False, f"excluded label prefix {pfx}", {}
    if labels & cfg.get("exclude_labels_scope", set()):
        return False, "fix belongs to a different repo", {}
    if (pat := cfg.get("exclude_title")) and re.search(pat, title, re.I):
        return False, "title matches exclusion", {}
    # An unfilled template title means the reporter did not describe the problem.
    # langfuse#16160 and #16162 both arrived as "bug: <short description>" from
    # one account, and their bodies are abuse rather than a report — the
    # substance check counts characters, and invective has plenty. This is
    # repo-independent: nobody's template placeholder is a workable issue.
    # Some repos triage themselves, and arriving before they finish is worse
    # than arriving late. openclaw's ClawSweeper reaches a verdict at a median
    # of 8 minutes and within 36 at p90; of the 36 issues it ruled on over
    # three days, only 7 were `queueable-fix` and 29 carried at least one
    # hands-off label. Racing it means roughly four dispatches in five land on
    # something it is about to rule out — #124314 was filed at 00:09, taken at
    # 00:10, and cost a full session to conclude "already fixed on main", which
    # is what ClawSweeper's `not-repro-on-main` would have said for free.
    # Speed is only an advantage where nobody else is deciding.
    if (mins := cfg.get("min_age_minutes")) and not triage_ready(cfg,labels):
        created = issue.get("created_at") or issue.get("createdAt") or ""
        if created:
            try:
                if age_hours(created) * 60 < mins:
                    return False, f"only {age_hours(created)*60:.0f} min old; " \
                                  f"waiting {mins} min for the repo's own triage", {}
            except Exception:  # noqa: BLE001
                pass
    if triage_declined(cfg, labels):
        return False, "upstream triage verdict is not queueable", {}

    if re.search(r"<\s*(short description|title|summary|brief description|one line)\s*>"
                 r"|^\s*(bug|feature|\[bug\]|\[feature\])\s*:\s*$", title, re.I):
        return False, "title is an unfilled template placeholder", {}
    if (pat := cfg.get("require_body")) and not re.search(pat, issue.get("body") or "", re.I):
        return False, "body lacks required in-scope signal", {}
    if issue.get("draft"):
        return False, "draft", {}

    # An issue with no body is unfixable, not merely thin. AutoGPT collects
    # client-side error reports whose entire content is the exception string in
    # the title: no repro, no version, no stack, no environment. Three of those
    # (#11089, #11095, #11098) were queued as candidates. Any "fix" for them is
    # a guess at which of several call sites raised, and a guessed fix is the
    # kind of PR that gets closed as invalid. Require enough body to reason from.
    body = (issue.get("body") or "").strip()
    # Checklists in an issue template are boilerplate, not content.
    substance = re.sub(r"^\s*[-*]\s*\[[ xX]\]\s.*$", "", body, flags=re.M)
    substance = re.sub(r"^\s*#{1,6}\s.*$", "", substance, flags=re.M).strip()
    if len(substance) < 80:
        return False, f"body has no substance ({len(substance)} chars after template)", {}

    if upstream == harness_access.PI:
        if 'bug' not in labels:
            return False, 'Pi issue no longer has the bug label', {}
        if not harness_access.pi_revalidated(upstream):
            return False, 'Pi PR access could not be reverified', {}

    prs = linked_prs(upstream, num)
    if prs and str(prs[0]).startswith("?unknown"):
        if rt.local():
            raise rt.JudgeDeferred('linked-PR lookup unavailable; retain for recheck')
        return False, f"linked-PR lookup unavailable, deferring: {prs[0][:110]}", {}
    if prs:
        if rt.local() and cfg.get('announce_before_work'):
            rt.setmeta(f'coordination:{upstream}#{num}',{'status':'not_needed',
                'reason':'Existing linked PR; no coordination message should be sent.', 'prs':prs[:3]})
        return False, f"already has PR(s): {prs[:3]}", {}

    coordination_needed = False
    if rt.local() and cfg.get('announce_before_work') and not coordination_allowed(upstream,issue):
        import coordination
        if not (allow_coordination and coordination.can_offer(upstream, issue)):
            return False, 'upstream coordination required', {}
        coordination_needed = True  # Full claim/semantic checks still precede any request.

    # The author can claim work in the original issue, not just comments.
    author = (issue.get('user') or {}).get('login','')
    if author and author.lower() != 'chelsealong' and '[bot]' not in author:
        if rt.local() and rt.config().get('judge_issue_triage'):
            discussion=''
            if issue.get('comments',0):
                try:
                    pages=json.loads(gh(['api','-X','GET','--paginate','--slurp',
                        f'repos/{upstream}/issues/{num}/comments','-f','per_page=100']))
                    discussion='\n\n'.join(f"{c['user']['login']} ({c.get('author_association','')}):\n{c.get('body') or ''}"
                        for page in pages for c in page)
                except Exception as error:
                    raise rt.JudgeDeferred('judge discussion lookup unavailable; retain pending work') from error
            with rt.judging(upstream):
                finding=intent.issue_intent(title+'\n\n'+body,author=author,discussion=discussion)
            authored_claim=finding['claim']
            if not authored_claim and finding['kind'] in ('QUESTION','DECISION'):
                # Keep the candidate in pending vetting; a text classification
                # cannot permanently discard a real bug or maintainer feedback.
                raise rt.JudgeDeferred('judge triage pending: '+finding['kind']+'; '+finding['evidence'][:240])
        else:
            with rt.judging(upstream):
                authored_claim, _ = intent.is_claim(body, author=author, default=True)
        if authored_claim:
            return False, f'issue author {author} offers to implement', {}

    who = claimants(upstream, num)
    # Our own claim is the pipeline's own comment, not a rival. Counting it as
    # one made claiming an act of self-exclusion: claim.sh commented, the next
    # scan rejected the issue as "claimed by chelsealong", and it left the queue
    # for good. langgraph accumulated eight such claims and zero PRs; adk had
    # two. Gated repos still wait for the assignment — watch.promote_claims
    # tracks that separately — but the issue stays visible either way.
    others = [w for w in who if w.lower() != "chelsealong"]
    if len(others) >= 2:
        return False, f"swarmed ({len(others)} claimants)", {}
    if others:
        return False, f"claimed by {others[0]}", {}

    if coordination_needed:
        return True, 'pending bounded ADK coordination', {'coordination_required': True}

    return True, "clear", {"labels": sorted(labels),
                           "comments": issue.get("comments", 0),
                           "self_claimed": len(who) > len(others)}


def age_hours(iso: str) -> float:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - t).total_seconds() / 3600


def vet_candidate(cfg, upstream, issue):
    # Admission-only: an ordinary task that used the last start must remain
    # eligible for final publication even when it lacks a replacement label.
    if rt.local() and rt.config().get('candidate_capacity_precheck'):
        import candidate_budget
        key=rt.repo_key(cfg.get('implements_in') or upstream)
        if candidate_budget.requires_replacement(key) and not candidate_budget.invited(cfg,issue):
            return False,'replacement requires upstream invitation or source reproduction',{}
    import screening
    from functools import partial
    return screening.candidate(partial(vet, allow_coordination=True), cfg, upstream, issue)


def scan_repo(key: str, limit: int, max_vet: int) -> dict:
    cfg = REPOS[key]
    upstream = cfg["upstream"]
    if repo_limits.disabled(key):
        return {"repo": key, "upstream": upstream, "implements_in": cfg.get("implements_in", upstream),
                "needs_assignment": False, "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "partial": True, "errors": [cfg.get("paused", repo_limits.DISABLED_REASON)],
                "candidates": [], "rejected": []}
    seen: dict[int, dict] = {}
    errors: list[str] = []
    for qual in cfg["searches"]:
        try:
            for it in search_issues(upstream, qual, limit,
                                    ignore_assignees=cfg.get("ignore_assignees", False)):
                seen.setdefault(it["number"], it)
        except Exception as e:  # noqa: BLE001
            msg = f"search failed [{qual}]: {e}"
            errors.append(msg)
            print(f"  ! {msg}", file=sys.stderr)

    ok, rejected = [], []
    # vet freshest-first and stop early: unclaimed issues are almost always recent,
    # and each vet costs up to three API calls.
    # Per-repo vetting depth. The default takes only the freshest few, which
    # suits a fast tracker where unclaimed issues are recent. It starves a
    # high-backlog, low-velocity one: langfuse carries ~198 open bugs, and of
    # the 15 freshest, 7 already had a PR — so the queue came back empty while
    # most of the backlog was never looked at.
    depth = cfg.get("max_vet", max_vet)
    fresh = sorted(seen.items(), key=lambda kv: kv[1]["created_at"], reverse=True)
    ordered = sorted(fresh, key=lambda kv:candidate_priority(cfg,kv[1]))[:depth]
    for num, it in ordered:
        try:
            passed, why, extra = vet_candidate(cfg, upstream, it)
        except RateLimited as e:
            errors.append(f"vet aborted at #{num}: {e}")
            print(f"  ! vet aborted at #{num} (rate limited)", file=sys.stderr)
            break
        except rt.JudgeDeferred as e:
            import watch
            watch.retain_for_vetting(key,{'number':num,'createdAt':it['created_at']})
            errors.append(f'vet pending at #{num}: {str(e)[:160]}')
            continue
        rec = {
            "number": num,
            "title": it.get("title", "")[:160],
            "url": it.get("html_url"),
            "created_at": it.get("created_at"),
            "age_hours": round(age_hours(it["created_at"]), 1),
            "reason": why,
            **extra,
        }
        (ok if passed else rejected).append(rec)

    # freshest first: unclaimed issues get taken within hours
    ok.sort(key=lambda r: (candidate_priority(cfg,{'labels':[{'name':l} for l in r.get('labels',[])]}),r['age_hours']))
    return {
        "repo": key,
        "upstream": upstream,
        "implements_in": cfg.get("implements_in", upstream),
        "needs_assignment": cfg.get("needs_assignment", False),
        "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "partial": bool(errors),
        "errors": errors,
        "candidates": ok,
        "rejected": rejected,
    }


def load_state(key: str) -> set[int]:
    p = STATE / f"{key}.json"
    if not p.exists():
        return set()
    return set(json.loads(p.read_text()).get("claimed", []))


def save_claim(key: str, number: int) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    p = STATE / f"{key}.json"
    d = json.loads(p.read_text()) if p.exists() else {"claimed": []}
    if number not in d["claimed"]:
        d["claimed"].append(number)
    p.write_text(json.dumps(d, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", action="append", help="repo key (default: all)")
    ap.add_argument("--limit", type=int, default=25, help="issues per search")
    ap.add_argument("--max-vet", type=int, default=8,
                    help="max issues to vet per repo (each costs up to 3 API calls)")
    ap.add_argument("--pop", metavar="KEY", help="print best unclaimed candidate for KEY")
    ap.add_argument("--claim", action="store_true", help="with --pop, mark it claimed")
    ap.add_argument("--unclaim", nargs=2, metavar=("KEY", "NUMBER"),
                    help="release a claim so the issue can be retried "
                         "(use when a run failed without doing any work)")
    a = ap.parse_args()

    if a.unclaim:
        key, num = a.unclaim[0], int(a.unclaim[1])
        p = STATE / f"{key}.json"
        if not p.exists():
            print(json.dumps({"error": f"no state for {key}"}))
            return 1
        d = json.loads(p.read_text())
        before = list(d.get("claimed", []))
        d["claimed"] = [n for n in before if n != num]
        p.write_text(json.dumps(d, indent=2) + "\n")
        print(json.dumps({"unclaimed": num, "remaining": d["claimed"]}))
        return 0

    if a.pop:
        f = QUEUE / f"{a.pop}.json"
        if not f.exists():
            print(json.dumps({"error": f"no queue for {a.pop}; run a scan first"}))
            return 1
        q = json.loads(f.read_text())
        done = load_state(a.pop)
        for c in q["candidates"]:
            if c["number"] not in done:
                if a.claim:
                    save_claim(a.pop, c["number"])
                print(json.dumps({**c, "upstream": q["upstream"],
                                  "implements_in": q["implements_in"],
                                  "needs_assignment": q["needs_assignment"],
                                  "scanned_at": q["scanned_at"]}, indent=2))
                return 0
        print(json.dumps({"error": "no unclaimed candidates", "scanned_at": q["scanned_at"]}))
        return 1

    QUEUE.mkdir(parents=True, exist_ok=True)
    keys = a.repo or list(REPOS)
    total, degraded = 0, []
    for k in keys:
        if k not in REPOS:
            print(f"unknown repo key: {k}", file=sys.stderr)
            continue
        print(f"scanning {k} ({REPOS[k]['upstream']}) ...", file=sys.stderr)
        res = scan_repo(k, a.limit, a.max_vet)
        n = len(res["candidates"])
        out = QUEUE / f"{k}.json"

        # A rate-limited scan yields zero candidates, which is indistinguishable from
        # "no work available" once written. Never let that clobber a good queue.
        if res["partial"] and n == 0 and out.exists():
            prev = json.loads(out.read_text())
            if prev.get("candidates"):
                degraded.append(k)
                prev["stale_since"] = prev.get("stale_since") or prev.get("scanned_at")
                prev["last_failed_scan"] = res["scanned_at"]
                prev["errors"] = res["errors"]
                out.write_text(json.dumps(prev, indent=2) + "\n")
                print(f"  ! scan degraded — kept previous queue "
                      f"({len(prev['candidates'])} candidate(s) from {prev['scanned_at']})",
                      file=sys.stderr)
                continue

        out.write_text(json.dumps(res, indent=2) + "\n")
        total += n
        flag = " [PARTIAL]" if res["partial"] else ""
        top = res["candidates"][0]["title"][:70] if n else "-"
        print(f"  {n:>2} candidate(s), {len(res['rejected'])} rejected{flag} | top: {top}",
              file=sys.stderr)

    print(f"\n{total} candidate(s) queued in {QUEUE}", file=sys.stderr)
    if degraded:
        print(f"WARNING: degraded scans kept stale queues for: {', '.join(degraded)}",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
