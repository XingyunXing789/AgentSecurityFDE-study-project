"""Dynamic fan-out (Send) and compile-time validation hardening tests.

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
    Send,
    StateGraph,
)


class SendFanOutTests(unittest.TestCase):
    def test_router_can_fan_out_over_a_list(self):
        def fan_out(state):
            return [Send("work", {"item": item}) for item in state["items"]]

        def work(state):
            return {"seen": [state["item"] * 10]}

        graph = (
            StateGraph({"items": list, "seen": Append})
            .add_node("work", work)
            .add_conditional_edges(START, fan_out)
            .add_edge("work", END)
        )
        steps = list(graph.compile().stream({"items": [1, 2, 3], "seen": []}))
        self.assertEqual(steps[0].ran, ("work", "work", "work"))
        self.assertEqual(steps[0].state["seen"], [10, 20, 30])

    def test_send_values_are_private_and_do_not_leak_into_state(self):
        def fan_out(state):
            return [Send("work", {"secret_input": "private"})]

        def work(state):
            return {"seen": [state["secret_input"]]}

        graph = (
            StateGraph({"seen": Append})
            .add_node("work", work)
            .add_conditional_edges(START, fan_out)
            .add_edge("work", END)
        )
        result = graph.compile().invoke({"seen": []})
        self.assertEqual(result, {"seen": ["private"]})

    def test_send_siblings_share_the_superstep_snapshot(self):
        def fan_out(state):
            return [Send("work", {"item": index}) for index in range(3)]

        def work(state):
            return {"seen": [f"{state['item']}:{len(state['seen'])}"]}

        graph = (
            StateGraph({"seen": Append})
            .add_node("work", work)
            .add_conditional_edges(START, fan_out)
            .add_edge("work", END)
        )
        result = graph.compile().invoke({"seen": []})
        self.assertEqual(result["seen"], ["0:0", "1:0", "2:0"])

    def test_identical_send_tasks_all_run(self):
        def fan_out(state):
            return [Send("work", {"item": 1}), Send("work", {"item": 1})]

        def work(state):
            return {"seen": [state["item"]]}

        graph = (
            StateGraph({"seen": Append})
            .add_node("work", work)
            .add_conditional_edges(START, fan_out)
            .add_edge("work", END)
        )
        self.assertEqual(graph.compile().invoke({"seen": []})["seen"], [1, 1])

    def test_send_to_unknown_node_fails_at_runtime(self):
        graph = (
            StateGraph({"seen": Append})
            .add_node("work", lambda state: {"seen": ["x"]})
            .add_conditional_edges(START, lambda state: [Send("ghost", {})])
            .add_edge("work", END)
        )
        with self.assertRaises(GraphExecutionError) as caught:
            graph.compile().invoke({"seen": []})
        self.assertIn("ghost", str(caught.exception))

    def test_send_values_must_be_a_dict(self):
        graph = (
            StateGraph({"seen": Append})
            .add_node("work", lambda state: {"seen": ["x"]})
            .add_conditional_edges(START, lambda state: Send("work", ["not", "a", "dict"]))
            .add_edge("work", END)
        )
        with self.assertRaises(GraphExecutionError):
            graph.compile().invoke({"seen": []})

    def test_interrupt_inside_a_send_task_can_be_resumed(self):
        def fan_out(state):
            return [Send("review", {"doc": "deploy plan"})]

        def review(state):
            if "approved" not in state:
                raise Interrupt({"question": f"Approve {state['doc']}?"})
            return {"seen": [f"{state['doc']}:{state['approved']}"]}

        graph = (
            StateGraph({"approved": bool, "seen": Append})
            .add_node("review", review)
            .add_conditional_edges(START, fan_out)
            .add_edge("review", END)
        )
        app = graph.compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted) as pause:
            app.invoke({"seen": []}, {"thread_id": "fan-1"})
        self.assertEqual(pause.exception.node, "review")
        self.assertEqual(pause.exception.payload, {"question": "Approve deploy plan?"})
        final = app.resume("fan-1", {"approved": True})
        self.assertEqual(final["seen"], ["deploy plan:True"])

    def test_json_checkpointer_roundtrips_a_send_frontier(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JsonFileCheckpointer(tmp)
            original = Checkpoint(
                step=1,
                state={"seen": []},
                frontier=(Send("scan", {"doc": "a", "index": 0}), "summarize"),
            )
            store.save("thread-send", original)
            loaded = JsonFileCheckpointer(tmp).load("thread-send")
            self.assertEqual(loaded, original)


class ValidationHardeningTests(unittest.TestCase):
    def test_unknown_path_map_target_fails_at_compile(self):
        graph = (
            StateGraph({"text": str})
            .add_node("a", lambda state: {"text": "a"})
            .add_edge(START, "a")
            .add_conditional_edges("a", lambda state: "yes", {"yes": "ghost"})
        )
        with self.assertRaises(GraphValidationError) as caught:
            graph.compile()
        self.assertIn("ghost", str(caught.exception))

    def test_duplicate_conditional_registration_is_rejected(self):
        graph = StateGraph({"text": str}).add_node("a", lambda state: {"text": "a"})
        graph.add_conditional_edges("a", lambda state: END)
        with self.assertRaises(GraphValidationError):
            graph.add_conditional_edges("a", lambda state: END)

    def test_edge_target_cannot_be_start(self):
        graph = StateGraph({"text": str}).add_node("a", lambda state: {"text": "a"})
        graph.add_edge(START, "a").add_edge("a", START)
        with self.assertRaises(GraphValidationError):
            graph.compile()

    def test_invalid_update_error_names_the_node(self):
        graph = (
            StateGraph({"text": str})
            .add_node("typo_node", lambda state: {"typo": 1})
            .add_edge(START, "typo_node")
            .add_edge("typo_node", END)
        )
        with self.assertRaises(GraphValidationError) as caught:
            graph.compile().invoke({"text": ""})
        self.assertIn("typo_node", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
