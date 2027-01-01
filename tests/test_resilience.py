"""Retry policy, step updates and JSON checkpoint backend tests.

Run with: python -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    START,
    Append,
    Checkpoint,
    GraphExecutionError,
    GraphInterrupted,
    GraphValidationError,
    Interrupt,
    JsonFileCheckpointer,
    MemoryCheckpointer,
    PendingInterrupt,
    RetryPolicy,
    StateGraph,
)


class RetryTests(unittest.TestCase):
    def test_node_is_retried_until_it_succeeds(self):
        calls = {"n": 0}

        def flaky(state):
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("temporary failure")
            return {"text": "ok"}

        graph = (
            StateGraph({"text": str})
            .add_node("flaky", flaky, retry=RetryPolicy(max_attempts=3))
            .add_edge(START, "flaky")
            .add_edge("flaky", END)
        )
        self.assertEqual(graph.compile().invoke({"text": ""}), {"text": "ok"})
        self.assertEqual(calls["n"], 3)

    def test_exhausted_retries_raise_execution_error(self):
        calls = {"n": 0}

        def broken(state):
            calls["n"] += 1
            raise RuntimeError("always down")

        graph = (
            StateGraph({"text": str})
            .add_node("broken", broken, retry=RetryPolicy(max_attempts=2))
            .add_edge(START, "broken")
            .add_edge("broken", END)
        )
        with self.assertRaises(GraphExecutionError) as caught:
            graph.compile().invoke({"text": ""})
        self.assertIn("2 attempts", str(caught.exception))
        self.assertEqual(calls["n"], 2)

    def test_interrupt_is_never_retried(self):
        calls = {"n": 0}

        def reviewer(state):
            calls["n"] += 1
            raise Interrupt("approve?")

        graph = (
            StateGraph({"text": str})
            .add_node("reviewer", reviewer, retry=RetryPolicy(max_attempts=3))
            .add_edge(START, "reviewer")
            .add_edge("reviewer", END)
        )
        app = graph.compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t1"})
        self.assertEqual(calls["n"], 1)

    def test_invalid_retry_policy_is_rejected(self):
        with self.assertRaises(GraphValidationError):
            RetryPolicy(max_attempts=0)
        with self.assertRaises(GraphValidationError):
            RetryPolicy(max_attempts=2, backoff_seconds=-0.1)


class StepUpdatesTests(unittest.TestCase):
    def test_stream_exposes_each_node_update(self):
        def left(state):
            return {"tags": ["left"]}

        def right(state):
            return {"tags": ["right"]}

        graph = (
            StateGraph({"tags": Append})
            .add_node(left)
            .add_node(right)
            .add_edge(START, "left")
            .add_edge("left", "right")
            .add_edge("right", END)
        )
        steps = list(graph.compile().stream({"tags": []}))
        self.assertEqual(steps[0].updates, (("left", {"tags": ["left"]}),))
        self.assertEqual(steps[0].state, {"tags": ["left"]})
        self.assertEqual(steps[1].updates, (("right", {"tags": ["right"]}),))
        self.assertEqual(steps[1].state, {"tags": ["left", "right"]})

    def test_step_updates_keep_raw_dicts_before_merging(self):
        def left(state):
            return {"score": 40}

        def right(state):
            return {"score": 90}

        graph = (
            StateGraph({"score": int})
            .add_node(left)
            .add_node(right)
            .add_edge(START, "left")
            .add_edge(START, "right")
            .add_edge("left", END)
            .add_edge("right", END)
        )
        step = next(graph.compile().stream({"score": 0}))
        self.assertEqual(step.updates, (("left", {"score": 40}), ("right", {"score": 90})))
        self.assertEqual(step.state, {"score": 90})


class JsonFileCheckpointerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_missing_thread_returns_none(self):
        store = JsonFileCheckpointer(self.root)
        self.assertIsNone(store.load("nope"))

    def test_checkpoint_roundtrip_with_pending_interrupt(self):
        store = JsonFileCheckpointer(self.root / "ckpt")

        original = Checkpoint(
            step=2,
            state={"text": "draft"},
            frontier=("review",),
            pending=PendingInterrupt("review", {"question": "approve?"}),
        )
        store.save("thread-1", original)
        loaded = JsonFileCheckpointer(self.root / "ckpt").load("thread-1")
        self.assertEqual(loaded, original)

    def test_resume_from_a_fresh_checkpointer_instance(self):
        def draft(state):
            return {"text": "draft"}

        def review(state):
            if "approved" not in state:
                raise Interrupt({"question": "approve?"})
            return {"text": state["text"] + "-yes"}

        graph = (
            StateGraph({"text": str, "approved": bool})
            .add_node(draft)
            .add_node(review)
            .add_edge(START, "draft")
            .add_edge("draft", "review")
            .add_edge("review", END)
        )
        directory = self.root / "ckpt"
        first = graph.compile(checkpointer=JsonFileCheckpointer(directory))
        with self.assertRaises(GraphInterrupted):
            first.invoke({"text": ""}, {"thread_id": "thread-a"})
        self.assertEqual(sorted(p.name for p in directory.glob("*.json")), ["thread-a.json"])

        second = graph.compile(checkpointer=JsonFileCheckpointer(directory))
        final = second.resume("thread-a", {"approved": True})
        self.assertEqual(final, {"text": "draft-yes", "approved": True})

    def test_thread_id_cannot_escape_the_directory(self):
        store = JsonFileCheckpointer(self.root / "ckpt")
        store.save("../../escape", Checkpoint(1, {"text": "x"}, (), None))
        written = list((self.root / "ckpt").glob("*.json"))
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0].parent.resolve(), (self.root / "ckpt").resolve())
        self.assertIsNotNone(store.load("../../escape"))


class BackoffTests(unittest.TestCase):
    def test_delay_grows_exponentially(self):
        policy = RetryPolicy(max_attempts=4, backoff_seconds=1.0, multiplier=2.0)
        self.assertEqual(policy.delay_before(1), 1.0)
        self.assertEqual(policy.delay_before(2), 2.0)
        self.assertEqual(policy.delay_before(3), 4.0)

    def test_delay_is_capped(self):
        policy = RetryPolicy(
            max_attempts=6, backoff_seconds=10.0, multiplier=2.0,
            max_backoff_seconds=25.0,
        )
        self.assertEqual(policy.delay_before(1), 10.0)
        self.assertEqual(policy.delay_before(2), 20.0)
        self.assertEqual(policy.delay_before(3), 25.0)
        self.assertEqual(policy.delay_before(5), 25.0)

    def test_zero_backoff_means_retry_immediately(self):
        policy = RetryPolicy(max_attempts=3, backoff_seconds=0.0)
        self.assertEqual(policy.delay_before(1), 0.0)
        self.assertEqual(policy.delay_before(2), 0.0)

    def test_multiplier_and_cap_are_validated(self):
        with self.assertRaises(GraphValidationError):
            RetryPolicy(multiplier=0.5)
        with self.assertRaises(GraphValidationError):
            RetryPolicy(max_backoff_seconds=-1.0)

    def test_retry_still_succeeds_with_backoff_configured(self):
        calls = []

        def flaky(state):
            calls.append(1)
            if len(calls) < 3:
                raise ValueError("boom")
            return {"text": "recovered"}

        builder = StateGraph({"text": str})
        builder.add_node(
            "flaky", flaky,
            retry=RetryPolicy(max_attempts=3, backoff_seconds=0.0, multiplier=2.0),
        )
        builder.add_edge(START, "flaky")
        builder.add_edge("flaky", END)
        app = builder.compile()
        self.assertEqual(app.invoke({"text": ""})["text"], "recovered")
        self.assertEqual(len(calls), 3)


class PathMapStrictnessTests(unittest.TestCase):
    def _graph(self):
        builder = StateGraph({"text": str, "verdict": str})
        builder.add_node("gate", lambda state: {})
        builder.add_node("good", lambda state: {"text": "ok"})
        builder.add_node("bad", lambda state: {"text": "no"})
        builder.add_edge(START, "gate")
        builder.add_conditional_edges(
            "gate", lambda state: state["verdict"], {"allow": "good", "deny": "bad"}
        )
        builder.add_edge("good", END)
        builder.add_edge("bad", END)
        return builder.compile()

    def test_unmapped_router_value_fails_at_the_routing_boundary(self):
        # The runtime wraps router failures into GraphExecutionError; the
        # point is that the message names the source, the value and the keys.
        app = self._graph()
        with self.assertRaises(GraphExecutionError) as caught:
            app.invoke({"text": "", "verdict": "weird"})
        message = str(caught.exception)
        self.assertIn("gate", message)
        self.assertIn("weird", message)
        self.assertIn("allow", message)
        self.assertIn("deny", message)
        self.assertNotIn("unknown node scheduled", message)

    def test_mapped_values_still_route(self):
        app = self._graph()
        self.assertEqual(app.invoke({"text": "", "verdict": "allow"})["text"], "ok")
        self.assertEqual(app.invoke({"text": "", "verdict": "deny"})["text"], "no")

    def test_send_passes_through_even_with_path_map(self):
        from agentflow import Send

        builder = StateGraph({"text": str})
        builder.add_node("gate", lambda state: {})
        builder.add_node("leaf", lambda state: {"text": "fan"})
        builder.add_edge(START, "gate")
        builder.add_conditional_edges(
            "gate",
            lambda state: [Send("leaf", {"text": "x"})],
            {"allow": "leaf"},
        )
        builder.add_edge("leaf", END)
        app = builder.compile()
        self.assertEqual(app.invoke({"text": ""})["text"], "fan")


if __name__ == "__main__":
    unittest.main()
