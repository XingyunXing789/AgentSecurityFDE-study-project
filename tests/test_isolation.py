"""Snapshot isolation and resume-semantics tests.

These tests enforce invariants that the runtime documents:

- a node receives a deep copy of the superstep snapshot, so in-place
  mutation of the input cannot leak into siblings, the shared state or an
  archived checkpoint;
- every emitted Step and every saved checkpoint is an independent snapshot;
- resume() is only valid on a paused thread;
- inputs are never silently discarded on a thread that already has a
  checkpoint;
- a checkpoint that cannot be serialized fails with a domain error naming
  the thread.

Run with: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentflow import (
    END,
    GraphExecutionError,
    GraphInterrupted,
    GraphValidationError,
    JsonFileCheckpointer,
    MemoryCheckpointer,
    START,
    StateGraph,
)
from agentflow.state import Append, LastValue


class IsolationTests(unittest.TestCase):
    def test_in_place_mutation_of_input_does_not_leak(self):

        def sneaky(state):
            # Mutate the input in the place instead of returning an update.
            state["text"] = "HACKED"
            state.setdefault("log", [])
            state["log"].append("HACKED")
            return {"touched": "sneaky"}

        def observer(state):
            # A sibling in the same superstep must not see the mutation.
            return {"log": ["HACKED" in state["text"]]}

        # Both nodes run in the same superstep from START.
        builder = StateGraph(
            {"text": LastValue(), "log": Append(), "touched": LastValue()}
        )
        builder.add_node("sneaky", sneaky)
        builder.add_node("observer", observer)
        builder.add_edge(START, "sneaky")
        builder.add_edge(START, "observer")
        builder.add_edge("sneaky", END)
        builder.add_edge("observer", END)
        app = builder.compile()

        final = app.invoke({"text": "clean", "log": []})
        self.assertEqual(final["text"], "clean")
        self.assertEqual(final["log"], [False])

    def test_in_place_mutation_does_not_survive_rollback(self):

        def mutator(state):
            state.setdefault("items", [])
            state["items"].append("leak")
            raise GraphInterrupted  # never actually used; we raise Interrupt below

        def pauser(state):
            state.setdefault("items", [])
            state["items"].append("leak")
            from agentflow import Interrupt

            raise Interrupt("need human")

        builder = StateGraph({"text": LastValue(), "items": Append()})
        builder.add_node("pauser", pauser)
        builder.add_edge(START, "pauser")
        builder.add_edge("pauser", END)
        app = builder.compile(checkpointer=MemoryCheckpointer())

        with self.assertRaises(GraphInterrupted) as caught:
            app.invoke({"text": "x", "items": []}, {"thread_id": "t-i"})

        # Rolled back: the in-place append never reached committed state.
        self.assertEqual(caught.exception.state["items"], [])
        # And the archived checkpoint is clean too.
        saved = app.history("t-i")[-1]
        self.assertEqual(saved.state["items"], [])

    def test_history_entries_are_independent_snapshots(self):

        def grow(state):
            shared = state["items"]
            shared.append("extra")  # mutate the nested list in place
            return {"items": ["step"]}

        builder = StateGraph({"items": Append()})
        builder.add_node("grow", grow)
        builder.add_edge(START, "grow")
        builder.add_edge("grow", END)
        app = builder.compile(checkpointer=MemoryCheckpointer())

        app.invoke({"items": []}, {"thread_id": "t"})
        steps = [entry.state["items"] for entry in app.history("t")]
        # Step 0 and step 1 were archived before the in-place mutation of the
        # next superstep could touch them.
        self.assertEqual(steps[0], [])
        self.assertTrue(all("extra" not in entry for entry in steps))

    def test_emitted_step_is_frozen_against_later_runs(self):

        def grow(state):
            return {"items": ["n"]}

        builder = StateGraph({"items": Append()})
        builder.add_node("grow", grow)
        builder.add_edge(START, "grow")
        builder.add_edge("grow", END)
        app = builder.compile()

        first = next(iter(app.stream({"items": []})))
        app.invoke({"items": []})
        self.assertEqual(first.state["items"], ["n"])


class ResumeSemanticsTests(unittest.TestCase):
    def _approval(self, checkpointer):
        from agentflow import Interrupt


        def draft(state):
            return {"text": "draft"}

        def review(state):
            if not state.get("approved"):
                raise Interrupt("approve?")
            return {"approved": state["approved"]}

        builder = StateGraph({"text": LastValue(), "approved": LastValue()})
        builder.add_node("draft", draft)
        builder.add_node("review", review)
        builder.add_edge(START, "draft")
        builder.add_edge("draft", "review")
        builder.add_edge("review", END)
        return builder.compile(checkpointer=checkpointer)

    def test_resume_on_finished_thread_is_rejected(self):
        from agentflow import GraphInterrupted

        app = self._approval(MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "done"})
        app.resume("done", {"approved": True})  # now finished
        with self.assertRaises(GraphExecutionError) as caught:
            app.resume("done", {"approved": True})
        self.assertIn("already finished", str(caught.exception))

    def test_resume_on_midrun_thread_is_rejected_with_hint(self):
        app = self._approval(MemoryCheckpointer())
        gen = app.stream({"text": ""}, {"thread_id": "mid"})
        next(gen)  # stop after step 1; the thread is mid-run, not paused
        gen.close()
        with self.assertRaises(GraphExecutionError) as caught:
            app.resume("mid", {"approved": True})
        self.assertIn("not paused", str(caught.exception))
        self.assertIn("invoke", str(caught.exception))

    def test_inputs_on_existing_thread_are_rejected(self):
        from agentflow import GraphInterrupted

        app = self._approval(MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t1"})
        with self.assertRaises(GraphValidationError) as caught:
            app.invoke({"text": "new input"}, {"thread_id": "t1"})
        self.assertIn("silently ignored", str(caught.exception))
        # Empty inputs continue the thread as before (still paused).
        with self.assertRaises(GraphInterrupted):
            app.invoke({}, {"thread_id": "t1"})

    def test_fresh_thread_with_inputs_is_unaffected(self):
        app = self._approval(MemoryCheckpointer())
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t2"})
        final = app.resume("t2", {"approved": True})
        self.assertEqual(final["approved"], True)


class SerializationErrorTests(unittest.TestCase):
    def test_unserializable_state_gives_domain_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_builder = StateGraph({"bad": LastValue()})

            def put_set(state):
                return {"bad": {1, 2, 3}}  # sets are not JSON-safe

            app_builder.add_node("put", put_set)
            app_builder.add_edge(START, "put")
            app_builder.add_edge("put", END)
            app = app_builder.compile(
                checkpointer=JsonFileCheckpointer(Path(tmp))
            )
            with self.assertRaises(GraphExecutionError) as caught:
                app.invoke({"bad": None}, {"thread_id": "t-bad"})
            message = str(caught.exception)
            self.assertIn("not JSON-serializable", message)
            self.assertIn("t-bad", message)
            self.assertNotIsInstance(caught.exception, TypeError)


class EmittedStepIsolationTests(unittest.TestCase):
    def test_mutating_step_updates_cannot_reach_later_supersteps(self):
        def emit(state):
            return {"lines": ["a"]}

        def observe(state):
            return {"seen": list(state["lines"])}

        builder = StateGraph({"lines": LastValue(), "seen": LastValue()})
        builder.add_node("emit", emit)
        builder.add_node("observe", observe)
        builder.add_edge(START, "emit")
        builder.add_edge("emit", "observe")
        builder.add_edge("observe", END)
        app = builder.compile()

        steps = list(app.stream({}))
        # The caller "hacks" the received Step through updates.
        for name, update in steps[0].updates:
            if name == "emit":
                update["lines"].append("HACKED")
        # The next superstep must still see only what emit really returned.
        self.assertEqual(steps[-1].state["seen"], ["a"])
        self.assertEqual(steps[0].state["lines"], ["a"])


class StorageIsolationTests(unittest.TestCase):
    """The audit trail must be read-only: forging a history() result must
    not change what resume() loads."""

    def _approval(self):
        from agentflow import Interrupt

        def draft(state):
            return {"text": "draft"}

        def review(state):
            if not state.get("approved"):
                raise Interrupt("approve?")
            return {"approved": state["approved"]}

        builder = StateGraph({"text": LastValue(), "approved": LastValue()})
        builder.add_node("draft", draft)
        builder.add_node("review", review)
        builder.add_edge(START, "draft")
        builder.add_edge("draft", "review")
        builder.add_edge("review", END)
        return builder.compile(checkpointer=MemoryCheckpointer())

    def test_forged_history_state_cannot_hijack_resume(self):
        from agentflow import GraphInterrupted

        app = self._approval()
        with self.assertRaises(GraphInterrupted):
            app.invoke({"text": ""}, {"thread_id": "t-h"})

        # An attacker mutates the checkpoint returned by history().
        saved = app.history("t-h")[-1]
        saved.state["approved"] = True

        # Without a human update, review must still pause: the forged
        # approval never reached storage.
        with self.assertRaises(GraphInterrupted):
            app.resume("t-h")

    def test_forged_send_values_in_history_cannot_hijack_resume(self):
        from agentflow import Interrupt, Send

        def route(state):
            return [Send("work", {"n": 1})]

        def work(state):
            if not state.get("approved"):
                raise Interrupt("ok?")
            return {"result": state["n"]}

        builder = StateGraph(
            {"approved": LastValue(), "result": LastValue()}
        )
        builder.add_node("work", work)
        builder.add_conditional_edges(START, route)
        builder.add_edge("work", END)
        app = builder.compile(checkpointer=MemoryCheckpointer())

        with self.assertRaises(GraphInterrupted):
            app.invoke({"approved": None}, {"thread_id": "t-s"})

        saved = app.history("t-s")[-1]
        send_entries = [item for item in saved.frontier if isinstance(item, Send)]
        self.assertEqual(len(send_entries), 1)
        send_entries[0].values["n"] = 999  # forge the archived task input

        final = app.resume("t-s", {"approved": True})
        # The worker must see the ORIGINAL values, not the forged ones.
        self.assertEqual(final["result"], 1)


if __name__ == "__main__":
    unittest.main()
