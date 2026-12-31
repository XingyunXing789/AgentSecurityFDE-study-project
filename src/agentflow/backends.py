"""Concrete persistence backends that implement the Checkpointer protocol.

Layer 4 (implementation): depends only on checkpoint.py. The runtime never
imports this module; you opt in by passing an instance to
compile(checkpointer=...). That is what "depend on the protocol, not the
implementation" looks like in practice: swapping MemoryCheckpointer for
JsonFileCheckpointer needs no change in runtime.py.

Contracts
---------
JsonFileCheckpointer(directory) -> Checkpointer
    save(thread_id, checkpoint) appends to the thread's history and rewrites
    one JSON file per thread atomically, so a crash cannot leave a
    half-written checkpoint.
    load(thread_id) returns the latest Checkpoint, or None.
    history(thread_id) returns every saved Checkpoint, oldest first.
    A thread_id is reduced to a safe file name, so a hostile id such as
    "../../etc/passwd" cannot escape the storage directory.

File format: {"latest": <checkpoint>, "history": [<checkpoint>, ...]}.
A legacy single-checkpoint file (the checkpoint at top level) is still
readable and is treated as a one-entry history.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .checkpoint import Checkpoint, PendingInterrupt
from .errors import GraphExecutionError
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


def _encode_checkpoint(checkpoint: Checkpoint) -> dict[str, Any]:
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
    return payload


def _decode_checkpoint(data: dict[str, Any]) -> Checkpoint:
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


class JsonFileCheckpointer:
    """Store each thread's checkpoint history as one JSON file on disk.

    Suitable for a single process or for resuming in a new process; not for
    concurrent writers on the same thread. History grows with every
    superstep, so prune it if a thread runs for a very long time.
    """

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def path_for(self, thread_id: str) -> Path:
        """Where the checkpoint for ``thread_id`` is stored."""
        return self.directory / f"{_file_stem(thread_id)}.json"

    def _read_history(self, path: Path) -> list[dict[str, Any]]:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "history" in data:
            return list(data["history"])
        return [data]

    def load(self, thread_id: str) -> Checkpoint | None:
        path = self.path_for(thread_id)
        if not path.exists():
            return None
        entries = self._read_history(path)
        return _decode_checkpoint(entries[-1]) if entries else None

    def history(self, thread_id: str) -> tuple[Checkpoint, ...]:
        path = self.path_for(thread_id)
        if not path.exists():
            return ()
        return tuple(_decode_checkpoint(entry) for entry in self._read_history(path))

    def save(self, thread_id: str, checkpoint: Checkpoint) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.path_for(thread_id)
        entries = self._read_history(path) if path.exists() else []
        entries.append(_encode_checkpoint(checkpoint))
        payload = {"latest": entries[-1], "history": entries}
        tmp = path.with_suffix(".json.tmp")
        try:
            text = json.dumps(payload, indent=2)
        except (TypeError, ValueError) as exc:
            # Fail with a domain error that names the thread, instead of a
            # raw TypeError from deep inside the json module.
            raise GraphExecutionError(
                f"checkpoint for thread {thread_id!r} is not JSON-serializable: "
                f"{exc}. State values, Send values and Interrupt payloads "
                "stored on disk must be JSON-safe (use lists, dicts, strings, "
                "numbers, booleans or None)"
            ) from exc
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
