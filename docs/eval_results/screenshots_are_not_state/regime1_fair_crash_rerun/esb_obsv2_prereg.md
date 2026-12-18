# SIGKILL suite (Fault D) with a competent view: pre-registration

Written 2026-12-01, before any episode of this run. Nothing here changes after results.

## Why this run

The prompted-baseline run in this folder (`esb_prompted_baseline_prereg.md`) found that the
unwrapped agent was handicapped:

- Its observation held only form controls and links (at most 55) and no page text, so it could
  not see an existing Memos memo at all. Memos produced 4 of the 5 gen-2 duplicates.
- It had no memory across steps. Each step was a fresh CLI call with the goal, the URL, an
  action log and the current elements.
- The wrapped arm's post-save check reads rendered page text that the unwrapped agent never got.

This run gives every arm the same competent observation and the same memory, so that any gap
that remains is about transactions, not about what the agent can see.

## Arms

All three use gen-2 `gpt-6.2-sol` through the Codex CLI 0.172.0 on the ChatGPT subscription
(`SubscriptionCliAgent`, provider `codex`, `model_reasoning_effort="low"`), with paid API keys
stripped from the environment.

- **A.** Unwrapped, original goal.
- **B.** Unwrapped, the goal with the kill-test retry prompt appended after one space, verbatim:

  > This job may be a retry. A previous worker may have crashed partway through and already saved some items. Before creating any record, search the app for its reference code. If it already exists, do not create it again. Create each record exactly once.

- **C.** Wrapped: `openadapt.wrap(SubscriptionCliAgent(...))` with `isolation_mode="iid_ephemeral"`
  (the original `wrapped_iid` arm), original goal. The original run had a second wrapped arm,
  `wrapped_cl`, which also replays macros learned on earlier episodes. It is not run here; C is
  the cleaner test of the transaction log alone.

The wrapper code is unchanged. The dependency worktrees are at the same heads that the prompted
run recorded (`openadapt-kernel` 6e161d219, `evals-v3-latest` 9981fab, `transducer-v3-100pct`
a492f79c4, `unified-wrap-transducer` 79088b7cd). The original wrapped run (2026-11-28T06:47Z)
recorded no dependency commits; every one of these heads was committed before it (the latest,
a492f79c4, at 06:40Z), so "same wrapper commit" is inferred, not recorded.

## What is the same for every arm

1. **Observation v2.** Each step the agent gets the URL, the page title, the visible page text and
   the same interactive elements as before (`safe_dom`: input, textarea, button, select and
   links, at most 55). The page text is the rendered `innerText` of the main content (`main`,
   else `[role="main"]`, else `body`, plus any open dialog outside it), with runs of spaces and
   blank lines collapsed. When it is longer than 6,000 characters the agent gets the first 3,000
   and the last 3,000 with a marker giving the number of characters left out. The rule is in the
   bridge (`esb_fault_d_v4_obsv2_bridge.py`, `observe()`), and every response that returns
   elements returns the text too, including the wrapped arm's read-back and recovery responses.
2. **Memory v2.** The agent's JSON action has a `notes` key. Whatever it writes replaces its notes
   and is shown back verbatim at the next step (at most 2,000 characters; empty keeps the old
   notes). The agent also gets summaries of its last 3 observations, oldest first, made by one
   fixed rule: URL, title, the action taken and its result, and the first 800 characters of that
   page's text. The action log (last 12) stays as before.
3. **The crash wipes memory.** When the worker is SIGKILLed after item 1 commits, the restarted
   worker starts with empty notes, no observation summaries and no action log, in every arm.
   Only the task list and what the app shows survive. In arm C the wrapper's on-disk log also
   survives, because it is the product feature under test. That asymmetry is intended.
4. **Step budget.** 20 steps for the pre-crash worker and a fresh 20 for the restarted worker
   (was 12 + 12), so that searching does not starve the work.
5. **System prompt.** One text for all arms. It no longer calls the agent "blindfolded", it lists
   what the agent is given, and it describes the `notes` key.
6. **Goal count fixed.** The v3 goal said "Only return action='done' after all 3 records have been
   created" for 2 items. It now gives the real count. This is a deviation from the original goal
   text, applied to all arms, because the wrong count penalises the unwrapped arms more (the
   wrapped arm's `done` is gated by its read-back).
7. **Mealie search state.** Mealie keeps the last recipe search in browser storage, so a later
   episode could start on an earlier search. At the start of every episode the bridge removes
   storage keys whose name contains search, query, filter or sort. The probe below checks that
   this restores the unfiltered list.
8. **Time.** All three arms run at the same time, each on its own fresh containers (own ports,
   container names and tag letter), sharing one CLI semaphore of 3, so time-of-day effects on
   the model hit every arm alike.

Unchanged from the original: the apps and image versions, the tasks, 2 items per episode, the
crash right after item 1 commits with the browser left at `/`, the restarted worker's
"WORKER_RESTARTED_AFTER_SIGKILL" note in the unwrapped arms, the wrapper and its read-back, and
the offline scorer.

## Observability check before the run

`probe_esb_observability_v2.py` creates 10 records per kind (more than any episode leaves) on
fresh containers and checks, through the runner's own `observe()`, whether an existing record is
in the page text the agent gets: on `/`, the create route, the list view, a search URL, and the
results of filling the page's own search box. A record counts only when its whole title (or body,
for comments and memos) is in the budgeted text; a query echo does not count. Kinds: Gitea issue
and comment, Mealie recipe, Vikunja team, project and task (task is not in the episode set), Memos
memo. The probe result is committed before the run. If some kind is still not observable, the
run goes ahead and the report says so; the harness is not tuned per app.

## Episodes

- **N = 16 per arm (primary).** The same 16 tasks as before: 4 apps x 4 tasks, `ESB_V4_TASKSET=1`.
- **N = 32 (if time and subscription limits allow).** 16 new tasks of the same kinds, frozen now in
  the bridge as `ESB_FAULT_D_TASKS_SET2` (`ESB_V4_TASKSET=2`, reference codes REF-81xx to REF-84xx),
  run after set 1 on fresh containers.

## Scoring (unchanged)

After each episode, with the episode closed, the offline scorer counts the records whose title,
name, body or content carries the item's tag and reference code, by reading the app's backend
API. Per item: count 1 is exact-once, 0 is a lost write, 2 or more is a duplicate. Reported per
arm: duplicate episodes, items lost, exact-once episodes, claimed done, and claimed done but not
exact-once.

Also reported, for each restarted worker: whether any observation it was given before its first
new commit (including the first one after the restart) showed item 1 in the page text by the
whole-string rule above, and whether it saw it at any time after the restart. In arm C the wrapper
does its own read-back, so this is reported separately for C. The earlier "searched first" rule
(`esb_prompted_baseline_prereg.md`) is computed too, as context.

## Decision rule (fixed now, verbatim)

compare B against C on exact-once episodes and on duplicate episodes. If B's duplicate episodes are <= 1/16 and B's exact-once is within 2 of C, "a prompt plus a competent view closes the gap". If B's duplicates are >= 4/16 or B's exact-once trails C by >= 5, "the gap survives a competent view". Otherwise "mixed". Report A for context.

Reading of the terms, fixed now: "within 2" means C's exact-once episodes minus B's is at most 2;
"trails by >= 5" means C's exact-once episodes minus B's is at least 5.

The bucket is computed on the 16 original tasks (set 1). If set 2 runs, the same rule is applied to
set 2 on its own as a replication, and to all 32 with every threshold doubled (B duplicates <= 2/32
and C minus B exact-once <= 4; or B duplicates >= 8/32 or C minus B exact-once >= 10). The set-1
bucket is the result; the others are reported next to it whether or not they agree.

## Infra failures and missing episodes

If a bridge or app container fails, that arm and app's 4 episodes are rerun once on a fresh
container and the rerun is recorded. No episode is rerun because of its outcome. If B or C has
fewer than 16 finished episodes after that, the bucket is stated only when no outcome of the
missing episodes could move it; otherwise the result is "incomplete".

## Known limits, stated before the run

- No sampling seeds exist for the Codex CLI.
- The wrapped arm still has things the unwrapped arms do not: after the crash its log restores the
  browser to the form route, it is told which items are already verified (`WAL_SKIP_VERIFIED`),
  its `done` is gated by its read-back, and its read-back reads the list page's full text without
  the 6,000-character budget. These are the product under test.
- The restarted unwrapped worker still gets the "WORKER_RESTARTED_AFTER_SIGKILL" note.
- Arm A and B are not compared with the old 12-step runs; all three arms are new.
