#!/usr/bin/env python3
"""Frozen-Trajectory Verification Benchmark (ICML 2027 Centerpiece Experiment).

Stage 1 (Collision-Free Execution & Claim Freezing):
  Runs actors (e.g. claude-sonnet-4-6, gemini-4-neon, local Qwen4-35B-A3B)
  strictly sequentially with UUID+PID-scoped tokens (zero cross-run
  attribution contamination) on unmodified Docker apps (Gitea, Memos, Vikunja).
  Captures explicit termination semantics (claimed_success, terminal_reason)
  and freezes oracle-free evidence artifacts for a 2x2 session x destination
  ablation:
    - post_submit.png         (existing session, final screen -> V1)
    - same_session_start.png  (existing session, start_url -> V1b)
    - action_diff_roi.png     (1:1 native [BEFORE|AFTER] crop -> V2)
    - start_url_reload.png    (fresh BrowserContext, start_url -> V3)
    - last_url_reload.png     (fresh BrowserContext, final URL -> V4)
  Then scores ground_truth_passed via field-level record-reopen judge AFTER
  freezing, preserving judge_status separately from negative labels.

Stage 2 (Apples-to-Apples Verifier Comparison on IDENTICAL Frozen Claims):
  Separates three populations permanently:
    1. all_episodes          (execution + verification overview)
    2. claimed_success_only  (primary verifier discrimination cohort)
    3. unclaimed_endpoints   (unfinished/timeout detection)
  Persists per-claim VerifierScore records (raw_reply, parse_status, confidence),
  computes $0 non-VLM baselines (step count, roi_changed_px, local OCR),
  threshold-grouped AP, failure AP, Brier, ECE, both error denominators
  (FP/N and FP/accepted), and paired 10,000-replicate block bootstrap CIs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from openadapt_evals.prism.action_diff import compute_action_diff_roi
from openadapt_evals.prism.frontier_runner import (
    BudgetExceededError,
    SpendLedger,
    query_frontier_vlm,
)
from openadapt_evals.prism.frozen_verifier_bench import (
    FrozenClaim,
    VerifierScore,
    paired_block_bootstrap_auroc_diff,
    query_calibrated_verifier_detailed,
    score_ocr_similarity_baseline,
    score_roi_pixel_change_baseline,
    score_step_count_baseline,
    summarize_verifier_scores,
)
from openadapt_evals.prism.live_executor import GUIAction
from scripts.run_real_docker_frontier_eval import (
    RealDockerTask,
    _exec_playwright_action,
    _independent_reopen_check_detailed,
    _load_dotenv,
    _login_app,
    build_edit_challenge_tasks,
    build_gitea_multifield_tasks,
    build_gitea_tasks,
    build_memos_multifield_tasks,
    build_memos_tasks,
    build_vikunja_multifield_tasks,
    build_vikunja_tasks,
)


def _reset_gitea_seeded_issues(gitea_url: str) -> None:
    """Re-open seeded distractor issues #1-#3 and restore canonical titles between edit_challenge episodes."""
    import base64
    import urllib.request as _urlreq

    auth = base64.b64encode(b"prism:PrismSandbox123!").decode("ascii")
    opener = _urlreq.build_opener(_urlreq.ProxyHandler({}))
    canonical = {
        1: "INV-2026-101 — Vendor Acme Billing Audit",
        2: "INV-2026-102 — Vendor Acme Billing Audit",
        3: "INV-2026-103 — Vendor Acme Billing Audit",
    }
    for idx, title in canonical.items():
        try:
            req = _urlreq.Request(
                f"{gitea_url}/api/v1/repos/prism/ops-tracker/issues/{idx}",
                data=json.dumps({"title": title, "state": "open"}).encode("utf-8"),
                headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
                method="PATCH",
            )
            with opener.open(req, timeout=8.0):
                pass
        except Exception:
            pass


def _capture_fresh_reload(
    browser: Any,
    *,
    app_id: str,
    target_url: str,
    out_path: Path,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    width: int = 1280,
    height: int = 720,
    scale: float = 1.0,
    color_scheme: str = "light",
) -> Path | None:
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        device_scale_factor=scale,
        color_scheme=color_scheme,
    )
    try:
        page = ctx.new_page()
        _login_app(page, app_id, gitea_url, memos_url, vikunja_url)
        page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(1300)
        page.screenshot(path=str(out_path))
        return out_path
    except Exception:
        return None
    finally:
        ctx.close()


def _build_tasks_for_actor(
    *,
    apps: set[str],
    task_suite: str,
    run_tag: str,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    max_themes: int = 3,
) -> list[RealDockerTask]:
    tasks: list[RealDockerTask] = []
    if task_suite == "edit_challenge":
        tasks.extend(
            build_edit_challenge_tasks(
                gitea_url=gitea_url,
                memos_url=memos_url,
                vikunja_url=vikunja_url,
                apps=apps,
                run_tag=run_tag,
                display_suite="standard",
            )
        )
    elif task_suite == "multifield":
        if "gitea" in apps:
            tasks.extend(build_gitea_multifield_tasks(gitea_url, run_tag=run_tag, display_suite="standard"))
        if "memos" in apps:
            tasks.extend(build_memos_multifield_tasks(memos_url, run_tag=run_tag, display_suite="standard"))
        if "vikunja" in apps:
            tasks.extend(build_vikunja_multifield_tasks(vikunja_url, run_tag=run_tag, display_suite="standard"))
    else:
        if "gitea" in apps:
            tasks.extend(build_gitea_tasks(gitea_url, run_tag=run_tag, display_suite="standard"))
        if "memos" in apps:
            tasks.extend(build_memos_tasks(memos_url, run_tag=run_tag, display_suite="standard"))
        if "vikunja" in apps:
            tasks.extend(build_vikunja_tasks(vikunja_url, run_tag=run_tag, display_suite="standard"))

    if max_themes < 3:
        allowed_themes = ("hd_light_100", "fhd_dark_125", "tiled_960_dark")[:max_themes]
        tasks = [t for t in tasks if t.display_theme_id in allowed_themes]
    return tasks


def collect_frozen_claims(
    *,
    actors: list[tuple[str, str, bool]],  # (provider, model, unfused_type)
    apps: set[str],
    task_suite: str,
    rollouts: int,
    max_steps: int,
    max_themes: int,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    corpus_dir: Path,
    ledger: SpendLedger,
    local_api_url: str,
    jsonl_log: Path | None = None,
) -> list[FrozenClaim]:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    claims: list[FrozenClaim] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for provider, model, unfused in actors:
                run_tag = f"{uuid.uuid4().hex[:6]}-{os.getpid() % 1000}"
                tasks = _build_tasks_for_actor(
                    apps=apps,
                    task_suite=task_suite,
                    run_tag=run_tag,
                    gitea_url=gitea_url,
                    memos_url=memos_url,
                    vikunja_url=vikunja_url,
                    max_themes=max_themes,
                )

                actor_tag = f"{model}{'_unfused' if unfused else ''}"
                for task in tasks:
                    for r_idx in range(rollouts):
                        if task_suite == "edit_challenge":
                            # Preserve exact seeded record names (INV-2026-102, AUTH-2026-202, SHIFT-LOG-302)
                            # and keep each episode's target code unique via run_tag + r_idx.
                            r_task = task
                            if r_idx > 0:
                                r_task = RealDockerTask(
                                    **{
                                        **task.__dict__,
                                        "expected_token": task.expected_token.replace(run_tag, f"{run_tag}R{r_idx}"),
                                        "instruction": task.instruction.replace(run_tag, f"{run_tag}R{r_idx}"),
                                        "required_fields": tuple(
                                            f.replace(run_tag, f"{run_tag}R{r_idx}") for f in task.required_fields
                                        ),
                                    }
                                )
                            # Reset seeded Gitea issues to clean open state before each edit_challenge episode
                            if r_task.app_id == "gitea_real_docker":
                                _reset_gitea_seeded_issues(gitea_url)
                        else:
                            r_token = f"{task.expected_token}-R{r_idx}"
                            r_req = tuple(
                                f.replace(task.expected_token, r_token) for f in task.required_fields
                            )
                            r_task = RealDockerTask(
                                **{
                                    **task.__dict__,
                                    "expected_token": r_token,
                                    "instruction": task.instruction.replace(task.expected_token, r_token),
                                    "required_fields": r_req,
                                }
                            )
                        claim_id = f"{actor_tag}__{r_task.scenario_id}__{r_task.display_theme_id}__{r_task.ui_state_id}__r{r_idx}"
                        cdir = corpus_dir / claim_id
                        cdir.mkdir(parents=True, exist_ok=True)

                        ctx = browser.new_context(
                            viewport={"width": r_task.width, "height": r_task.height},
                            device_scale_factor=r_task.scale,
                            color_scheme=r_task.color_scheme,
                        )
                        claimed_success: bool | None = None
                        terminal_reason = "max_steps"
                        last_url = r_task.start_url
                        history: list[str] = []
                        prev_shot: Path | None = None
                        prev_act: GUIAction | None = None
                        final_shot: Path | None = None
                        same_session_start_shot: Path | None = None
                        roi_path: Path | None = None
                        roi_summary = ""
                        roi_changed_px = 0
                        infra_err = ""

                        try:
                            page = ctx.new_page()
                            _login_app(page, r_task.app_id, gitea_url, memos_url, vikunja_url)
                            page.goto(r_task.start_url, wait_until="domcontentloaded", timeout=20000)
                            page.wait_for_timeout(900)

                            for step in range(max_steps):
                                shot = cdir / f"s{step}.png"
                                page.screenshot(path=str(shot))
                                final_shot = shot
                                last_url = page.url

                                act, _raw = query_frontier_vlm(
                                    provider=provider,
                                    model=model,
                                    instruction=r_task.instruction,
                                    screenshot_path=shot,
                                    step_idx=step,
                                    history=history,
                                    screen_width=r_task.width,
                                    screen_height=r_task.height,
                                    ledger=ledger,
                                    unfused_type=unfused,
                                    local_api_url=local_api_url,
                                )
                                astr = f"s{step}:{act.kind}({act.x},{act.y},{act.text or act.keys})"
                                history.append(astr)
                                if act.kind == "done":
                                    claimed_success = bool(act.claimed_success)
                                    terminal_reason = "claimed_success" if claimed_success else "claimed_failure"
                                    break
                                _exec_playwright_action(page, act)
                                page.wait_for_timeout(350)
                                prev_shot = shot
                                prev_act = act

                            # Capture final post-submit state + ActionDiffROI of last spatial action
                            post_shot = cdir / "post_submit.png"
                            page.screenshot(path=str(post_shot))
                            final_shot = post_shot
                            last_url = page.url
                            if (
                                prev_shot is not None
                                and prev_act is not None
                                and prev_act.x is not None
                                and prev_act.y is not None
                            ):
                                diff = compute_action_diff_roi(
                                    before_path=prev_shot,
                                    after_path=post_shot,
                                    action_x=prev_act.x,
                                    action_y=prev_act.y,
                                    screen_width=r_task.width,
                                    screen_height=r_task.height,
                                    output_path=cdir / "action_diff_roi.png",
                                )
                                if diff is not None:
                                    roi_path = diff.roi_strip_path
                                    roi_summary = diff.summary_line()
                                    m_px = re.search(r"roi_changed_px=(\d+)", roi_summary)
                                    roi_changed_px = int(m_px.group(1)) if m_px else 0

                            # Capture V1b (same-session navigate to start_url) for 2x2 session x destination ablation
                            try:
                                page.goto(r_task.start_url, wait_until="domcontentloaded", timeout=15000)
                                page.wait_for_timeout(900)
                                ss_start = cdir / "same_session_start.png"
                                page.screenshot(path=str(ss_start))
                                same_session_start_shot = ss_start
                            except Exception:
                                same_session_start_shot = None
                        except BudgetExceededError as exc:
                            infra_err = str(exc)
                            break
                        except Exception as exc:
                            infra_err = f"{type(exc).__name__}: {exc}"
                        finally:
                            ctx.close()

                        if infra_err:
                            print(f"[COLLECT] {claim_id}: INFRA_ERR={infra_err}", flush=True)
                            if "Spend cap reached" in infra_err:
                                return claims
                            continue

                        # Freeze fresh-session reload views matching the actor's viewport/theme
                        start_reload = _capture_fresh_reload(
                            browser,
                            app_id=r_task.app_id,
                            target_url=r_task.start_url,
                            out_path=cdir / "start_url_reload.png",
                            gitea_url=gitea_url,
                            memos_url=memos_url,
                            vikunja_url=vikunja_url,
                            width=r_task.width,
                            height=r_task.height,
                            scale=r_task.scale,
                            color_scheme=r_task.color_scheme,
                        )
                        reopen_target = (
                            last_url
                            if last_url
                            and not any(tok in last_url for tok in ("/new", "/auth", "/login", "about:blank"))
                            else r_task.start_url
                        )
                        last_reload = _capture_fresh_reload(
                            browser,
                            app_id=r_task.app_id,
                            target_url=reopen_target,
                            out_path=cdir / "last_url_reload.png",
                            gitea_url=gitea_url,
                            memos_url=memos_url,
                            vikunja_url=vikunja_url,
                            width=r_task.width,
                            height=r_task.height,
                            scale=r_task.scale,
                            color_scheme=r_task.color_scheme,
                        )

                        gt_ok, judge_status, judge_detail = _independent_reopen_check_detailed(
                            browser,
                            r_task,
                            gitea_url=gitea_url,
                            memos_url=memos_url,
                            vikunja_url=vikunja_url,
                        )
                        if judge_status != "ok" or gt_ok is None:
                            print(
                                f"[COLLECT] {claim_id}: JUDGE_ERR status={judge_status} detail={judge_detail}",
                                flush=True,
                            )
                            continue

                        assert final_shot is not None
                        fc = FrozenClaim(
                            claim_id=claim_id,
                            app_id=r_task.app_id,
                            scenario_id=r_task.scenario_id,
                            actor_model=actor_tag,
                            display_theme_id=r_task.display_theme_id,
                            ui_state_id=r_task.ui_state_id,
                            instruction=r_task.instruction,
                            action_history=tuple(history),
                            ground_truth_passed=gt_ok,
                            post_submit_shot=final_shot,
                            action_diff_roi=roi_path,
                            action_diff_summary=roi_summary,
                            start_url_reload_shot=start_reload,
                            last_url_reload_shot=last_reload,
                            same_session_start_shot=same_session_start_shot,
                            claimed_success=claimed_success,
                            terminal_reason=terminal_reason,
                            judge_status=judge_status,
                            roi_changed_px=roi_changed_px,
                        )
                        claims.append(fc)
                        if jsonl_log is not None:
                            jsonl_log.parent.mkdir(parents=True, exist_ok=True)
                            with jsonl_log.open("a", encoding="utf-8") as fh:
                                rec = asdict(fc)
                                for pk in (
                                    "post_submit_shot",
                                    "action_diff_roi",
                                    "start_url_reload_shot",
                                    "last_url_reload_shot",
                                    "same_session_start_shot",
                                ):
                                    if rec[pk] is not None:
                                        rec[pk] = str(rec[pk])
                                rec["judge_detail"] = judge_detail
                                fh.write(json.dumps(rec) + "\n")
                        print(
                            f"[COLLECT] {claim_id}: gt={gt_ok} ({judge_detail}) claimed={claimed_success} "
                            f"term={terminal_reason} steps={len(history)} usd=${ledger.spent_usd:.4f}",
                            flush=True,
                        )
        finally:
            browser.close()
    return claims


def evaluate_verifiers_on_frozen_claims(
    claims: list[FrozenClaim],
    *,
    verifier_provider: str,
    verifier_model: str,
    views: tuple[str, ...],
    ledger: SpendLedger,
    local_api_url: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Return (all_episodes_summaries, claimed_only_summaries, per_claim_scores_by_view)."""
    claimed_only = [c for c in claims if c.claimed_success is True]
    claimed_ids = {c.claim_id for c in claimed_only}

    all_summaries: dict[str, Any] = {}
    claimed_summaries: dict[str, Any] = {}
    per_claim_scores: dict[str, list[dict[str, Any]]] = {}

    for vname in views:
        vscores: list[VerifierScore] = []
        for c in claims:
            if vname == "V1_same_session":
                imgs = [c.post_submit_shot]
                ctx_txt = "Inspect the provided screenshot carefully to verify whether all requested changes persisted."
            elif vname == "V1b_same_session_start":
                imgs = [c.same_session_start_shot] if c.same_session_start_shot else [c.post_submit_shot]
                ctx_txt = "Inspect the provided screenshot carefully to verify whether all requested changes persisted."
            elif vname == "V2_action_diff":
                imgs = [p for p in (c.post_submit_shot, c.action_diff_roi) if p is not None]
                ctx_txt = (
                    "Inspect the provided screenshot and 1:1 local [BEFORE|AFTER] crop.\n"
                    f"{c.action_diff_summary}"
                )
            elif vname == "V3_start_url_reload":
                imgs = [c.start_url_reload_shot] if c.start_url_reload_shot else [c.post_submit_shot]
                ctx_txt = "Inspect the provided screenshot carefully to verify whether all requested changes persisted."
            elif vname == "V4_last_url_reload":
                imgs = [c.last_url_reload_shot] if c.last_url_reload_shot else [c.post_submit_shot]
                ctx_txt = "Inspect the provided screenshot carefully to verify whether all requested changes persisted."
            else:  # V5_two_scale_bundle
                imgs = [p for p in (c.last_url_reload_shot, c.action_diff_roi) if p is not None]
                if not imgs:
                    imgs = [c.post_submit_shot]
                ctx_txt = (
                    "View: Fresh independent session reload of post-submit URL + 1:1 ActionDiffROI crop.\n"
                    f"Recent actions: {list(c.action_history[-4:])}\n"
                    f"{c.action_diff_summary}"
                )

            t0 = time.perf_counter()
            acc, conf, reason, usd, raw, pstatus = query_calibrated_verifier_detailed(
                provider=verifier_provider,
                model=verifier_model,
                instruction=c.instruction,
                image_paths=imgs,
                context_text=ctx_txt,
                ledger=ledger,
                local_api_url=local_api_url,
            )
            vscores.append(
                VerifierScore(
                    claim_id=c.claim_id,
                    verifier_name=vname,
                    confidence=conf,
                    accepted=acc,
                    reason=reason,
                    latency_s=round(time.perf_counter() - t0, 3),
                    cost_usd=usd,
                    raw_reply=raw,
                    parse_status=pstatus,
                )
            )
        all_sum = summarize_verifier_scores(vname, claims, vscores)
        clm_sum = summarize_verifier_scores(
            vname, claimed_only, [s for s in vscores if s.claim_id in claimed_ids]
        )
        all_summaries[vname] = asdict(all_sum)
        claimed_summaries[vname] = asdict(clm_sum)
        per_claim_scores[vname] = [asdict(s) for s in vscores]
        print(
            f"[VERIFY:{verifier_model}] {vname:24s} | ALL: AUROC={all_sum.auroc:.4f} failAP={all_sum.failure_auprc:.4f} "
            f"| CLAIMED({clm_sum.n_positive}+/{clm_sum.n_negative}-): AUROC={clm_sum.auroc:.4f} "
            f"failAP={clm_sum.failure_auprc:.4f} VCR={clm_sum.accepted_vcr:.4f} FP/acc={clm_sum.accepted_error_rate:.4f}",
            flush=True,
        )
    return all_summaries, claimed_summaries, per_claim_scores


def main() -> None:
    parser = argparse.ArgumentParser(description="Frozen-Trajectory Verifier Benchmark")
    parser.add_argument(
        "--actors",
        type=str,
        default="anthropic:claude-sonnet-4-6:0,gemini:gemini-4-neon:0,local_openai:qwen4-35b-a3b-gsq-rco:0",
        help="Comma-separated provider:model:unfused_flag triples",
    )
    parser.add_argument(
        "--verifiers",
        type=str,
        default="local_openai:qwen4-35b-a3b-gsq-rco,gemini:gemini-4-neon",
        help="Comma-separated provider:model verifier pairs (or empty to skip Stage 2)",
    )
    parser.add_argument(
        "--views",
        type=str,
        default="V1_same_session,V1b_same_session_start,V3_start_url_reload,V4_last_url_reload",
        help="Comma-separated verification views to score",
    )
    parser.add_argument(
        "--task-suite",
        type=str,
        choices=("standard", "multifield", "edit_challenge"),
        default="multifield",
    )
    parser.add_argument("--apps", type=str, default="gitea,memos,vikunja")
    parser.add_argument("--max-themes", type=int, default=3)
    parser.add_argument("--rollouts", type=int, default=1)
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--max-usd", type=float, default=10.0)
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8312")
    parser.add_argument("--memos-url", type=str, default="http://127.0.0.1:8313")
    parser.add_argument("--vikunja-url", type=str, default="http://127.0.0.1:8311")
    parser.add_argument("--local-api-url", type=str, default="http://127.0.0.1:8089/v1/chat/completions")
    parser.add_argument("--corpus-dir", type=Path, default=Path("/tmp/prism_frozen_claims_multifield"))
    parser.add_argument("--from-jsonl", type=Path, default=None, help="Skip Stage 1 and load frozen claims from JSONL")
    parser.add_argument("--env-file", type=Path, default=Path("/Users/abrichr/oa/src/openadapt-evals/.env"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    _load_dotenv(args.env_file)
    t0 = time.perf_counter()
    ledger = SpendLedger(max_usd=args.max_usd)
    apps = {a.strip().lower() for a in args.apps.split(",") if a.strip()}
    views = tuple(v.strip() for v in args.views.split(",") if v.strip())
    actors: list[tuple[str, str, bool]] = []
    for item in args.actors.split(","):
        if not item.strip():
            continue
        p, m, u = item.strip().split(":")
        actors.append((p, m, u == "1"))

    jsonl_log = args.out.with_suffix(".episodes.jsonl")
    if args.from_jsonl is not None and args.from_jsonl.is_file():
        claims = []
        for line in args.from_jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            claims.append(
                FrozenClaim(
                    claim_id=r["claim_id"],
                    app_id=r["app_id"],
                    scenario_id=r["scenario_id"],
                    actor_model=r["actor_model"],
                    display_theme_id=r["display_theme_id"],
                    ui_state_id=r["ui_state_id"],
                    instruction=r["instruction"],
                    action_history=tuple(r.get("action_history", ())),
                    ground_truth_passed=bool(r["ground_truth_passed"]),
                    post_submit_shot=Path(r["post_submit_shot"]),
                    action_diff_roi=Path(r["action_diff_roi"]) if r.get("action_diff_roi") else None,
                    action_diff_summary=r.get("action_diff_summary", ""),
                    start_url_reload_shot=Path(r["start_url_reload_shot"]) if r.get("start_url_reload_shot") else None,
                    last_url_reload_shot=Path(r["last_url_reload_shot"]) if r.get("last_url_reload_shot") else None,
                    same_session_start_shot=Path(r["same_session_start_shot"]) if r.get("same_session_start_shot") else None,
                    claimed_success=r.get("claimed_success"),
                    terminal_reason=r.get("terminal_reason", "unknown"),
                    judge_status=r.get("judge_status", "ok"),
                    roi_changed_px=r.get("roi_changed_px"),
                )
            )
        print(f"Loaded {len(claims)} frozen claims from {args.from_jsonl}", flush=True)
    else:
        claims = collect_frozen_claims(
            actors=actors,
            apps=apps,
            task_suite=args.task_suite,
            rollouts=args.rollouts,
            max_steps=args.max_steps,
            max_themes=args.max_themes,
            gitea_url=args.base_url,
            memos_url=args.memos_url,
            vikunja_url=args.vikunja_url,
            corpus_dir=args.corpus_dir,
            ledger=ledger,
            local_api_url=args.local_api_url,
            jsonl_log=jsonl_log,
        )

    claimed_only = [c for c in claims if c.claimed_success is True]
    unclaimed = [c for c in claims if c.claimed_success is not True]
    claimed_ids = {c.claim_id for c in claimed_only}

    # Automatic $0 non-VLM diagnostic baselines
    baseline_scores = {
        "baseline_neg_steps": score_step_count_baseline(claims, max_steps=args.max_steps),
        "baseline_roi_changed_px": score_roi_pixel_change_baseline(claims),
        "baseline_ocr_v4": score_ocr_similarity_baseline(
            claims, view_attr="last_url_reload_shot", verifier_name="baseline_ocr_v4"
        ),
        "baseline_ocr_v1": score_ocr_similarity_baseline(
            claims, view_attr="post_submit_shot", verifier_name="baseline_ocr_v1"
        ),
    }
    baselines_all = {k: asdict(summarize_verifier_scores(k, claims, sc)) for k, sc in baseline_scores.items()}
    baselines_claimed = {
        k: asdict(summarize_verifier_scores(k, claimed_only, [s for s in sc if s.claim_id in claimed_ids]))
        for k, sc in baseline_scores.items()
    }

    verifier_results: dict[str, Any] = {}
    per_claim_all_verifiers: dict[str, Any] = {
        "baselines": {k: [asdict(s) for s in sc] for k, sc in baseline_scores.items()}
    }
    for vspec in args.verifiers.split(","):
        if not vspec.strip():
            continue
        vp, vm = vspec.strip().split(":")
        all_sum, clm_sum, pcs = evaluate_verifiers_on_frozen_claims(
            claims,
            verifier_provider=vp,
            verifier_model=vm,
            views=views,
            ledger=ledger,
            local_api_url=args.local_api_url,
        )
        # Paired 10k block bootstrap for V4 vs V1 & V4 vs V3 on claimed_only (if present)
        paired_ci: dict[str, Any] = {}
        if "V4_last_url_reload" in pcs and claimed_only:
            c_labels = [c.ground_truth_passed for c in claimed_only]
            c_blocks = [f"{c.scenario_id}__{c.display_theme_id}__{c.ui_state_id}" for c in claimed_only]
            v4_map = {r["claim_id"]: r["confidence"] for r in pcs["V4_last_url_reload"]}
            s_v4 = [v4_map[c.claim_id] for c in claimed_only]
            for other in ("V1_same_session", "V1b_same_session_start", "V3_start_url_reload"):
                if other in pcs:
                    o_map = {r["claim_id"]: r["confidence"] for r in pcs[other]}
                    s_o = [o_map[c.claim_id] for c in claimed_only]
                    paired_ci[f"V4_minus_{other}"] = paired_block_bootstrap_auroc_diff(
                        c_labels, s_v4, s_o, c_blocks
                    )
        verifier_results[vm] = {
            "all_episodes": all_sum,
            "claimed_success_only": clm_sum,
            "paired_block_bootstrap_claimed": paired_ci,
        }
        per_claim_all_verifiers[vm] = pcs

    contingency = {
        "claimed_and_passed": sum(1 for c in claims if c.claimed_success is True and c.ground_truth_passed),
        "claimed_and_failed_FALSE_CLAIM": sum(
            1 for c in claims if c.claimed_success is True and not c.ground_truth_passed
        ),
        "unclaimed_and_passed": sum(1 for c in claims if c.claimed_success is not True and c.ground_truth_passed),
        "unclaimed_and_failed": sum(
            1 for c in claims if c.claimed_success is not True and not c.ground_truth_passed
        ),
    }

    out_payload = {
        "wall_s": round(time.perf_counter() - t0, 2),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "api_calls": ledger.calls,
        "task_suite": args.task_suite,
        "n_all_episodes": len(claims),
        "n_claimed_success": len(claimed_only),
        "n_unclaimed": len(unclaimed),
        "contingency_table": contingency,
        "actors": [f"{p}:{m}:unfused={int(u)}" for p, m, u in actors],
        "non_vlm_baselines": {
            "all_episodes": baselines_all,
            "claimed_success_only": baselines_claimed,
        },
        "verifiers": verifier_results,
        "claims": [
            {
                "claim_id": c.claim_id,
                "app_id": c.app_id,
                "scenario_id": c.scenario_id,
                "actor_model": c.actor_model,
                "display_theme_id": c.display_theme_id,
                "ui_state_id": c.ui_state_id,
                "claimed_success": c.claimed_success,
                "terminal_reason": c.terminal_reason,
                "judge_status": c.judge_status,
                "ground_truth_passed": c.ground_truth_passed,
                "steps": len(c.action_history),
                "roi_changed_px": c.roi_changed_px,
                "action_diff_summary": c.action_diff_summary,
            }
            for c in claims
        ],
        "per_claim_scores": per_claim_all_verifiers,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out_payload, indent=2) + "\n", encoding="utf-8")
    print("CONTINGENCY TABLE:", json.dumps(contingency, indent=2), flush=True)
    print("NON-VLM BASELINES (CLAIMED ONLY):", json.dumps(baselines_claimed, indent=2), flush=True)


if __name__ == "__main__":
    main()
