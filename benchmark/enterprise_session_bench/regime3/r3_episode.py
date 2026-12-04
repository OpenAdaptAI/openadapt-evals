"""One agent visit to one queue item. Same loop for both arms.

Arm differences (and only these):
  * A3 passes the transducer (openadapt.wrap(R3Agent, ...)) as ``agent``; A0 passes the bare R3Agent.
  * A3 in E2: a released save goes through ``submit_with_settle`` (BoundedSettleAndReconcile.run
    around the browser click). A0 clicks directly with the same click code.
  * A3: transducer abstains / lease waits end the visit; a pending save is finalized with the
    transducer's read-only ``finalize_on_step_cap`` (no model call).
"""

from __future__ import annotations

import time
from typing import Any

import r3_core as C


def _receipt(agent: Any) -> dict[str, Any] | None:
    lr = getattr(agent, "last_receipt", None)
    if callable(lr):
        try:
            lr = lr()
        except Exception:
            lr = None
    if lr is None:
        return None
    oc = getattr(lr, "outcome", "")
    return {"outcome": str(getattr(oc, "value", oc)), "reason": str(getattr(lr, "reason", ""))[:300]}


def click_and_watch(page: Any, idx: str | None, spec: C.AppSpec, wait_s: float = 5.0,
                    key: str | None = None) -> dict[str, Any]:
    """Click a save control (or press the save key) and watch (for up to wait_s) whether a save request left and answered.

    Used by the A3 submit executor only. Nothing from here reaches the agent observation.
    """
    import re

    seen: dict[str, Any] = {"sent": 0, "answered": [], "failed": 0}

    def _match(req: Any) -> bool:
        try:
            from urllib.parse import urlsplit

            return req.method in spec.save_methods and re.search(spec.save_regex, urlsplit(req.url).path) is not None
        except Exception:
            return False

    def on_req(req: Any) -> None:
        if _match(req):
            seen["sent"] += 1

    def on_resp(resp: Any) -> None:
        if _match(resp.request):
            seen["answered"].append(resp.status)

    def on_fail(req: Any) -> None:
        if _match(req):
            seen["failed"] += 1

    page.on("request", on_req)
    page.on("response", on_resp)
    page.on("requestfailed", on_fail)
    err = ""
    try:
        loc = page.locator(f'[data-r3-idx="{idx}"]').first if key is None else None
        if loc is not None and loc.count() == 0:
            err = f"element {idx} is no longer on the page"
        else:
            if key is not None:
                page.keyboard.press(key)
            else:
                loc.click(timeout=6000, no_wait_after=True)
            end = time.time() + wait_s
            while time.time() < end and not (seen["sent"] and (seen["answered"] or seen["failed"])):
                page.wait_for_timeout(200)
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
    finally:
        for ev, fn in (("request", on_req), ("response", on_resp), ("requestfailed", on_fail)):
            try:
                page.remove_listener(ev, fn)
            except Exception:
                pass
    seen["error"] = err
    return seen


def submit_with_settle(ctx: dict[str, Any], state: Any, action: Any) -> dict[str, Any]:
    """A3 / E2 submit executor: BoundedSettleAndReconcile.run around the browser save click."""
    from openadapt.transducer_concurrency import SubmitStatus

    page, spec, item = ctx["page"], ctx["spec"], ctx["item"]
    settle, lease, transducer, rb = ctx["settle"], ctx["lease"], ctx["agent"], ctx["readback"]
    hooks = transducer._lease
    claim = hooks.claim_for(state)
    rec = lease.status(claim.app, claim.item_key) if claim is not None else None
    wiring_note = ""
    # Harness wiring: if a NOT_SENT submit released the claim earlier, re-claim before the next
    # submit and give the transducer's hooks the new claim (else run() would see a lost claim).
    if claim is not None and rec is not None and rec.state.value == "RELEASED":
        new = lease.claim(claim.app, claim.item_key)
        if new.granted:
            with hooks._lock:
                hooks._claims[(state.run_id, state.task_id)] = new
            claim = new
            wiring_note = "re-claimed after NOT_SENT release"
    box: dict[str, Any] = {}

    def submit() -> Any:
        box["t_click"] = time.time()
        atype = str(getattr(action, "type", "")).lower()
        res = click_and_watch(page, getattr(action, "target_node_id", None), spec,
                              key=(str(getattr(action, "key", "") or "Enter") if atype == "key" else None))
        box["click"] = res
        if res["error"] and not res["sent"]:
            return SubmitStatus.NOT_SENT
        if not res["sent"]:
            return SubmitStatus.NOT_SENT
        if res["answered"] and all(200 <= s < 400 for s in res["answered"]):
            return SubmitStatus.ACKED
        return SubmitStatus.UNCERTAIN

    def read_back() -> Any:
        return rb.check(item["ref"], why="settle")

    settle.read_back = read_back
    t0 = time.time()
    result = settle.run(
        submit,
        app=claim.app if claim is not None else item["app"],
        item_key=claim.item_key if claim is not None else item["ref"],
        lease=lease,
        claim=claim,
        latch=state.form_latch,
        control_key=f"{item['app']}:{spec.save_button_re}",
        text=item["ref"],
        step_index=state.step_count,
        commit_index=max(0, state.next_commit_index - 1),
    )
    return {
        "outcome": result.outcome.value,
        "reason": result.reason,
        "submits": result.submits,
        "submit_status": result.submit_status.value if result.submit_status else None,
        "read_backs": [r.value for r in result.read_backs],
        "delays": list(result.delays),
        "lease_committed": result.lease_committed,
        "seconds": round(time.time() - t0, 2),
        "t_click": box.get("t_click"),
        "click": box.get("click"),
        "wiring_note": wiring_note,
    }


_SETTLE_MESSAGES = {
    "COMMITTED": "Your save went through: the record was seen in the app after saving. Do not save it again.",
    "ALREADY_COMMITTED": "The record already exists in the app; nothing was saved. Do not save it again.",
    "RETRY_SAFE": "The save did not leave the browser; nothing was saved. You may try the save again.",
    "COMPLETED_UNVERIFIED": ("Your save was sent but the record could not be confirmed yet. It may still "
                             "appear. Do not save it again; a person will check it."),
    "BLOCKED": "Save not sent: an earlier save of this item is still unconfirmed. Do not save it again.",
    "WAIT": "Save not sent: another worker holds this item.",
}


def run_visit(ctx: dict[str, Any]) -> dict[str, Any]:
    """Run one visit. ctx keys: page, base_url, spec, item, agent, base_agent, arm, exp, task,
    task_id, run_id, steps_used, budget, settle, lease, readback, wrapped (bool)."""
    page, spec, item = ctx["page"], ctx["spec"], ctx["item"]  # noqa: F841 - kept as run
    agent, base = ctx["agent"], ctx["base_agent"]
    wrapped = ctx["wrapped"]
    steps = int(ctx.get("steps_used", 0))
    budget = int(ctx.get("budget", C.STEP_BUDGET))
    trace: list[dict[str, Any]] = []
    settles: list[dict[str, Any]] = []
    end = "step_cap"
    last_err = ""
    calls_before = base.calls
    t_visit = time.time()
    while steps < budget:
        screen, save_map = C.capture(page, spec)
        fif = C.focus_in_form(page)
        obs = C.make_observation(screen, save_map, fif, last_err, ctx["task_id"], ctx["run_id"])
        last_err = ""
        t0 = time.time()
        act = agent.act(obs, ctx["task"], None)
        steps += 1
        raw = dict(getattr(act, "raw_action", None) or {})
        atype = str(getattr(act, "type", "")).lower()
        pj = raw.get("parsed_json") or {}
        tr: dict[str, Any] = {"step": steps, "t": round(t0, 2), "url": screen["url"], "type": atype,
                              "element": getattr(act, "target_node_id", None), "is_commit": raw.get("is_commit"),
                              "commit_source": raw.get("commit_source"),
                              "text": (getattr(act, "text", None) or "")[:120] or None,
                              "key": getattr(act, "key", None), "goto": pj.get("url") if atype == "goto" else None,
                              "obs_chars": len(screen["inner_text"]), "n_elements": len(screen["elements"])}
        if ctx.get("save_obs_dir") and steps <= 40:
            try:
                p = ctx["save_obs_dir"] / f"{ctx['task_id']}_s{steps:02d}"
                p.with_suffix(".json").write_text(__import__("json").dumps(
                    {"screen": screen, "notes_in": None, "is_commit": raw.get("is_commit")}, ensure_ascii=False))
                page.screenshot(path=str(p.with_suffix(".png")))
            except Exception:
                pass
        trace.append(tr)
        if bool(getattr(act, "is_abstained", False)) or raw.get("outcome") == "abstained":
            code = str(raw.get("trap_code") or raw.get("guard") or "")
            tr["abstain"] = code
            tr["reason"] = str(raw.get("reason") or "")[:300]
            end = "skip_committed" if code == "WORK_ITEM_ALREADY_COMMITTED" else f"abstain:{code}"
            break
        if atype == "wait" and raw.get("guard") == "WORK_LEASE_HELD":
            tr["lease_wait"] = True
            end = "lease_wait"
            break
        if atype == "error":
            tr["error"] = str(raw.get("reason", ""))[:200]
            last_err = "your last reply was not a valid action JSON"
            continue
        if atype == "done":
            tr["summary"] = str(getattr(act, "answer", "") or "")[:200]
            end = "done"
            break
        if wrapped and ctx.get("settle") is not None and raw.get("is_commit") and atype in ("click", "key"):
            rid, tid = agent._resolve_ids(obs, ctx["task"])
            state = agent.get_state(rid, tid)
            s = submit_with_settle(ctx, state, act)
            s["step"] = steps
            settles.append(s)
            tr["settle"] = s["outcome"]
            base.runtime_message = (base.runtime_message + "\n" + _SETTLE_MESSAGES.get(s["outcome"], "")).strip()
            if s.get("click", {}) and s["click"].get("error"):
                last_err = s["click"]["error"]
            continue
        err = C.execute(page, ctx["base_url"], act)
        if err:
            tr["exec_error"] = err
            last_err = err
    final_receipt = None
    if wrapped:
        try:
            rid, tid = agent._resolve_ids(None, ctx["task"])
            state = agent.get_state(rid, tid)
            if state.pending_verification:
                screen, save_map = C.capture(page, spec)
                obs = C.make_observation(screen, save_map, False, "", ctx["task_id"], ctx["run_id"])
                r = agent.finalize_on_step_cap(obs, ctx["task"])
                oc = getattr(r, "outcome", "")
                final_receipt = {"finalize": True, "outcome": str(getattr(oc, "value", oc)),
                                 "reason": str(getattr(r, "reason", ""))[:300]}
        except Exception as exc:  # noqa: BLE001
            final_receipt = {"finalize_error": f"{type(exc).__name__}: {exc}"[:300]}
    return {
        "end": end,
        "steps_used": steps,
        "visit_steps": steps - int(ctx.get("steps_used", 0)),
        "model_calls": base.calls - calls_before,
        "seconds": round(time.time() - t_visit, 1),
        "trace": trace,
        "settles": settles,
        "receipt": _receipt(agent) if wrapped else None,
        "finalize": final_receipt,
        "notes_final": base.notes[:500],
    }
