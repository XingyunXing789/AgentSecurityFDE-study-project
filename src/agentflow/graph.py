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
means in an orchestration framework. Immutability is enforced, not just
claimed: nodes, edge tables and schema fields are wrapped in read-only
mappings, so mutating the blueprint after compile() cannot change a
compiled graph and mutating a compiled graph raises TypeError.

Validation rules
----------------
Every edge endpoint must be a real node, except that a source may be START
and a target may be END. START is never a target and END is never a source.
A node may have static edges or one conditional edge, not both, and not two
conditional registrations: the second one is rejected instead of silently
replacing the first. Every target named in a conditional path_map must also
exist, so a typo fails at compile time instead of at runtime. Every node
must be reachable from START, so a dead node fails at compile time instead
of silently never running.

Subgraph composition
--------------------
add_node(name, subgraph) accepts a CompiledGraph and wraps it as a node:
the parent state restricted to the subgraph's schema is passed in, the
subgraph runs to completion, and its result is folded back into the parent.
A field shared by both schemas must use the same reducer family on both
sides: Append on both (the parent receives only the entries the subgraph
added) or LastValue on both (the parent receives the final value). Fields
private to the subgraph are dropped, so a subgraph can keep scratch state.

Retry policy
------------
A RetryPolicy is applied here, at build time, by wrapping the node function.
The runtime never learns about retries: it still receives a plain node
callable. Interrupt is control flow, not a failure, so it is never retried.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from functools import wraps
from inspect import isclass
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .checkpoint import Checkpointer
from .errors import GraphExecutionError, GraphValidationError, Interrupt
from .extensions import AuditSink
from .routing import END, START, ConditionalEdge, EdgeSet
from .runtime import CompiledGraph, NodeFn
from .state import Append, Channel, LastValue, StateSchema


@dataclass(frozen=True)
class RetryPolicy:
    """How many times a failing node is retried before the run fails.

    The wait before each retry grows exponentially: attempt 1 waits
    ``backoff_seconds``, attempt 2 waits ``backoff_seconds * multiplier``,
    and so on, capped at ``max_backoff_seconds``. ``backoff_seconds == 0``
    still means "retry immediately".
    """

    max_attempts: int = 3
    backoff_seconds: float = 0.0
    multiplier: float = 2.0
    max_backoff_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise GraphValidationError("max_attempts must be at least 1")
        if self.backoff_seconds < 0:
            raise GraphValidationError("backoff_seconds must not be negative")
        if self.multiplier < 1:
            raise GraphValidationError("multiplier must be at least 1")
        if self.max_backoff_seconds < 0:
            raise GraphValidationError("max_backoff_seconds must not be negative")

    def delay_before(self, attempt: int) -> float:
        """Seconds to wait before retry number ``attempt`` (1-based). Pure."""
        if self.backoff_seconds <= 0 or attempt < 1:
            return 0.0
        raw = self.backoff_seconds * self.multiplier ** (attempt - 1)
        return min(raw, self.max_backoff_seconds)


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
                if attempt < policy.max_attempts:
                    delay = policy.delay_before(attempt)
                    if delay:
                        time.sleep(delay)
        raise GraphExecutionError(
            f"node {name!r} failed after {policy.max_attempts} attempts: {last_error}"
        ) from last_error

    return wrapped


def _subgraph_node(name: str, graph: CompiledGraph, parent: StateSchema) -> NodeFn:
    """Adapt a compiled graph into an ordinary node callable of the parent.

    Input: the parent state restricted to fields the subgraph declares.
    Output: for every subgraph field, the value to merge into the parent.
    When both sides use Append only the newly appended entries are returned.
    """

    def run(state: dict[str, Any]) -> dict[str, Any]:
        shared = {key: state[key] for key in graph.schema.fields if key in state}
        try:
            result = graph.invoke(shared)
        except GraphExecutionError as exc:
            raise GraphExecutionError(f"subgraph node {name!r} failed: {exc}") from exc
        except GraphValidationError as exc:
            raise GraphValidationError(
                f"subgraph node {name!r} returned an invalid update: {exc}"
            ) from exc
        update: dict[str, Any] = {}
        for key in graph.schema.fields:
            # Fields private to the subgraph are scratch space: never merge.
            if key not in parent.fields or key not in result:
                continue
            if key not in state:
                update[key] = result[key]
            elif isinstance(parent.fields[key], Append):
                before = list(state[key] or [])
                after = list(result[key] or [])
                update[key] = after[len(before):]
            else:
                update[key] = result[key]
        return update

    run.__name__ = name
    return run


@dataclass
class StateGraph:
    """Mutable blueprint. Not executable until compile() is called."""

    schema: StateSchema
    _nodes: dict[str, NodeFn] = field(default_factory=dict)
    _static: dict[str, list[str]] = field(default_factory=dict)
    _conditional: dict[str, ConditionalEdge] = field(default_factory=dict)
    _subgraphs: dict[str, CompiledGraph] = field(default_factory=dict)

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
        self._subgraphs = {}

    def add_node(
        self,
        name: str,
        fn: NodeFn | None = None,
        retry: RetryPolicy | None = None,
    ) -> "StateGraph":
        """Register a node. With one argument the function name is used.

        ``fn`` may also be a compiled subgraph, which is wrapped into a
        plain node callable so the runtime never learns about nesting.
        ``retry`` wraps the callable at build time; the runtime stays unaware.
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
        if isinstance(fn, CompiledGraph):
            self._subgraphs[name] = fn
            node: NodeFn = _subgraph_node(name, fn, self.schema)
        elif callable(fn):
            node = fn
        else:
            raise GraphValidationError(f"node {name!r} is not callable")
        self._nodes[name] = _with_retry(name, node, retry) if retry is not None else node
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

    def compile(
        self,
        checkpointer: Checkpointer | None = None,
        audit_sink: AuditSink | None = None,
    ) -> CompiledGraph:
        """Validate the blueprint, then freeze it into an executable graph.

        ``audit_sink`` accepts any AuditSink implementation (see
        extensions.py / audit_sink.py): it observes run and node events
        but cannot change them.
        """
        self._validate()
        edges = EdgeSet(
            static=MappingProxyType({k: tuple(v) for k, v in self._static.items()}),
            conditional=MappingProxyType(dict(self._conditional)),
        )
        return CompiledGraph(
            schema=self.schema,
            nodes=MappingProxyType(dict(self._nodes)),
            edges=edges,
            checkpointer=checkpointer,
            audit_sink=audit_sink,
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
        for name, sub in self._subgraphs.items():
            for key, sub_channel in sub.schema.fields.items():
                parent_channel = self.schema.fields.get(key)
                if parent_channel is None:
                    continue
                if isinstance(parent_channel, Append) != isinstance(sub_channel, Append):
                    raise GraphValidationError(
                        f"subgraph node {name!r} shares field {key!r} with an "
                        "incompatible reducer: use Append on both sides or "
                        "LastValue on both sides"
                    )
        if not self._has_entry():
            raise GraphValidationError("graph has no path from START")
        unreachable = sorted(nodes - self._reachable_nodes())
        if unreachable:
            raise GraphValidationError(
                f"node(s) unreachable from START: {unreachable}; "
                "add an edge that reaches them"
            )

    def _has_entry(self) -> bool:
        return START in self._conditional or bool(self._static.get(START))

    def _reachable_nodes(self) -> set[str]:
        """Nodes reachable from START. A conditional edge without path_map is
        treated as able to reach any node, so the check never rejects a
        graph that can actually run."""
        nodes = set(self._nodes)
        outgoing: dict[str, set[str]] = {}
        for source, targets in self._static.items():
            outgoing.setdefault(source, set()).update(targets)
        for source, route in self._conditional.items():
            if route.path_map is None:
                outgoing.setdefault(source, set()).update(nodes)
            else:
                outgoing.setdefault(source, set()).update(route.path_map.values())
        seen: set[str] = set()
        queue = deque([START])
        while queue:
            for target in outgoing.get(queue.popleft(), ()):
                if target in nodes and target not in seen:
                    seen.add(target)
                    queue.append(target)
        return seen
