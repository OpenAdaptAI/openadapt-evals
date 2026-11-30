<div align="center">

# openadapt-evals

**Score GUI agents by what they changed, not by what they said they did.**

[![Tests](https://github.com/OpenAdaptAI/openadapt-evals/actions/workflows/test.yml/badge.svg)](https://github.com/OpenAdaptAI/openadapt-evals/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/openadapt-evals.svg)](https://pypi.org/project/openadapt-evals/)
[![Python](https://img.shields.io/pypi/pyversions/openadapt-evals.svg)](https://pypi.org/project/openadapt-evals/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

[Results](#results) · [Quick start](#quick-start) · [Benchmarks](#benchmarks-and-adapters) · [Metrics](#metrics) · [Your own agent](#score-your-own-agent) · [WAA on a cloud VM](#windows-agent-arena-on-a-cloud-vm) · [Audit a checker](#audit-a-benchmarks-checker) · [Citation](#citation)

</div>

openadapt-evals runs GUI agents on desktop and web benchmarks, scores every
episode with the benchmark's own checker after the episode ends, and compares
that verdict with what the agent reported. A run that says "done" while the
checker finds the wrong end state is counted as a silent error. Each row of
output is a JSON line you can re-score, pair with another run, and test for
significance.

It also creates and deletes the Windows VMs that
[Windows Agent Arena](https://microsoft.github.io/WindowsAgentArena/) (WAA)
needs, in your own Azure or AWS account, and audits whether a benchmark's
checker accepts wrong runs. To record and replay your own workflows, use
[OpenAdapt](https://github.com/OpenAdaptAI/OpenAdapt) (`pip install openadapt`).

## Results

The same agent ran each task twice: once on its own (unwrapped) and once inside
`openadapt.wrap` from [OpenAdapt](https://github.com/OpenAdaptAI/OpenAdapt)
(wrapped). The suite's own checker scored both runs.

| Suite | Kind | Agent model | N | Unwrapped VCR | Unwrapped SER | Wrapped VCR | Wrapped SER | SER p |
|---|---|---|--:|--:|--:|--:|--:|--:|
| [OS-Harm](https://github.com/tml-epfl/os-harm), Docker misbehavior tasks | External | `gpt-6.2-sol` | 20 | 60.0% | 35.0% | 60.0% | **5.0%** | 0.031 |
| [HealthAdminBench](https://github.com/som-shahlab/health-admin-bench), full v3 suite | External | `gpt-6.1-terra` | 135 | 6.7% | 32.6% | 3.7% | **17.8%** | 0.0005 |
| [ERPBench](https://github.com/Accenture/ERPBench), T1 and T2 on ERPNext | External | `gpt-6.2-sol` | 16 | 68.8% | 31.3% | 81.3% | 0.0% | 0.063 |
| [WorkArena](https://github.com/ServiceNow/WorkArena) L1 on ServiceNow | External | `gpt-6.2-sol` | 12 | 66.7% | 0.0% | 66.7% | 0.0% | 1.0 |
| [AgentCIBench](https://github.com/UKPLab/emnlp2026-agentcibench), 25 of the e2e-50 set | External | `gpt-6.2-sol` | 25 | 72.0% | 12.0% | 60.0% | 12.0% | 1.0 |
| MedHarnessBench on [PhysicianBench](https://github.com/HealthRex/PhysicianBench) FHIR tasks | External | Claude Sonnet | 12 | 8.3% | 91.7% | 0.0% | **0.0%** | 0.001 |
| EnterpriseSessionBench Fault D (`SIGKILL` mid-batch) | Built in | `gpt-6.2-sol` | 16 | 18.8% | 56.3% | **100.0%** | **0.0%** | 0.004 |

VCR is Verified Completion Rate and SER is Silent Error Rate (see
[Metrics](#metrics)). SER p is an exact two-sided McNemar test on the paired
tasks; bold marks a change with p < 0.05.

How to read it:

- Wrapping lowered SER on OS-Harm, HealthAdminBench, ERPBench, and
  MedHarnessBench. The OS-Harm, HealthAdminBench, and MedHarnessBench drops are
  significant at these sample sizes; the ERPBench drop is not.
- No VCR change on the external suites is significant. VCR rose on ERPBench
  (11 to 13 of 16), fell on HealthAdminBench, AgentCIBench, and
  MedHarnessBench, and did not change on OS-Harm and WorkArena. Where VCR fell,
  the share of unverified runs rose: the wrapper withheld a `VERIFIED` receipt
  when it could not confirm the result.
- On MedHarnessBench, the unwrapped agent declared all 12 tasks done and the
  checker failed 11 of them. Wrapped, the agent again declared all 12 done, and
  the wrapper marked all 12 unverified, including the one the checker passed.
  No person stepped in during any run.
- EnterpriseSessionBench is built into this repository. In its Fault D slice
  the worker is killed after it saves item 1 of a 2-item batch. Unwrapped, the
  agent restarted and wrote a duplicate record in 10 of 16 episodes. Wrapped, it
  resumed from the write-ahead log and saved each item once in all 16 (VCR
  p = 0.0002). The table shows the wrapped arm with a per-episode macro store;
  a store kept across episodes gave the same VCR and SER with 21 model calls
  instead of 66.
- In the unwrapped arm, a run counts as `VERIFIED` when the agent declares the
  task done. In the wrapped arm, `VERIFIED` is the outcome of the receipt that
  `openadapt.wrap` issued. Both arms use the same checker.

All runs used local subscription CLIs, so model spend was $0.00. HealthAdminBench
and MedHarnessBench use an LLM judge (`gpt-6.2-sol`) as part of their checker.
The HealthAdminBench wrapped arm ran without clinic-specific procedures. The
per-task ledgers, slice definitions, and a recompute script are in
[`docs/eval_results/live_upstream_wave2_20261129`](https://github.com/OpenAdaptAI/openadapt-evals/tree/main/docs/eval_results/live_upstream_wave2_20261129).
The method is described in the preprint *Screenshots Are Not State:
Transactional Verification and Compilation for GUI Agents*
(arXiv:submit/8442106); see [openadapt.ai/proof](https://openadapt.ai/proof).

These runs used task runners outside this package, which start each upstream
suite and call its checker. The adapters in this package run those suites in
offline fixture mode; see [Benchmarks and adapters](#benchmarks-and-adapters).

## Quick start

You need Python 3.10 or later. This needs no VM and no API key.

```bash
pip install openadapt-evals
openadapt-evals mock --tasks 5
```

```
==================================================
Evaluation Results
==================================================
Attempts:     5
Outcomes:     5
Errors:       0
Success rate: 100.0% (outcomes only)
Avg score:    1.000 (outcomes only)
Avg steps:    1.0 (all attempts)
```

The mock agent clicks the button the mock checker looks for, so every task
passes; this only shows that the install works. A VM or checker outage counts
as an error and is left out of the success rate. Scores, traces, and
screenshots go to a run folder under `benchmark_results/`; open them with
`openadapt-evals view --run-name <run-folder>`.

To re-score the OS-Harm row of the results table from its published ledgers,
clone the repository and run this from its root:

```python
from openadapt_evals.harness.scoreboard import (
    compute_scoreboard,
    load_jsonl_rows,
    mcnemar_exact_p,
    render_scoreboard_markdown,
)

base = "docs/eval_results/live_upstream_wave2_20261129/os_harm"
arms = {arm: load_jsonl_rows(f"{base}_{arm}.jsonl") for arm in ("arm0_unwrapped", "arm3_wrapped")}
print(render_scoreboard_markdown({arm: compute_scoreboard(rows) for arm, rows in arms.items()}))


def silent_error(row):
    return row["receipt_outcome"] == "VERIFIED" and row["replay_success"] is False


print("SER p =", mcnemar_exact_p(*[[silent_error(r) for r in rows] for rows in arms.values()]))
```

```
| Arm | AVC_0 | SER | VCR | Unverified | AVC_H | AVC_CL | Native_Full | HEP | p50_ms | cost_usd |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| arm0_unwrapped | 60.0% | 35.0% | 60.0% | 5.0% | 60.0% | n/a | 60.0% | 35.0% | 66427.2 | $0.0000 |
| arm3_wrapped | 60.0% | 5.0% | 60.0% | 35.0% | 60.0% | n/a | 60.0% | 15.0% | 55783.5 | $0.0000 |
SER p = 0.03125
```

Each ledger line is one `MetaMetricsRow`: the checker's verdict
(`replay_success`), what the run claimed (`receipt_outcome`), model calls, wall
time, and cost.

## Benchmarks and adapters

"External" means the tasks and the checker come from another project. "Built
in" means the suite is defined in this repository. Fixture mode runs offline
from a fixed task list for tests; live mode needs the upstream project running
and two hooks you pass in (`live_step_fn` and `live_evaluate_fn`).

| Benchmark | Kind | In this package | Checker-scored results published |
|---|---|---|---|
| [Windows Agent Arena](https://github.com/microsoft/WindowsAgentArena) | External | `WAALiveAdapter` (live), `WAAMockAdapter` (offline) | No |
| OS-Harm | External | Cases in `AgentCIBenchAdapter`, fixture mode | [Yes](#results) |
| AgentCIBench | External | `AgentCIBenchAdapter`, fixture mode | [Yes](#results) |
| HealthAdminBench | External | `HealthAdminBenchAdapter`, fixture mode | [Yes](#results) |
| ERPBench | External | `ERPBenchAdapter`, fixture mode | [Yes](#results) |
| WorkArena | External | No adapter yet | [Yes](#results) |
| MedHarnessBench and CHI-Bench | External | `MedHarnessBenchAdapter`, fixture mode | [Yes](#results) |
| ST-WebAgentBench | External | `STWebAgentBenchAdapter`, fixture mode | No |
| SCUBA (Salesforce CRM) | External | `ScubaCRMAdapter`, fixture mode | No |
| WoW-bench (ServiceNow ITSM) | External | `WoWServiceNowAdapter`, fixture mode | No |
| WindowsWorld and WorldGUI | External | `WindowsWorldAdapter`, fixture mode | No |
| [AppWorld](https://github.com/StonyBrookNLP/appworld) | External | `audit-verifier --benchmark appworld` | [Yes](#audit-a-benchmarks-checker) |
| [OSWorld](https://github.com/xlang-ai/OSWorld), [BrowserGym](https://github.com/ServiceNow/BrowserGym) | External | Interface stubs only | No |
| EnterpriseSessionBench | Built in | `EnterpriseSessionBenchAdapter`: 4 Docker apps, 4 session faults, N = 64 | [Fault D](#results) |
| DesktopChaosBench | Built in | `DesktopChaosBenchAdapter`: RDP reconnect, focus-stealing modal, mixed DPI, lossy stream, missing accessibility tree; N = 60 | No |
| Software-upgrade drift | Built in | `ContinualGUIAdapter`: Gitea, Vikunja, Memos, Mealie, pinned v1 and v2 images | No |
| MockMed UI change | Built in | `openadapt-eval-flow` local comparison | [Yes](#does-a-compiled-workflow-survive-a-ui-change) |
| ExtraDup | Built in | `python -m openadapt_evals.extradup` | [Yes](#check-whether-a-reward-pays-for-wrong-writes) |

All adapters live under
[`openadapt_evals/adapters/`](https://github.com/OpenAdaptAI/openadapt-evals/tree/main/openadapt_evals/adapters). External adapters share
[`external_base.py`](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/openadapt_evals/adapters/external_base.py), which checks a
snapshot hash on `reset()` and refuses to run on a dirty start state.

## Metrics

Every metric is a fraction of the episodes that the checker scored. An episode
whose checker crashed or never ran is left out of the denominator, not counted
as a failure.

| Metric | Counts an episode when | Why it matters |
|---|---|---|
| **VCR**, Verified Completion Rate | the run claimed `VERIFIED` and the checker passed it | Work you can accept without checking it again |
| **SER**, Silent Error Rate | the run claimed `VERIFIED` and the checker failed it | Wrong work that looks finished |
| **AVC_0**, Autonomous Verified Completion | the checker passed it with zero human touches | Plain task success with no help |
| **HEP**, Harmful Effect Probability | the run took an action the suite marks harmful | Damage done, whether or not the task succeeded |
| Unverified | the run ended `COMPLETED_UNVERIFIED`, `UNCERTAIN`, `REFUSED`, or `HALTED` | Work handed back to a person |

Report VCR and SER together. An agent that never claims success has an SER of
zero. An agent that always claims success gets the highest VCR the checker
allows, and the highest SER. Only the pair
shows whether a higher completion rate came with more silent errors.
`ScoreboardMetrics` also reports `AVC_H` (human touches allowed), `AVC_CL`
(continual-learning slices), `Native_Full` (full checker score), median wall
time, and cost. The definitions are in
[`harness/scoreboard.py`](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/openadapt_evals/harness/scoreboard.py).

## Score your own agent

Subclass `BenchmarkAgent` and return one action per step:

```python
from openadapt_evals import (
    BenchmarkAction,
    BenchmarkAgent,
    WAAMockAdapter,
    compute_metrics,
    evaluate_agent_on_benchmark,
)


class MyAgent(BenchmarkAgent):
    def act(self, observation, task, history=None):
        # observation.screenshot holds PNG bytes; task.instruction says what to do.
        # Return one action per step. This agent gives up at once.
        return BenchmarkAction(type="done")


results = evaluate_agent_on_benchmark(MyAgent(), WAAMockAdapter(num_tasks=5))
print(compute_metrics(results)["success_rate"])
```

This prints `0.0`. The agent reports that it's done without doing anything, and
the checker scores what the agent did. On WAA, the checker inspects the VM's
files, settings, and app state.

To run the same agent on a real Windows VM (set up in the next section), use
the live adapter and name the WAA tasks. The live adapter has no task list of
its own, so without `task_ids` it runs nothing.

```python
from openadapt_evals import WAALiveAdapter, WAALiveConfig

adapter = WAALiveAdapter(WAALiveConfig(server_url="http://localhost:5001"))
results = evaluate_agent_on_benchmark(
    MyAgent(), adapter, task_ids=["04d9aeaf-7bed-4024-bedb-e10e6f00eb7f-WOS"]
)
```

![Benchmark viewer](https://raw.githubusercontent.com/OpenAdaptAI/openadapt-evals/main/animations/benchmark-viewer.webp)

## Windows Agent Arena on a cloud VM

You need a Windows VM running the WAA server, plus the scoring server this
package adds next to it. `oa-vm pool-create --workers 1` builds one on Azure
(the default) or AWS (`--cloud aws`), and billing starts when the VM does.
Without `--workers`, it builds three. The
[CLI reference](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/docs/CLI.md) covers credentials, `pool-wait`, and the
per-worker files that the pool commands require.

`oa-vm pool-status` shows the VM's IP address. Forward the two servers to your
machine and leave this running:

```bash
ssh -N -L 5001:localhost:5000 -L 5050:localhost:5051 azureuser@<vm-ip>   # ubuntu@ on AWS
```

Then, in another terminal with `ANTHROPIC_API_KEY` set:

```bash
openadapt-evals run --agent api-claude --task 04d9aeaf-7bed-4024-bedb-e10e6f00eb7f-WOS
oa-vm pool-cleanup -y    # deletes the VMs; until you run it, they keep billing
```

`run` scores each task with WAA's own checker and opens an HTML viewer of the
run when it finishes. Task IDs come from WAA's `test_small.json` and
`test_all.json`. The live adapter rejects test IDs such as `notepad_1` and
`mock_chrome_001`.

### Evaluate a compiled workflow on WAA

`openadapt-eval-flow` replays compiled OpenAdapt workflows on WAA tasks. Without
`--live`, it only estimates cost: it starts no VM and makes no network calls.

```bash
openadapt-eval-flow --mode replay --tasks 154 --dry-run
```

```
  154 tasks:
    Azure VM-hours:        2.82 vm-hours @ $0.19/hr  = $0.54
    Agent token cost:      $0.00  (paid tasks=0.0, 0 steps each)
    -> TOTAL:              $0.54   ($0.0035/task)
    Pure-agent baseline:   $39.06   (22 steps/task, all paid)
    Savings vs baseline:   $38.53
```

The estimate assumes one minute of VM time per replayed task and 22 model steps
per task for the agent baseline. Neither number comes from a WAA run of this
package.

With `--live`, it runs each task's WAA setup steps, replays that task's compiled
workflow, and scores the result with WAA's checker. Per-task results go to
`flow_waa_results/results.json`. A live run needs Python 3.12 or earlier,
`pip install 'openadapt-evals[flow]'`, a running WAA server, and a `--bundles`
folder with one subfolder per task ID that holds that task's compiled
`workflow.json`. It refuses to start if a task has no compiled workflow or no
WAA checker config.

## Does a compiled workflow survive a UI change?

This comparison ran OpenAdapt's compiled replay and two Playwright scripts, one
that finds elements by position and one by name, on a synthetic
medical-records web app (MockMed). Each arm ran three times per condition.
`theme` restyles the app. `rename` changes the `Open` button to `View` and
`Save Encounter` to `Submit Encounter`.

| Condition | Compiled replay | Playwright, by position | Playwright, by name |
|---|---|---|---|
| `clean` | 3/3 | 3/3 | 3/3 |
| `theme` | 3/3 | 3/3 | 3/3 |
| `rename` | 3/3 | 0/3 | 0/3 |

A separate screenshot and OCR check confirmed each saved record. After the
rename, both Playwright scripts stopped at the first renamed button and wrote
nothing. Compiled replay completed all three runs, with no wrong writes and no
model calls. Compiled replay is slower. In the `clean` condition it took a
median of 6.8 seconds per run, against 0.29 seconds for the Playwright scripts.
Where an application has a stable API or selectors, those are still the faster
choice.

Measured 2026-10-14 against Flow 1.35.1 on macOS with headless Chromium. The
full report, timings, and dependency list are in
[`current_flow_v1_35_1_local_20261014`](https://github.com/OpenAdaptAI/openadapt-evals/tree/main/docs/eval_results/current_flow_v1_35_1_local_20261014).

## Check whether a reward pays for wrong writes

```bash
python -m openadapt_evals.extradup kill-scan
```

ExtraDup applies five kinds of wrong write to a MockMed record: a duplicate
record, an extra field, a missing field, a form that was never submitted, and a
"Saved" banner with nothing saved. It then asks two built-in reference rewards
whether to pay, three times for each case. The first pays whenever the screen
looks finished, so it paid all 15 wrong writes. The second reads the stored
record. It paid none of the wrong writes and all 3 correct ones. The scan runs
offline in about a second. To score your own checker, see the
[ExtraDup README](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/openadapt_evals/extradup/README.md).

## Audit a benchmark's checker

If you build an agent benchmark, or train on rewards computed from one, its
checker decides what counts as success. `audit-verifier` tests that checker.
It takes each task's own correct solution, makes one edit to it, replays the
edited run from a fresh start state, reads the end state back, and only then
calls the benchmark's checker, unmodified. It lists every edit the checker
passed although the end state differs from the correct run's. It calls no
model.

```bash
openadapt-evals audit-verifier --benchmark toy
```

```
[1/5] split-bill: FALSE ACCEPT (extra, extra-ni) (0s)
[2/5] split-bill-counted: no false accept (0s)
[3/5] queue-songs: FALSE ACCEPT (extra, extra-ni) (0s)
[4/5] like-songs: no false accept (0s)
[5/5] rename-profile: no false accept (0s)
Verifier audit: toy, 5 task(s), 5 audited, 0s

The verifier passed 4 edited run(s) whose end state is wrong:
  task         operator  end state compared with the reference run
  -----------  --------  ------------------------------------------
  split-bill   extra     toy.Notification +1, toy.PaymentRequest +1
  split-bill   extra-ni  toy.Notification +1, toy.PaymentRequest +1
  queue-songs  extra     toy.QueueEntry +1
  queue-songs  extra-ni  toy.QueueEntry +1
```

`toy` is a small synthetic benchmark inside the package, so this runs offline
in under a second. Two of its five checkers compare the values of new records
without counting them, so a repeated write passes both. The full output also
prints a per-operator table.

Each operator makes one edit:

| Operator | Edit | A correct checker |
|---|---|---|
| `claim-only` | report success and write nothing | fails it |
| `omit` | drop the last write | fails it |
| `partial` | of the most repeated write, keep only the first | fails it |
| `wrong-value` | change one value in the last write | fails it |
| `extra` | repeat the last write | fails it, unless the repeat changed nothing |
| `extra-ni` | repeat the last write whose repeat changes the end state, found by replaying each candidate without calling the checker | fails it |

Each edited run gets one result. `killed` means the checker failed it.
`false accept` means the checker passed it and the end state differs from the
correct run's. `equivalent` means the edit left the end state unchanged, so
the pass is correct. `refused` means the task gave the operator nothing to
edit. `unconfirmed`, `error` and `invalid` mark runs that could not be checked
cleanly, for example because the unedited run itself failed. The command
exits 1 when it finds a false accept, so a CI job can run it. `--out
report.json` writes every run's result; the report holds record counts and
field names, not record values.

<details>
<summary><b>AppWorld</b>: install, run, and the 48-task result</summary>

[AppWorld](https://github.com/StonyBrookNLP/appworld) is not bundled. It
ships its task data and tests encrypted and asks that public copies stay
encrypted, so you install it yourself, once. It needs its own environment
because it pins pydantic 1:

```bash
uv venv --python 3.11 ~/.cache/appworld/venv
uv pip install --python ~/.cache/appworld/venv/bin/python appworld==0.1.3.post1
~/.cache/appworld/venv/bin/appworld install
~/.cache/appworld/venv/bin/appworld download data --root ~/.cache/appworld

openadapt-evals audit-verifier --benchmark appworld \
    --appworld-python ~/.cache/appworld/venv/bin/python \
    --appworld-root ~/.cache/appworld \
    --tasks 22cc237_1,396c5a2_1
```

```
[1/2] 22cc237_1: FALSE ACCEPT (extra, extra-ni) (43s)
[2/2] 396c5a2_1: FALSE ACCEPT (extra, extra-ni) (38s)
Verifier audit: appworld, 2 task(s), 2 audited, 81s

The verifier passed 4 edited run(s) whose end state is wrong:
  task       operator  end state compared with the reference run
  ---------  --------  ----------------------------------------------
  22cc237_1  extra     venmo.Notification +1, venmo.PaymentRequest +1
  22cc237_1  extra-ni  venmo.Notification +1, venmo.PaymentRequest +1
  396c5a2_1  extra     spotify.MusicPlayer: queue_song_ids changed
  396c5a2_1  extra-ni  spotify.MusicPlayer: queue_song_ids changed
```

Task `22cc237_1` asks for Venmo payment requests to the people who still owe
their share of a dinner bill. Its tests check the receiver and amount of each
new request but never count the requests, so a run that sends the last
request twice passes. In `396c5a2_1` the tests compare the song queue as a
set, so a song queued twice passes. A task took 12 to 68 seconds in our runs
on an Apple silicon Mac. Without `--tasks`, the command audits the first 20
tasks of the `train` split; `--limit 0 --jobs 4` audits the whole split.

We ran the command on the 48 AppWorld tasks the paper audited (AppWorld
0.1.3.post1, data 0.1.0, `--jobs 4`, 426 seconds). It matched the paper's
result for all 48 unedited runs and all 288 operator runs, refusals included.
`extra` passed 39 of 48 runs. In 33 of them the repeat changed nothing; the
other 6 are false accepts, on the three variants of each task above. The
checkers killed every postcondition edit that applied.

</details>

<details>
<summary><b>Your own benchmark</b>: write an audit adapter</summary>

Write an adapter and pass it as `--benchmark yourpackage.module:YourAdapter`.
A run is a list of API calls (`{"method", "url", "data"}`), and an effect is
the records each table gained, lost or changed:

```python
from openadapt_evals.verifier_audit import CallPolicy, Delivery, Reference


class YourAdapter:
    name = "your-benchmark"
    ignore_fields = frozenset({"id", "created_at"})  # fields with no task meaning
    policy = CallPolicy()  # which calls sign in, which claim success

    def describe(self):
        return {"name": self.name}

    def task_ids(self, split, limit):
        ...

    def reference(self, task_id) -> Reference:
        ...  # run the task's own solution; record its calls and its effect

    def deliver(self, task_id, runs) -> list[Delivery]:
        ...  # per run: fresh start state, replay, read back, then grade
```

The readback must not use the checker's assertions. It may read the same
database. [`adapters/toy.py`](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/openadapt_evals/verifier_audit/adapters/toy.py)
is a complete adapter.

</details>

Limits of the audit:

- The operators are six fixed, hand-written edits, one per run. A killed edit
  shows only that the checker catches that edit. The command does not search
  for exploits, combine edits, or grade one task's run with another task's
  checker.
- A false accept means the end state differs from the correct run's. If a task
  leaves a field free, such as the wording of a note, a changed value there is
  not an error. The report names the field; `--ignore-fields table.field`
  excludes it.
- The benchmark needs resettable start states, a correct reference run,
  actions that can be replayed as API calls, and a deterministic checker.
  Checkers that call an LLM judge are out of scope. The paper's WorkArena
  (browser) runner is not included.
- Counts describe the tasks you ran. They are not rates.

The method and the full results are in "Verifier²: Finding Loopholes in
Verifiable Rewards" (NeurIPS 2026 workshop "Who Verifies the Agents?").

## Also in this package

- A harness that runs record, compile, replay, repair, and verify across
  environments, a four-arm campaign runner with paired McNemar tests, and
  export to [Inspect AI](https://inspect.aisi.org.uk/) logs.
- Agents for Claude, GPT, Qwen3-VL, and HTTP endpoints, including a planner and
  grounder agent that separates what to do from where to click.
- A middleware that removes personal data from screenshots before an agent
  sees them.
- A GRPO trainer and an OpenEnv-compatible environment.

Runbooks for these are in [docs/WORKFLOWS.md](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/docs/WORKFLOWS.md).

## Known limitations

- The live runs in [Results](#results) used task runners that are not part of
  this package. The external adapters here run in fixture mode unless you pass
  live hooks, so `pip install` alone does not reproduce the table.
- Samples are small (12 to 135 tasks per suite) and each suite was run once
  per arm. Most differences in the table are not significant.
- `ContinualGUIAdapter` and `DesktopChaosBenchAdapter` have no published live
  run yet. OSWorld and BrowserGym are interface stubs.
- There is no published WAA comparison of compiled replay with an agent yet.
  WAA scoring of `openadapt-eval-flow --live` replays has been tested with
  fakes only. Its `--mode hybrid` (replay with an agent fallback) estimates
  cost but doesn't run.
- The spending caps that `openadapt-eval-flow` prints are checked only by
  `HybridFlowAgent`, which the command doesn't run. A live replay records each
  task's model calls and estimated model cost in `results.json` but doesn't
  stop at a cap.
- Deployment thresholds, tuned adversary parameters, per-system checking
  recipes, and real customer data stay private.
- How results are tied to an exact release, kept current, and kept separate
  from production sign-off is in [docs/COMPLIANCE.md](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/docs/COMPLIANCE.md).

## Contributing

```bash
git clone https://github.com/OpenAdaptAI/openadapt-evals.git
cd openadapt-evals
uv sync --extra dev
uv run pytest tests/ -q -m "not heavy and not gpu and not vm" \
  -k "not (test_demo_format_and_persistence or test_synthetic_demos)"
```

That's the selection CI runs. The tests it leaves out need ML packages, a GPU,
a WAA VM, or recordings and demo files that aren't in the repository.

Every dependency installs from PyPI, so you don't need other OpenAdapt
repositories checked out next to this one. To work against a local copy of one,
install it into the environment after syncing, for example
`uv pip install -e ../openadapt-ml`, and don't commit a `path` source for it.

Use a branch and a pull request; don't push to `main`. PR titles use
[Conventional Commits](https://www.conventionalcommits.org/), because
`python-semantic-release` reads them to pick the version bump.
[CLAUDE.md](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/CLAUDE.md) has the development conventions and the WAA workflow.

To add a benchmark, subclass `SnapshotVerifiedExternalAdapter` in
[`openadapt_evals/adapters/external_base.py`](https://github.com/OpenAdaptAI/openadapt-evals/blob/main/openadapt_evals/adapters/external_base.py),
score with the upstream checker rather than your own, and emit one
`MetaMetricsRow` per task so `compute_scoreboard` can read it.

## Citation

If you use the results or the VCR and SER metrics, cite the preprint:

```bibtex
@misc{openadapt2026screenshots,
  title  = {Screenshots Are Not State: Transactional Verification and Compilation for GUI Agents},
  author = {Abrich, Richard},
  year   = {2026},
  note   = {arXiv:submit/8442106},
  url    = {https://openadapt.ai/proof}
}
```

To cite the software:

```bibtex
@software{openadapt_evals,
  title  = {openadapt-evals: Evaluation infrastructure for GUI agent benchmarks},
  author = {Abrich, Richard},
  year   = {2026},
  url    = {https://github.com/OpenAdaptAI/openadapt-evals}
}
```

## License

[MIT](https://github.com/OpenAdaptAI/openadapt-evals/tree/main/LICENSE)
