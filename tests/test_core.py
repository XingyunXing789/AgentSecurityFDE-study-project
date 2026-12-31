"""Core tests. Run with: python -m unittest discover -s tests -v"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    START,
    Append,
    GraphExecutionError,
    GraphValidationError,
    MemoryCheckpointer,
    StateGraph,
)


def add_a(state):
    return {"text": state["text"] + "a"}


def add_b(state):
    return {"text": state["text"] + "b"}


class BuilderTests(unittest.TestCase):
    def test_linear_flow(self):
        graph = StateGraph({"text": str}).add_node(add_a).add_node(add_b)
        graph.add_edge(START, "add_a").add_edge("add_a", "add_b").add_edge("add_b", END)
        self.assertEqual(graph.compile().invoke({"text": ""}), {"text": "ab"})

    def test_conditional_route(self):
        def choose(state):
            return "add_b" if state["go"] else "done"

        def done(state):
            return {"text": "done"}

        graph = (
            StateGraph({"text": str, "go": bool})
            .add_node(add_a)
            .add_node(add_b)
            .add_node(done)
            .add_edge(START, "add_a")
            .add_conditional_edges("add_a", choose)
        )
        self.assertEqual(
            graph.compile().invoke({"text": "", "go": True}), {"text": "ab", "go": True}
        )
        self.assertEqual(
            graph.compile().invoke({"text": "", "go": False}),
            {"text": "done", "go": False},
        )

    def test_unknown_field_fails_loudly(self):
        graph = StateGraph({"text": str})
        graph.add_node("bad", lambda state: {"typo": 1})
        graph.add_edge(START, "bad").add_edge("bad", END)
        with self.assertRaises(GraphValidationError):
            graph.compile().invoke({"text": ""})

    def test_reject_static_and_conditional_on_same_node(self):
        graph = StateGraph({"text": str}).add_node(add_a)
        graph.add_edge(START, "add_a").add_edge("add_a", "add_a")
        graph.add_conditional_edges("add_a", lambda state: END)
        with self.assertRaises(GraphValidationError):
            graph.compile()

    def test_no_entry_point_rejected(self):
        graph = StateGraph({"text": str}).add_node(add_a)
        with self.assertRaises(GraphValidationError):
            graph.compile()


class RuntimeTests(unittest.TestCase):
    def test_stream_emits_one_event_per_superstep(self):
        graph = StateGraph({"text": str}).add_node(add_a).add_node(add_b)
        graph.add_edge(START, "add_a").add_edge("add_a", "add_b").add_edge("add_b", END)
        events = list(graph.compile().stream({"text": ""}))
        self.assertEqual([e.ran for e in events], [("add_a",), ("add_b",)])
        self.assertEqual([e.state["text"] for e in events], ["a", "ab"])

    def test_parallel_nodes_share_one_snapshot(self):
        def read_text(state):
            return {"seen": state["text"]}

        graph = StateGraph({"text": str, "seen": str, "log": Append})
        graph.add_node(add_a).add_node("observer", read_text)
        graph.add_edge(START, "add_a")
        graph.add_edge("add_a", "observer")
        graph.add_edge("add_a", END)
        graph.add_edge("observer", END)
        result = graph.compile().invoke({"text": "", "seen": "", "log": []})
        self.assertEqual(result["seen"], "a")

    def test_checkpoint_resume(self):
        graph = StateGraph({"text": str}).add_node(add_a).add_node(add_b)
        graph.add_edge(START, "add_a").add_edge("add_a", "add_b").add_edge("add_b", END)
        store = MemoryCheckpointer()
        app = graph.compile(checkpointer=store)
        config = {"thread_id": "t1"}
        app.invoke({"text": ""}, config)
        resumed = app.invoke({}, config)
        self.assertEqual(resumed, {"text": "ab"})

    def test_loop_guard(self):
        graph = StateGraph({"text": str}).add_node(add_a)
        graph.add_edge(START, "add_a").add_edge("add_a", "add_a")
        with self.assertRaises(GraphExecutionError):
            graph.compile().invoke({"text": ""})


class ReducerTests(unittest.TestCase):
    def test_max_value_keeps_the_larger_number(self):
        from agentflow import MaxValue

        reducer = MaxValue()
        self.assertEqual(reducer.merge(None, 5), 5)
        self.assertEqual(reducer.merge(5, None), 5)
        self.assertEqual(reducer.merge(5, 9), 9)
        self.assertEqual(reducer.merge(9, 5), 9)
        self.assertEqual(reducer.merge(9, 9), 9)

    def test_max_value_merges_parallel_updates(self):
        from agentflow import MaxValue

        graph = StateGraph({"score": MaxValue})
        graph.add_node("low", lambda state: {"score": 10})
        graph.add_node("high", lambda state: {"score": 80})
        graph.add_edge(START, "low").add_edge(START, "high")
        graph.add_edge("low", END).add_edge("high", END)
        self.assertEqual(graph.compile().invoke({"score": 0}), {"score": 80})


if __name__ == "__main__":
    unittest.main()
