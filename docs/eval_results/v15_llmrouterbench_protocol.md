# Pre-Registered Protocol: v15 Track C (`NPULH/LLMRouterBench`)

- **Frozen Before Inspecting Score Columns:** 2026-12-17 UTC
- **Archive:** `NPULH/LLMRouterBench` (`bench-release.tar.gz`)
- **Archive SHA-256:** `b79f8cde1a6f029c2efa663a3a3b6f7748defb22341fe59f328cebef6648c8f1`
- **Branch:** `research/v15-iconic` (locked `v14.3-best-paper-9.6` untouched)

## Part 1: Fixed-Incumbent 12-Bit Frontier Star Test (Astra 6.3 Exp 1)

- **Incumbent:** `gemini-2.5-flash`
- **12 Frozen Replacements:**
  1. `gemini-2.5-pro`
  2. `claude-sonnet-4`
  3. `gpt-5-chat`
  4. `gpt-5`
  5. `qwen3-235b-a22b-2507`
  6. `qwen3-235b-a22b-thinking-2507`
  7. `deepseek-v3-0324`
  8. `deepseek-v3.1-terminus`
  9. `deepseek-r1-0528`
  10. `glm-4.6`
  11. `kimi-k2-0905`
  12. `intern-s1`
- **Primary Dataset:** `simpleqa/test`
- **Replication Dataset:** `hle/test`
- **Matching & Deduplication:** Join all 13 models on `index` and verify identical `origin_query`. Normalize `origin_query` with Unicode NFC + collapsed whitespace; cluster identical stems so duplicates stay in the same partition.
- **Train/Test Split:** Sort canonical stem clusters by SHA-256 of normalized stem; first 50% train, second 50% held-out test.
- **Pre-Decision Grouping Feature:** Group A (`short`) = incumbent `completion_tokens <= train_median`; Group B (`long`) = incumbent `completion_tokens > train_median`. (Secondary check using UTF-8 byte length of `prediction` if `completion_tokens` includes hidden reasoning.)
- **Budget & Decision Rule:** Exact 50% escalation quota ($Q = \lfloor N_{\text{test}}/2 \rfloor$, or equal mix of floor/ceiling for odd $N$). Transmit 1 bit per replacement (12 bits total = Stanley star-graph orientation). Evaluate exact expected score under uniform sampling within partially selected group.
- **Controls:**
  1. Uniform escalation (50% random)
  2. Incumbent-risk (escalate lower incumbent-accuracy group first)
  3. Long-first (always escalate Group B first)
  4. Short-first (always escalate Group A first)
  5. Lower panel-mean group first
  6. Continuous ridge challenger (prompt length, incumbent completion length, logs)
- **Primary Statistic & Acceptance Criterion:** Mean paired test difference across the 12 predetermined pairs (clustered by stem, paired cluster bootstrap with full train+test refit + conditional test-only CI). Report all 12 individual pairs, worst loss, call share moved, and equal-spend money check (using logged per-item `cost`, allowing stopping, compared against best blind convex mixture at same expected training spend).
- **Cross-Task Transport:** Apply SimpleQA's frozen cutoff and 12 bits unchanged to HLE.

## Part 2: Effective Routing Dimension ($d_{\text{route}}$) Multi-Dataset Analysis (Carbon Hyp 1)

- **Flagship Multi-Dataset Matrix:** All datasets in `bench-release` where the 13 flagship models appear (`simpleqa/test`, `hle/test`, `mmlupro/test_3000`, `gpqa/test`, `aime/hybrid`, `arc-agi/v1`, `arenahard_coding`, `arenahard_creative_writing`, `arenahard_math`, `livecodebench/test`, `livemathbench/test`, `tau2/test` — using the maximal complete model × dataset intersection).
- **Split:** 50/50 stem-hashed train/test within each dataset.
- **Measurement:** Truncated SVD rank $d = 1, 2, \dots, \min(M, H)$ of the centered training score matrix. Plot **% score variance explained** vs. **held-out cascade regret (pp)** at 50% quota across all pairs, disaggregated into **within-family** vs. **cross-family** pairs.
