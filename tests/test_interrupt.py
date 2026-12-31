"""Interrupt / resume tests. Run with: python -m unittest discover -s tests -v"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from agentflow import (  # noqa: E402
    END,
    START,
    GraphExecutionError,
    GraphInterrupted,
    Interrupt,
    MemoryCheckpointer,
    StateGraph,
)


def approval_graph():
    def draft(state):
        return {"text": "draft"}

    def review(state):
        if "approved" not in state:
            raise Interrupt({"question": "approve?"})
        return {"text": state["text"] + ("-yes" if state["approved"] else "-no")}

    def finish(state):
        return {"text": state["text"] + "-done"}

    graph = (
        StateGraph({"text": str, "approved": bool})
        .add_node(draft)
        .add_node(review)
        .add_node(finish)
        .add_edge(START, "draft")
        .add_edge("draft", "review")
        .add_edge("review", "finish")
        .add_edge("finish", END)
    )
    return graph


class InterruptTests(unittest.TestCase):
    def test_invoke_exposes_pause(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted) as caught:
            app.invoke({"text": ""}, {"thread_id": "t1"})
        pause = caught.exception
        self.assertEqual(pause.node, "review")
        self.assertEqual(pause.payload, {"question": "approve?"})
        self.assertEqual(pause.thread_id, "t1")
        self.assertEqual(pause.state, {"text": "draft"})

    def test_resume_approves(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t1"})
        final = app.resume("t1", {"approved": True})
        self.assertEqual(final, {"text": "draft-yes-done", "approved": True})

    def test_resume_rejects(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t2"})
        final = app.resume("t2", {"approved": False})
        self.assertEqual(final, {"text": "draft-no-done", "approved": False})

    def test_resume_stream_emits_remaining_steps(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t3"})
        events = list(app.resume_stream("t3", {"approved": True}))
        self.assertEqual([e.number for e in events], [2, 3])
        self.assertEqual([e.ran for e in events], [("review",), ("finish",)])

    def test_invoke_on_paused_thread_does_not_advance(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t4"})
        with self.assertRaises(GraphInterrupted) as caught:
            app.invoke({}, {"thread_id": "t4"})
        self.assertEqual(caught.exception.state, {"text": "draft"})

    def test_interrupt_requires_checkpointer_and_thread_id(self):
        app = approval_graph().compile()
        with self.assertRaises(GraphExecutionError):
            app.invoke({"text": ""})
        with self.assertRaises(GraphExecutionError):
            approval_graph().compile(checkpointer=MemoryCheckpointer()).invoke(
                {"text": ""}
            )

    def test_resume_unknown_thread_fails(self):
        app = approval_graph().compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphExecutionError):
            app.resume("missing")
        with self.assertRaises(GraphExecutionError):
            approval_graph().compile().resume("t9")

    def test_pause_rolls_back_sibling_updates(self):
        def first(state):
            return {"text": state["text"] + "A"}

        def second(state):
            if "go" not in state:
                raise Interrupt("go?")
            return {"text": state["text"] + "B"}

        graph = (
            StateGraph({"text": str, "go": bool})
            .add_node("first", first)
            .add_node("second", second)
            .add_edge(START, "first")
            .add_edge(START, "second")
            .add_edge("first", END)
            .add_edge("second", END)
        )
        app = graph.compile(checkpointer=MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted) as caught:
            app.invoke({"text": ""}, {"thread_id": "t5"})
        self.assertEqual(caught.exception.state, {"text": ""})
        final = app.resume("t5", {"go": True})
        self.assertEqual(final["text"], "B", "second saw the snapshot before first ran")
        self.assertTrue(final["go"])


if __name__ == "__main__":
    unittest.main()
