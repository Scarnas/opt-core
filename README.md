# opt-core

The invariant canonical solver core of a decision-automation engine.

## Three-layer architecture

```
AI ingestion → per-niche adapter → opt-core (this repo)
```

1. **AI ingestion** — turns messy real-world input (documents, API dumps,
   free text) into structured domain data for a specific niche.
2. **Adapter** (not in this repo) — translates one niche's domain data
   (warehouses and SKUs, clinics and appointment slots, whatever the niche
   is) into the graph vocabulary this core understands, and translates
   solutions back into domain terms.
3. **Core** (`opt_core`, this repo) — a solver that knows nothing about any
   niche. It speaks only nodes, arcs, supply, demand, cost, capacity, flow.

The dependency direction is one-way: adapters import the core; the core
never imports an adapter and never imports anything domain-specific. It is
built to be published as a standalone package that has no idea what problem
it is ultimately being used to solve.

## The zero-domain-vocabulary invariant

The core package (`src/opt_core/`) contains **zero domain words** — no
warehouses, SKUs, stock, orders, lead times, vehicles, or any other
adapter-owned concept. This is load-bearing, not stylistic: it's what lets
the exact same core serve logistics, clinics, or any future niche without
modification. Enforce it by grepping the core package for domain words on
every change; any hit is a bug, not a style nit.

Scaling and domain semantics are the adapter's job, never the core's. Unit
scaling (e.g. converting float costs or fractional quantities into the
integers this solver requires) and giving "cost" its real-world meaning
happen in the adapter, before an instance is ever built. The core enforces
this at the type level: `FlowNode.supply`, `FlowArc.unit_cost`, and
`FlowArc.capacity` are `StrictInt` — a float, even a "whole" one like
`4.0`, is rejected rather than silently coerced, so an adapter that forgot
to scale its numbers fails loudly instead of producing a quietly-wrong plan.

## What's here

- `src/opt_core/canonical/min_cost_flow.py` — the first canonical column:
  min-cost flow, which subsumes both the transportation problem and the
  assignment problem. One solver (`solve`, backed by ortools'
  `SimpleMinCostFlow`); `assignment` is a convenience instance-builder on
  top of it, not a second algorithm. `validate` provides post-solve
  sanity checks (flow conservation, capacity limits, demand accounted for).
- `tests/` — hand-computed-optimum tests for the core solver, including the
  "multi-donor split" case that a naive single-donor greedy heuristic gets
  wrong but the flow solver gets right.
- `examples/logistics_transfer/` — the logistics adapter (imports the core; is
  not part of it). `SPEC.md` states the transfer problem formally and its exact
  reduction to min-cost flow; `providers.py` supplies `c_ab` and `p_b` from
  rate cards, fleet cost per km, OSRM road distance or deterministic test
  fixtures, enforcing the linearity contract at the boundary;
  `solve_transfer.py` solves, certifies, and aggregates the certified SKU
  movements into executable lanes; `verify_fixture.py` checks the sandbox
  fixture design itself. This directory is domain glue and is allowed to use
  domain words; the core package is not.
- `docs/CORRECTNESS.md` — what is proven, what is tested, and what remains a
  modeling assumption no proof can close.

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
uv run mypy src tests
```

## Correctness

There are three distinct grades of "correct" here, and they are not interchangeable:

1. **Specification** — is the question well-posed? Writing the spec down is what
   revealed that "minimise transport cost" alone has the degenerate optimum
   "move nothing". The spec is the proposition the code is measured against.
2. **Solver** — `certify()` proves optimality independently of the solver library,
   via the negative-cycle criterion, and returns node potentials anyone can
   re-check in O(E). This is the layer where the word "proof" is literally accurate.
3. **Model** — never provable. Inputs such as a trailing-mean demand rate or a
   zero-variance safety-stock assumption can be wrong, and a wrong input yields a
   provably optimal answer to the wrong question. Only fixtures with independently
   computed answers catch that.

Every solve runs `validate()` and `certify()` — the claim is that each
recommendation is *proved* optimal, not merely asserted.
