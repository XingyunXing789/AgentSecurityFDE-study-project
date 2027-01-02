# Architecture

This project independently implements the core ideas of a stateful graph
orchestrator from public architecture references. No source code from the
reference repository is used; unofficial project with no affiliation.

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
| `checkpoint.py` | Persist snapshots and their history | thread id + checkpoint | latest snapshot, full history | runtime knows only the protocol; history is append-only |
| `backends.py` | Concrete storage backends | thread id + checkpoint | JSON file per thread | atomic replace; history survives restarts; thread ids cannot escape the directory |
| `security.py` | Score prompts in, redact secrets out | prompt text / output text | `GuardResult` / `Redaction` | pure; every verdict lists matched rules |
| `runtime.py` | Execute supersteps | compiled graph + inputs | steps / final state / history | siblings share one state snapshot; `Send` values stay private to one task |
| `graph.py` | Build and validate | node/edge declarations, subgraphs | `CompiledGraph` | validation happens once, at compile; the compiled graph is deeply read-only; retry and subgraphs wrap nodes here, not in the runtime |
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

## Security guards: two directions

`security.py` is a leaf module with two pure guard families of the same
shape: a data table of named regex rules and a result object that lists
exactly which rules fired.

**Entry — `scan_prompt(text)`** guards what goes INTO a model. Rules in
`RULES` carry a weight and a reason; the score is the sum of matched
weights, and a prompt is blocked when `score >= BLOCK_THRESHOLD`:

```
START -> scan -> (allowed) -> answer -> leak_guard -> END
              -> (blocked) -> refuse -> END
```

**Exit — `redact(text)`** guards what comes OUT. A model or a tool result
can echo secrets and personal data back. `REDACT_RULES` covers API keys,
GitHub tokens, AWS keys, Bearer tokens, emails, Chinese ID numbers and
phone numbers; each hit becomes `[REDACTED:<rule>]` and `Redaction.matched`
lists the rules that fired:

```
answer draft: "uses sk-live-..., mail ops@example.com, call 13800138000"
redact(draft): "uses [REDACTED:api_key], mail [REDACTED:email], ..."
matched: ("api_key", "email", "cn_phone")
```

Both are plain functions, so they drop into a graph as ordinary nodes; see
`examples/04_security_guard.py`, `05_safe_agent.py` and
`08_output_redaction.py`.

## Enforced immutability at compile

`compile()` does not just validate the blueprint; it freezes it. Nodes,
the static edge table, the conditional edge table and the schema field
table are all wrapped in read-only mappings (`MappingProxyType`), and edge
target lists are tuples:

- mutating the `StateGraph` after `compile()` cannot change an already
  compiled graph (compile copied the tables),
- mutating a compiled graph (`app.nodes["x"] = ...`, `app.edges.static[...]`,
  `app.schema.fields[...]`) raises `TypeError`.

A frozen dataclass alone would only stop attribute reassignment; the
mapping wrappers are what make "immutable CompiledGraph" a fact.

## Retry policy (build-time decoration)

`RetryPolicy(max_attempts, backoff_seconds, multiplier,
max_backoff_seconds)` is applied inside `add_node`, which wraps the node
callable. The runtime still calls a plain function, so adding retries did
not touch a single line of the executor. Three rules:

1. `Interrupt` is control flow, not a failure. It propagates immediately and
   is never retried.
2. After the last attempt the wrapper raises `GraphExecutionError` naming
   the node and the attempt count; the runtime re-raises it unchanged
   instead of wrapping the message twice.
3. The wait before each retry grows exponentially —
   `backoff_seconds * multiplier**(attempt-1)`, capped at
   `max_backoff_seconds`. The delay math lives in the pure method
   `RetryPolicy.delay_before(attempt)`, so it is unit-tested without
   sleeping; `backoff_seconds == 0` still means "retry immediately".

## Strict path_map contract

When a conditional edge declares a `path_map`, the map is the whole
contract between the router's vocabulary and the graph's node names. In
`resolve_next` (routing.py, the leaf decision module):

- a router value that is a key of the map is translated to its node,
- a `Send` passes through untouched (a Send names the target itself),
- anything else raises `GraphValidationError` naming the source, the
  unmapped value and the known keys — at the routing boundary, before the
  label can be mistaken for a node name deep in the executor. The runtime
  then surfaces it as `GraphExecutionError` with the same explanation,
  following the "router errors are domain errors" rule below.

A typo like routing `"hight_risk"` when the map has `"high_risk"` now
fails with the offending value and the valid keys in the message, instead
of `unknown node scheduled: 'hight_risk'`.

## Continuous integration

`.github/workflows/tests.yml` runs `python -m unittest discover -s tests`
on every push and pull request (Python 3.10 and 3.12). The branch workflow
is: issues record intent, feature branches carry the work, pull requests
run CI and get a self-review before merging into `main`.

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

## Subgraph composition (a graph as a node)

`add_node(name, compiled_graph)` accepts a `CompiledGraph`. The builder
wraps it into a plain node callable, so the executor never learns about
nesting: a subgraph is executed by its own already-compiled runtime.

```
parent state {text, findings: Append, verdict}
      |
   prepare -> check = wrapper(compiled triage) -> decide -> END
                        |
                        +-- in:  {text, findings}  (fields triage declares)
                        +-- run triage supersteps: scan -> note
                        +-- out: {text, findings, scratch}
                                  |        |        |
                       LastValue   Append delta   private -> dropped
```

Contract for a shared field (declared in both schemas):

- `Append` on both sides: the subgraph receives the parent's current list
  as its starting point and the parent receives only the entries the
  subgraph appended after it, so nothing is counted twice.
- `LastValue` on both sides: the parent receives the subgraph's final
  value.
- Any other combination is rejected by `compile()` before anything runs.
- A field only the subgraph declares is scratch space and is never merged
  into the parent state.

Limitation: a subgraph runs as one node call without a thread id, so an
`Interrupt` inside it is reported as a failure of the subgraph node
instead of pausing the parent run.

## Enforced snapshot isolation

The superstep invariant used to be a documented assumption: "a node sees
the state at the START of its superstep". Nothing stopped a node from
mutating its input dict in place — and because siblings shared one
`snapshot` object, such a mutation leaked into sibling inputs mid-run,
survived an Interrupt rollback (which only discards returned updates), and
aliases the nested lists stored in checkpoints, letting later steps
retroactively corrupt the audit history.

Four deep-copy boundaries now make the invariant mechanical:

```
shared state --deepcopy--> per-node input   (siblings cannot touch each other)
live state   --deepcopy--> checkpoint state (history is frozen)
saved state  --deepcopy--> resumed state    (old snapshots stay put)
live state   --deepcopy--> Step.state       (emitted events are snapshots)
```

A later audit found the boundary set was asymmetric — copies guarded what
the engine sends out and what nodes read, but not everything a caller
could reach back through. Three more boundaries close it:

```
node returns --deepcopy--> Step.updates     (a mutated Step cannot reach live state)
live frontier --deepcopy-> archived frontier (Send.values in storage are frozen too)
stored checkpoint --deepcopy-> history()/load() results
                           (MemoryCheckpointer: the audit trail is read-only)
```

The last one matters for security, not just hygiene: before it, a caller
could mutate a `Checkpoint` received from `history()` and the next
`resume()` would load the forged state — an approval flag smuggled past
the human-in-the-loop pause was a one-liner. The same forgery applies to
a `Send` task's `values` in an archived frontier.

Tests in `tests/test_isolation.py` prove each boundary: a node that writes
`state["text"] = ...` and `state["items"].append(...)` in place changes
nothing observable — not in siblings, not after a rollback, not in any
history entry. Three further attack tests mutate a received `Step`'s
`updates`, forge `approved = True` in a history entry, and rewrite a
stored `Send.values` — each forgery changes nothing the engine loads.

## Resume and input semantics

- `resume(thread_id, update)` is only valid on a paused thread. On a
  mid-run thread (checkpoint exists, no pending interrupt, frontier not
  empty) it fails with "not paused (mid-run): call invoke(...)..."; on a
  finished thread it fails with "already finished". No silent no-ops.
- `invoke(inputs, {'thread_id': t})` on a thread that already has a
  checkpoint rejects non-empty `inputs` ("these inputs would be silently
  ignored"); empty inputs continue the thread, which is how a paused
  thread re-raises `GraphInterrupted` and how a mid-run thread continues.

## Clear persistence failures

`JsonFileCheckpointer.save` wraps `json.dumps` failures into
`GraphExecutionError` naming the thread and listing what is JSON-safe, so
a node that puts a `set` into the state fails with an explainable error
instead of a raw `TypeError` from inside the json module.

## Checkpoint timing and step zero

Two rules make checkpoints trustworthy under partial observation:

1. A fresh thread saves a **step 0** checkpoint (input state + entry
   frontier) before the first superstep runs, so `history()` always starts
   with what the run was given.
2. Every later checkpoint is saved **before** its `Step` is yielded. A
   `stream()` consumer that stops after one step (`next(gen)` then
   `gen.close()`) still leaves that step committed and the thread
   resumable; a later `invoke({}, {"thread_id": ...})` continues from the
   saved frontier.

## Router errors are domain errors

Only nodes may pause a run. Routers are resolved in `_next()`, which
catches `Interrupt` and turns it into `GraphExecutionError` ("router for
'x' raised Interrupt; only nodes can pause a run"), and wraps any other
router exception as `GraphExecutionError` naming the source and step (or
`at entry` for the `START` router). No raw `Interrupt` can escape from
the routing layer.

## Checkpoint history

The `Checkpointer` protocol has three methods now: `load`, `save` and
`history`. `save` appends a snapshot; `load` is the last one; `history`
returns the whole trail oldest-first. `CompiledGraph.history(thread_id)`
exposes it, which turns every thread into an audit trail:

```
step 1 draft        -> step 1 draft (pending review) -> step 2 review -> END
                          ^ paused, rolled back           ^ resumed
```

`MemoryCheckpointer` keeps the trail in a list. `JsonFileCheckpointer`
writes `{"latest": ..., "history": [...]}` atomically, still reads legacy
single-checkpoint files, and the history survives a new process.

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
- every node must be reachable from `START`; a dead node is rejected. A
  conditional edge without a `path_map` is treated as able to reach any
  node, so the check never rejects a graph that can run
- for a subgraph node, every field shared with the parent must use the
  same reducer family (both `Append` or both `LastValue`)

Dynamic targets from a router without a `path_map` (including `Send`) can
only be checked at runtime, where the executor reports unknown nodes.

## Where to add a new feature

- New merge behaviour (for example `max`): add a channel in `state.py`.
- New routing rule: add a pure helper in `routing.py`.
- New storage backend: add a class in `backends.py` implementing the
  `Checkpointer` protocol; the runtime does not change.
- New execution feature (for example streaming modes): change `runtime.py`
  only, then extend the public API in `__init__.py`.
- New composition feature (for example a subgraph as an edge target): wrap
  or validate it in `graph.py`; the runtime stays unaware.
- New node-level resilience (timeout, retry, caching): wrap the node
  callable in `graph.py`, keep the runtime unaware.
- New injection pattern: append a `Rule` to `RULES` in `security.py`.
- New secret or personal-data pattern: append a `RedactRule` to
  `REDACT_RULES` in `security.py`.

## Current scope

Implemented: linear edges, conditional edges, parallel fan-out with
snapshot isolation, dynamic fan-out via `Send` with private per-task input,
per-field reducers (`LastValue`, `Append`, `MaxValue`), step streaming with
per-node updates, checkpoint save/resume, human-in-the-loop interrupts,
node retry policies, JSON file checkpoints, prompt-injection guard,
compile-time validation (including `path_map` targets and reachability),
subgraph composition with reducer compatibility checks, checkpoint history,
enforced compile-time immutability, enforced snapshot isolation, precise
resume/input semantics, clear persistence failures,
checkpoint-before-yield timing, router error wrapping, output redaction,
and a loop guard.

Not implemented yet: multiple streaming modes. That is the deliberate next
step; it lives in `runtime.py` only.
