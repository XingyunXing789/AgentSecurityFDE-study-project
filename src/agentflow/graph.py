"""Builder API: StateGraph.

Layer 2: the only module that validates a blueprint and turns it into a
CompiledGraph. It depends downward on state, routing, checkpoint and runtime.

Contracts
---------
add_node(name, fn, retry=None): fn(state) -> dict with only schema fields
add_edge(src, dst): fixed transition
add_conditional_edges(src, router, path_map): dynamic transition
compile(): checks the blueprint, returns an immutable CompiledGraph
Validation happens once here, not on every run — this is what "compile"
means in an orchestration framework.

Validation rules
----------------
Every edge endpoint must be a real node, except that a source may be START
and a target may be END. START is never a target and END is never a source.
A node may have static edges or one conditional edge, not both, and not two
conditional registrations: the second one is rejected instead of silently
replacing the first. Every target named in a conditional path_map must also
exist, so a typo fails at compile time instead of at runtime.

Retry policy
------------
A RetryPolicy is applied here, at build time, by wrapping the node function.
The runtime never learns about retries: it still receives a plain node
callable. Interrupt is control flow, not a failure, so it is never retried.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from functools import wraps
from inspect import isclass
from typing import Any, Callable

from .checkpoint import Checkpointer
from .errors import GraphExecutionError, GraphValidationError, Interrupt
from .routing import END, START, ConditionalEdge, EdgeSet
from .runtime import CompiledGraph, NodeFn
from .state import Channel, LastValue, StateSchema


@dataclass(frozen=True)
class RetryPolicy:
    """How many times a failing node is retried before the run fails."""

    max_attempts: int = 3
    backoff_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise GraphValidationError("max_attempts must be at least 1")
        if self.backoff_seconds < 0:
            raise GraphValidationError("backoff_seconds must not be negative")


def _with_retry(name: str, fn: NodeFn, policy: RetryPolicy) -> NodeFn:
    """Return a node callable that retries ordinary failures."""

    @wraps(fn)
    def wrapped(state: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, policy.max_attempts + 1):
            try:
                return fn(state)
            except Interrupt:
                raise
            except Exception as exc:
                last_error = exc
                if attempt < policy.max_attempts and policy.backoff_seconds:
                    time.sleep(policy.backoff_seconds)
        raise GraphExecutionError(
            f"node {name!r} failed after {policy.max_attempts} attempts: {last_error}"
        ) from last_error

    return wrapped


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

    def add_node(
        self,
        name: str,
        fn: NodeFn | None = None,
        retry: RetryPolicy | None = None,
    ) -> "StateGraph":
        """Register a node. With one argument the function name is used.

        ``retry`` wraps the function at build time; the runtime stays unaware.
        """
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
        self._nodes[name] = _with_retry(name, fn, retry) if retry is not None else fn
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
        if source in self._conditional:
            raise GraphValidationError(
                f"node {source!r} already has conditional edges"
            )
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
        nodes = set(self._nodes)
        sources = nodes | {START}
        targets = nodes | {END}
        for source, targets_of_source in self._static.items():
            if source not in sources:
                raise GraphValidationError(f"edge source {source!r} is not a node")
            if source in self._conditional:
                raise GraphValidationError(
                    f"node {source!r} has both static and conditional edges"
                )
            for target in targets_of_source:
                if target not in targets:
                    raise GraphValidationError(f"edge target {target!r} is not a node")
        for source, route in self._conditional.items():
            if source not in sources:
                raise GraphValidationError(f"router source {source!r} is not a node")
            if route.path_map is None:
                continue
            for key, target in route.path_map.items():
                if target not in targets:
                    raise GraphValidationError(
                        f"path_map for {source!r} maps {key!r} to "
                        f"unknown node {target!r}"
                    )
        if not self._has_entry():
            raise GraphValidationError("graph has no path from START")

    def _has_entry(self) -> bool:
        return START in self._conditional or bool(self._static.get(START))
