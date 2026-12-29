"""Shared helpers for the quality gates.

Why this exists: Langfuse's run_experiment silently DROPS an item whose task crashed, and an evaluator
that crashes simply leaves its score out. Averaging "the results we got" then hides failures: with
8 of 9 advice scenarios crashing, the one that finished made the pass rate 100 %. So every gate first
checks that each EXPECTED item produced every REQUIRED score; anything missing fails the gate.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable


def scores_by_item(item_results, id_of: Callable) -> dict[str, dict[str, object]]:
    """{item id: {score name: value}} for the items that came back."""
    return {id_of(r.item): {e.name: e.value for e in r.evaluations} for r in item_results}


def missing_items(item_results, expected_ids: Iterable[str], id_of: Callable,
                  required: Iterable[str]) -> list[str]:
    """Expected ids that crashed, never ran, or lack one of the required scores (with the reason)."""
    got = scores_by_item(item_results, id_of)
    problems = []
    for item_id in expected_ids:
        if item_id not in got:
            problems.append(f"{item_id} (no result)")
            continue
        absent = [name for name in required if name not in got[item_id]]
        if absent:
            problems.append(f"{item_id} (missing {', '.join(absent)})")
    return problems
