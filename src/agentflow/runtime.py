"""The compiled graph executor: a Pregel-style superstep engine.

Layer 3: depends on the leaf modules (state, routing) and on the persistence
protocol. It never imports the builder (graph.py), so the dependency arrow
always points downward.

Contracts
---------
CompiledGraph.invoke(inputs) -> final state
CompiledGraph.stream(inputs) -> iterator of Step events
A node sees the state at the START of its superstep. Sibling nodes in the
same superstep cannot see each other's updates; updates are merged after
all sibling nodes finish. That is the key invariant to learn here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator

from .checkpoint import Checkpoint, Checkpointer
from .errors import GraphExecutionError
from .routing import END, START, EdgeSet, resolve_next
from .state import StateSchema

NodeFn = Callable[[dict[str, Any]], dict[str, Any]]

MAX_STEPS = 1000


@dataclass(frozen=True)
class Step:
    """One emitted superstep, used by stream() and by the learning examples."""

    number: int
    ran: tuple[str, ...]
    state: dict[str, Any]


@dataclass(frozen=True)
class CompiledGraph:
    """Validated, immutable and executable graph."""

    schema: StateSchema
    nodes: dict[str, NodeFn]
    edges: EdgeSet
    checkpointer: Checkpointer | None = None

    def invoke(
        self,
        inputs: dict[str, Any] | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run to completion and return the final state."""
        state, _, _ = self._resume_or_start(inputs, (config or {}).get("thread_id"))
        for step in self.stream(inputs, config):
            state = step.state
        return state

    def stream(
        self,
        inputs: dict[str, Any] | None = None,
        config: dict[str, Any] | None = None,
    ) -> Iterator[Step]:
        """Run and yield a Step after every superstep."""
        config = config or {}
        thread_id = config.get("thread_id")
        state, frontier, step_number = self._resume_or_start(inputs, thread_id)

        while frontier:
            if step_number >= MAX_STEPS:
                raise GraphExecutionError(
                    f"exceeded {MAX_STEPS} supersteps; check for a loop with no exit"
                )

            snapshot = dict(state)
            updates: list[dict[str, Any]] = []
            for name in frontier:
                node = self.nodes.get(name)
                if node is None:
                    raise GraphExecutionError(f"unknown node scheduled: {name!r}")
                try:
                    update = node(snapshot)
                except Exception as exc:
                    raise GraphExecutionError(
                        f"node {name!r} failed at step {step_number}: {exc}"
                    ) from exc
                updates.append(update)

            for update in updates:
                state = self.schema.apply(state, update)

            step_number += 1
            yield Step(number=step_number, ran=frontier, state=dict(state))

            if self.checkpointer is not None and thread_id is not None:
                self.checkpointer.save(
                    thread_id,
                    Checkpoint(step_number, dict(state), self._after(frontier, state)),
                )

            frontier = self._after(frontier, state)

    def _after(self, frontier: tuple[str, ...], state: dict[str, Any]) -> tuple[str, ...]:
        """Compute the next frontier, dropping the virtual END marker."""
        following: list[str] = []
        for name in frontier:
            following.extend(resolve_next(name, state, self.edges))
        return tuple(name for name in dict.fromkeys(following) if name != END)

    def _resume_or_start(
        self,
        inputs: dict[str, Any] | None,
        thread_id: str | None,
    ) -> tuple[dict[str, Any], tuple[str, ...], int]:
        if thread_id is not None and self.checkpointer is not None:
            saved = self.checkpointer.load(thread_id)
            if saved is not None:
                return dict(saved.state), saved.frontier, saved.step

        state = self.schema.apply({}, inputs or {})
        frontier = tuple(
            name for name in resolve_next(START, state, self.edges) if name != END
        )
        return state, frontier, 0
