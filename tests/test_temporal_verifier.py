"""Unit tests for Conservation of State Transitions & Partial-Observation Identification Verifier."""

from __future__ import annotations

import random

from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    TransitionBalanceVerifier,
    reconstruct_current_from_transitions,
    strict_value_equal,
)


def test_conservation_of_transitions_order_invariance() -> None:
    """sum Delta_i = e_final - e_initial recovers final state under ANY permutation."""
    chain = [
        StateTransition("status", "Draft", "Pending"),
        StateTransition("status", "Pending", "Review"),
        StateTransition("status", "Review", "Pending"),
        StateTransition("status", "Pending", "Approved"),
    ]
    for seed in range(10):
        shuffled = list(chain)
        random.Random(seed).shuffle(shuffled)
        res = reconstruct_current_from_transitions(shuffled)
        assert res.status == "identified"
        assert res.inferred_initial == "Draft"
        assert res.inferred_current == "Approved"
        assert res.consistent_finals == ("Approved",)
        assert res.net_degrees["Approved"] == 1
        assert res.net_degrees["Draft"] == -1
        assert res.net_degrees["Pending"] == 0
        assert res.net_degrees["Review"] == 0


def test_multi_toggle_beats_set_difference() -> None:
    """Open->Closed->Open->Closed has set(new)-set(old)==empty, yet degree balance identifies Closed."""
    chain = [
        StateTransition("state", "Open", "Closed"),
        StateTransition("state", "Closed", "Open"),
        StateTransition("state", "Open", "Closed"),
    ]
    # Set difference fails (returns empty set)
    olds = {t.old_value for t in chain}
    news = {t.new_value for t in chain}
    assert news - olds == set()

    # Transition balance uniquely identifies Closed across all permutations
    for seed in range(10):
        shuffled = list(chain)
        random.Random(seed).shuffle(shuffled)
        res = reconstruct_current_from_transitions(shuffled)
        assert res.status == "identified"
        assert res.inferred_current == "Closed"
        assert res.inferred_initial == "Open"


def test_symmetric_revert_cycle_and_sound_rejection() -> None:
    """B->T->B has S(E)={B, T}: Inconclusive for T or B, Rejected for unrelated C."""
    cycle = [
        StateTransition("website", "https://b.example", "https://t.example"),
        StateTransition("website", "https://t.example", "https://b.example"),
    ]
    res = reconstruct_current_from_transitions(cycle)
    assert res.status == "symmetric_cycle"
    assert res.inferred_current is None
    assert set(res.consistent_finals) == {"https://b.example", "https://t.example"}

    tbv = TransitionBalanceVerifier()
    v_t = tbv.adjudicate(expected_value="https://t.example", transitions=cycle)
    assert v_t.verdict == "inconclusive"
    assert v_t.evidence_source == "abstain_needs_active_inspection"

    # Sound rejection when target is outside S(E) = {B, T}
    v_other = tbv.adjudicate(expected_value="https://unrelated.example", transitions=cycle)
    assert v_other.verdict == "rejected"
    assert v_other.evidence_source == "transition_conservation"


def test_incomplete_disconnected_log_certified_inconclusive() -> None:
    """Missing middle transition (A->B, C->D) produces 2 sinks -> certified INCONCLUSIVE."""
    broken = [
        StateTransition("group", "A", "B"),
        StateTransition("group", "C", "D"),
    ]
    res = reconstruct_current_from_transitions(broken)
    assert res.status == "incomplete_log"
    assert res.n_components == 2
    assert res.inferred_current is None


def test_strict_value_equality_no_containment_bugs() -> None:
    """Strict equality rejects substring/token containment bugs ('Government' vs 'Non Government')."""
    assert not strict_value_equal("Government", "Non Government")
    assert not strict_value_equal("250", "$1,250.00")
    assert strict_value_equal("1250", "$1,250.00")
    assert strict_value_equal("1250.0", "$1,250.00")
    assert strict_value_equal("Products", "  products  ")

    tbv = TransitionBalanceVerifier()
    v1 = tbv.adjudicate(expected_value="Government", current_field_values=["Non Government"])
    assert v1.verdict == "rejected"
    v2 = tbv.adjudicate(expected_value="250", current_field_values=["$1,250.00"])
    assert v2.verdict == "rejected"


def test_prefix_vs_suffix_and_interior_omission_boundaries() -> None:
    """Verify exact partial-observation boundaries:
    - Dropped prefix (A->B dropped from A->B->C->B->D) still yields true terminal D.
    - Unrestricted missing suffix makes S(E) unbounded -> Inconclusive.
    - Dropped interior cycle-closing edge can silently shift sink (boundary of Theorem 1).
    """
    # Dropped prefix: B->C->B->D still has unique sink D
    dropped_prefix = [
        StateTransition("s", "B", "C"),
        StateTransition("s", "C", "B"),
        StateTransition("s", "B", "D"),
    ]
    res_p = reconstruct_current_from_transitions(dropped_prefix)
    assert res_p.status == "identified"
    assert res_p.inferred_current == "D"

    # Allow missing suffix -> unbounded S(E) -> Inconclusive
    res_s = reconstruct_current_from_transitions(dropped_prefix, allow_missing_suffix=True)
    assert res_s.status == "incomplete_log"
    assert res_s.consistent_finals == ()

    # Interior omission counterexample (Fable rev5): A->B->D->B->C->D minus B->D
    interior_drop = [
        StateTransition("s", "A", "B"),
        StateTransition("s", "D", "B"),
        StateTransition("s", "B", "C"),
        StateTransition("s", "C", "D"),
    ]
    res_i = reconstruct_current_from_transitions(interior_drop)
    assert res_i.status == "identified"
    assert res_i.inferred_current == "B"  # proves completeness is required for soundness


def test_current_field_overrides_stale_log() -> None:
    """Direct current-field observation overrides an incomplete log."""
    stale_log = [StateTransition("customer_group", "Individual", "Government")]
    tbv = TransitionBalanceVerifier()
    v_cur = tbv.adjudicate(
        expected_value="Government",
        current_field_values=["Non Profit"],
        transitions=stale_log,
    )
    assert v_cur.verdict == "rejected"
    assert v_cur.evidence_source == "current_field"


def test_field_filtering_and_disconnected_cycles() -> None:
    """Unrelated fields do not mix, and disconnected cycles are classified incomplete_log."""
    mixed = [
        StateTransition("item_group", "Products", "Consumable"),
        StateTransition("standard_rate", "10.0", "62.5"),
    ]
    res = reconstruct_current_from_transitions(mixed, target_field="item_group")
    assert res.status == "identified"
    assert res.inferred_current == "Consumable"

    disc_cycles = [
        StateTransition("status", "A", "B"),
        StateTransition("status", "B", "A"),
        StateTransition("status", "C", "D"),
        StateTransition("status", "D", "C"),
    ]
    res_dc = reconstruct_current_from_transitions(disc_cycles, target_field="status")
    assert res_dc.status == "incomplete_log"
    assert res_dc.n_components == 2
