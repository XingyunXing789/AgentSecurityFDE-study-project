"""Opt-in JSON Lines audit sink (local file only, no network).

Implements the ``AuditSink`` contract declared in ``extensions.py``.
It is deliberately NOT wired into ``CompiledGraph`` automatically:
attaching it is the caller's decision, so local runs stay silent
unless auditing is explicitly requested. One JSON object per line:

    {"ts": "...", "actor": "...", "action": "...",
     "when_epoch_s": ..., "duration_ms": ..., "details": {...}}

The ``AuditSink`` contract forbids raising into the run, so ``observe``
swallows ``OSError``, ``TypeError`` and ``ValueError`` (including
``UnicodeEncodeError``) from serialization or writing, and records the
failure in ``last_error`` for diagnostics.
"""

from __future__ import annotations

import json
import os
import threading
import time

from .extensions import AuditEvent


class JsonlAuditSink:
    """Append AuditEvent records to a local JSON Lines file."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.last_error: str | None = None

    def observe(self, event: AuditEvent) -> None:
        """Serialize one event and append it; never raises into the run."""
        try:
            record = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.gmtime(event.when_epoch_s)),
                "actor": event.actor,
                "action": event.action,
                "when_epoch_s": event.when_epoch_s,
                "duration_ms": event.duration_ms,
                "details": dict(event.details),
            }
            line = json.dumps(record, ensure_ascii=False)
            with self._lock:
                parent = os.path.dirname(os.path.abspath(self.path))
                os.makedirs(parent, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            self.last_error = None
        except (OSError, TypeError, ValueError) as exc:
            # Contract: an audit failure is diagnosed, never raised into the run.
            self.last_error = str(exc)
