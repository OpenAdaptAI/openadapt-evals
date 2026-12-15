"""Conservation of State Transitions & Partial-Observation Identification Verifier.

Formalizes GUI and audit-log state verification over unordered or partially
observed historical edit logs:

  Given a multiset of directed field transitions E = {(x_i -> y_i)}, define each
  transition as a signed basis vector Delta(x -> y) = e_y - e_x. Summing over
  a complete transition multiset cancels intermediate states independently of
  display order or timestamps:

      sum_i Delta_i = e_final - e_initial

  Partial-Observation Identification S(E, A):
    Let S(E, A) be the set of final values consistent with observed transitions E
    under observation assumption A (e.g., complete multiset, allowed missing prefix,
    or allowed missing suffix). The strongest sound three-valued decision rule
    (Bauer, Leucker, & Schallhart 2011) is:
      - Verified     if S = {T}
      - Rejected     if T not in S
      - Inconclusive otherwise (escalate to targeted active inspection).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
from typing import Sequence


@dataclass(frozen=True)
class StateTransition:
    """A single directed state transition x -> y observed in an activity log or timeline."""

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
    consistent_finals: tuple[str, ...]  # S(E, A) when finite; empty tuple means unbounded/unknown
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


_NUM_RE = re.compile(r"^[+-]?(?:[$€£¥]\s*)?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?$")


def _try_parse_number(s: str) -> float | None:
    """Parse a standalone currency/number string like '$1,250.00' -> 1250.0."""
    m = _NUM_RE.match(s.strip())
    if not m:
        return None
    cleaned = re.sub(r"[$€£¥,\s]", "", s.strip())
    try:
        return float(cleaned)
    except ValueError:
        return None


def strict_value_equal(
    expected: str,
    observed: str,
    *,
    normalize_display_formats: bool = True,
) -> bool:
    """Strict normalized field equality (NEVER substring containment).

    Fixes the containment bug where 'Government' matched 'Non Government'
    or '250' matched '$1,250.00'.
    """
    e = _norm_val(expected)
    o = _norm_val(observed)
    if not e or not o:
        return False
    if e.lower() == o.lower():
        return True
    if not normalize_display_formats:
        return False
    # Exact numeric/currency equivalence (e.g. '$1,250.00' == '1250' == '1250.00')
    en = _try_parse_number(e)
    on = _try_parse_number(o)
    if en is not None and on is not None:
        return abs(en - on) <= 1e-6
    return False


def reconstruct_current_from_transitions(
    transitions: Sequence[StateTransition],
    *,
    target_field: str | None = None,
    allow_missing_suffix: bool = False,
) -> TransitionBalanceResult:
    """Reconstruct consistent final state(s) S(E, A) via net-degree balance.

    Under A = complete transition multiset (or missing prefix only):
      - If E is a single weakly connected component with unique sink (+1) and
        unique source (-1), S(E, A) = {v_sink} (exact identification, even when
        the final state was previously exited, e.g., Open->Closed->Open->Closed).
      - If E is a single weakly connected Eulerian circuit (all net degrees == 0),
        S(E, A) = V(E) (all visited states are consistent; symmetric cycle -> Inconclusive).
      - Otherwise (disconnected or multi-sink), E certifies interior incompleteness.
    Under allow_missing_suffix=True:
      - An unrestricted unseen final edit makes S(E, A) unbounded (empty tuple -> Inconclusive),
        formalizing why direct current-field observation is required when silent writes exist.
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
            consistent_finals=(),
            net_degrees={},
            n_transitions=0,
            n_components=0,
            reason="no_non_trivial_transitions_observed",
        )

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

    if allow_missing_suffix:
        return TransitionBalanceResult(
            status="incomplete_log",
            inferred_current=None,
            inferred_initial=None,
            consistent_finals=(),
            net_degrees=pretty_deg,
            n_transitions=len(clean),
            n_components=n_comp,
            reason="unbounded_consistent_finals_under_unrestricted_missing_suffix",
        )

    # Case 1: Connected symmetric cycle (single component, sum Delta_i == 0)
    if not pos_nodes and not neg_nodes and n_comp == 1:
        return TransitionBalanceResult(
            status="symmetric_cycle",
            inferred_current=None,
            inferred_initial=None,
            consistent_finals=tuple(sorted(canon_to_rep.values())),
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
            consistent_finals=(canon_to_rep[sink_k],),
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
        consistent_finals=(),
        net_degrees=pretty_deg,
        n_transitions=len(clean),
        n_components=n_comp,
        reason=(
            f"incomplete_or_disconnected_transition_log: components={n_comp}, "
            f"pos_nodes={len(pos_nodes)}, neg_nodes={len(neg_nodes)}"
        ),
    )


class TransitionBalanceVerifier:
    """Three-valued verifier combining strict current-field equality with TransitionBalance."""

    def adjudicate(
        self,
        *,
        expected_value: str,
        target_field: str | None = None,
        current_field_values: Sequence[str] = (),
        transitions: Sequence[StateTransition] = (),
        normalize_display_formats: bool = True,
        allow_missing_suffix: bool = False,
    ) -> TemporalVerdict:
        # 1. Direct current-field observation always takes precedence over history logs
        non_empty_cur = [_norm_val(v) for v in current_field_values if _norm_val(v)]
        if non_empty_cur:
            # Check strict equality against each observed current-field value (no concatenation/substring)
            if len(non_empty_cur) == 1:
                if strict_value_equal(
                    expected_value,
                    non_empty_cur[0],
                    normalize_display_formats=normalize_display_formats,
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
            # Multiple distinct direct readings: check if all agree
            unique_cur = list(dict.fromkeys(v.lower() for v in non_empty_cur))
            if len(unique_cur) == 1:
                if strict_value_equal(
                    expected_value,
                    non_empty_cur[0],
                    normalize_display_formats=normalize_display_formats,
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
            return TemporalVerdict(
                verdict="inconclusive",
                evidence_source="abstain_needs_active_inspection",
                observed_current=None,
                balance=None,
                reason=f"conflicting_direct_current_field_readings:{non_empty_cur!r}",
            )

        # 2. Current field hidden/off-screen -> apply order-free Conservation of State Transitions
        bal = reconstruct_current_from_transitions(
            transitions,
            target_field=target_field,
            allow_missing_suffix=allow_missing_suffix,
        )
        if bal.status == "identified" and bal.inferred_current is not None:
            if strict_value_equal(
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

        # 2b. Sound rejection on symmetric cycle when target T is NOT in S(E, A) = V(E)
        if bal.status == "symmetric_cycle" and bal.consistent_finals:
            if not any(
                strict_value_equal(expected_value, v, normalize_display_formats=normalize_display_formats)
                for v in bal.consistent_finals
            ):
                return TemporalVerdict(
                    verdict="rejected",
                    evidence_source="transition_conservation",
                    observed_current=None,
                    balance=bal,
                    reason="target_not_in_consistent_cycle_vertices",
                )

        # 3. Provably ambiguous (symmetric cycle containing T, incomplete/truncated log, or empty) -> abstain
        return TemporalVerdict(
            verdict="inconclusive",
            evidence_source="abstain_needs_active_inspection",
            observed_current=None,
            balance=bal,
            reason=f"algebraically_inconclusive:{bal.status}:{bal.reason}",
        )
