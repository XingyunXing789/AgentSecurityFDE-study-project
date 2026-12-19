"""Builder API: StateGraph.

Layer 2: the only module that validates a blueprint and turns it into a
CompiledGraph. It depends downward on state, routing, checkpoint and runtime.

Contracts
---------
add_node(name, fn): fn(state) -> dict with only schema-declared fields
add_edge(src, dst): fixed transition
add_conditional_edges(src, router, path_map): dynamic transition
compile(): checks the blueprint, returns an immutable CompiledGraph
Validation happens once here, not on every run — this is what "compile"
means in an orchestration framework.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from inspect import isclass
from typing import Any, Callable

from .checkpoint import Checkpointer
from .errors import GraphValidationError
from .routing import END, START, ConditionalEdge, EdgeSet
from .runtime import CompiledGraph, NodeFn
from .state import Channel, LastValue, StateSchema


@dataclass
class StateGraph:
    """Mutable blueprint. Not executable until compile() is called."""

    schema: StateSchema
    _nodes: dict[str, NodeFn] = field(default_factory=dict)
    _static: dict[str, list[str]] = field(default_factory=dict)
    _conditional: dict[str, ConditionalEdge] = field(default_factory=dict)

    def __init__(
        self,
        fields: dict[str, Channel] | None = None,
        schema: StateSchema | None = None,
    ) -> None:
        if schema is None:
            resolved = fields or {}
            channels: dict[str, Channel] = {}
            for key, declared in resolved.items():
                if isclass(declared):
                    channels[key] = declared() if hasattr(declared, "merge") else LastValue()
                elif hasattr(declared, "merge"):
                    channels[key] = declared
                else:
                    channels[key] = LastValue()
            schema = StateSchema(fields=channels)
        self.schema = schema
        self._nodes = {}
        self._static = {}
        self._conditional = {}

    def add_node(self, name: str, fn: NodeFn | None = None) -> "StateGraph":
        """Register a node. With one argument the function name is used."""
        if fn is None:
            if not callable(name):
                raise GraphValidationError("add_node(fn) needs a callable")
            fn = name
            name = fn.__name__
        if name in (START, END):
            raise GraphValidationError(f"{name!r} is reserved")
        if name in self._nodes:
            raise GraphValidationError(f"duplicate node name: {name!r}")
        if not callable(fn):
            raise GraphValidationError(f"node {name!r} is not callable")
        self._nodes[name] = fn
        return self

    def add_edge(self, source: str, target: str) -> "StateGraph":
        """Fixed transition from source to target."""
        self._static.setdefault(source, []).append(target)
        return self

    def add_conditional_edges(
        self,
        source: str,
        router: Callable[[dict[str, Any]], Any],
        path_map: dict[str, str] | None = None,
    ) -> "StateGraph":
        """Route from source using router(state)."""
        self._conditional[source] = ConditionalEdge(source, router, path_map)
        return self

    def compile(self, checkpointer: Checkpointer | None = None) -> CompiledGraph:
        """Validate the blueprint, then freeze it into an executable graph."""
        self._validate()
        edges = EdgeSet(
            static={k: tuple(v) for k, v in self._static.items()},
            conditional=dict(self._conditional),
        )
        return CompiledGraph(
            schema=self.schema,
            nodes=dict(self._nodes),
            edges=edges,
            checkpointer=checkpointer,
        )

    def _validate(self) -> None:
        if not self._nodes:
            raise GraphValidationError("graph has no nodes")
        known = set(self._nodes) | {START, END}
        for source, targets in self._static.items():
            if source not in known:
                raise GraphValidationError(f"edge source {source!r} is not a node")
            if source in self._conditional:
                raise GraphValidationError(
                    f"node {source!r} has both static and conditional edges"
                )
            for target in targets:
                if target not in known:
                    raise GraphValidationError(f"edge target {target!r} is not a node")
        for source in self._conditional:
            if source not in known:
                raise GraphValidationError(f"router source {source!r} is not a node")
        if not self._has_entry():
            raise GraphValidationError("graph has no path from START")

    def _has_entry(self) -> bool:
        return START in self._conditional or bool(self._static.get(START))
