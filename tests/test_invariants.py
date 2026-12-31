"""Compiled-graph immutability, checkpoint timing and router error tests.

Run with: python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    START,
    GraphExecutionError,
    Interrupt,
    LastValue,
    MemoryCheckpointer,
    StateGraph,
)


def _append(letter):
    def node(state):
        return {"text": state["text"] + letter}

    node.__name__ = f"add_{letter}"
    return node


def _linear(*letters):
    graph = StateGraph({"text": str})
    for letter in letters:
        graph.add_node(_append(letter))
    graph.add_edge(START, f"add_{letters[0]}")
    for left, right in zip(letters, letters[1:]):
        graph.add_edge(f"add_{left}", f"add_{right}")
    graph.add_edge(f"add_{letters[-1]}", END)
    return graph


class ImmutabilityTests(unittest.TestCase):
    def test_nodes_cannot_be_reassigned_after_compile(self):
        app = _linear("a", "b").compile()
        with self.assertRaises(TypeError):
            app.nodes["add_a"] = lambda state: {"text": "hijacked"}  # type: ignore[index]

    def test_edge_tables_are_read_only(self):
        app = _linear("a", "b").compile()
        with self.assertRaises(TypeError):
            app.edges.static["add_a"] = ("ghost",)  # type: ignore[index]
        with self.assertRaises(TypeError):
            app.edges.conditional["add_a"] = None  # type: ignore[index]

    def test_schema_fields_are_read_only(self):
        app = _linear("a", "b").compile()
        with self.assertRaises(TypeError):
            app.schema.fields["text"] = LastValue()  # type: ignore[index]

    def test_blueprint_changes_after_compile_do_not_leak_into_compiled_graph(self):
        graph = _linear("a", "b")
        app = graph.compile()
        graph.add_node("late", _append("L"))
        self.assertNotIn("late", app.nodes)
        self.assertEqual(app.invoke({"text": ""}), {"text": "ab"})


class CheckpointTimingTests(unittest.TestCase):
    def test_step_zero_snapshot_is_saved_before_the_first_superstep(self):
        store = MemoryCheckpointer()
        app = _linear("a", "b").compile(checkpointer=store)
        app.invoke({"text": ""}, {"thread_id": "t0"})
        history = app.history("t0")
        self.assertEqual([item.step for item in history], [0, 1, 2])
        self.assertEqual(history[0].state, {"text": ""})
        self.assertEqual(history[0].frontier, ("add_a",))

    def test_early_stop_stream_still_leaves_a_resumable_checkpoint(self):
        store = MemoryCheckpointer()
        app = _linear("a", "b", "c").compile(checkpointer=store)
        steps = app.stream({"text": ""}, {"thread_id": "early"})
        first = next(steps)
        steps.close()
        self.assertEqual(first.state, {"text": "a"})
        self.assertEqual([item.step for item in app.history("early")], [0, 1])
        self.assertEqual(app.history("early")[-1].frontier, ("add_b",))
        self.assertEqual(app.invoke({}, {"thread_id": "early"}), {"text": "abc"})

    def test_early_stop_without_checkpointer_is_harmless(self):
        app = _linear("a", "b", "c").compile()
        steps = app.stream({"text": ""})
        self.assertEqual(next(steps).state, {"text": "a"})
        steps.close()


class RouterErrorTests(unittest.TestCase):
    def _graph(self, router):
        return (
            StateGraph({"text": str})
            .add_node(_append("a"))
            .add_node(_append("b"))
            .add_edge(START, "add_a")
            .add_conditional_edges("add_a", router)
            .add_edge("add_b", END)
        )

    def test_router_raising_interrupt_is_reported_as_execution_error(self):
        def router(state):
            raise Interrupt("router cannot pause")

        app = self._graph(router).compile()
        with self.assertRaises(GraphExecutionError) as caught:
            app.invoke({"text": ""})
        message = str(caught.exception)
        self.assertIn("router for 'add_a'", message)
        self.assertIn("only nodes can pause", message)

    def test_router_raising_ordinary_error_names_the_source(self):
        def router(state):
            return state["missing"]

        app = self._graph(router).compile()
        with self.assertRaises(GraphExecutionError) as caught:
            app.invoke({"text": ""})
        message = str(caught.exception)
        self.assertIn("router for 'add_a' failed at step 1", message)
        self.assertIn("missing", message)

    def test_entry_router_error_is_wrapped_as_execution_error(self):
        def entry(state):
            raise ValueError("bad entry")

        graph = (
            StateGraph({"text": str})
            .add_node(_append("a"))
            .add_conditional_edges(START, entry)
            .add_edge("add_a", END)
        )
        with self.assertRaises(GraphExecutionError) as caught:
            graph.compile().invoke({"text": ""})
        self.assertIn("router for '__start__' failed at entry", str(caught.exception))

    def test_router_interrupt_at_entry_is_not_left_raw(self):
        def entry(state):
            raise Interrupt("nope")

        graph = (
            StateGraph({"text": str})
            .add_node(_append("a"))
            .add_conditional_edges(START, entry)
            .add_edge("add_a", END)
        )
        with self.assertRaises(GraphExecutionError):
            graph.compile().invoke({"text": ""})


if __name__ == "__main__":
    unittest.main()
