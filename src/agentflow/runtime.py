"""The compiled graph executor: a Pregel-style superstep engine.

Layer 3: depends on the leaf modules (errors, state, routing) and on the
persistence protocol. It never imports the builder (graph.py), so the
dependency arrow always points downward.

Contracts
---------
CompiledGraph.invoke(inputs) -> final state
CompiledGraph.stream(inputs) -> iterator of Step events
CompiledGraph.resume(thread_id, update) -> final state
CompiledGraph.resume_stream(thread_id, update) -> iterator of Step events
CompiledGraph.history(thread_id) -> tuple of every saved Checkpoint
Step.updates -> (node name, raw update dict) pairs from one superstep
CompiledGraph.history(thread_id) -> every saved snapshot, deep-copied, so
no later run can retroactively change an archived checkpoint

Checkpoint timing invariant
---------------------------
A checkpoint is saved BEFORE a Step is yielded, and the very first
checkpoint of a fresh thread is step 0 (the input state and entry frontier).
So a consumer that stops iterating early still leaves a resumable
checkpoint behind, and history() always starts with what the run was given.

Router error invariant
----------------------
Only nodes may pause a run. A router that raises Interrupt, or any other
exception, is a programming error and surfaces as GraphExecutionError
naming the source node, never as a raw Interrupt escaping to the caller.

Superstep invariant
-------------------
A node sees the state at the START of its superstep. Sibling nodes in the
same superstep cannot see each other's updates; updates are merged after
all sibling nodes finish. Isolation is enforced, not assumed: every node
receives a deep copy of the snapshot, so mutating the input dict (or any
nested list in it) can never leak into siblings, into the shared state,
or into an already saved checkpoint.

Emitted Step invariant
----------------------
Every Step handed to the caller is fully frozen: ``state`` AND ``updates``
are deep copies of what the engine held at that moment. A consumer that
mutates a received Step (including nested content inside ``updates``) can
never reach the live state, a saved checkpoint, or a sibling node's
output. Isolation is symmetric: what leaves the engine is a copy, and
what enters a node is a copy.

Interrupt invariant
-------------------
A node may pause the whole run by raising Interrupt(payload). The engine
saves a checkpoint that marks the pending node and payload, then raises
GraphInterrupted to the caller. Any updates from sibling nodes of that
superstep are discarded (rolled back), and resume(thread_id, update) merges
the human update and re-runs the whole paused superstep from its first node.
So nodes should stay side-effect free until their superstep commits.

Dynamic fan-out invariant
-------------------------
A router may return Send(node, values) tasks. Every task runs in the same
superstep with its own values overlaid on the shared snapshot; the values
are private input and never leak into the shared state. Each task's return
value merges through the schema reducers in frontier order, so a fan-in
field normally uses Append.
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping

from .checkpoint import Checkpoint, Checkpointer, PendingInterrupt
from .errors import (
    GraphExecutionError,
    GraphInterrupted,
    GraphValidationError,
    Interrupt,
)
from .extensions import AuditEvent, AuditSink
from .routing import END, START, EdgeSet, Send, ordered_unique, resolve_next
from .state import StateSchema

NodeFn = Callable[[dict[str, Any]], dict[str, Any]]
FrontierItem = str | Send

MAX_STEPS = 1000


@dataclass(frozen=True)
class Step:
    """One emitted superstep, used by stream() and by the learning examples.

    ``state`` is the merged state after the superstep. ``updates`` keeps the
    raw dict each node returned, keyed by node name, before merging, so a
    caller can tell which node produced which change. When a node is fanned
    out with Send, its name appears once per task in ``ran`` and ``updates``.
    """

    number: int
    ran: tuple[str, ...]
    state: dict[str, Any]
    updates: tuple[tuple[str, dict[str, Any]], ...] = ()


@dataclass(frozen=True)
class CompiledGraph:
    """Validated, immutable and executable graph."""

    schema: StateSchema
    nodes: Mapping[str, NodeFn]
    edges: EdgeSet
    checkpointer: Checkpointer | None = None
    audit_sink: AuditSink | None = None

    def invoke(
        self,
        inputs: dict[str, Any] | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run to completion and return the final state."""
        config = config or {}
        thread_id = config.get("thread_id")
        state, frontier, step_number, pending = self._load(inputs, thread_id)
        if pending is not None:
            raise self._paused(thread_id, pending, state)
        for step in self._run(state, frontier, step_number, thread_id):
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
        state, frontier, step_number, pending = self._load(inputs, thread_id)
        if pending is not None:
            raise self._paused(thread_id, pending, state)
        yield from self._run(state, frontier, step_number, thread_id)

    def resume(
        self,
        thread_id: str,
        update: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Apply a human update to a paused thread and run to completion."""
        final: dict[str, Any] | None = None
        for step in self.resume_stream(thread_id, update):
            final = step.state
        if final is None:
            return self._require_checkpoint(thread_id).state
        return final

    def resume_stream(
        self,
        thread_id: str,
        update: dict[str, Any] | None = None,
    ) -> Iterator[Step]:
        """Continue a paused thread, applying ``update`` before re-running."""
        saved = self._require_checkpoint(thread_id)
        if saved.pending is None:
            if saved.frontier:
                raise GraphExecutionError(
                    f"thread {thread_id!r} is not paused (mid-run): call "
                    "invoke({}, {'thread_id': ...}) to continue it; resume() "
                    "is only for threads waiting on an Interrupt"
                )
            raise GraphExecutionError(
                f"thread {thread_id!r} already finished; there is nothing to "
                "resume. Start a new thread_id or re-invoke it to run again"
            )
        state = copy.deepcopy(saved.state)
        if update:
            state = self.schema.apply(state, update)
        # Deep copy the frontier as well: the archived one must stay frozen
        # against whatever the continued run does with its tasks.
        yield from self._run(state, copy.deepcopy(saved.frontier), saved.step, thread_id)

    def history(self, thread_id: str) -> tuple[Checkpoint, ...]:
        """Return every checkpoint saved for ``thread_id``, oldest first."""
        if self.checkpointer is None:
            raise GraphExecutionError(
                "history() needs a compiled graph with a checkpointer"
            )
        return self.checkpointer.history(thread_id)

    def _run(
        self,
        state: dict[str, Any],
        frontier: tuple[FrontierItem, ...],
        step_number: int,
        thread_id: str | None,
    ) -> Iterator[Step]:
        # Optional audit trail: the sink records who / when / what / how
        # long. Per the AuditSink contract an implementation never raises
        # into the run, so the engine calls it directly.
        sink = self.audit_sink
        if sink is not None:
            sink.observe(AuditEvent(
                actor="", action="run_start", when_epoch_s=time.time(),
                details={"thread_id": thread_id},
            ))
        while frontier:
            if step_number >= MAX_STEPS:
                raise GraphExecutionError(
                    f"exceeded {MAX_STEPS} supersteps; check for a loop with no exit"
                )

            snapshot = dict(state)
            outputs: list[tuple[str, dict[str, Any]]] = []
            paused: tuple[str, Any] | None = None
            for item in frontier:
                name, node_input = self._task_input(item, snapshot)
                node = self.nodes.get(name)
                if node is None:
                    raise GraphExecutionError(f"unknown node scheduled: {name!r}")
                started = time.perf_counter()
                try:
                    outputs.append((name, node(node_input)))
                except Interrupt as signal:
                    # A pause is control flow, not a node failure: no
                    # node_end event fires and run_end is not reached,
                    # because the run did not finish.
                    paused = (name, signal.payload)
                    break
                except GraphExecutionError:
                    # A node wrapper (for example a retry policy) already
                    # gave a precise message; do not wrap it a second time.
                    self._audit_node(sink, thread_id, name, step_number,
                                     started, "GraphExecutionError")
                    raise
                except Exception as exc:
                    self._audit_node(sink, thread_id, name, step_number,
                                     started, str(exc))
                    raise GraphExecutionError(
                        f"node {name!r} failed at step {step_number}: {exc}"
                    ) from exc
                self._audit_node(sink, thread_id, name, step_number, started, None)

            if paused is not None:
                name, payload = paused
                if thread_id is None or self.checkpointer is None:
                    raise GraphExecutionError(
                        f"node {name!r} raised Interrupt, but no checkpointer or "
                        "thread_id was given; compile(checkpointer=...) and pass "
                        "config={'thread_id': ...} so the run can be resumed"
                    )
                self.checkpointer.save(
                    thread_id,
                    Checkpoint(
                        step_number,
                        dict(state),
                        frontier,
                        PendingInterrupt(name, payload),
                    ),
                )
                raise GraphInterrupted(thread_id, name, payload, state)

            for name, update in outputs:
                try:
                    state = self.schema.apply(state, update)
                except GraphValidationError as exc:
                    raise GraphValidationError(
                        f"node {name!r} returned an invalid update: {exc}"
                    ) from exc

            step_number += 1
            next_frontier = self._after(frontier, state, step_number)
            # Save before yielding: an early-stopping consumer still leaves
            # a resumable checkpoint behind.
            self._save(thread_id, Checkpoint(step_number, dict(state), next_frontier))
            yield Step(
                number=step_number,
                ran=tuple(
                    item.node if isinstance(item, Send) else item for item in frontier
                ),
                # Deep copies keep every emitted Step a frozen snapshot:
                # later supersteps cannot retroactively change the state, and
                # the caller cannot reach live state through ``updates``.
                state=copy.deepcopy(state),
                updates=tuple(
                    (name, copy.deepcopy(update)) for name, update in outputs
                ),
            )
            frontier = next_frontier
        if sink is not None:
            sink.observe(AuditEvent(
                actor="", action="run_end", when_epoch_s=time.time(),
                details={"thread_id": thread_id},
            ))

    def _audit_node(
        self,
        sink: AuditSink | None,
        thread_id: str | None,
        node: str,
        step_number: int,
        started: float,
        error: str | None,
    ) -> None:
        """Emit one node_end audit event (no-op without a sink)."""
        if sink is None:
            return
        sink.observe(AuditEvent(
            actor="", action="node_end", when_epoch_s=time.time(),
            duration_ms=(time.perf_counter() - started) * 1000.0,
            details={
                "thread_id": thread_id, "node": node,
                "step": step_number, "error": error,
            },
        ))

    def _task_input(
        self,
        item: FrontierItem,
        snapshot: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        """Resolve a frontier entry into a node name and its private input."""
        if not isinstance(item, Send):
            # Deep copy: a node that mutates its input in place must not be
            # able to touch the snapshot its siblings are reading.
            return item, copy.deepcopy(snapshot)
        if not isinstance(item.values, dict):
            raise GraphExecutionError(
                f"Send({item.node!r}) values must be a dict, "
                f"got {type(item.values).__name__}"
            )
        return item.node, copy.deepcopy({**snapshot, **item.values})

    def _next(
        self,
        source: str,
        state: dict[str, Any],
        step_number: int | None = None,
    ) -> list[str | Send]:
        """Resolve one source's next tasks; router failures become domain errors."""
        where = " at entry" if step_number is None else f" at step {step_number}"
        try:
            return resolve_next(source, state, self.edges)
        except Interrupt as exc:
            raise GraphExecutionError(
                f"router for {source!r} raised Interrupt{where}; "
                "only nodes can pause a run"
            ) from exc
        except GraphExecutionError:
            raise
        except Exception as exc:
            raise GraphExecutionError(
                f"router for {source!r} failed{where}: {exc}"
            ) from exc

    def _after(
        self,
        frontier: tuple[FrontierItem, ...],
        state: dict[str, Any],
        step_number: int | None = None,
    ) -> tuple[FrontierItem, ...]:
        """Compute the next frontier, dropping the virtual END marker."""
        following: list[FrontierItem] = []
        for item in frontier:
            source = item.node if isinstance(item, Send) else item
            following.extend(self._next(source, state, step_number))
        return tuple(
            entry
            for entry in ordered_unique(following)
            if not (isinstance(entry, str) and entry == END)
        )

    def _load(
        self,
        inputs: dict[str, Any] | None,
        thread_id: str | None,
    ) -> tuple[dict[str, Any], tuple[FrontierItem, ...], int, PendingInterrupt | None]:
        """Load a saved checkpoint, or build the initial state from inputs."""
        if thread_id is not None and self.checkpointer is not None:
            saved = self.checkpointer.load(thread_id)
            if saved is not None:
                if inputs:
                    raise GraphValidationError(
                        f"thread {thread_id!r} already has a checkpoint, so "
                        "these inputs would be silently ignored; pass "
                        "inputs={{}} (or None) to continue the thread, or "
                        "use a fresh thread_id to start over"
                    )
                return (
                    copy.deepcopy(saved.state),
                    copy.deepcopy(saved.frontier),
                    saved.step,
                    saved.pending,
                )

        state = self.schema.apply({}, inputs or {})
        frontier = tuple(
            entry
            for entry in self._next(START, state)
            if not (isinstance(entry, str) and entry == END)
        )
        # Step 0 snapshot: the audit trail starts with what the run was given.
        self._save(thread_id, Checkpoint(0, dict(state), frontier))
        return state, frontier, 0, None

    def _require_checkpoint(self, thread_id: str) -> Checkpoint:
        if self.checkpointer is None:
            raise GraphExecutionError(
                "resume() needs a compiled graph with a checkpointer"
            )
        saved = self.checkpointer.load(thread_id)
        if saved is None:
            raise GraphExecutionError(f"no checkpoint saved for thread {thread_id!r}")
        return saved

    def _paused(
        self,
        thread_id: str | None,
        pending: PendingInterrupt,
        state: dict[str, Any],
    ) -> GraphInterrupted:
        return GraphInterrupted(thread_id or "", pending.node, pending.payload, state)

    def _save(self, thread_id: str | None, checkpoint: Checkpoint) -> None:
        if thread_id is not None and self.checkpointer is not None:
            # Deep copy into storage: the archived snapshot must stay frozen
            # even if the live state keeps changing.
            frozen = Checkpoint(
                checkpoint.step,
                copy.deepcopy(checkpoint.state),
                # The frontier is archived too: Send.values in a stored
                # frontier must stay frozen like the state beside it.
                copy.deepcopy(checkpoint.frontier),
                checkpoint.pending,
            )
            self.checkpointer.save(thread_id, frozen)
