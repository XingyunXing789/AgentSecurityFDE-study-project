"""Domain errors for the orchestration core.

Keeping errors in their own leaf module means every layer can raise them
without importing a higher layer.
"""

from __future__ import annotations

from typing import Any


class GraphError(Exception):
    """Base class for all errors raised by this package."""


class GraphValidationError(GraphError):
    """The graph definition is invalid (raised at build or compile time)."""


class GraphExecutionError(GraphError):
    """The graph failed while it was running."""


class Interrupt(Exception):
    """Control-flow signal raised by a node to pause and wait for a human.

    It is not an error: the engine catches it, saves the paused thread in the
    checkpointer and surfaces it to the caller as GraphInterrupted.
    """

    def __init__(self, payload: Any = None) -> None:
        super().__init__(f"graph paused for human input: {payload!r}")
        self.payload = payload


class GraphInterrupted(GraphError):
    """The graph paused at a node and needs a human decision before resuming.

    Attributes
    ----------
    thread_id: the paused thread, pass it to CompiledGraph.resume()
    node: name of the node that raised Interrupt
    payload: whatever the node passed to Interrupt(payload)
    state: committed state at the moment of the pause
    """

    def __init__(
        self,
        thread_id: str,
        node: str,
        payload: Any,
        state: dict[str, Any],
    ) -> None:
        super().__init__(
            f"graph paused at node {node!r} on thread {thread_id!r}; "
            f"call resume({thread_id!r}, update) to continue"
        )
        self.thread_id = thread_id
        self.node = node
        self.payload = payload
        self.state = dict(state)
