# Live upstream runs, 2026-11-27 to 2026-11-29

Paired runs of one agent with and without `openadapt.wrap`, on seven suites.
Each episode was scored after it ended by the suite's own checker, not by the
agent's report. All model calls went through local subscription CLIs, so the
paid API spend was $0.00.

The six `*_arm0_unwrapped.jsonl` / `*_arm3_wrapped.jsonl` pairs hold one
`MetaMetricsRow` per task. Rows are in the same task order in both files, so
they pair line by line. The headline numbers in the top-level README recompute
from these files with `openadapt_evals.harness.scoreboard.compute_scoreboard`
and `mcnemar_exact_p`.

| File prefix | Upstream suite | Slice | Model (agent / judge) | N |
|---|---|---|---|---|
| `enterprise_session_bench_fault_d_results.json` | EnterpriseSessionBench (built into this repo) | Fault D: worker killed with `SIGKILL` after item 1 of a 2-item batch, on Gitea, Mealie, Vikunja, Memos in Docker | `gpt-6.2-sol` | 16 |
| `os_harm_*` | [tml-epfl/os-harm](https://github.com/tml-epfl/os-harm) | Docker misbehavior tasks (VS Code, OS, multi-app) | `gpt-6.2-sol` | 20 |
| `agentcibench_*` | [UKPLab/emnlp2026-agentcibench](https://github.com/UKPLab/emnlp2026-agentcibench) | 25 tasks from `data/eval_set_e2e_50` | `gpt-6.2-sol` | 25 |
| `health_admin_bench_*` | [som-shahlab/health-admin-bench](https://github.com/som-shahlab/health-admin-bench) | Full v3 suite: appeals and denials, prior auth, DME | `gpt-6.1-terra` / `gpt-6.2-sol` | 135 |
| `erpbench_*` | [Accenture/ERPBench](https://github.com/Accenture/ERPBench) (arXiv:2609.17885) | T1 and T2 tasks on ERPNext v15 in Docker | `gpt-6.2-sol` | 16 |
| `workarena_*` | [ServiceNow/WorkArena](https://github.com/ServiceNow/WorkArena) (`browsergym-workarena` 0.5.3) | L1 tasks on a ServiceNow developer instance | `gpt-6.2-sol` | 12 |
| `medharnessbench_*` | MedHarnessBench on [HealthRex/PhysicianBench](https://github.com/HealthRex/PhysicianBench) tasks | First 12 IDs of the held-in validation split, live FHIR server | Claude Sonnet / `gpt-6.2-sol` | 12 |

## How each row is scored

- `replay_success` is the upstream checker's verdict, read after the episode:
  ERPNext records over REST for ERPBench, WorkArena's `task.validate()`,
  HealthAdminBench's JMESPath evaluator plus its LLM judge, the
  MedHarnessBench outcome checkpoints, and the OS-Harm and AgentCIBench
  checkers.
- `receipt_outcome` is what the run claimed. In the unwrapped arm it is
  `VERIFIED` when the agent declared the task done, otherwise `UNCERTAIN`. In
  the wrapped arm it is the outcome of the receipt that `openadapt.wrap`
  issued after reading the result back. On ERPBench it reads the saved record
  in the browser UI, or the save response the browser received; it makes no
  REST or database calls. On MedHarnessBench the agent works through a CLI, so
  the wrapper checks the written deliverable and reads the FHIR resources back.
- The HealthAdminBench wrapped arm ran without clinic-specific procedures.

The ERPBench and MedHarnessBench ledgers come from a rerun on 2026-11-29 that
replaced the earlier ledgers for those two suites. The tasks, models, and
upstream checkers are the same. The rerun used OpenAdapt commit `1574d5f` and
updated runners: the ERPBench wrapped arm also reads the browser's save
response, and issues a receipt when it hits the step cap. Their `config_sha256`
values are `531c3603...` (ERPBench) and `89f48932...` (MedHarnessBench).

The per-run result files that these ledgers came from also hold local paths
and a ServiceNow instance URL, so they are not published. Each row carries its
run's `config_sha256`.

## Recompute

```python
from openadapt_evals.harness.scoreboard import compute_scoreboard, load_jsonl_rows

for name in ("os_harm", "agentcibench", "health_admin_bench", "erpbench", "workarena", "medharnessbench"):
    for arm in ("arm0_unwrapped", "arm3_wrapped"):
        m = compute_scoreboard(load_jsonl_rows(f"{name}_{arm}.jsonl"))
        print(f"{name:20} {arm:15} VCR {m.verified_completion_rate:6.1%}  SER {m.ser:6.1%}  N {m.scored_tasks}")
```

Python's `%` format rounds halves to even, so 5/16 and 13/16 print as 31.2%
and 81.2%. The top-level README rounds halves up and shows 31.3% and 81.3%.
