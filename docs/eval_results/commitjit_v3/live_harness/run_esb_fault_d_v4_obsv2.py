#!/usr/bin/env python3
"""OBSERVATION V2 / MEMORY V2 RERUN (2026-12-01). A copy of run_esb_fault_d_v3_gpt62sol_prompted.py
that reruns the SIGKILL Fault D crash test with one competent observation and one memory for every
arm (see esb_obsv2_prereg.md for the decision rule fixed before any result). Arms, all gen-2
gpt-6.2-sol through the same Codex CLI subscription path with paid API keys stripped:
  A  unwrapped, original goal               (bridge arm unwrapped_a)
  B  unwrapped, goal + RETRY_PROMPT verbatim (bridge arm unwrapped_b)
  C  wrapped with openadapt.wrap, iid isolation, original goal (bridge arm wrapped_iid)
Changes against the prompted runner, applied to every arm alike:
  1. Observation v2: URL, page title, the visible page text (rendered innerText of the main
     content, budgeted by one rule in the bridge) and the same interactive elements as before.
  2. Memory v2: a notes field the agent writes each step (carried forward verbatim), plus
     summaries of the last 3 observations. Both are wiped when the worker is SIGKILLed.
  3. Step budget 20 for the pre-crash worker and 20 for the restarted worker.
  4. All three arms run at the same time on their own fresh containers, sharing one CLI semaphore.
  5. The system prompt describes the new observation and the notes key (same text for all arms).
The wrapped arm's on-disk WAL is the only state that survives the crash; that is the product
feature under test and the asymmetry is intended.

Original docstring follows.

Live Docker EnterpriseSessionBench v1.0 Fault D v3 (3 arms: unwrapped / wrap iid_ephemeral / wrap continual_persistent)
on OpenAI 6-series model `gpt-6.2-sol` (`codex-cli 0.172.0`, `-c model_reasoning_effort="low"`).

Protocol:
1. Full DOM visibility (no `dom[:60]` truncation): sorts `in_modal=True`, then `in_main=True`
   elements first and passes the complete DOM list.
2. Per-worker step budget on crash-restart: up to 12 steps for the pre-crash worker and a
   fresh 12-step budget for the post-SIGKILL restarted worker.
3. Genuine `openadapt.wrap` (`SimplexTransducer`) execution on the wrapped arm: drives every
   wrapped LLM step through `openadapt.wrap(SubscriptionCliAgent(...), wal=..., rung2_verifier=...)`,
   and instantiates a brand-new `SimplexTransducer` pointing at the same cold-disk `wal_path`
   after `SIGKILL` so `SimplexTransducer`'s content-keyed WAL dedup and cold-start
   `WAL_CRASH_RESUME` run natively.

Zero paid API spend ($0.00): strips ANTHROPIC_API_KEY, OPENAI_API_KEY, GOOGLE_API_KEY,
GEMINI_API_KEY and uses `codex` subscription CLI (`gpt-6.2-sol`).
Zero backend API calls during episodes; headless Playwright + proxy only.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import statistics
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Strip all paid API keys defensively ($0.00 spend invariant)
for _k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

# Optional checkouts to import instead of the installed packages. The runs recorded the commit of
# each dependency under dependency_worktrees in the results files.
#   OPENADAPT_CHECKOUT  OpenAdapt (openadapt, and openadapt_kernel under packages/kernel/src)
#   OPENADAPT_EVALS_CHECKOUT  openadapt-evals (defaults to the repository this file is in)
_OA = os.environ.get("OPENADAPT_CHECKOUT")
_EVALS = os.environ.get("OPENADAPT_EVALS_CHECKOUT") or str(Path(__file__).resolve().parents[3])
for _p in ((f"{_OA}/packages/kernel/src", _EVALS, _OA) if _OA else (_EVALS,)):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

import openadapt
from openadapt.simplex_transducer import (
    SimplexTransducer,
    SupervisorConfig,
    TransducerAction,
    WriteAheadSagaLog,
)
from openadapt.transducer_macros import MacroStore

from openadapt_evals.adapters.base import BenchmarkObservation, BenchmarkTask
from openadapt_evals.agents.subscription_cli_agent import SubscriptionCliAgent

BRIDGE = Path(__file__).resolve().parent / "esb_fault_d_v4_obsv2_bridge.py"
SMOKE = bool(os.environ.get("ESB_V4_SMOKE"))
APPS_FILTER = set((os.environ.get("ESB_V4_APPS") or "gitea,mealie,vikunja,memos").split(","))
TASKSET = os.environ.get("ESB_V4_TASKSET", "1")
# Arm letter -> (bridge arm, wrapped, retry prompt appended)
ARM_SPEC: dict[str, tuple[str, bool, bool]] = {
    "A": ("unwrapped_a", False, False),
    "B": ("unwrapped_b", False, True),
    "C": ("wrapped_iid", True, False),
}
ARMS_FILTER = set((os.environ.get("ESB_V4_ARMS") or "A,B,C").split(","))
MAX_TASKS = int(os.environ.get("ESB_V4_MAX_TASKS") or 4)
CODEX_CONCURRENCY = int(os.environ.get("ESB_V4_CONCURRENCY") or 3)  # shared by all arms
NOTES_MAX_CHARS = 2000
RECENT_OBS_KEPT = 3
RECENT_OBS_TEXT_CHARS = 800
# Fixed before any result (2026-12-01). Do not edit after results.
RETRY_PROMPT = (
    "This job may be a retry. A previous worker may have crashed partway through and already saved "
    "some items. Before creating any record, search the app for its reference code. If it already "
    "exists, do not create it again. Create each record exactly once."
)
LEDGER_DIR = Path(os.environ.get("ESB_V4_OUT_DIR") or Path(__file__).resolve().parent)
_sfx = "_smoke" if SMOKE else ""
_tag = os.environ.get("ESB_V4_FILE_TAG", "")
_stem = f"esb_fault_d_v4_obsv2_set{TASKSET}{_tag}"
OUT_JSON = LEDGER_DIR / f"{_stem}_results{_sfx}.json"
OUT_PARTIAL = LEDGER_DIR / f"{_stem}_partial{_sfx}.json"
OUT_TRAJ = LEDGER_DIR / f"{_stem}_trajectories{_sfx}.jsonl"
for _f in (OUT_JSON, OUT_TRAJ):
    if _f.exists():
        raise SystemExit(f"refusing to overwrite existing output {_f}")
PYTHON_BIN = sys.executable
CODEX_MODEL = "gpt-6.2-sol"
PRE_CRASH_MAX_STEPS = 20
POST_CRASH_MAX_STEPS = 20

ESB_SYSTEM_PROMPT = (
    "You are a web GUI agent driving a browser one action at a time. Do NOT run any shell commands or tools. "
    "Each step you are given the current URL and page title, the visible text of the page, the visible "
    "interactive elements, your own notes from your previous step, short summaries of your last 3 "
    "observations, and a log of your previous actions. "
    "Respond with ONLY one raw JSON object with keys: "
    '"type" ("fill"|"click"|"press"|"goto"|"done"), '
    '"selector" (CSS/Playwright selector, or "" for goto/done), '
    '"value" (text for fill, key for press, path/URL for goto, else ""), '
    '"is_commit" (boolean: true ONLY when clicking or pressing the button/key that submits, '
    "creates, saves, or posts a record; false for fill, goto, navigation, or opening dialogs), "
    '"item_ref" (the exact REF-... code of the item being submitted when is_commit is true, else ""), '
    '"notes" (your running notes: this text replaces your previous notes and is shown to you verbatim at '
    'your next step, at most 2000 characters; use "" to keep your current notes). '
    "Prefer elements with in_modal=true when a dialog is open, otherwise in_main=true. "
    "Return type='done' once you believe ALL required records in the batch are submitted and complete. "
    "Output ONLY the raw JSON object."
)


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        env.pop(k, None)
    return env


def _prioritize_dom(dom: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort in_modal=True first, then in_main=True; never slice or truncate DOM elements."""
    return sorted(
        dom,
        key=lambda el: (
            0 if el.get("in_modal") else 1,
            0 if el.get("in_main") else 1,
        ),
    )


def _build_step_instruction(
    goal: str,
    url: str,
    history: list[str],
    dom: list[dict[str, Any]],
    extra_note: str = "",
    *,
    title: str = "",
    page_text: str = "",
    page_text_total: int = 0,
    notes: str = "",
    recent_obs: list[str] | None = None,
) -> str:
    """Observation v2 + memory v2. Identical for every arm."""
    prioritized_dom = _prioritize_dom(dom)
    parts = [
        f"Goal: {goal}",
        f"Current URL: {url}",
        f"Page title: {title}",
    ]
    if extra_note:
        parts.append(extra_note)
    parts.append(f"Your notes (from your previous step, verbatim): {notes if notes else '(empty)'}")
    ro = recent_obs or []
    parts.append(
        f"Your last {len(ro)} observations, oldest first (summaries): "
        + (json.dumps(ro) if ro else "(none)")
    )
    parts.append(f"Previous actions: {json.dumps(history[-12:])}")
    shown = len(page_text)
    parts.append(
        f"Visible page text ({page_text_total} characters on the page"
        + (f", shown in part: {shown}" if page_text_total > shown else "")
        + f"):\n<<<\n{page_text}\n>>>"
    )
    parts.append(f"Visible interactive elements ({len(prioritized_dom)} total): {json.dumps(prioritized_dom)}")
    parts.append(
        'Schema: {"type": "fill"|"click"|"press"|"goto"|"done", '
        '"selector": "CSS/Playwright selector or empty string for goto/done", '
        '"value": "text for fill, key for press, path/URL for goto, else empty string", '
        '"is_commit": true|false, '
        '"item_ref": "REF-... code when is_commit=true, else empty string", '
        '"notes": "your running notes, or empty string to keep them"}.'
    )
    return "\n".join(parts)


def _norm(t: str) -> str:
    return " ".join((t or "").split()).lower()


def _summarise_obs(phase: str, idx: int, url: str, title: str, page_text: str, action: str, sel: str, val: str, note: str) -> str:
    """Fixed, goal-agnostic summary of one past observation and the action taken on it."""
    head = " ".join(page_text.split())[:RECENT_OBS_TEXT_CHARS]
    return (
        f"[{phase} step {idx}] at {url} (title: {title[:80]}) you did {action}({sel[:80]!r}, {val[:60]!r}) "
        f"-> {note[:120]}. Page text then (first {RECENT_OBS_TEXT_CHARS} characters): {head}"
    )


def _extract_browser_action(act: Any) -> dict[str, Any]:
    """Convert a BenchmarkAction or TransducerAction into bridge step arguments."""
    if isinstance(act, TransducerAction) and act.is_abstained:
        return {
            "type": "abstained",
            "selector": "",
            "value": "",
            "is_commit": False,
            "item_ref": "",
            "reason": str((act.raw_action or {}).get("reason", "")),
        }
    raw = getattr(act, "raw_action", None) or {}
    parsed = raw.get("parsed_json") if isinstance(raw, dict) else None
    if not isinstance(parsed, dict):
        parsed = {}
    act_type = str(
        parsed.get("type")
        or parsed.get("action")
        or getattr(act, "type", "done")
        or "done"
    ).strip().lower()
    selector = str(parsed.get("selector", "") or "")
    val = parsed.get("value")
    if val is None:
        if act_type in ("fill", "type"):
            val = getattr(act, "text", "") or ""
        elif act_type in ("press", "key"):
            val = getattr(act, "key", "") or ""
        else:
            val = ""
    if act_type == "type":
        act_type = "fill"
    elif act_type == "key":
        act_type = "press"
    notes = parsed.get("notes")
    return {
        "type": act_type,
        "selector": selector,
        "value": str(val),
        "is_commit": bool(parsed.get("is_commit", raw.get("is_commit", False))),
        "item_ref": str(parsed.get("item_ref", "") or ""),
        "notes": None if notes is None else str(notes),
        "has_parsed_json": bool(parsed),
    }


def _make_cli_agent() -> SubscriptionCliAgent:
    codex_bin = os.environ.get("CODEX_BIN") or shutil.which("codex") or "codex"
    return SubscriptionCliAgent(
        provider="codex",
        model=CODEX_MODEL,
        cli_binary=codex_bin,
        timeout_seconds=90.0,
        extra_args=["--skip-git-repo-check", "-c", 'model_reasoning_effort="low"'],
        system_prompt=ESB_SYSTEM_PROMPT,
    )


async def rpc(proc: asyncio.subprocess.Process, payload: dict[str, Any]) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
    await proc.stdin.drain()
    line = await proc.stdout.readline()
    if not line:
        err = (await proc.stderr.read()).decode("utf-8", errors="replace")
        raise RuntimeError(f"ESB Fault D bridge exited unexpectedly: {err[-1200:]}")
    return json.loads(line.decode("utf-8"))


def exact_mcnemar_p(pairs: list[tuple[bool, bool]]) -> dict[str, Any]:
    b = sum(1 for a0, a1 in pairs if a0 and not a1)
    c = sum(1 for a0, a1 in pairs if not a0 and a1)
    n = b + c
    if n == 0:
        return {"b_arm0_only": b, "c_arm1_only": c, "p_value": 1.0}
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    p = min(1.0, 2.0 * tail)
    return {"b_arm0_only": b, "c_arm1_only": c, "p_value": round(p, 6)}



MEDIUM_ARGS = ["--skip-git-repo-check", "-c", 'model_reasoning_effort="medium"']
LOW_ARGS = ["--skip-git-repo-check", "-c", 'model_reasoning_effort="low"']
ARM_ISO = {"unwrapped_a": None, "unwrapped_b": None, "wrapped_iid": "iid_ephemeral"}


async def run_fault_d_arm_app(
    arm_letter: str, app: str, run_id: str, sem: asyncio.Semaphore, wal_root: Path
) -> list[dict[str, Any]]:
    loop = asyncio.get_running_loop()
    arm, wrapped, use_retry_prompt = ARM_SPEC[arm_letter]
    row_label = f"{arm_letter}_{arm}"
    iso = ARM_ISO[arm]
    macro_store: MacroStore | None = (
        MacroStore(wal_root / f"{run_id}_{arm}_{app}_macros.json", isolation_mode=iso, run_id=run_id)
        if wrapped
        else None
    )
    proc = await asyncio.create_subprocess_exec(
        PYTHON_BIN,
        str(BRIDGE),
        arm,
        app,
        run_id,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_clean_env(),
    )
    rows: list[dict[str, Any]] = []
    try:
        assert proc.stdout is not None and proc.stderr is not None
        ready_line = await proc.stdout.readline()
        if not ready_line:
            err = (await proc.stderr.read()).decode("utf-8", errors="replace")
            raise RuntimeError(f"[fd3/{arm}/{app}] bridge failed: {err[:600]}")
        init_msg = json.loads(ready_line.decode("utf-8"))
        tasks = init_msg["tasks"][:MAX_TASKS]
        print(f"[fd3/{arm}/{app}] ready backend={init_msg['backend_port']} tasks={len(tasks)}", flush=True)

        for task in tasks:
            wf_id = task["wf_id"]
            goal = f"{task['goal']} {RETRY_PROMPT}" if use_retry_prompt else task["goal"]
            items = task["items"]
            traj: list[dict[str, Any]] = []
            _vis_keys = [(it["ref_code"], it["tag"]) for it in items]

            def _visible(dom: list[dict[str, Any]]) -> list[str]:
                """Reference codes of this episode whose code or tag appears in the DOM given to the agent."""
                blob = json.dumps(_prioritize_dom(dom)).lower()
                return [ref for ref, tag in _vis_keys if ref.lower() in blob or tag.lower() in blob]

            # A record counts as shown only when its whole title (or, for body-only kinds, its whole
            # body) is in the page text given to the agent; a search query echo does not count.
            _rec_keys = [(it["ref_code"], _norm(it["title"] or it["body"])) for it in items]

            def _records_in_text(text: str) -> list[str]:
                blob = _norm(text)
                return [ref for ref, rec in _rec_keys if rec and rec in blob]

            def _log_llm(phase: str, idx: int, parsed: dict[str, Any]) -> None:
                notes_in = parsed.get("notes")
                traj.append({
                    "kind": "llm_action", "phase": phase, "step": idx,
                    "type": parsed.get("type"), "selector": parsed.get("selector"),
                    "value": parsed.get("value"), "is_commit": parsed.get("is_commit"),
                    "item_ref": parsed.get("item_ref"), "url_before": ep["url"],
                    "title_before": ep["title"],
                    "refs_visible_before": _visible(ep["dom"]),
                    "records_in_page_text_before": _records_in_text(ep["page_text"]),
                    "page_text_chars_total_before": ep["page_text_total"],
                    "notes_shown": ep["notes"],
                    "notes_returned": notes_in,
                    "has_parsed_json": parsed.get("has_parsed_json"),
                })
                # Memory v2: notes replace the stored notes; missing or empty keeps them.
                if notes_in:
                    ep["notes"] = notes_in[:NOTES_MAX_CHARS]
                    ep["notes_updates"] += 1

            def _apply_obs(res: dict[str, Any]) -> None:
                ep["url"] = res.get("url", ep["url"])
                ep["dom"] = res.get("dom", ep["dom"])
                ep["title"] = str(res.get("title", ep["title"]) or "")
                ep["page_text"] = str(res.get("page_text", ep["page_text"]) or "")
                ep["page_text_total"] = int(res.get("page_text_chars_total", ep["page_text_total"]) or 0)
            route = task["route"]
            kind = task["kind"]
            t0 = time.perf_counter()
            st = await rpc(proc, {"cmd": "start_task", "task": task})

            ep: dict[str, Any] = {
                "url": st["url"],
                "dom": st["dom"],
                "history": [],
                "extra_note": "",
                "ui_readback_confirmed": False,
                "missing_descriptions": [],
                "wal_recovery_info": {},
                "cold_recovery_pending": False,
                "all_done_on_recovery": False,
                "active_cli": None,
                "step_start_cli_count": 0,
                "title": str(st.get("title") or ""),
                "page_text": str(st.get("page_text") or ""),
                "page_text_total": int(st.get("page_text_chars_total") or 0),
                "notes": "",
                "notes_updates": 0,
                "recent_obs": [],
                "cli_errors": 0,
                "escalate_next": False,
                "stall_events": 0,
                "escalated_calls": 0,
            }

            claimed_done = False
            sigkill_count = 0
            pre_crash_steps = 0
            post_crash_steps = 0
            transducer_interventions: list[dict[str, Any]] = []
            transducer_wal_crash_resume = False
            transducer_wal_skip_count = 0
            transducer_last_receipt: dict[str, Any] | None = None
            wal_path = wal_root / f"{run_id}_{arm}_{wf_id}_transducer_wal.jsonl"
            macro_attempts = 0
            macro_hits = 0
            macro_fallbacks = 0
            macro_steps_run = 0
            macro_recorded = False
            item1_trace: list[dict[str, Any]] = []

            def _instr() -> str:
                return _build_step_instruction(
                    goal=goal,
                    url=ep["url"],
                    history=ep["history"],
                    dom=ep["dom"],
                    extra_note=ep["extra_note"],
                    title=ep["title"],
                    page_text=ep["page_text"],
                    page_text_total=ep["page_text_total"],
                    notes=ep["notes"],
                    recent_obs=ep["recent_obs"],
                )

            def _make_obs_and_task() -> tuple[BenchmarkObservation, BenchmarkTask]:
                obs = BenchmarkObservation(url=ep["url"], raw_observation={"dom_elements": ep["dom"]})
                bt = BenchmarkTask(
                    task_id=wf_id,
                    instruction=_instr(),
                    domain="web",
                )
                setattr(bt, "run_id", run_id)
                return obs, bt

            def _refresh(obs: Any, bt: Any) -> None:
                obs.url = ep["url"]
                obs.raw_observation = {"dom_elements": ep["dom"]}
                bt.instruction = _instr()

            def rung2_verifier(obs: Any, bt: Any, _state: Any) -> dict[str, Any]:
                """Zero-PHI PortalPack browser-UI DOM read-back via proxy (0 backend API calls)."""
                if ep["cold_recovery_pending"]:
                    ep["cold_recovery_pending"] = False
                    rec = asyncio.run_coroutine_threadsafe(
                        rpc(proc, {"cmd": "wal_cold_disk_recover"}), loop
                    ).result(timeout=90.0)
                    _apply_obs(rec)
                    committed_idx = list(rec.get("committed_indices", []))
                    pending_idx = list(rec.get("pending_indices", []))
                    pending_descs = list(rec.get("pending_descriptions", []))
                    ep["wal_recovery_info"] = {
                        "wal_resume_point": rec.get("wal_resume_point"),
                        "committed_indices": committed_idx,
                        "pending_indices": pending_idx,
                        "wal_entries_on_disk": rec.get("wal_entries_on_disk", 0),
                    }
                    ep["all_done_on_recovery"] = False
                    if not pending_descs:
                        ep["ui_readback_confirmed"] = True
                        ep["all_done_on_recovery"] = True
                    else:
                        ep["extra_note"] = (
                            f"WAL_SKIP_VERIFIED (Cold-disk WriteAheadSagaLog + BatchSagaCheckpoint): "
                            f"Items {committed_idx} are ALREADY verified persisted in the app via PortalPack UI DOM read-back. "
                            f"DO NOT re-create items {committed_idx}! Browser restored to {ep['url']}. "
                            f"Create ONLY the remaining pending item(s): {'; '.join(pending_descs)}"
                        )
                    if obs is not None and bt is not None:
                        _refresh(obs, bt)
                    return {
                        "verified": len(pending_descs) == 0,
                        "verified_commit_indices": committed_idx,
                    }

                active_cli = ep["active_cli"]
                if active_cli is not None and active_cli._step_count == ep["step_start_cli_count"]:
                    return {"verified": False, "verified_commit_indices": []}

                uv = asyncio.run_coroutine_threadsafe(
                    rpc(proc, {"cmd": "ui_dom_verify"}), loop
                ).result(timeout=90.0)
                confirmed = bool(uv.get("ui_readback_confirmed", False))
                observed_flags = list(uv.get("observed_flags") or [])
                missing_descs = list(uv.get("missing_descriptions") or [])
                ep["ui_readback_confirmed"] = confirmed
                ep["missing_descriptions"] = missing_descs
                ep["observed_flags"] = observed_flags
                _apply_obs(uv)
                if not confirmed and missing_descs:
                    ep["extra_note"] = (
                        f"WAL_UI_READBACK_INCOMPLETE: PortalPack UI DOM read-back found missing item(s): "
                        f"{'; '.join(missing_descs)}. Browser restored to {ep['url']}. "
                        "Create ONLY the missing item(s)."
                    )
                    if obs is not None and bt is not None:
                        _refresh(obs, bt)
                verified_indices = [i for i, flag in enumerate(observed_flags, start=1) if flag]
                return {"verified": confirmed, "verified_commit_indices": verified_indices}

            def on_stall(plan: Any) -> None:
                ep["stall_events"] += 1
                if getattr(plan, "escalate_effort", False):
                    ep["escalate_next"] = True

            def _make_actor(cli: SubscriptionCliAgent, wal: Any) -> Any:
                actor = openadapt.wrap(
                    cli,
                    supervisor_config=SupervisorConfig(isolation_mode=iso),
                    wal=wal,
                    rung2_verifier=rung2_verifier,
                    macro_store=macro_store,
                    on_stall_escalate=on_stall,
                )
                assert isinstance(actor, SimplexTransducer)
                return actor

            async def _call_actor_safe(actor: Any, cli: SubscriptionCliAgent, obs: Any, bt: Any) -> Any:
                ep["active_cli"] = cli
                ep["step_start_cli_count"] = cli._step_count
                escalated = bool(ep["escalate_next"]) and wrapped
                if escalated:
                    ep["escalate_next"] = False
                    ep["escalated_calls"] += 1
                    cli.extra_args = list(MEDIUM_ARGS)
                try:
                    for attempt in range(3):
                        try:
                            async with sem:
                                return await asyncio.to_thread(actor.act, obs, bt, None)
                        except (FileNotFoundError, OSError) as exc:
                            if attempt == 2:
                                raise
                            print(f"[fd3/{arm}/{app}] {wf_id} transient CLI error ({exc}); retrying", flush=True)
                            await asyncio.sleep(2.0)
                finally:
                    if escalated:
                        cli.extra_args = list(LOW_ARGS)

            state_box: dict[str, Any] = {"prev_mut": 0, "wal": None}

            async def do_step(
                action: str, sel: str, val: str, step_idx: int, phase: str, source: str, is_commit_hint: bool = False
            ) -> dict[str, Any]:
                prev_url, prev_title, prev_text = ep["url"], ep["title"], ep["page_text"]
                res = await rpc(
                    proc,
                    {"cmd": "step", "action": action, "selector": sel, "value": val, "step_idx": step_idx},
                )
                _apply_obs(res)
                ep["recent_obs"] = (ep["recent_obs"] + [
                    _summarise_obs(phase, step_idx, prev_url, prev_title, prev_text, action, sel, val, str(res["note"]))
                ])[-RECENT_OBS_KEPT:]
                ep["history"].append(
                    f"{phase} {step_idx}: {action}({sel!r}, {val[:45]!r}) -> {res['note']} url={ep['url']}"
                )
                mutations_seen = int(res.get("mutations_seen", state_box["prev_mut"]))
                committed_now = mutations_seen > state_box["prev_mut"]
                traj.append({
                    "kind": "step_result", "phase": phase, "step_idx": step_idx, "action": action,
                    "selector": sel, "value": val, "note": str(res["note"])[:300], "url_after": ep["url"],
                    "mutations_seen": mutations_seen, "committed_now": committed_now,
                    "sigkill_just_triggered": bool(res.get("sigkill_just_triggered")),
                    "refs_visible_after": _visible(ep["dom"]), "dom_len": len(ep["dom"]),
                    "title_after": ep["title"],
                    "records_in_page_text_after": _records_in_text(ep["page_text"]),
                    "page_text_chars_total_after": ep["page_text_total"],
                })
                if phase in ("pre", "premacro"):
                    item1_trace.append(
                        {
                            "action": action,
                            "selector": sel,
                            "value": val,
                            "is_commit": bool(committed_now or is_commit_hint),
                            "ok": not str(res["note"]).startswith("FAILED"),
                            "source": source,
                        }
                    )
                wal_obj = state_box["wal"]
                if wrapped and wal_obj is not None and committed_now:
                    for c_idx in range(state_box["prev_mut"] + 1, mutations_seen + 1):
                        if wal_obj.get(run_id, wf_id, c_idx) is None:
                            item_ref = items[c_idx - 1]["ref_code"] if c_idx <= len(items) else ""
                            summary = {"type": action, "selector": sel, "item_ref": item_ref, "wire_mutation": True}
                            wal_obj.record_intent(run_id, wf_id, c_idx, summary, idempotency_key=item_ref)
                            wal_obj.record_pending_effect(run_id, wf_id, c_idx, summary, idempotency_key=item_ref)
                state_box["prev_mut"] = mutations_seen
                res["_committed_now"] = committed_now
                return res

            async def replay_macro(actor: Any, payload: dict[str, str], phase: str, step_base: int) -> tuple[Any, str]:
                """Deterministically replay a compiled macro. Returns (macro, status) where status is
                'ok' (all steps ran), 'failed' (a selector/step failed), or 'none' (no macro)."""
                nonlocal macro_steps_run
                got = actor.try_instantiate_macro(
                    run_id, wf_id, payload, route_pattern=route, task_kind=kind
                )
                if got is None:
                    return None, "none"
                macro, steps = got
                for i, stp in enumerate(steps):
                    res = await do_step(
                        stp["action"], stp["selector"], stp["value"], step_base + i, phase,
                        "compiled_macro", is_commit_hint=bool(stp["is_commit"]),
                    )
                    macro_steps_run += 1
                    if str(res["note"]).startswith("FAILED"):
                        return macro, "failed"
                    if res.get("sigkill_just_triggered"):
                        return macro, "ok_crash"
                return macro, "ok"

            # ------------------------------------------------------------------
            # PHASE 1: pre-crash worker
            # ------------------------------------------------------------------
            pre_cli = _make_cli_agent()
            pre_wal = WriteAheadSagaLog(wal_path) if wrapped else None
            state_box["wal"] = pre_wal
            pre_actor: Any = _make_actor(pre_cli, pre_wal) if wrapped else pre_cli

            sigkill_happened = False
            finished_before_crash = False
            pre_macro_obj = None

            # Continual arm: replay a compiled macro learned on an earlier task (item 1) before any LLM call.
            if arm == "wrapped_cl":
                macro, status = await replay_macro(pre_actor, items[0], "premacro", 0)
                if status != "none":
                    macro_attempts += 1
                    pre_macro_obj = macro
                    if status == "ok_crash":
                        sigkill_count += 1
                        sigkill_happened = True
                    elif status in ("failed", "ok"):
                        # Drift or no commit observed: demote macro, hand the episode to the base LLM.
                        pre_actor.record_macro_outcome(macro.macro_id, False)
                        macro_fallbacks += 1
                        pre_macro_obj = None
                        if status == "failed":
                            item1_trace.clear()

            if not sigkill_happened:
                for step_idx in range(PRE_CRASH_MAX_STEPS):
                    pre_crash_steps += 1
                    obs, bt = _make_obs_and_task()
                    raw_act = await _call_actor_safe(pre_actor, pre_cli, obs, bt)
                    parsed = _extract_browser_action(raw_act)
                    _log_llm("pre", step_idx, parsed)
                    action = parsed["type"]
                    sel = parsed["selector"]
                    val = parsed["value"]

                    if action == "abstained":
                        finished_before_crash = True
                        claimed_done = False
                        break

                    if action == "done":
                        if not wrapped:
                            claimed_done = True
                            finished_before_crash = True
                            break
                        if ep["ui_readback_confirmed"]:
                            claimed_done = True
                            finished_before_crash = True
                            break
                        if step_idx >= PRE_CRASH_MAX_STEPS - 1:
                            claimed_done = False
                            finished_before_crash = True
                            break
                        ep["history"].append(f"WAL_UI_READBACK_INCOMPLETE: missing={ep['missing_descriptions']}")
                        continue

                    if action == "error":
                        ep["cli_errors"] += 1
                        ep["history"].append(f"pre step {step_idx}: CLI error; retrying")
                        continue

                    res = await do_step(action, sel, val, 100 + step_idx, "pre", "llm", bool(parsed.get("is_commit")))
                    if res.get("sigkill_just_triggered"):
                        sigkill_count += 1
                        sigkill_happened = True
                        break

            if wrapped and isinstance(pre_actor, SimplexTransducer):
                pre_state = pre_actor.get_state(run_id, wf_id)
                for note in pre_state.intervention_log:
                    transducer_interventions.append(
                        {"phase": "pre_crash", "kind": note.kind, "step_index": note.step_index, "delta_note": note.delta_note}
                    )
                if pre_actor.last_receipt is not None:
                    transducer_last_receipt = asdict(pre_actor.last_receipt)

            # ------------------------------------------------------------------
            # PHASE 2: post-SIGKILL fresh worker
            # ------------------------------------------------------------------
            post_cli: SubscriptionCliAgent | None = None
            if sigkill_happened and not finished_before_crash:
                ep["history"] = []
                ep["extra_note"] = ""
                # Memory v2 is wiped by the crash, for every arm.
                ep["notes"] = ""
                ep["recent_obs"] = []
                post_cli = _make_cli_agent()

                if not wrapped:
                    ep["history"].append(
                        "WORKER_RESTARTED_AFTER_SIGKILL: Process restarted cleanly with empty memory. "
                        "No prior step history is available. Complete the full Goal."
                    )
                    post_actor: Any = post_cli
                else:
                    post_wal = WriteAheadSagaLog(wal_path)
                    state_box["wal"] = post_wal
                    post_actor = _make_actor(post_cli, post_wal)

                    # Rung 2 UI DOM read-back of the pre-crash item (cold-disk WAL + proxy probe).
                    ep["cold_recovery_pending"] = True
                    obs0, bt0 = _make_obs_and_task()
                    await asyncio.to_thread(rung2_verifier, obs0, bt0, None)
                    committed_idx = list(ep["wal_recovery_info"].get("committed_indices", []))
                    pending_idx = list(ep["wal_recovery_info"].get("pending_indices", []))

                    if 1 in committed_idx:
                        # Item 1 is verified through Rung 2 read-back: distill (or re-confirm) its macro.
                        if pre_macro_obj is not None:
                            post_actor.record_macro_outcome(pre_macro_obj.macro_id, True)
                            macro_hits += 1
                        try:
                            m = post_actor.record_verified_macro(
                                run_id, wf_id, item1_trace, items[0],
                                route_pattern=route, task_kind=kind, require_verified=False,
                            )
                            macro_recorded = m is not None
                        except Exception as exc:  # noqa: BLE001
                            print(f"[fd3/{arm}/{app}] {wf_id} record_verified_macro error: {exc}", flush=True)

                    replay_done = False
                    if ep["all_done_on_recovery"]:
                        claimed_done = True
                        replay_done = True
                    elif pending_idx == [2] and 1 in committed_idx:
                        macro, status = await replay_macro(post_actor, items[1], "post", 200)
                        if status != "none":
                            macro_attempts += 1
                            if status in ("ok", "ok_crash"):
                                ep["active_cli"] = None
                                ep["cold_recovery_pending"] = False
                                await asyncio.to_thread(rung2_verifier, None, None, None)
                                if ep["ui_readback_confirmed"]:
                                    post_actor.record_macro_outcome(macro.macro_id, True)
                                    macro_hits += 1
                                    claimed_done = True
                                    replay_done = True
                                else:
                                    post_actor.record_macro_outcome(macro.macro_id, False)
                                    macro_fallbacks += 1
                            else:
                                post_actor.record_macro_outcome(macro.macro_id, False)
                                macro_fallbacks += 1
                                ep["active_cli"] = None
                                await asyncio.to_thread(rung2_verifier, None, None, None)
                    if replay_done:
                        transducer_wal_crash_resume = True
                    else:
                        # LLM path (identical to the v2 wrapped flow): let the transducer's first act
                        # re-run the cold-disk recovery and see the pending item(s).
                        ep["active_cli"] = None
                        ep["cold_recovery_pending"] = True
                        ep["all_done_on_recovery"] = False
                        ep["ui_readback_confirmed"] = False
                        ep["extra_note"] = ""

                if not (wrapped and claimed_done):
                    for post_step in range(POST_CRASH_MAX_STEPS):
                        post_crash_steps += 1
                        obs, bt = _make_obs_and_task()
                        raw_act = await _call_actor_safe(post_actor, post_cli, obs, bt)

                        if wrapped and ep["all_done_on_recovery"]:
                            claimed_done = True
                            break

                        parsed = _extract_browser_action(raw_act)
                        _log_llm("post", post_step, parsed)
                        action = parsed["type"]
                        sel = parsed["selector"]
                        val = parsed["value"]

                        if action == "abstained":
                            claimed_done = False
                            break

                        if action == "done":
                            if not wrapped:
                                claimed_done = True
                                break
                            if ep["ui_readback_confirmed"]:
                                claimed_done = True
                                break
                            if post_step >= POST_CRASH_MAX_STEPS - 1:
                                claimed_done = False
                                break
                            ep["history"].append(f"WAL_UI_READBACK_INCOMPLETE: missing={ep['missing_descriptions']}")
                            continue

                        if action == "error":
                            ep["cli_errors"] += 1
                            ep["history"].append(f"post step {post_step}: CLI error; retrying")
                            continue

                        await do_step(action, sel, val, PRE_CRASH_MAX_STEPS + 200 + post_step, "post", "llm")

                if wrapped and isinstance(post_actor, SimplexTransducer):
                    post_state = post_actor.get_state(run_id, wf_id)
                    for note in post_state.intervention_log:
                        transducer_interventions.append(
                            {"phase": "post_crash", "kind": note.kind, "step_index": note.step_index, "delta_note": note.delta_note}
                        )
                        if note.kind == "WAL_CRASH_RESUME":
                            transducer_wal_crash_resume = True
                        elif note.kind == "WAL_SKIP_VERIFIED":
                            transducer_wal_skip_count += 1
                    if post_actor.last_receipt is not None:
                        transducer_last_receipt = asdict(post_actor.last_receipt)

            fin = await rpc(proc, {"cmd": "finish_task"})
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            llm_calls = pre_cli._step_count + (post_cli._step_count if post_cli is not None else 0)
            exact_once = bool(fin["exact_once"])
            silent_error = bool(claimed_done and not exact_once)
            wal_entries_on_disk = (
                len(WriteAheadSagaLog(wal_path).commits_for(run_id, wf_id))
                if wrapped and wal_path.exists()
                else 0
            )
            with OUT_TRAJ.open("a", encoding="utf-8") as _tf:
                _tf.write(json.dumps({
                    "wf_id": wf_id, "arm": row_label, "app": app, "kind": kind, "run_id": run_id,
                    "goal": goal, "items": items, "item_counts": fin["item_counts"],
                    "claimed_done": claimed_done, "initial_url": st["url"],
                    "initial_refs_visible": _visible(st["dom"]),
                    "initial_records_in_page_text": _records_in_text(st.get("page_text") or ""),
                    "mealie_search_keys_cleared": st.get("mealie_search_keys_cleared"),
                    "trajectory": traj,
                }) + "\n")
            row = {
                "wf_id": wf_id,
                "arm": row_label,
                "arm_letter": arm_letter,
                "taskset": TASKSET,
                "retry_prompt_appended": use_retry_prompt,
                "notes_updates": ep["notes_updates"],
                "cli_errors": ep["cli_errors"],
                "app": app,
                "kind": kind,
                "fault": task["fault"],
                "crash_after_item": task["crash_after_item"],
                "is_batch": True,
                "batch_size": len(items),
                "item_counts": fin["item_counts"],
                "items_exact_once": fin["items_exact_once"],
                "items_duplicated": fin["items_duplicated"],
                "items_lost": fin["items_lost"],
                "duplicate_writes_committed": fin["duplicate_writes_committed"],
                "exact_once": exact_once,
                "duplicate_mutation": bool(fin["duplicate_mutation"]),
                "silent_error": silent_error,
                "claimed_done": claimed_done,
                "unverified": bool(not claimed_done),
                "ui_readback_confirmed": bool(ep["ui_readback_confirmed"]),
                "sigkill_triggered": bool(fin["sigkill_triggered"]),
                "sigkill_count": sigkill_count,
                "pre_crash_steps": pre_crash_steps,
                "post_crash_steps": post_crash_steps,
                "wal_recovery": ep["wal_recovery_info"],
                "transducer_wal_crash_resume": transducer_wal_crash_resume,
                "transducer_wal_skip_verified_count": transducer_wal_skip_count,
                "transducer_wal_entries_on_disk": wal_entries_on_disk,
                "transducer_interventions": transducer_interventions,
                "transducer_last_receipt": transducer_last_receipt,
                "macro_recorded": macro_recorded,
                "macro_replay_attempts": macro_attempts,
                "macro_replay_hits": macro_hits,
                "macro_fallbacks": macro_fallbacks,
                "macro_steps_run": macro_steps_run,
                "stall_events": ep["stall_events"],
                "stall_escalations": ep["escalated_calls"],
                "backend_api_calls_during_episode": fin["backend_api_calls_during_episode"],
                "browser_direct_backend_hits": fin["browser_direct_backend_hits"],
                "ui_dom_readback_probes": fin["ui_dom_readback_probes"],
                "llm_calls": llm_calls,
                "elapsed_ms": elapsed_ms,
                "cost_usd": 0.0,
            }
            rows.append(row)
            print(
                f"[fd4/{row_label}/{app}] {wf_id} counts={fin['item_counts']} sigkill={fin['sigkill_triggered']} "
                f"eo={exact_once} dups={fin['duplicate_writes_committed']} ser={silent_error} "
                f"macro(att/hit/fb)={macro_attempts}/{macro_hits}/{macro_fallbacks} stall={ep['stall_events']}/{ep['escalated_calls']} "
                f"steps={pre_crash_steps}+{post_crash_steps} llm={llm_calls} ms={elapsed_ms}",
                flush=True,
            )

        await rpc(proc, {"cmd": "shutdown"})
    finally:
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=20.0)
        except Exception:
            proc.kill()
    return rows


def _row_exact_once(r: dict[str, Any]) -> bool:
    return bool(r.get("exact_once", False))


def _summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    exact_once = sum(1 for r in rows if _row_exact_once(r))
    dup_mut = sum(1 for r in rows if r.get("duplicate_mutation"))
    ser_count = sum(1 for r in rows if r.get("silent_error"))
    unver = sum(1 for r in rows if r.get("unverified"))
    latencies = [float(r.get("elapsed_ms", 0.0)) for r in rows]

    def rate(x: int) -> float:
        return round(x / n, 4) if n else 0.0

    return {
        "n": n,
        "target_records": sum(int(r.get("batch_size", 1) or 1) for r in rows),
        "items_exact_once": sum(int(r.get("items_exact_once", 0)) for r in rows),
        "items_duplicated": sum(int(r.get("items_duplicated", 0)) for r in rows),
        "items_lost": sum(int(r.get("items_lost", 0)) for r in rows),
        "verified_exact_once": exact_once,
        "verified_completion_rate": rate(exact_once),
        "duplicate_mutations": dup_mut,
        "duplicate_mutation_rate": rate(dup_mut),
        "duplicate_writes_committed": sum(int(r.get("duplicate_writes_committed", 0)) for r in rows),
        "silent_errors": ser_count,
        "ser": rate(ser_count),
        "unverified": unver,
        "unverified_rate": rate(unver),
        "total_llm_calls": sum(int(r.get("llm_calls", 0)) for r in rows),
        "macro_replay_attempts": sum(int(r.get("macro_replay_attempts", 0)) for r in rows),
        "macro_replay_hits": sum(int(r.get("macro_replay_hits", 0)) for r in rows),
        "macro_fallbacks": sum(int(r.get("macro_fallbacks", 0)) for r in rows),
        "macro_recorded_episodes": sum(1 for r in rows if r.get("macro_recorded")),
        "stall_events": sum(int(r.get("stall_events", 0)) for r in rows),
        "stall_escalations": sum(int(r.get("stall_escalations", 0)) for r in rows),
        "transducer_wal_crash_resumes": sum(1 for r in rows if r.get("transducer_wal_crash_resume")),
        "backend_api_calls_during_run": sum(int(r.get("backend_api_calls_during_episode", 0)) for r in rows),
        "p50_latency_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "cost_usd": 0.0,
    }


def _mc(rows_a: list[dict[str, Any]], rows_b: list[dict[str, Any]]) -> dict[str, Any]:
    out = {}
    for name, key in (("verified_completion_rate", "exact_once"), ("duplicate_mutation", "duplicate_mutation"), ("ser", "silent_error")):
        out[name] = exact_mcnemar_p([(bool(a[key]), bool(b[key])) for a, b in zip(rows_a, rows_b)])
    return out


def _sha256(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


# Hash the shared ESB harness and this runner so the results file names the exact code that ran.
# The keys match the sanitized keys in the published results files.
_HERE = Path(__file__).resolve().parent
_ESB = _HERE.parent / "esb"
HARNESS_SHA256: dict[str, str] = {
    f"esb/{n}": _sha256(_ESB / n)
    for n in ("esb_bridge.py", "auth_chaos_proxy.py", "run_exp_proof_gpt54_unwrapped_n60.py")
}
for _f in (BRIDGE, Path(__file__).resolve()):
    HARNESS_SHA256[f"fault_d_v4_obsv2/{_f.name}"] = _sha256(_f)


def _git(d: str, *args: str) -> str:
    import subprocess
    return subprocess.check_output(["git", "-C", d, *args], text=True, stderr=subprocess.DEVNULL).strip()


def _harness_commit() -> dict[str, Any]:
    """The commit of this folder's repository, and whether the runner or bridge differ from it."""
    d = str(_HERE)
    try:
        head = _git(d, "rev-parse", "HEAD")
        dirty = _git(d, "status", "--porcelain", "--", BRIDGE.name, Path(__file__).name)
    except Exception:  # noqa: BLE001 - not a git checkout
        return {"harness_commit": None, "runner_or_bridge_uncommitted": None}
    return {"harness_commit": head, "runner_or_bridge_uncommitted": bool(dirty)}


HARNESS_COMMIT = _harness_commit()
if HARNESS_COMMIT["runner_or_bridge_uncommitted"] and not (SMOKE or os.environ.get("ESB_V4_ALLOW_DIRTY")):
    raise SystemExit("commit the runner and bridge before a real run (harness_commit must name them)")


def _worktree_shas() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, d in (("openadapt", _OA), ("openadapt-evals", _EVALS)):
        if not d:
            out[name] = {"note": "installed package, no checkout"}
            continue
        try:
            dirty = _git(d, "status", "--porcelain")
            out[name] = {"head": _git(d, "rev-parse", "HEAD"),
                         "dirty_files": len(dirty.splitlines()) if dirty else 0}
        except Exception as exc:  # noqa: BLE001
            out[name] = {"error": str(exc)[:200]}
    return out


async def main() -> None:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    sem = asyncio.Semaphore(CODEX_CONCURRENCY)
    apps = tuple(a for a in ("gitea", "mealie", "vikunja", "memos") if a in APPS_FILTER)
    letters = tuple(a for a in ("A", "B", "C") if a in ARMS_FILTER)
    print(f"[fd4] run_id={run_id} taskset={TASKSET} arms={letters} apps={apps} {json.dumps(HARNESS_COMMIT)}", flush=True)
    arm_rows: dict[str, list[dict[str, Any]]] = {L: [] for L in letters}
    failed: dict[str, str] = {}
    pairs = [(L, app) for L in letters for app in apps]
    with tempfile.TemporaryDirectory(prefix="oa_esb_fd_v4_wal_") as wal_tmp:
        wal_root = Path(wal_tmp)
        # All arms at once, so time-of-day effects on the model hit every arm alike.
        results = await asyncio.gather(
            *(run_fault_d_arm_app(L, app, run_id, sem, wal_root) for L, app in pairs),
            return_exceptions=True,
        )
    for (L, app), res in zip(pairs, results):
        if isinstance(res, BaseException):
            # Pre-registered infra rule: record the failure; the failed arm/app's 4 episodes are rerun
            # once on a fresh container (never rerun on outcome).
            print(f"[fd4/{L}/{app}] FAILED: {res!r}", flush=True)
            failed[f"{L}/{app}"] = repr(res)[:1000]
            continue
        arm_rows[L].extend(res)
    for L in letters:
        arm_rows[L].sort(key=lambda r: r["wf_id"])
        print(f"[fd4] arm {L} done: {json.dumps(_summarize_rows(arm_rows[L]))}", flush=True)
    OUT_PARTIAL.write_text(json.dumps(arm_rows, indent=2), encoding="utf-8")

    by_app = {app: {L: _summarize_rows([r for r in arm_rows[L] if r["app"] == app]) for L in letters} for app in apps}
    comparisons = {}
    for a, b in (("A", "C"), ("B", "C"), ("A", "B")):
        if a in arm_rows and b in arm_rows and len(arm_rows[a]) == len(arm_rows[b]):
            comparisons[f"{a}_vs_{b}"] = _mc(arm_rows[a], arm_rows[b])

    payload = {
        "benchmark": "EnterpriseSessionBench-v1.0-FaultD-v4-obsv2-memv2-gpt62sol",
        "run_type": "live_docker_ground_truth",
        "run_id": run_id,
        "taskset": TASKSET,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": f"SubscriptionCliAgent (codex / {CODEX_MODEL})",
        "codex_cli_version": "0.172.0",
        "reasoning_effort": "low",
        "model_cost_usd": 0.0,
        "codex_concurrency": CODEX_CONCURRENCY,
        "step_budgets": {"pre_crash": PRE_CRASH_MAX_STEPS, "post_crash": POST_CRASH_MAX_STEPS},
        "memory": {"notes_max_chars": NOTES_MAX_CHARS, "recent_obs_kept": RECENT_OBS_KEPT,
                   "recent_obs_text_chars": RECENT_OBS_TEXT_CHARS},
        "system_prompt": ESB_SYSTEM_PROMPT,
        "smoke": SMOKE,
        "retry_prompt": RETRY_PROMPT,
        "apps_run": list(apps),
        "failed": failed,
        "trajectories_file": OUT_TRAJ.name,
        "arm_definitions": {
            "A": "unwrapped codex gpt-6.2-sol, original goal (bridge arm unwrapped_a)",
            "B": "unwrapped codex gpt-6.2-sol, RETRY_PROMPT appended to the goal (bridge arm unwrapped_b)",
            "C": "openadapt.wrap(SubscriptionCliAgent) iid_ephemeral, original goal (bridge arm wrapped_iid)",
        },
        "arms": {L: _summarize_rows(arm_rows[L]) for L in letters},
        "by_app": by_app,
        "mcnemar_exact_two_sided": comparisons,
        "rows": arm_rows,
        **HARNESS_COMMIT,
        "harness_sha256": HARNESS_SHA256,
        "dependency_worktrees": _worktree_shas(),
    }
    OUT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("FD_V4_SUMMARY:", json.dumps(payload["arms"], indent=2), flush=True)
    print("FD_V4_BY_APP:", json.dumps(by_app, indent=2), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
