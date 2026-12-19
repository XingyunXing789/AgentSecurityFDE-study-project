"""Example 1: the smallest graph. Run with: python examples/01_linear.py"""

from agentflow import END, START, StateGraph


def greet(state):
    print("  node greet sees:", state)
    return {"text": "hello " + state["text"]}


def shout(state):
    print("  node shout sees:", state)
    return {"text": state["text"].upper()}


graph = StateGraph({"text": str}).add_node(greet).add_node(shout)
graph.add_edge(START, "greet").add_edge("greet", "shout").add_edge("shout", END)
app = graph.compile()

print("final:", app.invoke({"text": "world"}))
print("steps:")
for step in app.stream({"text": "world"}):
    print(" ", step.number, step.ran, step.state)
