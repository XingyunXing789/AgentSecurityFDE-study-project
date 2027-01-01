"""Edge kinds and next-node resolution.

Layer 1 (leaf): pure decision logic. It reads state, never changes it.

Contracts
---------
Router(state) -> str | Send | list[str | Send]
    Returns the next node name(s). A plain name is a fixed target that sees
    the shared snapshot. A Send(node, values) is a dynamic task that runs
    ``node`` once with ``values`` overlaid on the snapshot, so one router
    call can fan out over a list of items.
resolve_next(source, state, edges, conditional) -> list[str | Send]
    Returns the ordered next tasks. Plain node names are de-duplicated so a
    node runs at most once per superstep; Send tasks are never de-duplicated
    because each one is a separate unit of work.
    Static edges and a conditional route on the same source are mutually
    exclusive; otherwise both branches would run.
    When a conditional edge declares a path_map, the mapping is the whole
    contract: a router value that is not a key of the map raises
    GraphValidationError naming the source and the available keys, instead
    of silently passing through and failing later as an unknown node.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .errors import GraphValidationError

START = "__start__"
END = "__end__"

Router = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class Send:
    """A dynamic task: run ``node`` once with per-task ``values``.

    ``values`` is overlaid on the current snapshot for that task only. It is
    private input, not a state update: only what the node returns is merged
    into the shared state through the schema reducers.
    """

    node: str
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConditionalEdge:
    source: str
    router: Router
    path_map: dict[str, str] | None = None


@dataclass(frozen=True)
class EdgeSet:
    static: Mapping[str, tuple[str, ...]]
    conditional: Mapping[str, ConditionalEdge]


def resolve_next(
    source: str,
    state: dict[str, Any],
    edges: EdgeSet,
) -> list[str | Send]:
    """Decide which tasks run after ``source``. Pure: state is read only."""
    route = edges.conditional.get(source)
    if route is not None:
        choice = route.router(state)
        raw = [choice] if isinstance(choice, (str, Send)) else list(choice)
        candidates: list[str | Send] = []
        for item in raw:
            if isinstance(item, Send) or route.path_map is None:
                candidates.append(item)
            elif item in route.path_map:
                candidates.append(route.path_map[item])
            else:
                raise GraphValidationError(
                    f"router for {source!r} returned {item!r}, which is not a "
                    f"key of its path_map; known keys: {sorted(route.path_map)}"
                )
    else:
        candidates = list(edges.static.get(source, ()))
    return ordered_unique(candidates)


def ordered_unique(items: list[str | Send]) -> list[str | Send]:
    """Keep order; drop repeated node names but keep every Send task."""
    seen: set[str] = set()
    ordered: list[str | Send] = []
    for item in items:
        if isinstance(item, Send):
            ordered.append(item)
        elif item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered
