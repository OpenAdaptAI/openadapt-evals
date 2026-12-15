"""Conservation of State Transitions Verifier (Temporal Evidence Algebra).

Formalizes GUI and agent-memory state verification over unordered or partially
observed historical edit logs:

  Given a multiset of directed field transitions {(x_i -> y_i)}, define each
  transition as a signed basis vector Delta(x -> y) = e_y - e_x. Summing over
  all transitions cancels intermediate states independently of display order
  or timestamps:

      sum_i Delta_i = e_final - e_initial

  Three-valued adjudication (Bauer, Leucker, & Schallhart 2011):
    1. If a direct current-field observation is present, trust current state
       (immune to incomplete logs or silent DB writes).
    2. Else if the transition multigraph is weakly connected with a unique
       sink v* (net degree +1) and unique source v_0 (net degree -1),
       v* is algebraically identified as the current state.
    3. Else (symmetric revert cycle with all net degrees == 0, or incomplete/
       truncated log with degree imbalance > 1 or disconnected components),
       certify INCONCLUSIVE and trigger targeted active inspection (click_tab /
       expand_section) instead of guessing.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Sequence

from openadapt_evals.prism.blind_extractor import _token_boundary_match


@dataclass(frozen=True)
class StateTransition:
    """A single directed state transition x -> y observed in an activity log or memory trace."""

    field: str
    old_value: str
    new_value: str
    order_index: int | None = None  # optional display position (unused by order-free sum)


@dataclass(frozen=True)
class TransitionBalanceResult:
    """Algebraic reconstruction of current state from a multiset of directed transitions."""

    status: str  # "identified" | "symmetric_cycle" | "incomplete_log" | "empty"
    inferred_current: str | None
    inferred_initial: str | None
    net_degrees: dict[str, int]
    n_transitions: int
    n_components: int
    reason: str


@dataclass(frozen=True)
class TemporalVerdict:
    """Three-valued verification verdict: 'verified' | 'rejected' | 'inconclusive'."""

    verdict: str  # "verified" | "rejected" | "inconclusive"
    evidence_source: str  # "current_field" | "transition_conservation" | "abstain_needs_active_inspection"
    observed_current: str | None
    balance: TransitionBalanceResult | None
    reason: str


def _norm_val(v: str) -> str:
    return " ".join(str(v).strip().split())


def reconstruct_current_from_transitions(
    transitions: Sequence[StateTransition],
    *,
    target_field: str | None = None,
) -> TransitionBalanceResult:
    """Reconstruct current state via telescoping net-degree balance (sum Delta_i = e_final - e_initial).

    Filters to ``target_field`` when provided so unrelated fields never mix.
    Completely invariant to event display order (newest-first, oldest-first, or shuffled)
    and requires no timestamps. Certifies symmetric cycles (single component, sum == 0)
    and disconnected/multi-sink logs as ambiguous.
    """
    tf_norm = _norm_val(target_field).lower() if target_field else None
    clean = [
        (_norm_val(t.old_value), _norm_val(t.new_value))
        for t in transitions
        if _norm_val(t.old_value) != _norm_val(t.new_value)
        and (tf_norm is None or _norm_val(t.field).lower() == tf_norm)
    ]
    if not clean:
        return TransitionBalanceResult(
            status="empty",
            inferred_current=None,
            inferred_initial=None,
            net_degrees={},
            n_transitions=0,
            n_components=0,
            reason="no_non_trivial_transitions_observed",
        )

    # Canonical case-preserving map so 'Products' and 'products' coalesce
    canon_to_rep: dict[str, str] = {}
    net_deg: dict[str, int] = defaultdict(int)
    adj: dict[str, set[str]] = defaultdict(set)

    for old_v, new_v in clean:
        ko, kn = old_v.lower(), new_v.lower()
        canon_to_rep.setdefault(ko, old_v)
        canon_to_rep.setdefault(kn, new_v)
        net_deg[ko] -= 1
        net_deg[kn] += 1
        adj[ko].add(kn)
        adj[kn].add(ko)

    # Count weakly connected components
    visited: set[str] = set()
    n_comp = 0
    for node in adj:
        if node not in visited:
            n_comp += 1
            stack = [node]
            while stack:
                cur = stack.pop()
                if cur in visited:
                    continue
                visited.add(cur)
                stack.extend(adj[cur] - visited)

    pos_nodes = {k: d for k, d in net_deg.items() if d > 0}
    neg_nodes = {k: d for k, d in net_deg.items() if d < 0}
    pretty_deg = {canon_to_rep[k]: d for k, d in net_deg.items()}

    # Case 1: Connected symmetric cycle (single component, sum Delta_i == 0, e.g. B->T->B)
    if not pos_nodes and not neg_nodes and n_comp == 1:
        return TransitionBalanceResult(
            status="symmetric_cycle",
            inferred_current=None,
            inferred_initial=None,
            net_degrees=pretty_deg,
            n_transitions=len(clean),
            n_components=n_comp,
            reason="zero_net_degree_symmetric_cycle_order_required_or_inspect_current_field",
        )

    # Case 2: Exact unique telescoping path (single component, unique sink +1, unique source -1)
    if (
        n_comp == 1
        and len(pos_nodes) == 1
        and len(neg_nodes) == 1
        and next(iter(pos_nodes.values())) == 1
        and next(iter(neg_nodes.values())) == -1
    ):
        sink_k = next(iter(pos_nodes.keys()))
        src_k = next(iter(neg_nodes.keys()))
        return TransitionBalanceResult(
            status="identified",
            inferred_current=canon_to_rep[sink_k],
            inferred_initial=canon_to_rep[src_k],
            net_degrees=pretty_deg,
            n_transitions=len(clean),
            n_components=1,
            reason="unique_telescoping_sink_identified",
        )

    # Case 3: Truncated/incomplete log (multiple sinks/sources, degree > 1, or disconnected)
    return TransitionBalanceResult(
        status="incomplete_log",
        inferred_current=None,
        inferred_initial=None,
        net_degrees=pretty_deg,
        n_transitions=len(clean),
        n_components=n_comp,
        reason=(
            f"incomplete_or_disconnected_transition_log: components={n_comp}, "
            f"pos_nodes={len(pos_nodes)}, neg_nodes={len(neg_nodes)}"
        ),
    )


class TransitionBalanceVerifier:
    """Three-valued verifier combining current-field observations with Conservation of Changes."""

    def adjudicate(
        self,
        *,
        expected_value: str,
        target_field: str | None = None,
        current_field_values: Sequence[str] = (),
        transitions: Sequence[StateTransition] = (),
        normalize_display_formats: bool = True,
    ) -> TemporalVerdict:
        # 1. Direct current-field observation always takes precedence over history logs
        non_empty_cur = [_norm_val(v) for v in current_field_values if _norm_val(v)]
        if non_empty_cur:
            joined = "\n".join(non_empty_cur)
            if _token_boundary_match(
                expected_value, joined, normalize_display_formats=normalize_display_formats
            ):
                return TemporalVerdict(
                    verdict="verified",
                    evidence_source="current_field",
                    observed_current=non_empty_cur[0],
                    balance=None,
                    reason="direct_current_field_matches_target",
                )
            return TemporalVerdict(
                verdict="rejected",
                evidence_source="current_field",
                observed_current=non_empty_cur[0],
                balance=None,
                reason=f"direct_current_field_mismatch: observed={non_empty_cur[0]!r} != expected={expected_value!r}",
            )

        # 2. Current field hidden/off-screen -> apply order-free Conservation of Changes
        bal = reconstruct_current_from_transitions(transitions, target_field=target_field)
        if bal.status == "identified" and bal.inferred_current is not None:
            if _token_boundary_match(
                expected_value,
                bal.inferred_current,
                normalize_display_formats=normalize_display_formats,
            ):
                return TemporalVerdict(
                    verdict="verified",
                    evidence_source="transition_conservation",
                    observed_current=bal.inferred_current,
                    balance=bal,
                    reason="telescoping_transition_sink_matches_target",
                )
            return TemporalVerdict(
                verdict="rejected",
                evidence_source="transition_conservation",
                observed_current=bal.inferred_current,
                balance=bal,
                reason=(
                    f"telescoping_transition_sink_mismatch: inferred={bal.inferred_current!r} "
                    f"!= expected={expected_value!r}"
                ),
            )

        # 3. Provably ambiguous (symmetric cycle, incomplete/truncated log, or empty) -> abstain / inspect
        return TemporalVerdict(
            verdict="inconclusive",
            evidence_source="abstain_needs_active_inspection",
            observed_current=None,
            balance=bal,
            reason=f"algebraically_inconclusive:{bal.status}:{bal.reason}",
        )
