# Backlog

Ordered. Each task states how you know it is done — if you cannot check the
acceptance criterion, the task is not ready to start.

`./scripts/check.sh` must be green before and after every one of these.

## 1. Stand up OSRM and prove the distances are real

`OsrmDistance` is written (uses `/table`, one request for the whole matrix) and
wired to `--osrm=<url>`, but has never contacted a server. Everything else in
the cost chain is real; this is the last hand-written input.

Done when: a local OSRM with a Lithuania OSM extract answers; running
`solve_transfer.py --osrm=...` reports `osrm` in the provenance summary for
every lane; the returned distances are within a sane margin of the hand table
in `branches.json` (that table is approximate, so treat a >25% deviation on a
known lane as a bug in the setup, not in OSRM); and a lane OSRM cannot route
falls through to the next provider with the demotion visible in provenance.

## 2. Rate-card provider fed from real data

`RateCardTransportCost` exists and is tested against a synthetic sparse card.
It has never seen a client's actual lane rates.

Done when: a real (or realistically sparse) rate card loads from a file, the
chain prefers it, uncovered lanes fall through to the distance-based provider,
and the provenance summary shows the mix rather than a single source.

## 3. Close the remaining adapter defects

In the platform repo, not here. `warehouse-ops-mcp/KNOWN_ISSUES.md` items 2 and
3 are still open: `getAvailability` returns raw quants instead of aggregating
per (warehouse, SKU), and `getSupplierForSku` is an uncached N+1 inside a loop.

Done when: the fixture oracle still reports 240/240 agreement, and enabling
Odoo's Lots & Serial Numbers (which creates multiple quants per warehouse-SKU
pair, the exact trigger for issue 3) does not change any reported on-hand.

## 4. A load fixture for the N+1

Correctness fixtures are 40 SKUs by design and must stay small and fast. The
performance defect needs its own artifact.

Done when: a ~2,000-SKU, 6-branch fixture exists separately from the
correctness fixtures, and the brief's runtime is recorded before and after the
caching fix.

## 5. Objective M — minmax / bottleneck

A second canonical column, not a reweighting of the first. Minimising
`max_b u_b/nu_b` is a parametric feasibility search: fix a threshold, test
whether a feasible flow exists, binary-search the threshold. P and M give
different answers on the same data.

Done when: the core gains the column with its own exhaustive small-instance
tests, and the adapter can solve both and show the trade-off. Do not fold it
into min-cost flow.

## 6. A second niche

The core claims to be domain-free. One adapter does not test that claim.

Done when: a second, genuinely different domain (clinic appointment slots, crew
rostering) reduces onto the existing canonical columns without a single change
to `src/opt_core/`. Any change the core needs is the interesting finding —
record it rather than making it quietly.

## Explicitly NOT a task: consolidation

Truck loading, routing and shipment consolidation are future work (SPEC.md
section 7). They are NP-hard, need CP-SAT or MILP, and cost the cheap
independently-checkable certificate. Do not start until rebalancing is proven
useful against a real client's data, and never at the cost of the existing
guarantee.
