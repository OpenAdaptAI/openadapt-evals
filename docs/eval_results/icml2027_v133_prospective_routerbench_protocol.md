# Prospective Preregistered Protocol — RouterBench 0-Shot (v13.3)

**Timestamped and committed BEFORE downloading `routerbench_0shot.pkl` or inspecting any model scores.**

## 1. Dataset & Scope
- **Source:** HuggingFace `withmartian/routerbench`, file `routerbench_0shot.pkl` (Hu et al., 2024).
- **Disjointness:** 100% disjoint from LiveCodeBench, LiveBench, MMLU-ProX, CIFAR-10, xRouteBench, SWE-bench Verified, DecideBench v2, RewardBench, and EmoContext.
- **Models:** All $M=11$ LLM accuracy/performance columns present in `routerbench_0shot.pkl`, sorted alphabetically by column name. Drop any row containing missing/nonfinite values in those 11 columns.

## 2. Two Observable Groups ($H = 2$)
Chosen strictly from the public README benchmark list prior to download, excluding LLM-judged MT-Bench and MMLU:
- **Group A (Math & Code):** rows whose `eval_name` (case-insensitive) starts with or contains `gsm8k` or `mbpp`.
- **Group B (Commonsense):** rows whose `eval_name` (case-insensitive) starts with or contains `hellaswag` or `winogrande`.

## 3. Deterministic Split
Within each unique `eval_name` in Group A $\cup$ Group B, sort rows ascending by `sha256(str(sample_id))` (falling back to `sha256(str(prompt))` if `sample_id` is absent). The first $\lfloor n_{\text{eval}}/2 \rfloor$ rows form the **training** split; the remaining rows form the **held-out test** split.

## 4. Exact Optimal Report & Packed Codec
Compute exact rational (`Fraction`) training contrasts $c_j = s_{j,A} - s_{j,B}$ for all $M$ models, encode via canonical `leaderboard_audit.encode_contrast_permutation`, pack into $\lceil\lceil\log_2(M!)\rceil / 8\rceil$ bytes (for $M=11$: $\lceil\log_2(11!)\rceil = 26$ bits, packed in **4 bytes**) via `pack_lehmer_bytes`, and decode via `unpack_lehmer_bytes` with zero training scores at decode time.

## 5. Primary & Secondary Comparisons (50% Exact Quota)
At exact 50% quota ($Q = N_{\text{test}}/2$):
- **Primary panel:** All training-defined stronger-specialist ordered pairs $(i, j)$ with $\bar{s}^{\text{train}}_j > \bar{s}^{\text{train}}_i$ ($M(M-1)/2 = 55$ pairs for $M=11$).
- **Primary comparators (all orientation-invariant):**
  1. **Uniform 50% allocation**,
  2. **Incumbent-risk** (prioritize the group where incumbent $i$ has lower training accuracy),
  3. **Group mean-score ordering** (prioritize the group with lower $M$-model training mean accuracy).
- **Secondary:** All $M(M-1) = 110$ ordered pairs against the same three comparators, plus hindsight oracle reference.
- **Uncertainty:** Quota-preserving group-stratified paired question-level bootstrap (2,000 draws, NumPy `default_rng(20261219)`, holding the $M$-model panel fixed).
- **Reporting commitment:** Report all primary and secondary outcomes verbatim regardless of sign or significance.
