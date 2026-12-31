"""Example 3: pause for human approval, then resume.

Run with: python examples/03_human_in_the_loop.py
"""

from agentflow import (
    END,
    START,
    GraphInterrupted,
    Interrupt,
    MemoryCheckpointer,
    StateGraph,
)


def draft(state):
    return {"message": "deploy service v2 to production"}


def review(state):
    if "approved" not in state:
        raise Interrupt({"question": "Approve deployment?", "action": state["message"]})
    return {"status": "approved" if state["approved"] else "rejected"}


def deploy(state):
    return {"message": state["message"] + " [deployed]"}


def notify(state):
    return {"message": state["message"] + " -> " + state["status"]}


def after_review(state):
    return "deploy" if state["status"] == "approved" else "notify"


graph = (
    StateGraph({"message": str, "approved": bool, "status": str})
    .add_node(draft)
    .add_node(review)
    .add_node(deploy)
    .add_node(notify)
    .add_edge(START, "draft")
    .add_edge("draft", "review")
    .add_conditional_edges("review", after_review)
    .add_edge("deploy", "notify")
    .add_edge("notify", END)
)

store = MemoryCheckpointer()
app = graph.compile(checkpointer=store)


def run_demo(thread_id, decision):
    print(f"--- thread {thread_id} ---")
    config = {"thread_id": thread_id}
    try:
        app.invoke({"message": ""}, config)
    except GraphInterrupted as pause:
        print("  paused at node:", pause.node)
        print("  human question:", pause.payload)
        print("  committed state:", pause.state)
    final = app.resume(thread_id, {"approved": decision})
    print("  final state:", final)


run_demo("release-42", True)
run_demo("release-43", False)
