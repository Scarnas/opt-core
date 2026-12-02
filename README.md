# opt-core

A small optimization library: a min-cost flow solver that knows nothing about
the problem it is solving, plus a checker that proves each solution is optimal
without trusting the solver.

It is meant to sit at the bottom of a three-layer system:

```
input extraction → per-domain adapter → opt-core (this repo)
```

1. **Input extraction** turns messy input (documents, API exports, free text)
   into structured data for one domain.
2. **An adapter** maps that domain's data (warehouses and SKUs, clinics and
   appointment slots) onto a flow network, and maps the solution back.
   One example adapter lives in `examples/`.
3. **The core** (`src/opt_core/`) works only with nodes, arcs, supply,
   demand, cost, capacity and flow.

Adapters import the core; the core never imports an adapter.

## Design rules

**No domain vocabulary in the core.** `src/opt_core/` contains no words like
warehouse, SKU, stock or vehicle, so the same package can serve logistics,
scheduling or anything else unchanged. `scripts/check_invariants.py` scans for
these words and fails the build if it finds one.

**Integers only.** `FlowNode.supply`, `FlowArc.unit_cost` and
`FlowArc.capacity` are `StrictInt`. Converting prices or fractional quantities
to integers is the adapter's job. Even `4.0` is rejected, so an adapter that
forgets to scale its numbers fails immediately rather than producing a
plausible but wrong plan.

## Contents

- `src/opt_core/canonical/min_cost_flow.py`: the solver (`solve`, using
  OR-Tools `SimpleMinCostFlow`), `assignment` as a helper that builds an
  assignment problem as a flow instance, and `validate`, which checks
  feasibility: flow conservation, capacities and demand.
- `src/opt_core/canonical/certificate.py`: `certify`, which checks
  optimality. It runs Bellman-Ford on the residual network. If there is no
  negative cycle, the flow is optimal and the node potentials are returned as
  a certificate that anyone can re-check in O(E). If there is one, the cycle
  is returned as proof that a cheaper flow exists.
- `tests/`: tests against hand-computed optima, including a case where one
  destination is best served from several sources, which a greedy
  one-source-per-destination heuristic gets wrong.
- `examples/logistics_transfer/`: an adapter for rebalancing stock between
  warehouses. `SPEC.md` defines the problem and its reduction to min-cost
  flow. `providers.py` supplies transport costs from rate cards, a fleet cost
  per km, OSRM road distances or fixed test values. `solve_transfer.py` runs
  reduce → solve → certify, then groups the moves into routes. The input data
  files are not included in this repo.
- `TASKS.md`: what's next, with acceptance criteria for each item.

## Development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
./scripts/check.sh   # invariant check, ruff, mypy --strict, pytest
```

## What "correct" means here

There are three separate questions, and only one of them can be proven:

1. **Is the problem stated correctly?** `SPEC.md` writes the objective down.
   Doing so showed that "minimise transport cost" on its own has a trivial
   optimum: move nothing. The spec adds a penalty for unmet demand to fix that.
2. **Is the solution optimal for that problem?** Yes, and this is proven:
   every solve runs `validate()` and `certify()`, and the certificate does not
   depend on OR-Tools being right.
3. **Are the inputs right?** This can't be proven. A demand forecast or
   safety-stock assumption can be wrong, and then the solver returns the
   optimal answer to the wrong question. Test fixtures with independently
   computed answers are the only check.
