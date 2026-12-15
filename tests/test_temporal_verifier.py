"""Unit tests for Conservation of State Transitions Verifier (temporal_verifier.py)."""

from __future__ import annotations

import random

from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    TransitionBalanceVerifier,
    reconstruct_current_from_transitions,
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
        assert res.net_degrees["Approved"] == 1
        assert res.net_degrees["Draft"] == -1
        assert res.net_degrees["Pending"] == 0
        assert res.net_degrees["Review"] == 0


def test_symmetric_revert_cycle_certified_inconclusive() -> None:
    """B -> T -> B and T -> B -> T have identical net degree 0 -> certified INCONCLUSIVE."""
    cycle = [
        StateTransition("website", "https://b.example", "https://t.example"),
        StateTransition("website", "https://t.example", "https://b.example"),
    ]
    res = reconstruct_current_from_transitions(cycle)
    assert res.status == "symmetric_cycle"
    assert res.inferred_current is None

    v = TransitionBalanceVerifier().adjudicate(expected_value="https://t.example", transitions=cycle)
    assert v.verdict == "inconclusive"
    assert v.evidence_source == "abstain_needs_active_inspection"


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


def test_current_field_overrides_silent_write_stale_log() -> None:
    """Direct current-field observation overrides an incomplete log after a silent DB write."""
    stale_log = [StateTransition("customer_group", "Individual", "Government")]
    tbv = TransitionBalanceVerifier()
    # Without current field, log suggests Government
    v_log = tbv.adjudicate(expected_value="Government", transitions=stale_log)
    assert v_log.verdict == "verified"
    assert v_log.evidence_source == "transition_conservation"
    # With direct current-field observation ('Non Profit'), rejects stale log cleanly!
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
