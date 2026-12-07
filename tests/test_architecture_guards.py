"""Ownership guards for the session/catalog boundary.

The integration is an adapter: it consumes ``smartbox.session`` and never
assembles facts, imports the engine/client/transport, or calls a write path
that bypasses ``session.writes``.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADAPTER = REPO_ROOT / "custom_components" / "smartbox"

FORBIDDEN_MODULES = {
    "smartbox.core.engine",
    "smartbox.protocol.events",
    "smartbox.protocol.ws_user",
}
FORBIDDEN_NAMES = {
    "SmartboxEngine",
    "SmartboxClient",
    "Snapshot",
    "Update",
    "WsUserTransport",
}

#: The identity view owns the setup-only gates;
#: every other adapter module projects facts through the catalog/session.
FACTS_ALLOWED_MODULES = frozenset({"identity.py"})


def _adapter_sources() -> list[Path]:
    return sorted(ADAPTER.rglob("*.py"))


def test_adapter_does_not_import_engine_client_or_transport() -> None:
    """The session owns the wire; adapters see only its API."""
    offenders: list[str] = []
    for path in _adapter_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module in FORBIDDEN_MODULES:
                    offenders.append(f"{path.name}: from {module}")
                offenders.extend(
                    f"{path.name}: {module}.{alias.name}"
                    for alias in node.names
                    if alias.name in FORBIDDEN_NAMES
                )
            elif isinstance(node, ast.Import):
                offenders.extend(
                    f"{path.name}: import {alias.name}"
                    for alias in node.names
                    if alias.name in FORBIDDEN_MODULES
                )
    assert not offenders, offenders


def test_adapter_does_not_replay_protocol_events() -> None:
    """The session owns protocol-event construction for membership replay."""
    offenders: list[str] = []
    for path in _adapter_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        offenders.extend(
            f"{path.name}:{node.lineno}"
            for node in ast.walk(tree)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "ingest_event"
            )
        )
    assert not offenders, offenders


def test_adapter_does_not_construct_node_facts() -> None:
    """Only the catalog's projections build facts for production code."""
    offenders: list[str] = []
    for path in _adapter_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "NodeFacts"
            ):
                offenders.extend([f"{path.name}:{node.lineno}"])
    assert not offenders, offenders


def test_adapter_builds_facts_only_in_the_identity_view() -> None:
    """Catalog-backed modules project facts; they never assemble them."""
    offenders: list[str] = []
    for path in _adapter_sources():
        if path.name in FACTS_ALLOWED_MODULES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                offenders.extend(
                    f"{path.name}:{node.lineno}: import {alias.name}"
                    for alias in node.names
                    if alias.name == "facts_for"
                )
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "facts_for":
                    offenders.extend([f"{path.name}:{node.lineno}"])
                if isinstance(func, ast.Attribute) and func.attr == "facts_for":
                    offenders.extend([f"{path.name}:{node.lineno}"])
    assert not offenders, offenders


def test_adapter_writes_through_the_named_session_facade() -> None:
    """Every write-shaped attribute hangs off the session's write facade."""
    offenders: list[str] = []
    for path in _adapter_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr.startswith("set_")
                and isinstance(node.ctx, ast.Load)
                and not ast.unparse(node.value).endswith("writes")
            ):
                offenders.extend([f"{path.name}:{node.lineno}: {ast.unparse(node)}"])
    assert not offenders, offenders
