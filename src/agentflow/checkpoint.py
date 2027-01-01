"""Persistence protocol and an in-memory implementation.

Layer 4: the lowest layer. The runtime depends only on the protocol, never
on a concrete store, so a database backend can replace it later.
"""

from __future__ import annotations

import copy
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
    """Storage contract: latest snapshot plus append-only history."""

    def load(self, thread_id: str) -> Checkpoint | None: ...

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None: ...

    def history(self, thread_id: str) -> tuple[Checkpoint, ...]: ...


class MemoryCheckpointer:
    """Process-local checkpointer, useful for tests and demos.

    Every save is appended to the thread's history, so load() is simply the
    last entry. The history is the audit trail a run can be inspected from.

    Isolation contract: load() and history() return deep copies, so a
    caller mutating a received Checkpoint can never corrupt what a later
    resume() would load. The runtime already freezes what it hands to
    save(); this side freezes what storage hands back out.
    """

    def __init__(self) -> None:
        self._items: dict[str, list[Checkpoint]] = {}

    def load(self, thread_id: str) -> Checkpoint | None:
        items = self._items.get(thread_id)
        return copy.deepcopy(items[-1]) if items else None

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None:
        self._items.setdefault(thread_id, []).append(checkpoint)

    def history(self, thread_id: str) -> tuple[Checkpoint, ...]:
        return tuple(copy.deepcopy(item) for item in self._items.get(thread_id, ()))
