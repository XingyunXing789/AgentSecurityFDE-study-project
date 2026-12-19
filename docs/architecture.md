# Architecture

This project re-implements the core ideas of a stateful graph orchestrator
from scratch. No source code from the reference repository is used.

## The one rule that prevents a messy architecture

Dependencies point **downward only**:

```
__init__.py        public API: re-export names, contain no logic
    |
  graph.py         builder: validate a blueprint, produce a compiled graph
    |
  runtime.py       executor: run supersteps, never imports the builder
    |
state.py  routing.py   checkpoint.py   errors.py   (leaf modules)
```

If you find yourself importing `graph.py` from `runtime.py`, stop: that is
the moment the architecture becomes hard to maintain.

## Module contracts

| Module | Responsibility | Input | Output | Invariant |
| --- | --- | --- | --- | --- |
| `state.py` | Merge field updates | old state + node update | new state | pure; rejects unknown fields |
| `routing.py` | Decide next nodes | current state + edges | ordered node names | pure; static and conditional are exclusive |
| `checkpoint.py` | Persist snapshots | thread id + checkpoint | saved/loaded snapshot | runtime knows only the protocol |
| `runtime.py` | Execute supersteps | compiled graph + inputs | steps / final state | siblings share one state snapshot |
| `graph.py` | Build and validate | node/edge declarations | `CompiledGraph` | validation happens once, at compile |

## Superstep model

1. Take the current frontier of node names.
2. Every node in the frontier reads the **same** state snapshot.
3. Collect each node's partial update.
4. Merge updates into the state using the schema reducers.
5. Emit a `Step` event, then resolve the next frontier.

A run ends when the frontier is empty or contains only `END`.

## Where to add a new feature

- New merge behaviour (for example `max`): add a channel in `state.py`.
- New routing rule: add a pure helper in `routing.py`.
- New storage backend: implement the `Checkpointer` protocol.
- New execution feature (streaming modes, interrupts): change `runtime.py`
  only, then extend the public API in `__init__.py`.

## Current scope

Implemented: linear edges, conditional edges, per-field reducers, step
streaming, checkpoint save/resume, validation and a loop guard.

Not implemented yet: subgraphs, parallel fan-out via `Send`, durable
execution across processes, human-in-the-loop interrupts, streaming modes.
These are deliberate next steps, each with one clear home in the table above.
