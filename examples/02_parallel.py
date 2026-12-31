"""Example 2: parallel fan-out, shared snapshot, and reducers.

Run with: python examples/02_parallel.py
"""

from agentflow import END, START, Append, MaxValue, StateGraph


def triage(state):
    print("  [superstep input] triage sees:", state)
    return {"flags": ["triage"], "score": 40}


def enrich(state):
    print("  [superstep input] enrich sees:", state)
    return {"flags": ["enrich"], "score": 85}


def summarize(state):
    print("  [superstep input] summarize sees:", state)
    return {"flags": [f"summary(score={state['score']})"]}


graph = StateGraph({"flags": Append, "score": MaxValue})
graph.add_node(triage).add_node(enrich).add_node(summarize)
graph.add_edge(START, "triage").add_edge(START, "enrich")
graph.add_edge("triage", "summarize").add_edge("enrich", "summarize")
graph.add_edge("summarize", END)

app = graph.compile()

print("final:", app.invoke({"flags": [], "score": 0}))
print("supersteps:")
for step in app.stream({"flags": [], "score": 0}):
    print(f"  step {step.number}: ran={step.ran} state={step.state}")
