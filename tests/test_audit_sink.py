"""Audit sink tests. Run with: python -m unittest discover -s tests -v"""

import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    START,
    AuditEvent,
    JsonlAuditSink,
    MemoryCheckpointer,
    StateGraph,
)


class JsonlAuditSinkTest(unittest.TestCase):
    def test_writes_one_json_object_per_line(self):
        tmp = tempfile.mkdtemp(prefix="agentflow_audit_")
        path = os.path.join(tmp, "audit.jsonl")
        sink = JsonlAuditSink(path)
        now = time.time()
        sink.observe(AuditEvent(actor="alice", action="invoke",
                                when_epoch_s=now,
                                duration_ms=12.5,
                                details={"thread": "t1"}))
        sink.observe(AuditEvent(actor="", action="checkpoint_save",
                                when_epoch_s=now))
        with open(path, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["actor"], "alice")
        self.assertEqual(lines[0]["action"], "invoke")
        self.assertEqual(lines[0]["duration_ms"], 12.5)
        self.assertEqual(lines[0]["details"], {"thread": "t1"})
        self.assertIn("ts", lines[0])
        self.assertIsNone(lines[1]["duration_ms"])
        self.assertEqual(lines[1]["details"], {})
        self.assertIsNone(sink.last_error)

    def test_unwritable_path_never_raises(self):
        sink = JsonlAuditSink(os.path.join("Z:", "no", "such", "dir",
                                           "audit.jsonl") if os.name == "nt"
                              else "/proc/no/such/dir/audit.jsonl")
        # must not raise, even though the target directory cannot exist
        sink.observe(AuditEvent(actor="a", action="invoke",
                                when_epoch_s=time.time()))
        self.assertIsNotNone(sink.last_error)


    def test_non_serializable_details_never_raises_and_recovers(self):
        path = os.path.join(tempfile.mkdtemp(prefix="agentflow_audit_"),
                            "audit.jsonl")
        sink = JsonlAuditSink(path)
        # Failure path: serialization fails before any file I/O.
        sink.observe(AuditEvent(actor="a", action="invoke",
                                when_epoch_s=time.time(),
                                details={"bad": object()}))
        self.assertIsNotNone(sink.last_error)
        # Recovery: the next well-formed event still lands in the file.
        sink.observe(AuditEvent(actor="a", action="run_end",
                                when_epoch_s=time.time()))
        self.assertIsNone(sink.last_error)
        with open(path, encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["action"], "run_end")

    def test_unencodable_details_never_raises(self):
        sink = JsonlAuditSink(os.path.join(
            tempfile.mkdtemp(prefix="agentflow_audit_"), "audit.jsonl"))
        # Boundary: json.dumps(ensure_ascii=False) produces a lone surrogate
        # that the UTF-8 file writer cannot encode (UnicodeEncodeError).
        sink.observe(AuditEvent(actor="a", action="invoke",
                                when_epoch_s=time.time(),
                                details={"bad": "\ud800"}))
        self.assertIsNotNone(sink.last_error)

    def test_graph_run_survives_bad_audit_details(self):
        path = os.path.join(tempfile.mkdtemp(prefix="agentflow_audit_"),
                            "audit.jsonl")
        sink = JsonlAuditSink(path)
        graph = StateGraph({"x": int})
        graph.add_node("step", lambda state: {"x": state["x"] + 1})
        graph.add_edge(START, "step")
        graph.add_edge("step", END)
        compiled = graph.compile(checkpointer=MemoryCheckpointer(),
                                 audit_sink=sink)
        # An arbitrary object thread_id is not JSON-serializable, so every
        # audit event emitted by the engine hits the serialization failure path.
        final = compiled.invoke({"x": 1}, config={"thread_id": object()})
        self.assertEqual(final["x"], 2)
        self.assertIsNotNone(sink.last_error)


if __name__ == "__main__":
    unittest.main()
