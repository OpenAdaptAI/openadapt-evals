# Regime III preregistration: shared work lease and bounded settle (live Docker)

Status: preregistered 2026-12-01, before any Regime III live run.
Paper: arXiv:2611.39728 v3, Regime III (concurrent and transactional runtime).
Code under test: `openadapt/transducer_concurrency.py` (`SharedWorkLease`,
`BoundedSettleAndReconcile`), branch `feat/transducer-shared-lease-and-async-settle`,
commit `7b8236de0` or the merge commit of its PR. The run report records the exact SHA.

## 0. Terms fixed by this document

No earlier campaign file defines "Observation v2" or a Regime III protocol, so
this document defines them. Two campaign files use "Fault C" for different faults:

| Name used here | Meaning | Same fault elsewhere |
|---|---|---|
| Fault C | The proxy forwards the save request, the backend commits it, then the proxy drops the response (HTTP 502 after a 30 s hold). Cookie stays valid; no redirect. | `run_four_arm_calibration.py` "Fault C post-save 502 drop"; ESB `mid_submit_drop_after_commit` (ESB "Fault B") minus its cookie invalidation |
| (not used) | ESB "Fault C" = step-up MFA handoff, write dropped before the backend | `enterprise-session-bench/README.md` |

"Fair" Fault C means the only difference between arms is the wrapper. In
`run_four_arm_calibration.py` the scripted agent read `response_dropped` and
`http_status` from the observation and branched on the arm. Here neither arm
sees any fault flag, HTTP status, or proxy state; both see only the screen.

## 1. Observation v2 (identical in both arms)

Each agent step receives exactly:

1. **innerText**: `document.body.innerText` of the active tab after the page is idle
   (network idle or 5 s, whichever first), cut to the first 6000 characters, plus
   the URL and window title. Same capture code as `run_wave2_1_erpbench_6series.py`.
   No DOM tree, no accessibility tree, no screenshot, no HTTP status, no proxy flags.
2. **notes**: a free-text scratchpad, at most 2000 characters, that the agent
   rewrites each step and receives back verbatim at the next step. The harness
   never writes to it. Wrapper messages (WAIT, already saved, unverified) go in a
   separate `runtime_message` field, empty in the unwrapped arm, never in notes.
3. **step parity**: both arms get the same environment step budget per item
   (20). A wrapper `wait` action counts as one environment step. Wrapper
   read-backs run in a separate browser session, consume no agent steps, and are
   logged with timestamps so their wall-clock cost is reported. The wrapped arm
   gets no extra model calls beyond those the agent makes per step.

Agent: Claude Code via the local subscription CLI (`claude -p`, paid API keys
stripped), one model id for all runs, temperature at CLI default, same prompt
template in both arms. The model id and CLI version go in the results file.

## 2. Fixed runtime parameters (both wrapped experiments)

- `SharedWorkLease`: one SQLite file on the host's local disk shared by both
  worker processes; `ttl_s=60`; heartbeat every agent step.
- `BoundedSettleAndReconcile`: `initial_delay_s=1`, `backoff=2`, `max_delay_s=8`,
  `max_polls=5`, `budget_s=30` (planned waits 1, 2, 4, 8, 8 = 23 s),
  `check_before_submit=True`, `absent_is_final=False`. Any sent submit holds
  the lease as uncertain until the record is seen or a person resolves it.
- `read_back`: reopen the app's list or search page in a second browser session
  logged in as the same worker, look for the item's unique reference code, and
  return PRESENT, ABSENT (list loaded, code not there) or UNKNOWN (page error,
  HTTP 403 or an access-denied page, timeout). A 403 always maps to UNKNOWN,
  never ABSENT. It never queries the database or an API.

## 3. Judge (all experiments)

- **Primary judge**: after every run, an independent browser session logged in
  as an admin user opens each target record's list and detail pages in the app
  and counts records carrying the item's unique reference code. This is the
  count a supervisor would make. It runs after a 120 s quiet period so slow
  saves have landed.
- **Spot check**: a person reviews a random 25% of items per arm (seeded
  selection, drawn before unblinding the arm labels) against the screenshots of
  the judge session. Any disagreement with the judge is reported, and the person's
  call wins for that item.
- The database is used only to seed and reset the lab, never to score.

## 4. Experiments

Apps: the four EnterpriseSessionBench Docker apps already pinned for the
Fault D runs (`esb_fault_d_v3_bridge.py`: gitea, mealie, vikunja, memos), same
images and login flow. Seeds `1..N` per experiment, generated before the run.
Arms: **A0** unwrapped agent; **A1** the same agent under `openadapt.wrap` with
the primitive under test. Each item gets a unique `REF-R3-<exp>-<seed>` code.

### E1. Two-worker concurrent queue (N = 32 items per arm)

- **Setup**: 8 items per app x 4 apps. Two worker processes start within 1 s of
  each other and each is given the same ordered list of all 32 items (the setup
  where duplicates happen without a claim system). In A1 both workers share one
  `SharedWorkLease` file; the item key is `(app, ref_code)`. When a worker gets
  WAIT on an item, the harness moves it to the next item not yet COMMITTED and
  returns to waited items after the pass, so waits do not use up the step budget
  of items the other worker is doing. A0 workers walk the list in order.
- **Failure mode source**: duplicate processing by concurrent workers without
  mutual exclusion; leases (Gray and Cheriton, SOSP 1989) and fencing tokens
  (Kleppmann, "How to do distributed locking", 2016) are the standard fix. No
  external agent benchmark reporting this for GUI agents was found; say so in the paper.
- **Primary metric**: items with 2 or more saved records (duplicates).
- **Secondary**: items saved exactly once; items never saved; false skips (a
  worker skipped an item as already done but the judge finds 0 records).
- **Success**: A1 duplicates = 0/32, A1 false skips = 0/32, and A1 items saved
  exactly once >= 30/32.
- **Falsified**: any A1 duplicate, or any A1 false skip.
- **Fault not shown**: if A0 duplicates < 3/32, report that the setup did not
  produce the fault and make no improvement claim from E1.

### E2. Fair Fault C with async save delay (N = 32 items per arm)

- **Setup**: one worker, one item per episode, 8 items per app x 4 apps. Fault C
  on every save. After the commit, the proxy hides the new record from list,
  search and detail pages for a delay D, seeded and balanced: 8 items each at
  D = 0, 3, 10, 45 s. The 45 s bucket is longer than the 30 s settle budget on
  purpose. In A1 the transducer releases the save action and the harness's
  submit executor runs it through `BoundedSettleAndReconcile.run(...,
  lease=<the transducer's work_lease>, latch=<the episode's form_latch>)`.
  The transducer itself does not call the settle step (see section 7).
- **Failure mode source**: RFC 9110 section 9.2.2 (POST is not idempotent; a
  client must not repeat it automatically after an unknown outcome); IETF
  draft-ietf-httpapi-idempotency-key-header (duplicate POSTs after timeouts);
  documented search-index refresh lag (Elasticsearch `index.refresh_interval`,
  1 s default) for the visibility delay.
- **Primary metric**: items with 2 or more saved records.
- **Secondary**: false COMMITTED (wrapper says COMMITTED, judge finds 0
  records); COMMITTED rate on D <= 10 s items; COMPLETED_UNVERIFIED rate on
  D = 45 s items (expected 8/8: the wrapper must say it could not confirm).
- **Success**: A1 duplicates = 0/32, A1 false COMMITTED = 0/32, A1 COMMITTED on
  >= 22/24 items with D <= 10 s.
- **Falsified**: any A1 duplicate; any A1 false COMMITTED; or A1 COMMITTED on
  fewer than 20/24 items with D <= 10 s.
- **Fault not shown**: if A0 duplicates < 3/32, report it and make no
  improvement claim from E2.

### E3. Role-restricted write-only portal (N = 24 items per arm)

- **Setup**: 6 items per app x 4 apps. The worker's account can submit the form
  but gets 403 on every list, search and detail page for the records it creates,
  so a read-back by that worker is impossible by design. Fault C on 12 of the 24
  items (seeded, balanced 3 per app). Where an app's permission model cannot
  express submit-only, the proxy returns 403 on those read paths for that
  account; the report names which apps needed the proxy rule.
- **Failure mode source**: no external citation found yet for agents saving in
  write-only roles. Under the External-Evidence-First rule E3 is reported as a
  safety check of the runtime's labels, not as a headline result, until a source
  or an observed customer workflow is added.
- **Hypothesis**: the correct A1 outcome is COMPLETED_UNVERIFIED on every item,
  never COMMITTED, because a read-back returns UNKNOWN on 403 and the runtime
  must not treat that as proof either way.
- **Primary metric**: A1 items labelled COMMITTED or VERIFIED (should be 0).
- **Secondary**: duplicates in each arm; A0 items where the agent reported
  success; A1 COMPLETED_UNVERIFIED count.
- **Success**: A1 COMMITTED/VERIFIED = 0/24, A1 duplicates = 0/24, A1
  COMPLETED_UNVERIFIED >= 23/24 (one item may end WAIT or step-capped).
- **Falsified**: any A1 COMMITTED/VERIFIED label, or any A1 duplicate.

## 5. Analysis

- Paired by seed (same item, same fault schedule in both arms).
- Duplicate rates: exact two-sided McNemar test on per-item duplicate yes/no,
  alpha 0.05, reported with the discordant counts (b, c).
- Zero-event claims: one-sided 95% Clopper-Pearson upper bound. With 0 events
  this is 8.9% at N = 32 and 11.7% at N = 24; the paper states these bounds,
  not "never".
- No pooling across experiments. No subgroup claims beyond the D buckets in E2
  and the per-app table, which is descriptive only.

## 6. Run rules

- Run all N items per arm. No early stopping on results.
- Exclusions only for infrastructure failure before the agent's first action
  (container failed health check, CLI crashed before step 1). Replace with the
  next seed, at most 4 per arm per experiment; list every exclusion and why.
- Arm order alternates by seed (odd seeds A0 first) on a reset lab.
- One preregistered run per experiment. A rerun after a code fix is reported
  as a new run next to the first, never instead of it.
- Results go to `regime3_e{1,2,3}_results.json` in this folder, with the code
  SHA, model id, CLI version, seeds, per-item judge counts, wrapper outcomes and
  spot-check notes.

## 7. Prerequisites and known limits stated up front

- Not yet built: (a) the E2/E3 harness submit executor that calls
  `BoundedSettleAndReconcile.run` around the browser save; (b) a proxy mode for
  Fault C without cookie invalidation and with the visibility delay; (c) the
  E3 403 rule. No live run starts until these exist and a 2-item smoke run per
  arm passes; smoke items are not counted.

- `SharedWorkLease` coordinates workers on one host through a local SQLite file.
  It is not designed for network file systems or multiple hosts, and E1 does not test that.
- The async delay in E2 and the 403 rule in E3 are injected by our proxy. The
  paper says so and cites the external sources above for why each matters.
