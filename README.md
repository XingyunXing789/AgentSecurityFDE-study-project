# Agent Security & FDE Study Project

[![tests](https://github.com/XingyunXing789/AgentSecurityFDE-study-project/actions/workflows/tests.yml/badge.svg)](https://github.com/XingyunXing789/AgentSecurityFDE-study-project/actions/workflows/tests.yml)

## What this is
A personal learning project for AI Agent development and LLM/agent
security, aligned with FDE (Forward Deployed Engineer) skills:
agent orchestration, model evaluation, and AI security.

## What I learned / focus
- Stateful agent orchestration with LangGraph (graph, nodes, cycles,
  human-in-the-loop)
- Prompt injection / jailbreak / data leakage defense ideas
- Model evaluation and red-teaming basics

## Current implementation: `agentflow`

A small, readable independent implementation of a stateful graph orchestration
core, written from scratch by studying public architecture descriptions and
documentation; kept deliberately separate from the reference projects. Layout:

```
src/agentflow/       layered orchestration core (one module per responsibility)
  graph.py           StateGraph builder: nodes, edges, conditional edges, retry, subgraphs, compile()
  runtime.py         superstep executor: invoke / stream / resume / history
  state.py           state schema and reducers: LastValue, Append, MaxValue
  routing.py         edge kinds, Send dynamic tasks, next-node resolution
  checkpoint.py      persistence protocol, in-memory checkpointer, checkpoint history
  backends.py        concrete persistence backends: JsonFileCheckpointer
  security.py        guardrails: prompt-injection scoring (entry) + redaction (exit)
  errors.py          domain errors and control-flow signals
examples/            runnable walkthroughs, one concept per file
tests/               unittest suite covering all modules
docs/architecture.md layered architecture, contracts and extension points
```

### Features
- `StateGraph` builder with nodes, static edges, conditional edges, and a
  one-time `compile()` validation step
- Pregel-style superstep engine: sibling nodes share one state snapshot
  and their updates merge through per-field reducers
- Dynamic fan-out: a router may return `Send(node, values)` tasks to map
  the same node over a data-dependent number of items in one superstep;
  each task gets private values overlaid on the snapshot, and results fan
  in through reducers such as `Append`
- Compile-time validation: every edge endpoint and `path_map` target must
  be a real node (START/END only where allowed); duplicate conditional
  registrations and edges into START are rejected before any run
- Reducers: `LastValue` (overwrite), `Append` (list concatenation),
  `MaxValue` (keep the larger number)
- `invoke()` / `stream()` for final state or step-by-step observation;
  each `Step` exposes both the merged state and the raw per-node updates
- Human-in-the-loop: a node raises `Interrupt(payload)` to pause, the run
  is checkpointed, `resume(thread_id, update)` merges the human decision
  and re-runs the paused superstep
- Prompt-injection guard: deterministic rule table with weighted scoring
  (`scan_prompt`), usable as a graph node before the model call
- Node retry policy: `add_node(name, fn, retry=RetryPolicy(max_attempts=3))`
  with exponential backoff (`multiplier`, `max_backoff_seconds`), so a flaky
  dependency is not hammered at a constant rate
  retries ordinary failures at build time; `Interrupt` is never retried
- Durable checkpoints: `JsonFileCheckpointer` keeps each thread on disk so
  a new process can resume it; it implements the same protocol as the
  in-memory store, so the runtime does not change
- Subgraph composition: `add_node(name, compiled_graph)` wraps a compiled
  graph as an ordinary node. Shared fields must use the same reducer
  family on both sides: `Append` on both folds only the entries the
  subgraph added, `LastValue` on both passes the final value back;
  subgraph-private fields never leave the subgraph
- Reachability validation at compile: a node that no edge from `START`
  can reach is rejected instead of silently never running
- Checkpoint history: every saved snapshot is appended, and
  `CompiledGraph.history(thread_id)` returns the thread's audit trail
  (memory and JSON backends; legacy single-checkpoint files still load)
- Enforced immutability: `compile()` wraps nodes, edge tables and schema
  fields in read-only mappings, so a compiled graph cannot be edited by
  accident or by a later blueprint change
- Checkpoint timing: step 0 (input state + entry frontier) is saved before
  the first superstep, and every later checkpoint is written before its
  `Step` is yielded, so an early-stopping `stream()` consumer still leaves
  a resumable thread behind
- Router errors are domain errors: a router that raises `Interrupt` or any
  other exception surfaces as `GraphExecutionError` naming the source,
  never as a raw `Interrupt` escaping to the caller
- Output redaction: `redact(text)` masks API keys, GitHub/AWS/Bearer
  tokens, emails, Chinese ID numbers and phone numbers with
  `[REDACTED:<rule>]` and reports which rules fired — pair it with
  `scan_prompt` for guards on both the way in and the way out
- Strict path_map contract: when a conditional edge declares a
  `path_map`, a router value that is not a key fails immediately with the
  source, the unmapped value and the known keys listed — instead of
  failing later as an unknown node deep in the executor
- CI: the unittest suite runs on every push and pull request (Python
  3.10 / 3.12)
- Enforced snapshot isolation: every node receives a deep copy of the
  superstep snapshot, every emitted `Step` and every saved checkpoint is
  deep-copied, so in-place mutation of an input dict (or any nested list)
  can never leak into siblings, the shared state or the audit history.
  The boundary set is symmetric: `Step.updates` is deep-copied, archived
  frontiers (including `Send.values`) are frozen in storage, and
  `MemoryCheckpointer.load()`/`history()` return deep copies — so
  mutating a received `Step` or a `history()` result cannot forge what a
  later `resume()` loads
- Precise resume/input semantics: `resume()` on a thread that is not
  paused fails with a message that says what to do instead (`invoke` for
  mid-run, new thread for finished); passing non-empty inputs to a thread
  that already has a checkpoint is rejected instead of silently ignored
- Clear persistence failures: `JsonFileCheckpointer` reports a
  non-JSON-serializable checkpoint as a `GraphExecutionError` naming the
  thread, not a raw `TypeError` from inside the json module

### Quick start
Requires Python 3.10 or newer. No third-party runtime dependencies.

Optionally install the package in editable mode (needs a PEP 517 build
backend; `setuptools>=61.0` is declared in `pyproject.toml`):
```bash
python -m pip install -e .
```
Or run directly from the checkout without installing:
```bash
PYTHONPATH=src python examples/01_linear.py
PYTHONPATH=src python examples/02_parallel.py
PYTHONPATH=src python examples/03_human_in_the_loop.py
PYTHONPATH=src python examples/04_security_guard.py
PYTHONPATH=src python examples/05_safe_agent.py
PYTHONPATH=src python examples/06_dynamic_fanout.py
PYTHONPATH=src python examples/07_subgraphs.py
PYTHONPATH=src python examples/08_output_redaction.py

PYTHONPATH=src python -m unittest discover -s tests -v
```

## Reference (ideas only, no code copied)
- langchain-ai/langgraph — https://github.com/langchain-ai/langgraph
- NVIDIA/NeMo-Guardrails — guardrail concepts
- promptfoo / garak / PyRIT — evaluation & red-teaming ideas

## Note
This is a study repository. All implementation code is written by me.
No source code from the referenced repositories is copied.

## Repositories

| Platform | Repository | Language | Notes |
|---|---|---|---|
| GitHub (English) | https://github.com/XingyunXing789/AgentSecurityFDE-study-project | English | this repository |
| Gitee (Chinese) | https://gitee.com/felix-luckdev/AgentSecurity-fde-study-project | Chinese | independently maintained edition, not a mirror |

The two repositories are maintained independently with separate commit histories and pushed separately. Content is not automatically synced.

## Disclaimer
This is an unofficial study project. All implementation code is written by the
author from public architecture references; no upstream source code was copied,
and there is no affiliation with the referenced upstream projects.

## License

This repository is **source-available, non-commercial** software, licensed under
the [PolyForm Noncommercial License 1.0.0](LICENSE).

- You may read, study, modify and share the code for **non-commercial purposes**
  (personal learning, teaching, research, hobby projects).
- **Commercial use is not permitted** without a separate written commercial
  license from the author.
- Commercial-specific development (SSO, billing, multi-tenant backends,
  enterprise integrations) is **not carried out in this public repository**;
  any such core lives outside it and is not published here.
- Any older commits that were published under a different license (for
  example MIT) remain under that original license as historical fact; no
  history is rewritten. The current license applies from the commit that
  introduced it onward.
- This is not an OSI-approved open-source license; please describe it as
  "source-available, non-commercial", not "open source".

## Contributing

The **core commercial paths** — graph/runtime orchestration, the security
layer, the extension contracts in `extensions.py` and their wiring — take
**no external pull requests**; file issues and ideas instead. Peripheral and
documentation changes (examples, docs, test backfill) are welcome as pull
requests. This is a solo study project with no bounty program: contributors
are credited by name (README credits or release notes) and may reference the
work in a portfolio with the author's acknowledgement. If a contribution is
ever reused in a closed-source or commercial edition, the author will
request a CLA or written permission first.

## Deployment notes

This project is a **library**, not a service: no daemon, no Docker image,
no fixed data directory. Consume it by cloning and adding `src/` to the
import path (see Quick start); there is no install step or system
integration. Durable checkpoint persistence exists via
`JsonFileCheckpointer` — point it at an application-owned directory and
include that directory in your own backup routine. Audit records go
wherever an `AuditSink` implementation sends them; attach one with
`compile(audit_sink=...)` and the engine emits `run_start` / `node_end`
(including per-node duration and errors) / `run_end` events. The opt-in
`JsonlAuditSink` appends one JSON object per line to a local file and
writes nothing else, anywhere. Per the `AuditSink` contract, serialization
and I/O failures never raise into a running graph; the reason is recorded
in `sink.last_error` for diagnostics.
