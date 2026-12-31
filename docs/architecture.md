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
  runtime.py       executor: run supersteps and resume paused runs
    |
state.py   routing.py   checkpoint.py   security.py   (leaf modules)
    |
errors.py          cross-cutting: domain errors and control-flow signals
```

If you find yourself importing `graph.py` from `runtime.py`, stop: that is
the moment the architecture becomes hard to maintain.

## Module contracts

| Module | Responsibility | Input | Output | Invariant |
| --- | --- | --- | --- | --- |
| `state.py` | Merge field updates | old state + node update | new state | pure; rejects unknown fields |
| `routing.py` | Decide next nodes | current state + edges | ordered node names | pure; static and conditional are exclusive |
| `checkpoint.py` | Persist snapshots | thread id + checkpoint | saved/loaded snapshot | runtime knows only the protocol |
| `security.py` | Score prompts for injection risk | prompt text | `GuardResult` | pure; every verdict lists matched rules |
| `runtime.py` | Execute supersteps | compiled graph + inputs | steps / final state | siblings share one state snapshot |
| `graph.py` | Build and validate | node/edge declarations | `CompiledGraph` | validation happens once, at compile |
| `errors.py` | Typed failures | - | exceptions | leaves only; any layer may import |

## Superstep model

1. Take the current frontier of node names.
2. Every node in the frontier reads the **same** state snapshot.
3. Collect each node's partial update.
4. Merge updates into the state using the schema reducers.
5. Emit a `Step` event, then resolve the next frontier.

A run ends when the frontier is empty or contains only `END`.

## Interrupt and resume (human-in-the-loop)

1. A node raises `Interrupt(payload)` when it needs a human decision.
2. The engine aborts that superstep without merging any sibling updates
   (rollback), saves a checkpoint that records the pending node, the
   payload, the committed state and the same frontier.
3. The caller receives `GraphInterrupted(thread_id, node, payload, state)`.
4. `resume(thread_id, update)` applies the human update through the schema
   and re-runs the paused superstep from its first node. The node checks
   the state, sees the answer and returns its normal update.
5. Execution continues until `END`; checkpoints are saved after every
   completed superstep, so a crashed process can resume from the last one.

Invariant: nodes must stay side-effect free until their superstep commits,
because a paused superstep is re-run in full after resume.

## Security guard

`security.py` is a leaf module: rules are data (`RULES`), each rule has a
name, a compiled regex, a weight and a reason. `scan_prompt(text)` returns
`GuardResult(allowed, score, matched, reasons)`; a prompt is blocked when
`score >= BLOCK_THRESHOLD`. Because the guard is a pure function, it drops
into a graph as an ordinary node and routes with a conditional edge:

```
START -> scan -> (allowed) -> answer -> END
              -> (blocked) -> refuse -> END
```

## Where to add a new feature

- New merge behaviour (for example `max`): add a channel in `state.py`.
- New routing rule: add a pure helper in `routing.py`.
- New storage backend: implement the `Checkpointer` protocol.
- New execution feature (streaming modes, subgraphs): change `runtime.py`
  only, then extend the public API in `__init__.py`.
- New injection pattern: append a `Rule` to `RULES` in `security.py`.

## Current scope

Implemented: linear edges, conditional edges, parallel fan-out with
snapshot isolation, per-field reducers (`LastValue`, `Append`, `MaxValue`),
step streaming, checkpoint save/resume, human-in-the-loop interrupts,
prompt-injection guard, validation and a loop guard.

Not implemented yet: subgraphs, dynamic fan-out via `Send`, durable
execution across processes, multiple streaming modes. These are deliberate
next steps, each with one clear home in the table above.
