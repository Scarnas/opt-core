# Working in opt-core

A domain-free optimization core plus one worked adapter. The core solves
canonical OR problems and knows nothing about what it is solving; adapters
reduce a real problem onto it and translate the answer back.

**Before you claim anything works:** `./scripts/check.sh`
That runs invariants, ruff, mypy --strict and pytest. It is the only signal
that counts. If it is not green, nothing else you say matters.

## Layout

    src/opt_core/            the invariant core. Zero domain words. Publishable alone.
      canonical/min_cost_flow.py   solver (ortools SimpleMinCostFlow) + validate()
      canonical/certificate.py     independent optimality proof (Bellman-Ford)
    examples/logistics_transfer/   the adapter. Domain words allowed here ONLY.
      SPEC.md                the proposition: objective, constraints, reduction
      providers.py           c_ab and p_b, from rate cards / fleet / OSRM / fixtures
      solve_transfer.py      reduce -> solve -> certify -> aggregate into lanes
      verify_fixture.py      checks the sandbox fixture design itself
    the README Correctness section      what is proven, what is tested, what is assumed
    scripts/check_invariants.py   the checks prose cannot enforce
    TASKS.md                 the backlog, with acceptance criteria

## Read this before changing behaviour

`examples/logistics_transfer/SPEC.md` is the proposition the code is measured
against. "Correct" means "agrees with SPEC.md". If you believe the code should
behave differently, **change the spec first and say why** — do not quietly
change the code and leave the spec describing something else. That gap is how
the optimization criterion ended up living inside a greedy loop in the first
place, which is the problem this repo exists to fix.

## Invariants (scripts/check_invariants.py enforces all of these)

Each is here because breaking it yields a *plausible but wrong* system rather
than an obvious failure. That is the bar. Do not weaken a check to make it
pass; if one genuinely no longer applies, change the spec first.

1. **The core speaks no domain vocabulary.** No warehouse, SKU, stock, lane,
   supplier, truck. This is what lets the same core serve logistics, clinics or
   anything else unmodified, and what keeps it publishable standalone.
2. **The dependency arrow points one way.** Adapters import the core. The core
   never imports an adapter, a provider, or anything vendor-specific.
3. **The linearity contract.** A unit cost may depend on the lane and the SKU.
   It may NOT depend on quantity. A quantity-dependent cost turns the objective
   into `sum f_ab(x_ab)`, which min-cost flow does not solve — while `certify()`
   would keep returning valid certificates for the linearised problem. A wrong
   plan wearing a proof is the worst outcome available here. Volume discounts
   and truck-load breaks are real and belong in the deferred consolidation
   layer, not in a provider.
4. **The proof is never bypassed.** `solve_transfer.py` calls `validate()` and
   `certify()` on every solve. The product claim is that each recommendation is
   *proved* optimal, not asserted.
5. **The guard tests stay.** They encode failure modes that already happened.
   Deleting one to make a build green is exactly what check 5 catches.

## What "correct" means here — three different grades

- **Specification** (SPEC.md): is the question well-posed? Writing it down is
  what revealed that "minimise transport cost" alone has the optimal solution
  "ship nothing".
- **Solver**: `certify()` proves optimality via the negative-cycle criterion,
  independently of ortools, and returns node potentials anyone can re-check in
  O(E). This is the layer where "proof" is literally accurate.
- **Model**: NOT provable, ever. Safety stock `f = r*L` assumes zero variance;
  the demand rate is a trailing mean; the problem separates per SKU only while
  no capacity is shared. A wrong input yields a provably optimal answer to the
  wrong question. Only a fixture with independently computed answers catches
  that. See the Correctness section in README and do not blur these three in anything written
  for a customer.

## Scope boundary

This answers "how should inventory be rebalanced", and presents the answer as
executable lanes. It does NOT answer "how should trucks be loaded and routed" —
that needs fixed truck costs, shared capacity, weight/volume limits, multi-stop
routes and time windows, at which point SKUs couple and min-cost flow is the
wrong tool. Consolidation is deliberately future work (SPEC.md section 7). Do
not start it, and do not let lane-shaped output tempt you into MILP/CP-SAT: the
lane view is an aggregation over per-SKU optima, not a second optimization.

Solving per SKU is correct *because* the model separates. Never aggregate
before solving — donor surplus is per-SKU, so pooling first discards the
constraint that makes the problem real.

## Gotchas that have already cost real time

- **`uv sync` can fail on a stale `.venv`.** Set `UV_PROJECT_ENVIRONMENT` to a
  path outside the repo if the in-tree venv cannot be removed.
- **A fix in source that was never rebuilt is worth nothing.** The adapter's
  consumption bug sat fixed in TypeScript for six weeks while every call served
  a stale `dist/`. Rebuild, and restart any long-running process, before
  concluding anything from observed behaviour.
- **Never sort on a value you rounded for display.** Rounding first manufactures
  ties that get broken by database row order. That bug silently decided which
  branch got served.
- **Costs are integer cents.** The core rejects floats rather than guess a
  rounding rule. Scale at the provider boundary, once.
- **OSRM has never made a real call.** `OsrmDistance` is written and wired but
  untested against a live server. Tests run on `StaticTableDistance` so they
  stay reproducible offline. Do not describe OSRM as working until it has
  returned real distances.
