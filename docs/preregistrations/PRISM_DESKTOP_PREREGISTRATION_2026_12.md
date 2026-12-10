# PRISM-Desktop Pre-Registration (2026-12-10)

**Status:** Pre-registered before running frontier-model or open-weight CUA sweeps.
**Target repo:** `OpenAdaptAI/openadapt-evals` (public MIT upon arXiv submission under Model C).
**Reference baseline:** Meta Superintelligence Labs' *Computer Use at the Edge of the Statistical Precipice* (`arXiv:2605.08261`, DigiWorld — mobile-only).

## 1. Hypotheses

1. **H1 (Blind-Replay Collapse):** A ~1 MB blind-replay policy that replays recorded successful action sequences without observing the screen achieves >= 90% of the source agent's `pass@k` on static single-configuration desktop tasks, and collapses to **< 15%** on PRISM-Desktop's multifactorial configurations.
2. **H2 (Multifactorial Desktop Instability):** Frontier and open-weight CUAs exhibit statistically meaningful performance shifts (matched-pair `MAD >= 0.05`) across at least three of the four independent desktop axes (`instance`, `data_profile`, `display_theme` [DPI/resolution/GTK theme], and `ui_state` [window tiling/focus/dialogs]).
3. **H3 (Silent Write Errors Under Variation):** Unwrapped CUAs produce a non-zero Silent Error Rate (`SER > 0`, claiming completion when an independent-session supervisor reopen check shows the write did not land) that increases under display/theme and data-profile shifts; wrapping the same agent with OpenAdapt's read-back verification (`openadapt.wrap`) reduces `SER` without inflating human minutes beyond the pre-registered budget.

## 2. Benchmark Suite Scope

- **10 real open-source desktop & self-hosted enterprise applications** across 6 work domains (zero synthetic clone apps):
  1. `libreoffice_calc` (Office spreadsheets)
  2. `libreoffice_writer` (Office documents)
  3. `thunderbird` (Desktop email)
  4. `gimp` (Raster image editing)
  5. `inkscape` (Vector graphics)
  6. `vscode` (Developer IDE)
  7. `nautilus_files` (OS file manager & terminal)
  8. `openemr_chromium` (Enterprise EHR web-desktop)
  9. `invoiceninja_chromium` (Enterprise billing/ERP web-desktop)
  10. `nextcloud_chromium` (Enterprise files/collaboration web-desktop)
- **Combinatorial space:** 10 apps x 10 scenarios x 10+ instances x 10 data profiles x 10 display/DPI/theme configs x 10 initial desktop window states = **1,000,000+ candidate configurations** compiled offline through automated coherence, feasibility, and triviality filters.
- **Execution infrastructure:** Parallel zero-KVM `Xvfb` + `openbox` desktop pools on Google Colab (for Linux + self-hosted enterprise web-desktop + co-located local open-weight VLMs at $0 API spend) plus a held-out cross-OS slice on Windows/macOS lab hosts.

## 3. Verification & Statistical Protocol

- **Primary judge:** Careful-supervisor check — an independent session reopens the saved file or record in the application's own screen (`supervisor_reopen_passed`). Database/file diffs are recorded separately as optional lab-only oracles (`privileged_state_passed`).
- **Metrics:** Suite-level and per-app `success`, `VCR` (Verified Completion Rate), and `SER` (Silent Error Rate), always reported adjacent (`VCR` next to `SER`), plus wall time, model calls, USD cost, and human minutes.
- **Uncertainty:** Wilson score intervals at the configuration level; hierarchical bootstrap (`B = 1,000` replicates, fixed apps, resampling scenarios -> configuration axes -> rollouts) at the suite level; matched-pair `MAD` and 90th-percentile `|Delta|` per axis.
- **Fair baseline:** Every OpenAdapt-wrapped arm is compared against the same base model prompted to read back and verify its own write before reporting completion.

## 4. Rejection Criteria (Able to Falsify)

- If blind replay achieves >= 15% on PRISM-Desktop varied configurations, the variation axes are insufficient and must be strengthened before publication.
- If `openadapt.wrap` fails to reduce `SER` relative to the fair read-back baseline (overlapping 95% hierarchical bootstrap CIs or worse `VCR` at higher human-minute cost), report the result plainly as a null/loss.
