"""Concrete persistence backends that implement the Checkpointer protocol.

Layer 4 (implementation): depends only on checkpoint.py. The runtime never
imports this module; you opt in by passing an instance to
compile(checkpointer=...). That is what "depend on the protocol, not the
implementation" looks like in practice: swapping MemoryCheckpointer for
JsonFileCheckpointer needs no change in runtime.py.

Contracts
---------
JsonFileCheckpointer(directory) -> Checkpointer
    save(thread_id, checkpoint) writes one JSON file per thread, replacing
    it atomically, so a crash cannot leave a half-written checkpoint.
    load(thread_id) returns the latest Checkpoint, or None.
    A thread_id is reduced to a safe file name, so a hostile id such as
    "../../etc/passwd" cannot escape the storage directory.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .checkpoint import Checkpoint, PendingInterrupt
from .routing import Send

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")


def _file_stem(thread_id: str) -> str:
    """Turn any thread id into a file name that stays inside the directory."""
    cleaned = _UNSAFE.sub("_", thread_id).strip("_")
    return cleaned or "thread"


def _encode_item(item: str | Send) -> str | dict[str, Any]:
    """Frontier entries are node names, or Send tasks serialised as objects."""
    if isinstance(item, Send):
        return {"send": item.node, "values": item.values}
    return item


def _decode_item(raw: Any) -> str | Send:
    if isinstance(raw, dict):
        return Send(raw["send"], raw.get("values") or {})
    return raw


class JsonFileCheckpointer:
    """Store each thread's latest checkpoint as one JSON file on disk.

    Suitable for a single process or for resuming in a new process; not for
    concurrent writers on the same thread.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def path_for(self, thread_id: str) -> Path:
        """Where the checkpoint for ``thread_id`` is stored."""
        return self.directory / f"{_file_stem(thread_id)}.json"

    def load(self, thread_id: str) -> Checkpoint | None:
        path = self.path_for(thread_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        pending: PendingInterrupt | None = None
        raw_pending = data.get("pending")
        if raw_pending is not None:
            pending = PendingInterrupt(raw_pending["node"], raw_pending["payload"])
        return Checkpoint(
            step=data["step"],
            state=data["state"],
            frontier=tuple(_decode_item(item) for item in data["frontier"]),
            pending=pending,
        )

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "step": checkpoint.step,
            "state": checkpoint.state,
            "frontier": [_encode_item(item) for item in checkpoint.frontier],
            "pending": None,
        }
        if checkpoint.pending is not None:
            payload["pending"] = {
                "node": checkpoint.pending.node,
                "payload": checkpoint.pending.payload,
            }
        path = self.path_for(thread_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
