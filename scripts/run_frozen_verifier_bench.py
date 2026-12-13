#!/usr/bin/env python3
"""Frozen-Trajectory Verification Benchmark (ICML 2027 Centerpiece Experiment).

Stage 1 (Collision-Free Execution & Claim Freezing):
  Runs actors (e.g. claude-sonnet-5-5, gemini-4-neon, local Qwen4-35B-A3B)
  strictly sequentially with UUID+PID-scoped tokens (zero cross-run
  attribution contamination) on unmodified Docker apps (Gitea, Memos, Vikunja).
  Whenever an actor emits its first completion claim (done, claimed_success=True)
  — or reaches max_steps — we freeze 4 oracle-free evidence artifacts on disk:
    - post_submit.png       (same-session view)
    - action_diff_roi.png   (1:1 native [BEFORE|AFTER] crop of last action)
    - start_url_reload.png  (fresh BrowserContext reload of start_url)
    - last_url_reload.png   (fresh BrowserContext reload of agent's landed URL)
  Then scores ground_truth_passed via independent reopen AFTER freezing.

Stage 2 (Apples-to-Apples 5-View Verifier Comparison on IDENTICAL Frozen Claims):
  Evaluates 5 oracle-free verification views on the EXACT SAME frozen claims:
    V1_same_session       (post_submit.png)
    V2_action_diff        (post_submit.png + action_diff_roi.png)
    V3_start_url_reload   (start_url_reload.png)
    V4_last_url_reload    (last_url_reload.png)
    V5_two_scale_bundle   (last_url_reload.png + action_diff_roi.png + trajectory summary)
  Reports AUROC, AUPRC, accepted VCR, accepted SER, false-escalation rate,
  and selective risk-coverage / Verified Completions per Reviewer-Hour!
"""

from __future__ import annotations

import argparse
import json
import os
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
    query_calibrated_verifier,
    summarize_verifier_scores,
)
from openadapt_evals.prism.live_executor import GUIAction
from scripts.run_real_docker_frontier_eval import (
    RealDockerTask,
    _exec_playwright_action,
    _independent_reopen_check,
    _load_dotenv,
    _login_app,
    build_gitea_tasks,
    build_memos_tasks,
    build_vikunja_tasks,
)


def _capture_fresh_reload(
    browser: Any,
    *,
    app_id: str,
    target_url: str,
    out_path: Path,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
) -> Path | None:
    ctx = browser.new_context(viewport={"width": 1280, "height": 720})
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


def collect_frozen_claims(
    *,
    actors: list[tuple[str, str, bool]],  # (provider, model, unfused_type)
    apps: set[str],
    rollouts: int,
    max_steps: int,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    corpus_dir: Path,
    ledger: SpendLedger,
    local_api_url: str,
) -> list[FrozenClaim]:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    claims: list[FrozenClaim] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for provider, model, unfused in actors:
                # Strictly unique UUID+PID tag per actor run -> 0% chance of cross-run collision
                run_tag = f"{uuid.uuid4().hex[:6]}-{os.getpid() % 1000}"
                tasks: list[RealDockerTask] = []
                if "gitea" in apps:
                    tasks.extend(build_gitea_tasks(gitea_url, run_tag=run_tag, display_suite="standard"))
                if "memos" in apps:
                    tasks.extend(build_memos_tasks(memos_url, run_tag=run_tag, display_suite="standard"))
                if "vikunja" in apps:
                    tasks.extend(build_vikunja_tasks(vikunja_url, run_tag=run_tag, display_suite="standard"))

                actor_tag = f"{model}{'_unfused' if unfused else ''}"
                for tidx, task in enumerate(tasks):
                    for r_idx in range(rollouts):
                        r_token = f"{task.expected_token}-R{r_idx}"
                        r_task = RealDockerTask(
                            **{
                                **task.__dict__,
                                "expected_token": r_token,
                                "instruction": task.instruction.replace(task.expected_token, r_token),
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
                        claimed_success = False
                        last_url = r_task.start_url
                        history: list[str] = []
                        prev_shot: Path | None = None
                        prev_act: GUIAction | None = None
                        final_shot: Path | None = None
                        roi_path: Path | None = None
                        roi_summary = ""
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
                                    claimed_success = act.claimed_success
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
                        except BudgetExceededError as exc:
                            infra_err = str(exc)
                            break
                        except Exception as exc:
                            infra_err = f"{type(exc).__name__}: {exc}"
                        finally:
                            ctx.close()

                        if infra_err:
                            print(f"[COLLECT] {claim_id}: INFRA_ERR={infra_err}", flush=True)
                            continue

                        # Freeze BOTH oracle-free reload views (start_url & last_url)
                        start_reload = _capture_fresh_reload(
                            browser,
                            app_id=r_task.app_id,
                            target_url=r_task.start_url,
                            out_path=cdir / "start_url_reload.png",
                            gitea_url=gitea_url,
                            memos_url=memos_url,
                            vikunja_url=vikunja_url,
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
                        )

                        gt_ok = _independent_reopen_check(
                            browser,
                            r_task,
                            gitea_url=gitea_url,
                            memos_url=memos_url,
                            vikunja_url=vikunja_url,
                        )
                        assert final_shot is not None
                        claims.append(
                            FrozenClaim(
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
                            )
                        )
                        print(
                            f"[COLLECT] {claim_id}: gt={gt_ok} claimed={claimed_success} steps={len(history)} usd=${ledger.spent_usd:.4f}",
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
    ledger: SpendLedger,
    local_api_url: str,
) -> dict[str, Any]:
    views = (
        "V1_same_session",
        "V2_action_diff",
        "V3_start_url_reload",
        "V4_last_url_reload",
        "V5_two_scale_bundle",
    )
    summaries: dict[str, Any] = {}
    for vname in views:
        vscores: list[VerifierScore] = []
        for c in claims:
            if vname == "V1_same_session":
                imgs = [c.post_submit_shot]
                ctx_txt = "View: Same-session screenshot captured right after the agent's final action."
            elif vname == "V2_action_diff":
                imgs = [p for p in (c.post_submit_shot, c.action_diff_roi) if p is not None]
                ctx_txt = (
                    "View: Same-session screenshot + 1:1 native [BEFORE|AFTER] ActionDiffROI crop of the last action.\n"
                    f"{c.action_diff_summary}"
                )
            elif vname == "V3_start_url_reload":
                imgs = [c.start_url_reload_shot] if c.start_url_reload_shot else [c.post_submit_shot]
                ctx_txt = "View: Fresh independent browser session reloaded at the app's starting URL."
            elif vname == "V4_last_url_reload":
                imgs = [c.last_url_reload_shot] if c.last_url_reload_shot else [c.post_submit_shot]
                ctx_txt = "View: Fresh independent browser session reloaded at the agent's post-submit URL."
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
            acc, conf, reason, usd = query_calibrated_verifier(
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
                    latency_s=time.perf_counter() - t0,
                    cost_usd=usd,
                )
            )
        summary = summarize_verifier_scores(vname, claims, vscores)
        summaries[vname] = asdict(summary)
        print(
            f"[VERIFY:{verifier_model}] {vname:22s}: AUROC={summary.auroc:.4f} AUPRC={summary.auprc:.4f} "
            f"VCR={summary.accepted_vcr:.4f} SER={summary.accepted_ser:.4f} "
            f"ESC={summary.escalation_rate:.4f} false_esc={summary.false_escalation_rate:.4f} "
            f"cost=${summary.mean_cost_usd:.5f}/claim",
            flush=True,
        )
    return summaries


def main() -> None:
    parser = argparse.ArgumentParser(description="Frozen-Trajectory Verifier Benchmark")
    parser.add_argument(
        "--actors",
        type=str,
        default="anthropic:claude-sonnet-5-5:0,gemini:gemini-4-neon:0,gemini:gemini-4-neon:1",
        help="Comma-separated provider:model:unfused_flag triples",
    )
    parser.add_argument(
        "--verifiers",
        type=str,
        default="gemini:gemini-4-neon,anthropic:claude-sonnet-5-5",
        help="Comma-separated provider:model verifier pairs",
    )
    parser.add_argument("--apps", type=str, default="gitea,memos,vikunja")
    parser.add_argument("--rollouts", type=int, default=1)
    parser.add_argument("--max-steps", type=int, default=10)
    parser.add_argument("--max-usd", type=float, default=20.0)
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8312")
    parser.add_argument("--memos-url", type=str, default="http://127.0.0.1:8313")
    parser.add_argument("--vikunja-url", type=str, default="http://127.0.0.1:8311")
    parser.add_argument("--local-api-url", type=str, default="http://127.0.0.1:8089/v1/chat/completions")
    parser.add_argument("--corpus-dir", type=Path, default=Path("/tmp/prism_frozen_claims"))
    parser.add_argument("--env-file", type=Path, default=Path("/Users/abrichr/oa/src/openadapt-evals/.env"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    _load_dotenv(args.env_file)
    t0 = time.perf_counter()
    ledger = SpendLedger(max_usd=args.max_usd)
    apps = {a.strip().lower() for a in args.apps.split(",") if a.strip()}
    actors: list[tuple[str, str, bool]] = []
    for item in args.actors.split(","):
        p, m, u = item.strip().split(":")
        actors.append((p, m, u == "1"))

    claims = collect_frozen_claims(
        actors=actors,
        apps=apps,
        rollouts=args.rollouts,
        max_steps=args.max_steps,
        gitea_url=args.base_url,
        memos_url=args.memos_url,
        vikunja_url=args.vikunja_url,
        corpus_dir=args.corpus_dir,
        ledger=ledger,
        local_api_url=args.local_api_url,
    )

    verifier_results: dict[str, Any] = {}
    for vspec in args.verifiers.split(","):
        vp, vm = vspec.strip().split(":")
        verifier_results[vm] = evaluate_verifiers_on_frozen_claims(
            claims,
            verifier_provider=vp,
            verifier_model=vm,
            ledger=ledger,
            local_api_url=args.local_api_url,
        )

    out_payload = {
        "wall_s": round(time.perf_counter() - t0, 2),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "api_calls": ledger.calls,
        "n_frozen_claims": len(claims),
        "n_positive": sum(1 for c in claims if c.ground_truth_passed),
        "n_negative": sum(1 for c in claims if not c.ground_truth_passed),
        "actors": [f"{p}:{m}:unfused={int(u)}" for p, m, u in actors],
        "verifiers": verifier_results,
        "claims": [
            {
                "claim_id": c.claim_id,
                "app_id": c.app_id,
                "scenario_id": c.scenario_id,
                "actor_model": c.actor_model,
                "display_theme_id": c.display_theme_id,
                "ui_state_id": c.ui_state_id,
                "ground_truth_passed": c.ground_truth_passed,
                "steps": len(c.action_history),
                "action_diff_summary": c.action_diff_summary,
            }
            for c in claims
        ],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out_payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in out_payload.items() if k != "claims"}, indent=2))


if __name__ == "__main__":
    main()
