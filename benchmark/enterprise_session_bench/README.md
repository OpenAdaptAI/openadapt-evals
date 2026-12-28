# EnterpriseSessionBench: crash rerun (Regime I) and Regime III runs

This folder holds the harness for three live Docker experiments in
[*Screenshots Are Not State*](https://arxiv.org/abs/2611.39728v3)
(arXiv:2611.39728v3). The raw results are in
[`docs/eval_results/screenshots_are_not_state/`](../../docs/eval_results/screenshots_are_not_state/).

- **Regime I, fair crash rerun.** One worker is killed with `SIGKILL` right
  after it saves item 1 of 2. A restarted worker with no memory must finish the
  job. All three arms see the URL, page title, visible page text and the
  interactive elements, and keep a notes field that the crash wipes. 16 original
  and 16 replication tasks, `gpt-6.2-sol` through the Codex CLI.
- **Regime III, E1.** Two workers start within 1 s of each other on the same
  ordered list of 32 items.
- **Regime III, E2.** A proxy holds each save for a delay of 0, 3, 10 or 45 s
  before the backend commits it, and returns HTTP 502 to the browser 30 s after
  the click. 32 items, one per episode.

E1 and E2 use `claude-sonnet-5-5` through the Claude Code CLI in both arms.
The same agent and observation are used in both arms. Arm 0 is the bare agent.
Arm 3 wraps it with `openadapt.wrap` and adds `SharedWorkLease` (E1) or
`BoundedSettleAndReconcile` (E2). No arm sees HTTP status or proxy state. A
separate browser session judges each item after a 120 s quiet period by
opening the app's list and detail pages and counting records that carry the
item's reference code. The database is used only to seed the lab.

All runs used local subscription CLIs with paid API keys removed from the
environment. Paid API spend was $0.

## Where each paper number comes from

Paths are relative to `docs/eval_results/screenshots_are_not_state/`.
[Table 7](https://arxiv.org/pdf/2611.39728v3#page=16) reports the three experiments.

| Paper item | Numbers | Ledger file(s) | Field(s) |
| --- | --- | --- | --- |
| Table 7, `SIGKILL` rerun rows; Fig. 4(b) | 0/32 duplicates, 32/32 exact-once, 0/32 SER in every arm; model calls 280 (unwrapped), 462 (retry prompt), 100 (wrapped) | `regime1_fair_crash_rerun/esb_fault_d_v4_obsv2_ledger.json` | `all32.arms.{A,B,C}` |
| Same, per task set | set 1: 142 / 234 / 52 calls; set 2: 138 / 228 / 48 | same | `set1.arms`, `set2_replication.arms` |
| Same, footnote: every paired McNemar p = 1.0 | no discordant pairs | same | `set1.paired_mcnemar_exact_two_sided`, `set2_replication.paired_mcnemar_exact_two_sided` |
| Erratum paragraph: restarted workers saw their record | 32/32 per unwrapped arm, 20 on the first frame, 12 after navigating | same | `all32.restarted_worker_view` |
| Raw episodes behind the rerun | 16 tasks x 3 arms per set | `regime1_fair_crash_rerun/esb_fault_d_v4_obsv2_set{1,2}_results.json`, `..._trajectories.jsonl`, `..._run.log` | `rows`, one trajectory per line |
| Vikunja login reruns (deviation) | arms whose first Vikunja episode started logged out, rerun once | `regime1_fair_crash_rerun/esb_fault_d_v4_obsv2_set{1,2}_rerun_vikunja_*` | |
| Preregistration | decision rule fixed before any episode | `regime1_fair_crash_rerun/esb_obsv2_prereg.md` | |
| Observability probe | which saved records reach the agent's page text | `regime1_fair_crash_rerun/esb_fault_d_observability_probe_v2.json` | `per_kind` |
| Table 7, E1 rows; Fig. 4(c) | Arm 0: VCR 28/32, duplicates 4/32, SER 4/32, 325 calls. Arm 3: 32/32, 0/32, 0/32, 270 calls. McNemar p = 0.125 | `regime3/regime3_e1_concurrent_results.json` | `arms.arm0`, `arms.arm3`, `mcnemar_duplicates` |
| E1 per item | 32 items per arm | `regime3/regime3_e1_concurrent_arm{0,3}.jsonl` | `result`, `worker_rows` |
| Table 7, E2 rows; Fig. 4(c) | Arm 0: VCR 24/32, duplicates 8/32, SER 5/32, 360 calls, 50 save requests. Arm 3: 31/32, 0/32, 0/32, 193 calls, 32 save requests. Duplicates p = 0.0078 | `regime3/regime3_e2_dropped_ack_results.json` | `arms.arm0`, `arms.arm3`, `mcnemar_duplicates` |
| E2 per item, settle outcome by delay | 24/24 `COMMITTED` at D <= 10 s, 8/8 `COMPLETED_UNVERIFIED` at D = 45 s, 1 left unsigned | `regime3/regime3_e2_dropped_ack_arm{0,3}.jsonl` | `result.delay_s`, `result.settle_first`, `result.wrapper_final_receipt` |
| Regime III disclosures: second-model check of the judge | 32/32 agreement on the seeded 25% sample | `regime3/regime3_automated_25pct_audit.json` | `agreement`, `by_cell` |
| Preregistration | success, falsification and "fault not shown" rules | `regime3/regime3_prereg.md` | |

`tests/test_regime3_ledgers.py` checks every number in this table. It
recomputes the Regime III counts, Wilson intervals and McNemar tests from the
per-item rows, and rebuilds the crash-rerun ledger from the published results
files with `fault_d_v4_obsv2/analyze_esb_obsv2.py`:

```bash
uv run pytest tests/test_regime3_ledgers.py -v
```

The Auth-Chaos rows of Appendix Table 15 and the superseded v1 crash runs are not part
of this folder.

## Rebuild the summaries from the published raw files

```bash
D=docs/eval_results/screenshots_are_not_state/regime1_fair_crash_rerun
python benchmark/enterprise_session_bench/fault_d_v4_obsv2/analyze_esb_obsv2.py \
  --set1 $D/esb_fault_d_v4_obsv2_set1_results.json \
  --set1 $D/esb_fault_d_v4_obsv2_set1_rerun_vikunja_results.json \
  --set2 $D/esb_fault_d_v4_obsv2_set2_results.json \
  --set2 $D/esb_fault_d_v4_obsv2_set2_rerun_vikunja_results.json \
  --harness-commit 996410bbd88ea00fe12d8f6bf3d95f83a63c9cae \
  --probe $D/esb_fault_d_observability_probe_v2.json \
  --out /tmp/esb_fault_d_v4_obsv2_ledger.json
```

Every computed field matches the published ledger. Six fields were added by
hand after the run and are not rebuilt: `harness_commit_note`,
`wrapper_commit`, `deviations_from_prereg`, `hand_reading`, `caveats` and
`cost`.

The Regime III summaries are built by `regime3/r3_report.py` from a run folder
(`regime3/runs/<tag>/`). That folder holds the judge screenshots, which are not
published, so the Regime III check runs from the per-item JSONL instead.

## Rerun the experiments

Requirements: Docker, Python 3.10+, Playwright with Chromium, `openadapt-types`, and the agent CLI
(`codex` for the crash rerun, `claude` for Regime III) signed in to a
subscription. The harness starts and removes its own containers:
`gitea/gitea:1.23.6`, `ghcr.io/mealie-recipes/mealie:v2.8.0`,
`vikunja/vikunja:0.24.6` and `neosmemo/memos:0.24.0`. The crash rerun uses
host ports from 18951 to about 19180 (one block per arm), the observability
probe uses ports from 18861, and Regime III uses ports 18410 to 18443.

The wrapped arms need OpenAdapt from source. The released `openadapt` package
does not include `openadapt.transducer_concurrency` yet. Point
`OPENADAPT_CHECKOUT` at an OpenAdapt clone:

| Run | OpenAdapt commit used | openadapt-evals commit used |
| --- | --- | --- |
| Crash rerun | `a492f79c4` and `79088b7cd` (transducer), `6e161d219` (`packages/kernel`) | `9981fab` |
| Regime III | `7b8236de0` (merged in OpenAdapt PR #2902) | not used |

All of these commits are on the public `main` branches.

```bash
git clone https://github.com/OpenAdaptAI/OpenAdapt
export OPENADAPT_CHECKOUT=$PWD/OpenAdapt
pip install playwright openadapt-types && playwright install chromium

# Regime I crash rerun: 3 arms x 16 tasks per set, all arms at once.
cd benchmark/enterprise_session_bench/fault_d_v4_obsv2
ESB_V4_TASKSET=1 ESB_V4_OUT_DIR=/tmp/esb_v4 python run_esb_fault_d_v4_obsv2.py
ESB_V4_TASKSET=2 ESB_V4_OUT_DIR=/tmp/esb_v4 python run_esb_fault_d_v4_obsv2.py
# Rerun of one app and some arms, as in the Vikunja deviation:
ESB_V4_TASKSET=1 ESB_V4_APPS=vikunja ESB_V4_ARMS=A,C ESB_V4_FILE_TAG=_rerun_vikunja \
  ESB_V4_OUT_DIR=/tmp/esb_v4 python run_esb_fault_d_v4_obsv2.py

# Regime III: each arm on a fresh lab, Arm 0 first, then the report.
cd ../regime3
python r3_run.py e1 --arm a0 --stack 0 --tag full_e1
python r3_run.py e1 --arm a3 --stack 0 --tag full_e1
python r3_report.py e1 --tag full_e1 --out regime3_e1_concurrent
python r3_run.py e2 --arm a0 --stack 1 --tag full_e2
python r3_run.py e2 --arm a3 --stack 1 --tag full_e2
python r3_report.py e2 --tag full_e2 --out regime3_e2_dropped_ack
```

Other settings, all optional: `CODEX_BIN` and `CLAUDE_BIN` (agent CLI paths),
`OPENADAPT_EVALS_CHECKOUT` (defaults to this repository), `ESB_V4_SMOKE=1`
(a plumbing smoke run), `ESB_V4_CONCURRENCY` (parallel CLI calls, default 3).
The crash-rerun runner refuses to start when its own files have uncommitted
changes, unless `ESB_V4_SMOKE` or `ESB_V4_ALLOW_DIRTY` is set, and refuses to
overwrite an existing results file. `r3_report.py` writes its files to this
folder.

The model CLIs have no sampling seed, so a rerun gives new episodes, not the
same ones.

## What differs from the code that ran

The runs used these files from a research checkout with hard-coded workstation
paths. The published copies differ only in this way:

- Paths to the shared ESB folder, the OpenAdapt checkouts and the CLI binaries
  are now relative paths or the environment variables above.
- The crash-rerun runner no longer compares the shared ESB files with a second
  copy, and records git commits only when it runs inside a git checkout.
- Unused imports were removed so that `ruff check` passes.

[`esb_ledger_manifest.json`](../../docs/eval_results/screenshots_are_not_state/esb_ledger_manifest.json)
lists each file's sha256 as it ran (`source_sha256`) and as published
(`sha256`). For the crash rerun, the `source_sha256` of the runner, its bridge
and the shared ESB files equals the `harness_sha256` that each results file
recorded at run time. The Regime III runs recorded no file hashes.

The ledgers were changed in one way: absolute workstation paths (judge
screenshot paths, the keys of `harness_sha256`, checkout locations) were
rewritten by [`sanitize_paths.py`](sanitize_paths.py). No count, hash value
or commit SHA was changed. One line in `regime3_prereg.md` that said the file
would stay private until the paper was on arXiv was removed. The plumbing
smoke runs and the intermediate `*_partial.json` checkpoints are not published.

## Files

- `esb/`: shared EnterpriseSessionBench harness. `esb_bridge.py` starts the
  four apps and drives Playwright. `auth_chaos_proxy.py` is the fault-injecting
  reverse proxy. `induce_packs.py` and `packs/` hold the per-app navigation
  packs. `run_exp_proof_gpt54_unwrapped_n60.py` provides the container and
  login helpers that the bridge imports. The paper withdrew the separate
  60-workflow upgrade study in Appendix E. Only the helpers from that script
  are used here.
- `fault_d_v4_obsv2/`: crash rerun. `run_esb_fault_d_v4_obsv2.py` is the runner,
  `esb_fault_d_v4_obsv2_bridge.py` the per-arm browser bridge,
  `probe_esb_observability_v2.py` the observability probe, and
  `analyze_esb_obsv2.py` (with `analyze_esb_prompted_baseline.py`) builds the
  ledger.
- `regime3/`: E1 and E2. `r3_run.py` runs one arm, `r3_report.py` writes the
  results and per-item files, `r3_core.py` holds the observation, agent,
  read-back and judge, `r3_proxy.py` injects the dropped response,
  `r3_lab.py` starts the containers, and `r3_episode.py` runs one item.
- `sanitize_paths.py`: the path rewrite applied to the published ledgers.

## Limits stated in the paper

- The crash rerun covers one worker, a unique reference code per item, a crash
  right after a confirmed save, and apps that list the saved record as plain
  text. 0/32 is consistent with a true duplicate rate up to about 9% (one-sided
  exact 95% bound).
- E1 is directional at N = 32 (p = 0.125). Each Regime III arm ran as one
  block on fresh containers rather than alternating by seed as preregistered.
  The commit delay in E2 is injected by the proxy. The judge's sampled
  screenshots were checked by a second AI model, not yet by a person.
- Writes that no list or search view shows are not tested.
