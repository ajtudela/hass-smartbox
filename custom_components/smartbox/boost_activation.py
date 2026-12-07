"""Boost and runback activation, planned by the library.

The vendor frame rules live in ``smartbox.device.boost``. This module keeps the
integration's entry points, translates the Home Assistant inputs — the
discovery node record and the per-node preference store — and maps a refusal to
a translated service error, so the ``boost_*``/``runback_*`` messages stay
unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from smartbox.device import BoostPreferences, NodeFacts
from smartbox.device.boost import (
    BoostPlan,
    BoostPlanError,
    plan_boost as _plan_boost,
    plan_runback as _plan_runback,
)

from .exceptions import validation_error

if TYPE_CHECKING:
    from collections.abc import Callable

    from smartbox.core.state import NodeState
    from smartbox.protocol.client import NodeRef
    from smartbox.session import SessionWrites

    from .boost_prefs import BoostPrefs
    from .identity import SmartboxNodeInfo


def plan_boost(
    node: SmartboxNodeInfo,
    state: NodeState | None,
    prefs: BoostPrefs | None,
    *,
    facts: NodeFacts | None = None,
) -> BoostPlan:
    """Resolve the boost activation for one node.

    Production callers pass the session's live-precedence facts; the
    discovery projection is the fallback for previews and tests.
    """
    return _activation(_plan_boost, node, state, prefs, facts)


def plan_runback(
    node: SmartboxNodeInfo,
    state: NodeState | None,
    prefs: BoostPrefs | None,
    *,
    facts: NodeFacts | None = None,
) -> BoostPlan:
    """Resolve a runback activation, which only the FULL endpoint carries."""
    return _activation(_plan_runback, node, state, prefs, facts)


def _activation(
    planner: Callable[[NodeFacts, BoostPreferences | None], BoostPlan],
    node: SmartboxNodeInfo,
    state: NodeState | None,
    prefs: BoostPrefs | None,
    facts: NodeFacts | None,
) -> BoostPlan:
    resolved = facts if facts is not None else node.facts.with_state(state)
    try:
        return planner(resolved, _prefs(prefs, node))
    except BoostPlanError as err:
        key = f"{err.kind}_{err.reason}"
        raise validation_error(key, **err.detail) from err


async def apply_boost_plan(
    writes: SessionWrites,
    dev_id: str,
    ref: NodeRef,
    plan: BoostPlan,
) -> None:
    """Send one resolved activation on the controller's path."""
    await writes.apply_boost_plan(dev_id, ref, plan)


async def deactivate_boost(
    writes: SessionWrites,
    dev_id: str,
    ref: NodeRef,
    *,
    legacy: bool,
) -> None:
    """Deactivate boost on the path the controller family uses."""
    await writes.set_boost(dev_id, ref, on=False, legacy=legacy)


def _prefs(prefs: BoostPrefs | None, node: SmartboxNodeInfo) -> BoostPreferences | None:
    if prefs is None:
        return None
    record = prefs.get(node.node_id)
    return BoostPreferences(
        boost_temp_c=record.boost_temp_c,
        boost_time=record.boost_time,
        runback_temp_c=record.runback_temp_c,
        runback_time=record.runback_time,
    )
