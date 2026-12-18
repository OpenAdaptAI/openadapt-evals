# Superseded: Pre-v3 (`v1`/`v2`) Headline Counts Archive

**Status: Superseded as of December 14, 2026.**

`headline_counts.json` in this directory is retained strictly for archival provenance of earlier (`v1`/`v2`) drafts of *Screenshots Are Not State: Transactional Verification and Compilation for GUI Agents* (`arXiv:2611.39728`).

For the current, verified **`v3`** results, formal checks, and raw ledgers, use:
- **Verified v3 ledgers & manifest:** [`docs/eval_results/commitjit_v3/`](../commitjit_v3/)
- **Revised paper (`v3`):** https://arxiv.org/abs/2611.39728v3

### Key `v1`/`v2` entries withdrawn or revised in `v3`
- **Four-app Docker upgrade table (`N = 60`):** Withdrawn due to non-independent verification.
- **Pooled `N = 64` / SIGKILL worker-crash duplicate-write reduction:** Withdrawn (`0/32` duplicates across all three groups after page-text visibility was restored).
- **`ST-WebAgentBench` (`N = 44`) SER reduction:** Withdrawn (`10/44` silent errors across all three groups under uniform blind refusal scoring).
- **Full `N = 135` `HealthAdminBench` slice:** Not reproduced under revised wrapper (`35.6%` vs `43.0%` SER, `p = 0.23`); the paired `N = 52` slice is retained (`32/52` to `1/52` silent errors, with `45/52` escalations and autonomous verified completions `20/52` to `6/52`).
- **20-task `OS-Harm` slice:** Replaced by independent task-text-probe rerun (`8/20` to `0/20` silent errors, `p = 0.0078`).
