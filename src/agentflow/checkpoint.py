"""Persistence protocol and an in-memory implementation.

Layer 4: the lowest layer. The runtime depends only on the protocol, never
on a concrete store, so a database backend can replace it later.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .routing import Send


@dataclass(frozen=True)
class PendingInterrupt:
    """A paused superstep: which node stopped and what it asked the human."""

    node: str
    payload: Any


@dataclass(frozen=True)
class Checkpoint:
    """Snapshot of one completed superstep, or of a paused one."""

    step: int
    state: dict[str, Any]
    frontier: tuple[str | Send, ...]
    pending: PendingInterrupt | None = None


class Checkpointer(Protocol):
    """Storage contract. Any backend must implement these two methods."""

    def load(self, thread_id: str) -> Checkpoint | None: ...

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None: ...


class MemoryCheckpointer:
    """Process-local checkpointer, useful for tests and demos."""

    def __init__(self) -> None:
        self._items: dict[str, Checkpoint] = {}

    def load(self, thread_id: str) -> Checkpoint | None:
        return self._items.get(thread_id)

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None:
        self._items[thread_id] = checkpoint
