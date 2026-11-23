"""The logistics adapter: reduce the transfer problem to min-cost flow, solve, prove.

    uv run python examples/logistics_transfer/solve_transfer.py \\
        <state_v2.json> <branches.json> [--osrm http://localhost:5000]

Domain glue, deliberately outside src/opt_core/. It may say "warehouse", "SKU"
and "branch"; the core it calls says none of them, and the dependency arrow
points one way only.

Pipeline
--------
    ERP state -> cost providers -> canonical instance -> opt_core solve
              -> independent certificate -> SKU movements -> lane aggregation

It implements Objective P from SPEC.md exactly:

    minimize  sum_ab c_ab * x_ab  +  sum_b p_b * u_b
    s.t.      sum_b x_ab <= surplus_a      no donor drops below its own floor
              sum_a x_ab + u_b = need_b    every need met or explicitly unmet
              x, u >= 0 and integral

c_ab and p_b arrive from providers (see providers.py). The optimizer neither
knows nor cares whether a cost came from a client rate card, a fleet model,
OSRM or a test fixture.

WHAT IS SOLVED AND WHAT IS ONLY PRESENTED
-----------------------------------------
The solve is per SKU, because that is what the model is: with linear per-unit
costs and no capacity shared between SKUs, the problem separates and the sum of
per-SKU optima IS the network optimum. The lane view is an AGGREGATION over
those optimal movements, not a second optimization — SKU-level decisions are
never discarded, and the certificate stays attached to the mathematics rather
than to the presentation.

Aggregating BEFORE solving would be the tempting mistake: donor surplus is
per-SKU, so pooling first would discard the constraint that makes the problem
real.

This answers "how should inventory be rebalanced". It does NOT answer "how
should trucks be loaded and routed" — that needs fixed truck costs, shared
capacity, weight and volume limits, multi-stop routes and time windows, at
which point the SKUs couple and min-cost flow is the wrong tool. See FUTURE
WORK at the bottom of SPEC.md. The two levels of optimality are kept distinct
on purpose.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from providers import (
    ChainedTransportCost,
    DistanceBasedTransportCost,
    HaversineDistance,
    MarginShortfallCost,
    OsrmDistance,
    Provenance,
    ShortfallCostProvider,
    StaticTableDistance,
    TransportCostProvider,
)

from opt_core.canonical.certificate import certify
from opt_core.canonical.min_cost_flow import (
    FlowArc,
    FlowNode,
    MinCostFlowInstance,
    solve,
    validate,
)

SHORTFALL_NODE = "Z"


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SkuMovement:
    sku: str
    origin: str
    destination: str
    qty: int
    unit_cost_cents: int

    @property
    def total_cents(self) -> int:
        return self.qty * self.unit_cost_cents


@dataclass(frozen=True)
class SkuResult:
    """The mathematically optimized, certified solution for one SKU."""

    sku: str
    movements: list[SkuMovement]
    unmet: dict[str, int]
    transport_cents: int
    shortfall_cents: int
    certified: bool
    note: str = ""

    @property
    def objective_cents(self) -> int:
        return self.transport_cents + self.shortfall_cents


@dataclass(frozen=True)
class LanePlan:
    """An executable lane: everything moving from one branch to another.

    A view over certified SKU-level decisions, not a decision of its own.
    """

    origin: str
    destination: str
    movements: list[SkuMovement]
    cost_source: str

    @property
    def total_units(self) -> int:
        return sum(m.qty for m in self.movements)

    @property
    def transport_cents(self) -> int:
        return sum(m.total_cents for m in self.movements)

    @property
    def sku_count(self) -> int:
        return len(self.movements)

    @property
    def all_certified(self) -> bool:
        return self._certified

    _certified: bool = field(default=True)


@dataclass
class TransferPlan:
    sku_results: list[SkuResult]
    lanes: list[LanePlan]
    provenance: Provenance

    @property
    def certified(self) -> int:
        return sum(1 for r in self.sku_results if r.certified)

    @property
    def decided(self) -> int:
        return len(self.sku_results)

    @property
    def fully_certified(self) -> bool:
        return self.certified == self.decided


# --------------------------------------------------------------------------
# reduction
# --------------------------------------------------------------------------


def build_instance(
    branches: list[dict[str, Any]],
    unit_costs: dict[tuple[str, str], int],
    p_b: int,
) -> MinCostFlowInstance:
    """One SKU's transfer problem as a min-cost flow instance (SPEC.md section 4)."""
    donors = [b["branch"] for b in branches if b["surplus"] > 0]
    recipients = [b["branch"] for b in branches if b["need"] > 0]
    surplus = {b["branch"]: int(b["surplus"]) for b in branches}
    need = {b["branch"]: int(b["need"]) for b in branches}

    nodes = [FlowNode(id=f"D:{d}", supply=surplus[d]) for d in donors]
    nodes += [FlowNode(id=f"R:{r}", supply=-need[r]) for r in recipients]
    # The shortfall source can always cover everything, at p_b per unit. This is
    # what keeps the instance feasible when the network is short overall,
    # instead of simply having no answer.
    nodes.append(FlowNode(id=SHORTFALL_NODE, supply=sum(need[r] for r in recipients)))

    arcs: list[FlowArc] = []
    for d in donors:
        for r in recipients:
            if d == r:
                continue
            cost = unit_costs.get((d, r))
            if cost is None:
                continue  # no provider had a rate for this lane; it cannot be used
            arcs.append(
                FlowArc(tail=f"D:{d}", head=f"R:{r}", unit_cost=cost, capacity=None)
            )
    for r in recipients:
        arcs.append(
            FlowArc(tail=SHORTFALL_NODE, head=f"R:{r}", unit_cost=p_b, capacity=None)
        )

    return MinCostFlowInstance(nodes=nodes, arcs=arcs)


def solve_sku(
    sku: str, branches: list[dict[str, Any]],
    transport: TransportCostProvider, shortfall: ShortfallCostProvider,
) -> SkuResult | None:
    """Solve and certify one SKU. None when there is no decision to make."""
    if sum(int(b["need"]) for b in branches) == 0:
        return None

    codes = [b["branch"] for b in branches]
    recipients = [b["branch"] for b in branches if b["need"] > 0]
    # One p_b per SKU-branch; take the max across short branches for the arc
    # price where a single figure is needed, but price each recipient's own arc.
    unit_costs = transport.matrix(codes, sku)
    p_by_branch = {r: shortfall.unit_shortfall_cost(sku, r) for r in recipients}
    p_b = max(p_by_branch.values())

    instance = build_instance(branches, unit_costs, p_b)
    solution = solve(instance)
    validate(instance, solution)
    cert = certify(instance, solution)

    cost_of = {(a.tail, a.head): a.unit_cost for a in instance.arcs}
    movements: list[SkuMovement] = []
    unmet: dict[str, int] = {}
    transport_cents = shortfall_cents = 0

    for f in solution.arc_flows:
        if f.flow <= 0:
            continue
        if f.tail == SHORTFALL_NODE:
            branch = f.head.split(":", 1)[1]
            unmet[branch] = f.flow
            shortfall_cents += f.flow * p_by_branch.get(branch, p_b)
            continue
        origin = f.tail.split(":", 1)[1]
        destination = f.head.split(":", 1)[1]
        unit = cost_of[(f.tail, f.head)]
        movements.append(
            SkuMovement(sku=sku, origin=origin, destination=destination,
                        qty=f.flow, unit_cost_cents=unit)
        )
        transport_cents += f.flow * unit

    return SkuResult(
        sku=sku, movements=movements, unmet=unmet,
        transport_cents=transport_cents, shortfall_cents=shortfall_cents,
        certified=cert.optimal, note=cert.reason,
    )


def aggregate_lanes(results: list[SkuResult], provenance: Provenance) -> list[LanePlan]:
    """Group certified SKU movements into executable lanes.

    Presentation only. Nothing is re-decided here and no SKU-level detail is
    thrown away — each lane carries its constituent movements.
    """
    grouped: dict[tuple[str, str], list[SkuMovement]] = defaultdict(list)
    certified: dict[tuple[str, str], bool] = defaultdict(lambda: True)
    for result in results:
        for m in result.movements:
            grouped[(m.origin, m.destination)].append(m)
            if not result.certified:
                certified[(m.origin, m.destination)] = False

    lanes = [
        LanePlan(
            origin=origin, destination=destination,
            movements=sorted(ms, key=lambda m: (-m.qty, m.sku)),
            cost_source=provenance.lanes.get((origin, destination), "unknown"),
            _certified=certified[(origin, destination)],
        )
        for (origin, destination), ms in grouped.items()
    ]
    return sorted(lanes, key=lambda lane: -lane.total_units)


def plan_network(
    state: dict[str, Any],
    transport: TransportCostProvider,
    shortfall: ShortfallCostProvider,
    provenance: Provenance,
) -> TransferPlan:
    results = [
        r for item in state["skus"]
        if (r := solve_sku(item["sku"], item["branches"], transport, shortfall))
    ]
    return TransferPlan(
        sku_results=results,
        lanes=aggregate_lanes(results, provenance),
        provenance=provenance,
    )


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------


def eur(cents: float) -> str:
    return f"{cents / 100:,.2f}"


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    osrm_url = next(
        (a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--osrm=")), None
    )
    state = json.loads(Path(args[0] if args else "state_v2.json").read_text())
    branch_path = Path(args[1] if len(args) > 1 else "branches.json")
    branch_cfg = json.loads(branch_path.read_text())

    coords = {b["code"]: (b["lat"], b["lon"]) for b in branch_cfg["branches"]}
    cents_per_km = float(state["transport_cents_per_unit_km"])
    provenance = Provenance()

    # The tiering. Swapping the distance source changes ONE line; nothing
    # downstream of the cost layer is aware it happened.
    primary = (
        OsrmDistance(coords, base_url=osrm_url) if osrm_url
        else StaticTableDistance(branch_cfg["road_km_approx"])
    )
    transport = ChainedTransportCost(
        [
            DistanceBasedTransportCost(primary, cents_per_km),
            DistanceBasedTransportCost(HaversineDistance(coords), cents_per_km),
        ],
        provenance,
    )
    shortfall = MarginShortfallCost(
        {item["sku"]: int(item["margin_cents"]) for item in state["skus"]}
    )
    provenance.shortfall = shortfall.name

    plan = plan_network(state, transport, shortfall, provenance)

    print("OPERATIONAL PLAN — executable transport lanes\n")
    for lane in plan.lanes:
        status = "VALID" if lane.all_certified else "NOT PROVEN"
        print(f"{lane.origin} -> {lane.destination}")
        for m in lane.movements[:6]:
            print(f"    {m.sku:<12} {m.qty:>6} units")
        if lane.sku_count > 6:
            print(f"    ... {lane.sku_count - 6} more SKUs")
        print(f"    {'':<12} {'':>6}")
        print(f"    SKUs           {lane.sku_count:>6}")
        print(f"    Total units    {lane.total_units:>6}")
        print(f"    Transport      EUR {eur(lane.transport_cents)}")
        print(f"    Cost source    {lane.cost_source}")
        print(f"    Certificate    {status}\n")

    transport_total = sum(lane.transport_cents for lane in plan.lanes)
    shortfall_total = sum(r.shortfall_cents for r in plan.sku_results)
    units = sum(lane.total_units for lane in plan.lanes)
    unmet = sum(sum(r.unmet.values()) for r in plan.sku_results)

    print("-" * 62)
    print(f"{len(plan.lanes)} lanes | {units} units | {unmet} units left short")
    print(f"transport EUR {eur(transport_total)} + shortfall EUR {eur(shortfall_total)}"
          f" = objective EUR {eur(transport_total + shortfall_total)}")
    print(f"certificates: {plan.certified}/{plan.decided} SKU solutions proved optimal")
    print(f"\ncost provenance: {provenance.summary()}"
          f" | shortfall: {provenance.shortfall}")
    print("\nOptimal inventory rebalancing under the supplied costs and constraints,")
    print("expressed as executable lanes. NOT a solution to truck loading, routing,")
    print("or shipment consolidation — see FUTURE WORK in SPEC.md.")


if __name__ == "__main__":
    main()
