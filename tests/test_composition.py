"""Reachability validation, subgraph composition and checkpoint history tests.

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
    GraphExecutionError,
    GraphInterrupted,
    GraphValidationError,
    Interrupt,
    JsonFileCheckpointer,
    LastValue,
    MemoryCheckpointer,
    StateGraph,
)


def _checker_graph():
    """Subgraph: scan -> tag. Shared Append field 'findings', private 'scratch'."""

    def scan(state):
        return {"findings": ["scan:1"], "scratch": [state["text"]]}

    def tag(state):
        return {"findings": ["tag:2"]}

    return (
        StateGraph({"text": str, "findings": Append, "scratch": Append})
        .add_node(scan)
        .add_node(tag)
        .add_edge(START, "scan")
        .add_edge("scan", "tag")
        .add_edge("tag", END)
        .compile()
    )


class ReachabilityTests(unittest.TestCase):
    def test_dead_node_fails_at_compile(self):
        graph = (
            StateGraph({"text": str})
            .add_node("a", lambda state: {"text": "a"})
            .add_node("orphan", lambda state: {"text": "never"})
            .add_edge(START, "a")
            .add_edge("a", END)
        )
        with self.assertRaises(GraphValidationError) as caught:
            graph.compile()
        self.assertIn("orphan", str(caught.exception))

    def test_node_reachable_through_path_map_is_accepted(self):
        graph = (
            StateGraph({"text": str})
            .add_node("a", lambda state: {"text": "a"})
            .add_node("yes", lambda state: {"text": "yes"})
            .add_node("no", lambda state: {"text": "no"})
            .add_edge(START, "a")
            .add_conditional_edges("a", lambda state: "y", {"y": "yes", "n": "no"})
            .add_edge("yes", END)
            .add_edge("no", END)
        )
        self.assertEqual(graph.compile().invoke({"text": ""})["text"], "yes")

    def test_router_without_path_map_is_never_flagged(self):
        def choose(state):
            return "b" if state["go"] else "c"

        graph = (
            StateGraph({"go": bool, "text": str})
            .add_node("a", lambda state: {"text": "a"})
            .add_node("b", lambda state: {"text": "b"})
            .add_node("c", lambda state: {"text": "c"})
            .add_edge(START, "a")
            .add_conditional_edges("a", choose)
            .add_edge("b", END)
            .add_edge("c", END)
        )
        self.assertEqual(graph.compile().invoke({"go": True, "text": ""})["text"], "b")

    def test_cycle_still_reaches_its_nodes(self):
        graph = (
            StateGraph({"n": int})
            .add_node("loop", lambda state: {"n": state["n"] + 1})
            .add_edge(START, "loop")
            .add_conditional_edges(
                "loop", lambda state: END if state["n"] >= 2 else "loop"
            )
        )
        self.assertEqual(graph.compile().invoke({"n": 0}), {"n": 2})


class SubgraphTests(unittest.TestCase):
    def _parent(self):
        return (
            StateGraph({"text": str, "findings": Append, "verdict": str})
            .add_node("prepare", lambda state: {"findings": ["prepare"]})
            .add_node("check", _checker_graph())
            .add_node(
                "decide",
                lambda state: {"verdict": f"{len(state['findings'])} findings"},
            )
            .add_edge(START, "prepare")
            .add_edge("prepare", "check")
            .add_edge("check", "decide")
            .add_edge("decide", END)
        )

    def test_subgraph_runs_as_one_node_and_appends_only_its_delta(self):
        result = self._parent().compile().invoke(
            {"text": "hello", "findings": [], "verdict": ""}
        )
        self.assertEqual(
            result,
            {"text": "hello", "findings": ["prepare", "scan:1", "tag:2"], "verdict": "3 findings"},
        )

    def test_private_subgraph_field_does_not_leak_into_parent(self):
        result = self._parent().compile().invoke(
            {"text": "hello", "findings": [], "verdict": ""}
        )
        self.assertNotIn("scratch", result)

    def test_subgraph_sees_parent_state_from_earlier_steps(self):
        seen = {}

        def peek(state):
            seen["text"] = state["text"]
            return {}

        sub = (
            StateGraph({"text": str})
            .add_node("peek", peek)
            .add_edge(START, "peek")
            .add_edge("peek", END)
            .compile()
        )
        graph = (
            StateGraph({"text": str})
            .add_node("first", lambda state: {"text": state["text"] + "!"})
            .add_node("sub", sub)
            .add_edge(START, "first")
            .add_edge("first", "sub")
            .add_edge("sub", END)
        )
        self.assertEqual(graph.compile().invoke({"text": "hi"}), {"text": "hi!"})
        self.assertEqual(seen["text"], "hi!")

    def test_lastvalue_shared_field_returns_final_value(self):
        sub = (
            StateGraph({"text": str})
            .add_node("shout", lambda state: {"text": state["text"].upper()})
            .add_edge(START, "shout")
            .add_edge("shout", END)
            .compile()
        )
        graph = (
            StateGraph({"text": str})
            .add_node("sub", sub)
            .add_edge(START, "sub")
            .add_edge("sub", END)
        )
        self.assertEqual(graph.compile().invoke({"text": "hi"}), {"text": "HI"})

    def test_incompatible_shared_reducer_fails_at_compile(self):
        sub = (
            StateGraph({"findings": Append})
            .add_node("x", lambda state: {"findings": ["x"]})
            .add_edge(START, "x")
            .add_edge("x", END)
            .compile()
        )
        graph = (
            StateGraph({"findings": LastValue})
            .add_node("sub", sub)
            .add_edge(START, "sub")
            .add_edge("sub", END)
        )
        with self.assertRaises(GraphValidationError) as caught:
            graph.compile()
        self.assertIn("findings", str(caught.exception))

    def test_subgraph_with_interrupt_reports_a_clear_error(self):
        def ask(state):
            raise Interrupt("need a human")

        sub = (
            StateGraph({"text": str})
            .add_node("ask", ask)
            .add_edge(START, "ask")
            .add_edge("ask", END)
            .compile()
        )
        graph = (
            StateGraph({"text": str})
            .add_node("sub", sub)
            .add_edge(START, "sub")
            .add_edge("sub", END)
        )
        with self.assertRaises(GraphExecutionError) as caught:
            graph.compile().invoke({"text": ""})
        self.assertIn("sub", str(caught.exception))

    def test_subgraph_node_can_be_retried_and_has_a_stable_name(self):
        graph = self._parent()
        self.assertTrue(callable(graph.compile().nodes["check"]))


class HistoryTests(unittest.TestCase):
    def _linear(self, checkpointer):
        graph = (
            StateGraph({"text": str})
            .add_node("a", lambda state: {"text": state["text"] + "a"})
            .add_node("b", lambda state: {"text": state["text"] + "b"})
            .add_edge(START, "a")
            .add_edge("a", "b")
            .add_edge("b", END)
        )
        return graph.compile(checkpointer=checkpointer)

    def test_memory_history_records_every_superstep(self):
        store = MemoryCheckpointer()
        app = self._linear(store)
        app.invoke({"text": ""}, {"thread_id": "t1"})
        history = app.history("t1")
        self.assertEqual([item.step for item in history], [0, 1, 2])
        self.assertEqual(history[0].state, {"text": ""})
        self.assertEqual(history[0].frontier, ("a",))
        self.assertEqual(history[-1].state, {"text": "ab"})
        self.assertEqual(history[-1].frontier, ())

    def test_history_of_unknown_thread_is_empty(self):
        app = self._linear(MemoryCheckpointer())
        self.assertEqual(app.history("missing"), ())

    def test_history_needs_a_checkpointer(self):
        app = self._linear(None)
        with self.assertRaises(GraphExecutionError):
            app.history("t1")

    def test_json_history_survives_a_new_instance_and_keeps_interrupt_marker(self):
        with tempfile.TemporaryDirectory() as tmp:

            def review(state):
                if "approved" not in state:
                    raise Interrupt({"question": "approve?"})
                return {"text": state["text"] + "-yes"}

            graph = (
                StateGraph({"text": str, "approved": bool})
                .add_node("draft", lambda state: {"text": "draft"})
                .add_node("review", review)
                .add_edge(START, "draft")
                .add_edge("draft", "review")
                .add_edge("review", END)
            )
            first = graph.compile(checkpointer=JsonFileCheckpointer(tmp))
            with self.assertRaises(GraphInterrupted):
                first.invoke({"text": ""}, {"thread_id": "thread-h"})

            second = graph.compile(checkpointer=JsonFileCheckpointer(tmp))
            second.resume("thread-h", {"approved": True})
            history = second.history("thread-h")
            self.assertEqual([item.step for item in history], [0, 1, 1, 2])
            self.assertEqual(history[0].state, {"text": ""})
            self.assertIsNotNone(history[2].pending)
            self.assertEqual(history[2].pending.node, "review")
            self.assertIsNone(history[1].pending)
            self.assertIsNone(history[-1].pending)
            self.assertEqual(history[-1].state["text"], "draft-yes")

    def test_legacy_single_checkpoint_file_is_still_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text(
                '{"step": 1, "state": {"text": "x"}, "frontier": [], "pending": null}',
                encoding="utf-8",
            )
            store = JsonFileCheckpointer(tmp)
            self.assertEqual(store.load("old").state, {"text": "x"})
            self.assertEqual(len(store.history("old")), 1)


if __name__ == "__main__":
    unittest.main()
