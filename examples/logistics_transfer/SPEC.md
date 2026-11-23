# Specification — the inter-branch transfer problem

This is the proposition. Nothing in this repo can be called correct until
something like this is written down, because "correct" means "agrees with a
stated specification" and until now no specification existed — the
optimization criterion lived implicitly inside a greedy loop in the original
adapter (`recommendTransfer` in `logic.odoo.ts`).

This document is domain glue. It is deliberately outside `src/opt_core/`,
which stays free of every word below.

---

## 1. Data

For one SKU, over a set of branches `B`:

| symbol | meaning | source |
|---|---|---|
| `h_b` | units on hand at branch `b` | ERP stock quants, aggregated per (branch, SKU) |
| `r_b` | demand rate at `b`, units/day | ERP outgoing moves **originating at b**, over a window |
| `L_b` | replenishment lead time at `b`, days | supplier lead time |
| `c_ab` | cost of moving one unit `a → b` | distance matrix × per-unit-km rate |
| `p_b` | penalty per unit of unmet need at `b` | lost margin, or the cost of an emergency PO |

Derived:

```
f_b = r_b · L_b            floor: cover that must survive the lead time
σ_b = max(0, h_b − f_b)    surplus: what b can give without dropping below floor
ν_b = max(0, f_b − h_b)    need:    what b is short of its floor
```

**Assumption A1 (safety stock).** `f_b = r_b · L_b` assumes zero variance in
both demand and lead time. The textbook form is `f_b = r_b·L_b + z·s`, with a
service-level factor `z` and a demand standard deviation `s`. A1 is the
`z = 0` special case — a 50% service level. This is a modeling choice, not a
theorem, and it is almost certainly wrong for a real distributor.

**Assumption A2 (rate estimator).** `r_b` is a trailing mean. It carries no
trend and no seasonality, and it is undefined for a SKU with no movement.

**Assumption A3 (separability).** The problem is solved per SKU. This is
valid only if transport cost is linear per unit with no shared capacity
between SKUs. The moment a real truck with a real volume limit enters, the
SKUs couple and the per-SKU decomposition is no longer optimal — it becomes
a different and harder problem.

Assumptions A1–A3 are **not provable**. They are falsifiable against
reality, and they must be named in any claim made to a customer.

---

## 2. Decision variables

```
x_ab ∈ ℤ≥0    units moved from branch a to branch b,   x_aa = 0
u_b  ∈ ℤ≥0    units of b's need left unmet
```

Integrality is not a convenience: you cannot ship 3.7 pallets.

---

## 3. The objective — and the bug this exposes

The obvious objective, "minimize total transport cost", is **ill-posed**:

```
min Σ c_ab · x_ab   subject to   Σ_a x_ab ≤ ν_b
```

has the optimal solution `x = 0`, cost 0. Moving nothing is always cheapest
if coverage is not valued. So an objective function must either make
coverage a hard constraint or price it. Both are legitimate; they are
different problems with different answers.

### Objective F — full coverage, cheapest

```
minimize    Σ_{a,b} c_ab · x_ab
subject to  Σ_b x_ab ≤ σ_a          (C1) no donor drops below its own floor
            Σ_a x_ab = ν_b          (C2) every need met exactly
            x_ab ∈ ℤ≥0,  x_aa = 0
```

Feasible only when `Σ σ_a ≥ Σ ν_b`. On a network that is short overall it has
no answer at all, which is the wrong behaviour for a product.

### Objective P — priced shortfall (recommended)

```
minimize    Σ_{a,b} c_ab · x_ab  +  Σ_b p_b · u_b
subject to  Σ_b x_ab ≤ σ_a               (C1)
            Σ_a x_ab + u_b = ν_b         (C2')
            x_ab, u_b ∈ ℤ≥0,  x_aa = 0
```

Always feasible, degrades gracefully when the network is short, and makes
the trade-off explicit: ship when moving a unit is cheaper than going
without it. `p_b` is a modeling parameter — an honest one, because it can be
read off the P&L (lost gross margin per unit, or the premium on an emergency
purchase order).

**Objective P is the specification this repo targets.**

### Objective M — minmax / bottleneck (a different problem)

"Don't let any branch be badly exposed" is not objective P with different
numbers. It is

```
minimize    max_b  u_b / ν_b
```

This is **not** a min-cost flow. It is solved by parametric search: fix a
threshold θ, impose `u_b ≤ θ·ν_b`, and ask whether a feasible flow exists —
a pure feasibility flow problem — then binary-search θ. So minmax needs its
own canonical column in the core; it cannot be obtained by reweighting the
min-cost-flow costs. Objectives P and M give **different answers on the same
data**, and which one is right is a business decision, not a mathematical
one.

---

## 4. Reduction of Objective P to min-cost flow

This is the part that is provable, and the reduction is exact.

```
nodes:
  D_a  for each branch a with σ_a > 0        supply = σ_a
  R_b  for each branch b with ν_b > 0        supply = −ν_b
  Z    a shortfall source                    supply = Σ_b ν_b

arcs:
  D_a → R_b   unit_cost = c_ab   capacity = None    (a ≠ b)
  Z   → R_b   unit_cost = p_b    capacity = None
```

Total supply `Σσ + Σν` exceeds total demand `Σν`, so the core's dummy
balancing sink absorbs the slack at zero cost. Flow on `D_a → R_b` is `x_ab`;
flow on `Z → R_b` is `u_b`. Every feasible flow corresponds to exactly one
feasible `(x, u)` at the same cost, and conversely — so the minimum-cost flow
is exactly the optimum of Objective P.

**Scaling (adapter's responsibility).** The core takes `StrictInt`. Quantities
are whole SKU units; `σ_b`, `ν_b` come from floats and must be rounded with a
stated rule (`σ` floored, `ν` ceiled — conservative in both directions).
Costs are integer cents. Rounding is a decision that changes answers and
therefore belongs in this spec, not in an undocumented `Math.floor`.

---

## 5. What the current greedy actually optimizes

Nothing. `recommendTransfer` sorts recipients by urgency, sorts donors by
surplus descending, and takes `donors.find(d => d.surplus > 0)` — first fit.
There is no `c_ab` term anywhere in it; it has no notion of distance.

Consequence: **its approximation ratio is unbounded.** Take two donors with
equal surplus, one next door and one across the country, and order them so
the distant one sorts first. Greedy ships from the distant one. Scale the
distance and the ratio to optimal grows without limit. This is not a tuning
problem; it is the absence of an objective.

The honest claim to a customer is therefore not "our optimizer is better than
your heuristic by X%". It is: your current logic does not price distance at
all, here is what it costs on your data, and here is a certificate that our
answer is the cheapest one that exists.

---

## 6. Decisions (resolved 2026-09-20)

1. **`p_b`** — contribution margin per unit is tier one, read from the ERP.
   Not a constant: supplied by a `ShortfallCostProvider` (see `providers.py`),
   with emergency-premium, SLA-criticality and flat-penalty implementations
   available and a deterministic one for tests.
2. **Objective P** for v1. Objective M (minmax) is a separate canonical column
   and is not implemented.
3. **Donor floor stays hard.** C1 is not relaxable. A priced safety-stock
   breach can be added later by giving the donor a shortfall arc of its own.
4. **Transport is per unit-km** for v1, supplied by a `TransportCostProvider`.
   Fixed and step shipment costs are deferred — they make this fixed-charge
   network flow (see section 7).
5. **`c_ab` comes from a provider chain**: a client rate card where one exists,
   then their own cost per km over real road distance (OSRM), then a crude
   fallback. Straight-line is a test fallback only.

### The linearity contract

A unit cost may depend on the lane and the SKU. It may **not** depend on
quantity. A quantity-dependent cost turns the objective into `sum f_ab(x_ab)`,
which min-cost flow does not solve — while `certify()` would keep returning
valid certificates for the linearised problem. A wrong plan wearing a proof is
the worst failure available here, so the provider boundary rejects a fractional
or negative cost rather than rounding it.

### Cost provenance

A certificate proves optimality for the instance built from whatever the
providers returned. If a rate card is stale, or a routing call times out and
something quietly falls back to straight-line distance, the certificate stays
valid and becomes meaningless. Every lane therefore records which provider
supplied its cost, so the claim "optimal given THESE costs" is auditable rather
than merely asserted.

---

## 7. Scope boundary, and what comes after

### What this solves

> Optimal network-wide inventory rebalancing under the supplied business costs
> and constraints, expressed as executable transport lanes.

The solve is per SKU because that is what the model is: with linear per-unit
costs and no capacity shared between SKUs, the problem separates and the sum of
per-SKU optima **is** the network optimum. The lane view is an aggregation over
those optimal movements — a presentation layer. SKU-level decisions are kept,
and the certificate stays attached to the mathematics, not the presentation.

Aggregating *before* solving would be the tempting mistake: donor surplus is
per-SKU, so pooling first discards the constraint that makes the problem real.

### What this does NOT solve

The certificate proves optimality for the stated model given the supplied
transport costs, shortfall penalties and inventory data, under linear separable
movement costs. It proves **nothing** about whether the resulting truck plan is
optimal in the real world once there are fixed truck costs, shared truck
capacity, weight or volume limits, multi-stop routes, vehicle availability,
driver constraints, time windows, loading constraints, economies of scale, or
fixed lane-activation costs.

Those two levels of optimality must not be blurred in anything said to a
customer.

### FUTURE WORK — physical consolidation (do not build yet)

Once rebalancing is validated against a real client's data, the open question
is how the optimized movements should be consolidated into actual shipments:

    KAU -> ALY: SKU A 100, SKU B 200, SKU C 50
      =>  Truck 1: A 100, B 150     Truck 2: B 50, C 50

subject to capacity, weight, volume, fixed truck cost, lane activation, stops,
vehicle availability and delivery windows. At that point the SKUs couple
through shared transport resources and it becomes a fixed-charge, capacitated,
multi-commodity transportation or routing problem — CP-SAT or MILP territory,
not min-cost flow.

That is a genuine downgrade in what can be promised: a MILP gives a proven
optimum with a duality gap, not a witness a third party re-checks in linear
time. So it belongs behind its own boundary:

    Inventory rebalancing (min-cost flow + certificate)
            -> optimized movements
            -> lane aggregation
            -> FUTURE: consolidation (CP-SAT / MILP / routing)

Build it only after the rebalancing engine is proven correct and useful, and
never at the cost of the existing guarantee.
