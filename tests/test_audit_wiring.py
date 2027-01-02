"""Engine audit wiring tests. Run with: python -m unittest discover -s tests -v"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    GraphExecutionError,
    JsonlAuditSink,
    START,
    StateGraph,
)


def _build_recording_sink():
    """An in-memory AuditSink for assertions (contract: never raises)."""
    from agentflow import AuditSink

    class RecordingSink(AuditSink):
        def __init__(self):
            self.events = []

        def observe(self, event):
            self.events.append(event)

    return RecordingSink()


class AuditWiringTest(unittest.TestCase):
    def test_run_without_sink_is_silent_and_green(self):
        g = StateGraph({"n": int})
        g.add_node("a", lambda s: {"n": 1})
        g.add_edge(START, "a")
        g.add_edge("a", END)
        graph = g.compile()  # no audit_sink: runs exactly as before
        self.assertEqual(graph.invoke({}), {"n": 1})

    def test_successful_run_emits_run_node_run_end(self):
        g = StateGraph({"n": int, "m": int})
        g.add_node("a", lambda s: {"n": 1})
        g.add_node("b", lambda s: {"m": 2})
        g.add_edge(START, "a")
        g.add_edge("a", "b")
        g.add_edge("b", END)
        sink = _build_recording_sink()
        graph = g.compile(audit_sink=sink)
        graph.invoke({}, {"thread_id": "t-run"})
        actions = [e.action for e in sink.events]
        self.assertEqual(actions, ["run_start", "node_end", "node_end", "run_end"])
        nodes = [e.details["node"] for e in sink.events if e.action == "node_end"]
        self.assertEqual(nodes, ["a", "b"])
        for e in sink.events:
            self.assertEqual(e.details.get("thread_id"), "t-run")
        for e in sink.events:
            if e.action == "node_end":
                self.assertIsInstance(e.duration_ms, float)
                self.assertGreaterEqual(e.duration_ms, 0.0)
                self.assertIsNone(e.details["error"])

    def test_failing_node_emits_error_and_no_run_end(self):
        def boom(_state):
            raise ValueError("bad input")

        g = StateGraph()
        g.add_node("a", boom)
        g.add_edge(START, "a")
        g.add_edge("a", END)
        sink = _build_recording_sink()
        graph = g.compile(audit_sink=sink)
        with self.assertRaises(GraphExecutionError):
            graph.invoke({})
        actions = [e.action for e in sink.events]
        self.assertEqual(actions, ["run_start", "node_end"])  # no run_end
        failed = sink.events[-1]
        self.assertIn("bad input", failed.details["error"])
        self.assertEqual(failed.details["node"], "a")

    def test_jsonl_sink_round_trip_through_real_engine(self):
        g = StateGraph({"n": int})
        g.add_node("a", lambda s: {"n": 1})
        g.add_edge(START, "a")
        g.add_edge("a", END)
        tmp = tempfile.mkdtemp(prefix="agentflow_audit_wiring_")
        path = os.path.join(tmp, "audit.jsonl")
        graph = g.compile(audit_sink=JsonlAuditSink(path))
        graph.invoke({})
        with open(path, encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]
        actions = [r["action"] for r in records]
        self.assertEqual(actions, ["run_start", "node_end", "run_end"])
        self.assertEqual(records[1]["details"]["node"], "a")


if __name__ == "__main__":
    unittest.main()
