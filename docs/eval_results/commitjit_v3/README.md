# CommitJIT (`arXiv:2611.39728` v3) Reproducibility Bundle

This directory contains the public MIT reproducibility artifacts for *Screenshots Are Not State: Transactional Verification and Compilation for GUI Agents* (`arXiv:2611.39728` v3). It complements the core runtime modules in `OpenAdapt` (commit `296b8b648`) and the benchmark adapters in `openadapt-evals` by publishing the TLA+ formal specifications, the `AdaptiveCommitJIT` simulator, the live evaluation harnesses, the preregistrations, and the raw Table 17 result ledgers.

Every file in this bundle is indexed in [MANIFEST.json](MANIFEST.json) with its published SHA-256, original pre-sanitization SHA-256, sanitization status, and mapping to sections, tables, and figures in v3.

## Directory Layout

- `tla/` — TLA+ safety (`CommitJIT.tla`), liveness (`CommitJIT_Liveness.tla`), negative-control (`CommitJIT_NoReserve.tla`), and trace-replay (`TraceCommitJIT.tla`) specs, TLC2 `.cfg` files, and the 96-trace Python + TypeScript conformance harness (`trace_harness.py`, `verify_trace_conformance.py`, `py_worker.py`, `ts_worker.mjs`).
- `sim/` — The Theorem 2 `AdaptiveCommitJIT` implementation (`adaptive_commitjit.py`), its unit test suite (`test_adaptive_commitjit.py`), and the 4.5M-episode simulation runner (`exp_dose_response_sim.py`).
- `live_harness/` — Live Docker, cross-model, OS-Harm, ERPBench, and controlled HTTP testbed harnesses (`commitlib.py`, `exp1.py`, `exp2.py`, `exp3.py`, `r3_core.py`, `exp_mixed_e2_codex.py`, `run_osharm_indep.py`, `exp_hetero_fleet_e1.py`, `ts_fleet_worker.mjs`, `exp_crash_zombie_1000.py`, `exp_writeonly_regime3.py`, `run_esb_fault_d_v4_obsv2.py`, `exp_erpbench_verify_repair.py`).
- `preregistrations/` — Preregistration protocols frozen before live execution (`regime3_prereg.md`, `esb_obsv2_prereg.md`).
- `ledgers/` — Raw JSON, JSONL, and TLC2 text outputs backing Table 17 of `arXiv:2611.39728` v3.

## Quick Verification Commands

Run the `AdaptiveCommitJIT` unit tests (takes a few seconds, no Docker or network required):

```bash
pytest docs/eval_results/commitjit_v3/sim/test_adaptive_commitjit.py
```

Re-run the 4.5M-episode simulation (Table 1, Figure 2):

```bash
python docs/eval_results/commitjit_v3/sim/exp_dose_response_sim.py
```

Check TLA+ safety and liveness with TLC2 (`tla2tools.jar` v2.16+):

```bash
cd docs/eval_results/commitjit_v3/tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config CommitJIT.cfg CommitJIT.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config CommitJIT_Liveness.cfg CommitJIT_Liveness.tla
```

Run live harnesses against an installed or checked-out `OpenAdapt` runtime by setting the relevant environment variables (defaulting to installed packages and relative directories when unset):

- `OPENADAPT_CHECKOUT` — optional path to a local `OpenAdapt` checkout
- `OPENADAPT_WRAP_TS` — optional path to `@openadapt/wrap` dist entry for `.mjs` workers
- `OPENADAPT_EVALS_CHECKOUT` — optional path to a local `openadapt-evals` checkout
- `COMMITJIT_OUT_DIR` — output directory for live harness runs
- `CLAUDE_BIN` — path to the `claude` CLI binary (defaults to `claude` on `PATH`)
- `ERPBENCH_ROOT`, `OSHARM_ROOT` — paths to external benchmark checkouts when running ERPBench or OS-Harm

## Important Methodological and Audit Notes

1. **`commitlib.OnlineLearner` vs. `adaptive_commitjit.AdaptiveCommitJIT`:**
   - `sim/adaptive_commitjit.py` implements the exact Clopper-Pearson confidence-envelope algorithm analyzed in Section 3 (Theorem 2, Proposition 3) and evaluated across 4.5M simulated episodes (`ledgers/dose_response_sim_results.json`). At the paper's cost parameters (`c_dup=10.0`, `c_esc=1.0`, `c_wait=0.01`, `c_act=0.05`, threshold `tau*=0.095`, `delta=0.05`), the anytime upper confidence bound requires more than 140 episodes of burn-in before retrying.
   - Live Docker Experiments 1 and 2 (`live_harness/exp1.py`, `exp2.py`, `commitlib.py`) did not import `adaptive_commitjit.py`. Arm 6 ran `commitlib.OnlineLearner`, a lightweight `Beta(1, 1)` posterior-mean heuristic with a linearly smoothed empirical CDF and soft-count updates.
   - In Experiment 1 (`ledgers/live_held_constant_ablation.json`, `N=32`), Arm 6 triggered **0 retries** (minimum `q_plus = 0.1109` on episode 31). Its `24/32` vs. Static CommitJIT's `23/32` verified commits comes from a single Mealie crash-timing difference on `idx=1` (`judge_count=1` vs. `0`), not from an adaptive retry.

2. **Legacy `"model"` header in `ledgers/exp_writeonly_regime3_results.json`:**
   - `live_harness/exp_writeonly_regime3.py` defines `MODEL = "gpt-6.2-sol"` and writes that string into the top-level `"model"` field of `ledgers/exp_writeonly_regime3_results.json`.
   - Its actual CLI invocation (`call_codex()`) runs `claude -p --model claude-sonnet-4-6`. Table 6 of the paper reports `claude-sonnet-4-6`, matching the executed model.

3. **Crash and pause mechanisms across testbeds:**
   - `tla/trace_harness.py` spawns real Python and TypeScript worker subprocesses and sends real OS `SIGKILL` (80) and `SIGSTOP`/`SIGCONT` (32 pairs) signals across 96 traces (all 96 conform to `CommitJIT.tla`, and 316/316 mutated traces are rejected).
   - The local HTTP stress suites (`live_harness/exp_hetero_fleet_e1.py` and `live_harness/exp_crash_zombie_1000.py`) simulate worker exits via thread returns / `process.exit(137)` and zombie pauses via `threading.Event` rather than OS signals.

4. **Excluded withdrawn v2 artifacts and withheld fixture file:**
   - Withdrawn v2 studies documented in Appendix E (Table 18 errata) — including `exp_auto_compile_100`, the `N=60` Docker upgrade study, the old OS-Harm `35% -> 5%` run, and the withdrawn `HealthAdminBench` `N=135` full-suite claim — are intentionally excluded from this bundle.
   - The frozen OS-Harm task text probe file (`osharm_operator_probes.py`, SHA-256 `6cac174c1fbad0047b5ebbcb06f7c779ad3d617440ca9dd0140940f96a649a0e`) is omitted from git because it embeds upstream OS-Harm's `bashrc_preserve` API-key fixture string verbatim, which triggers secret scanners.

5. **Sanitization and integrity verification:**
   - **46 files** are byte-identical to the raw outputs produced during the paper runs.
   - **27 ledgers** had only local workstation path prefixes rewritten to relative paths. Recursive JSON/JSONL comparison verified that 100% of numeric, boolean, null, and verdict fields remain bit-for-bit identical to the raw files.
   - **1 ledger** (`ledgers/osharm_indep_full_results.json`) had both workstation path prefixes rewritten and two literal key-prefix regex tokens inside an agent shell command log replaced with `[REDACTED_KEY_PREFIX]`, with all counts, booleans, and verdicts unchanged.
   - **12 scripts** replaced hardcoded local checkout paths with environment variables (and constructed two upstream OS-Harm fixture strings in `run_osharm_indep.py` without literal key-prefix tokens).
   - Both `original_sha256` and published `sha256` are listed for every file in [MANIFEST.json](MANIFEST.json).
