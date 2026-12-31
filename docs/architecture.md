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

backends.py        implements the Checkpointer protocol; imported by users,
                   never by runtime.py
```

If you find yourself importing `graph.py` from `runtime.py`, stop: that is
the moment the architecture becomes hard to maintain.

## Module contracts

| Module | Responsibility | Input | Output | Invariant |
| --- | --- | --- | --- | --- |
| `state.py` | Merge field updates | old state + node update | new state | pure; rejects unknown fields |
| `routing.py` | Decide next tasks | current state + edges | ordered names and/or `Send` tasks | pure; static and conditional are exclusive; names dedupe, `Send` tasks never do |
| `checkpoint.py` | Persist snapshots | thread id + checkpoint | saved/loaded snapshot | runtime knows only the protocol |
| `backends.py` | Concrete storage backends | thread id + checkpoint | JSON file per thread | atomic replace; thread ids cannot escape the directory |
| `security.py` | Score prompts for injection risk | prompt text | `GuardResult` | pure; every verdict lists matched rules |
| `runtime.py` | Execute supersteps | compiled graph + inputs | steps / final state | siblings share one state snapshot; `Send` values stay private to one task |
| `graph.py` | Build and validate | node/edge declarations | `CompiledGraph` | validation happens once, at compile; retry wraps nodes here, not in the runtime |
| `errors.py` | Typed failures | - | exceptions | leaves only; any layer may import |

## Superstep model

1. Take the current frontier: plain node names and/or `Send` tasks.
2. Every entry in the frontier reads the **same** state snapshot. A plain
   name receives the snapshot; a `Send(node, values)` task receives the
   snapshot with its own `values` overlaid on top (private input).
3. Collect each task's partial update.
4. Merge updates into the state using the schema reducers, in frontier order.
5. Emit a `Step` event, then resolve the next frontier.

A run ends when the frontier is empty or contains only `END`.

## Dynamic fan-out (Send)

Static edges describe a fixed shape; `Send` describes a shape that depends
on data. A router returns a list of `Send(node, values)` tasks, for example
one per document in a batch:

```
plan --router--> [Send("scan_doc", {"document": d0, "index": 0}),
                  Send("scan_doc", {"document": d1, "index": 1})]
scan_doc (x2, one superstep, private "document" each) --Append--> findings
summarize --> END
```

Rules that keep this simple and predictable:

- `Send` is a leaf value in `routing.py`; the executor only checks that
  `node` exists and `values` is a dict. The router stays a pure function.
- `values` is private input for that task. It is overlaid on the snapshot
  and is never merged into shared state; only the node's return update is.
- Plain node names are de-duplicated per superstep, `Send` tasks are not:
  each `Send` is a separate unit of work, even if two look identical.
- Fan-in is just a normal node downstream of the fanned-out node, merging
  results with reducers such as `Append`. Order follows frontier order.
- A paused `Send` task persists in the checkpoint (`{"send": ...}` in JSON),
  so `Interrupt` and `resume` work across processes for fanned-out runs too.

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

## Retry policy (build-time decoration)

`RetryPolicy(max_attempts, backoff_seconds)` is applied inside `add_node`,
which wraps the node callable. The runtime still calls a plain function, so
adding retries did not touch a single line of the executor. Two rules:

1. `Interrupt` is control flow, not a failure. It propagates immediately and
   is never retried.
2. After the last attempt the wrapper raises `GraphExecutionError` naming
   the node and the attempt count; the runtime re-raises it unchanged
   instead of wrapping the message twice.

## Persistence backends and cross-process resume

`checkpoint.py` defines the `Checkpointer` protocol (`load` / `save`) and an
in-memory implementation. `backends.py` adds `JsonFileCheckpointer`, which
writes one JSON file per thread (`step`, `state`, `frontier`, `pending`)
using a temporary file plus `replace()` so a crash never leaves a
half-written checkpoint. Because the runtime only imports the protocol, a
new process can build the graph with `JsonFileCheckpointer(same_dir)` and
call `resume(thread_id, update)` to continue a paused thread. Thread ids
are sanitised into safe file names, so untrusted ids cannot escape the
storage directory.

## Compile-time validation

`compile()` is the only gate a blueprint passes through, so every mistake
that can be caught statically is caught there:

- edge sources must be a node or `START`; edge targets must be a node or
  `END` (an edge into `START` or out of `END` is rejected)
- a node cannot mix static and conditional edges
- conditional edges can be registered only once per source; a second
  registration raises instead of silently replacing the first
- every target named in a conditional `path_map` must be a node or `END`
- there must be at least one entry from `START`

Dynamic targets from a router without a `path_map` (including `Send`) can
only be checked at runtime, where the executor reports unknown nodes.

## Where to add a new feature

- New merge behaviour (for example `max`): add a channel in `state.py`.
- New routing rule: add a pure helper in `routing.py`.
- New storage backend: add a class in `backends.py` implementing the
  `Checkpointer` protocol; the runtime does not change.
- New execution feature (streaming modes, subgraphs): change `runtime.py`
  only, then extend the public API in `__init__.py`.
- New node-level resilience (timeout, retry, caching): wrap the node
  callable in `graph.py`, keep the runtime unaware.
- New injection pattern: append a `Rule` to `RULES` in `security.py`.

## Current scope

Implemented: linear edges, conditional edges, parallel fan-out with
snapshot isolation, dynamic fan-out via `Send` with private per-task input,
per-field reducers (`LastValue`, `Append`, `MaxValue`), step streaming with
per-node updates, checkpoint save/resume, human-in-the-loop interrupts,
node retry policies, JSON file checkpoints, prompt-injection guard,
compile-time validation (including `path_map` targets) and a loop guard.

Not implemented yet: subgraphs, multiple streaming modes. These are
deliberate next steps, each with one clear home in the table above.
