"""Edge kinds and next-node resolution.

Layer 1 (leaf): pure decision logic. It reads state, never changes it.

Contracts
---------
Router(state) -> str | list[str]
    Returns the name of the next node (or node names for a parallel fan-out).
resolve_next(source, state, edges, conditional) -> list[str]
    Returns the ordered, de-duplicated list of nodes to run in the next step.
    Static edges and a conditional route on the same source are mutually
    exclusive; otherwise both branches would run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

START = "__start__"
END = "__end__"

Router = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class ConditionalEdge:
    source: str
    router: Router
    path_map: dict[str, str] | None = None


@dataclass(frozen=True)
class EdgeSet:
    static: dict[str, tuple[str, ...]]
    conditional: dict[str, ConditionalEdge]


def resolve_next(
    source: str,
    state: dict[str, Any],
    edges: EdgeSet,
) -> list[str]:
    """Decide which nodes run after ``source``. Pure: state is read only."""
    route = edges.conditional.get(source)
    if route is not None:
        choice = route.router(state)
        choices = [choice] if isinstance(choice, str) else list(choice)
        if route.path_map is not None:
            choices = [route.path_map.get(item, item) for item in choices]
        candidates = choices
    else:
        candidates = list(edges.static.get(source, ()))
    return _unique(candidates)


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered
