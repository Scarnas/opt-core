"""Proof-level tests: optimality, not merely feasibility.

Three independent lines of evidence, deliberately not sharing a code path
with the solver:

1. Certificate  — every solve is checked against the negative-cycle
   optimality criterion by a Bellman-Ford pass that never touches ortools.
2. Brute force  — on instances small enough to enumerate exhaustively, the
   solver's cost is compared to the true minimum over ALL feasible integer
   flows. This is ground truth, not corroboration.
3. Metamorphic  — relations that must hold between the answers to related
   instances, whatever the instances are. These catch whole classes of bug
   that a fixed expected-output test cannot.
"""

from __future__ import annotations

import random
from itertools import product

import pytest

from opt_core.canonical.certificate import CertificationError, certify
from opt_core.canonical.min_cost_flow import (
    ArcFlow,
    FlowArc,
    FlowNode,
    MinCostFlowInstance,
    MinCostFlowSolution,
    solve,
    validate,
)

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def transportation(
    supplies: list[int], demands: list[int], costs: list[list[int]]
) -> MinCostFlowInstance:
    """A fully-connected bipartite transportation instance."""
    nodes = [FlowNode(id=f"s{i}", supply=s) for i, s in enumerate(supplies)]
    nodes += [FlowNode(id=f"t{j}", supply=-d) for j, d in enumerate(demands)]
    arcs = [
        FlowArc(tail=f"s{i}", head=f"t{j}", unit_cost=costs[i][j])
        for i in range(len(supplies))
        for j in range(len(demands))
    ]
    return MinCostFlowInstance(nodes=nodes, arcs=arcs)


def enumerate_transportation_plans(
    supplies: list[int], demands: list[int]
) -> list[list[list[int]]]:
    """Every non-negative integer matrix with the given row and column sums.

    Exhaustive ground truth for balanced transportation instances. Only
    tractable for tiny totals, which is exactly the point: brute force is
    the oracle, the solver is the thing under test.
    """
    num_sources, num_sinks = len(supplies), len(demands)
    plans: list[list[list[int]]] = []
    matrix = [[0] * num_sinks for _ in range(num_sources)]

    def fill_row(row: int, remaining_cols: list[int]) -> None:
        if row == num_sources:
            if all(c == 0 for c in remaining_cols):
                plans.append([r[:] for r in matrix])
            return

        def fill_cell(col: int, left_in_row: int, cols: list[int]) -> None:
            if col == num_sinks:
                if left_in_row == 0:
                    fill_row(row + 1, cols)
                return
            for amount in range(min(left_in_row, cols[col]) + 1):
                matrix[row][col] = amount
                next_cols = cols[:]
                next_cols[col] -= amount
                fill_cell(col + 1, left_in_row - amount, next_cols)
            matrix[row][col] = 0

        fill_cell(0, supplies[row], remaining_cols)

    fill_row(0, demands[:])
    return plans


def brute_force_minimum(
    supplies: list[int], demands: list[int], costs: list[list[int]]
) -> int:
    plans = enumerate_transportation_plans(supplies, demands)
    assert plans, "instance has no feasible plan"
    return min(
        sum(
            plan[i][j] * costs[i][j]
            for i in range(len(supplies))
            for j in range(len(demands))
        )
        for plan in plans
    )


# --------------------------------------------------------------------------
# 1. the certificate itself
# --------------------------------------------------------------------------


def test_certificate_confirms_a_known_optimum() -> None:
    instance = transportation([3, 2], [2, 3], [[1, 5], [4, 2]])
    solution = solve(instance)
    certificate = certify(instance, solution)

    assert certificate.optimal
    assert certificate.improving_cycle is None
    assert certificate.residual_arcs_checked > 0
    # The witness must cover every real node, so a third party can recheck
    # the reduced-cost inequality without re-deriving anything.
    assert set(certificate.potentials) == {n.id for n in instance.nodes}


def test_certificate_witness_survives_independent_recheck() -> None:
    """Re-verify the certificate the way an auditor would: by hand, in O(E)."""
    instance = transportation([4, 4], [3, 5], [[2, 9], [7, 3]])
    solution = solve(instance)
    certificate = certify(instance, solution)
    assert certificate.optimal

    pi = certificate.potentials
    flow_of = {(f.tail, f.head): f.flow for f in solution.arc_flows}
    for arc in instance.arcs:
        flow = flow_of[(arc.tail, arc.head)]
        reduced = arc.unit_cost + pi[arc.tail] - pi[arc.head]
        # Complementary slackness: an arc carrying flow strictly between its
        # bounds must have zero reduced cost; an unused arc must not be cheap.
        if flow > 0 and (arc.capacity is None or flow < arc.capacity):
            assert reduced == 0, f"{arc.tail}->{arc.head} carries flow at {reduced=}"
        if flow == 0:
            assert reduced >= 0, f"unused arc {arc.tail}->{arc.head} has {reduced=}"


def test_certificate_rejects_a_feasible_but_suboptimal_flow() -> None:
    """The test that proves the certificate has teeth.

    A hand-built flow that is perfectly legal — conservation holds, no
    capacity is exceeded, all demand met — but takes the expensive crossing
    instead of the cheap diagonal. validate() accepts it; certify() must not.
    """
    instance = transportation([1, 1], [1, 1], [[1, 10], [10, 1]])

    expensive = MinCostFlowSolution(
        status="optimal",
        arc_flows=[
            ArcFlow(tail="s0", head="t0", flow=0),
            ArcFlow(tail="s0", head="t1", flow=1),
            ArcFlow(tail="s1", head="t0", flow=1),
            ArcFlow(tail="s1", head="t1", flow=0),
        ],
        total_cost=20,
        unmet_demand={},
    )

    # Feasibility is not the issue: the existing checker is happy.
    validate(instance, expensive)

    certificate = certify(instance, expensive)
    assert not certificate.optimal
    cycle = certificate.improving_cycle
    assert cycle is not None
    assert cycle.total_cost < 0
    assert cycle.savings_per_unit == -cycle.total_cost
    # The true optimum costs 2 against this flow's 20.
    assert solve(instance).total_cost == 2


def test_certify_raises_on_an_infeasible_flow() -> None:
    """Optimality is not a well-posed question about an illegal flow."""
    instance = transportation([1, 1], [1, 1], [[1, 10], [10, 1]])
    broken = MinCostFlowSolution(
        status="optimal",
        arc_flows=[
            ArcFlow(tail="s0", head="t0", flow=1),
            ArcFlow(tail="s0", head="t1", flow=1),
            ArcFlow(tail="s1", head="t0", flow=0),
            ArcFlow(tail="s1", head="t1", flow=0),
        ],
        total_cost=11,
        unmet_demand={},
    )
    with pytest.raises(CertificationError):
        certify(instance, broken)


def test_certificate_handles_excess_supply() -> None:
    """Surplus sources hold back; the dummy balancing node must be restored."""
    instance = transportation([10, 10], [3, 4], [[1, 8], [6, 2]])
    solution = solve(instance)
    assert solution.status == "optimal"
    certificate = certify(instance, solution)
    assert certificate.optimal


# --------------------------------------------------------------------------
# 2. brute force: exhaustive ground truth on small instances
# --------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(300))
def test_matches_exhaustive_minimum_on_small_instances(seed: int) -> None:
    rng = random.Random(seed)
    num_sources = rng.randint(2, 3)
    num_sinks = rng.randint(2, 3)

    total = rng.randint(2, 6)
    supplies = _random_composition(rng, total, num_sources)
    demands = _random_composition(rng, total, num_sinks)
    costs = [
        [rng.randint(0, 12) for _ in range(num_sinks)] for _ in range(num_sources)
    ]

    instance = transportation(supplies, demands, costs)
    solution = solve(instance)

    assert solution.status == "optimal"
    assert solution.total_cost == brute_force_minimum(supplies, demands, costs)
    validate(instance, solution)
    assert certify(instance, solution).optimal


def _random_composition(rng: random.Random, total: int, parts: int) -> list[int]:
    """Split `total` into `parts` non-negative integers summing to it."""
    cuts = sorted(rng.randint(0, total) for _ in range(parts - 1))
    bounds = [0, *cuts, total]
    return [bounds[i + 1] - bounds[i] for i in range(parts)]


def test_exhaustive_enumerator_is_itself_correct() -> None:
    """The oracle needs checking too, or it proves nothing."""
    plans = enumerate_transportation_plans([2, 1], [1, 2])
    for plan in plans:
        assert [sum(row) for row in plan] == [2, 1]
        assert [sum(col) for col in zip(*plan, strict=True)] == [1, 2]
    # Every distinct plan appears exactly once.
    assert len({tuple(tuple(r) for r in p) for p in plans}) == len(plans)
    # Enumerated by hand: s0 sends (1,1) or (0,2); s1 takes the remainder.
    assert len(plans) == 2


# --------------------------------------------------------------------------
# 3. metamorphic properties
# --------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(60))
def test_scaling_all_costs_scales_the_optimum_and_fixes_the_argmin(
    seed: int,
) -> None:
    """Cost is measured in an arbitrary unit; changing it must not change the plan."""
    rng = random.Random(seed)
    supplies, demands, costs = _random_instance(rng)
    factor = rng.randint(2, 7)

    base = solve(transportation(supplies, demands, costs))
    scaled_costs = [[c * factor for c in row] for row in costs]
    scaled = solve(transportation(supplies, demands, scaled_costs))

    assert scaled.total_cost == base.total_cost * factor
    # The plan itself must be optimal for the scaled instance too.
    assert certify(transportation(supplies, demands, scaled_costs), base).optimal


@pytest.mark.parametrize("seed", range(60))
def test_relaxing_a_capacity_never_increases_the_optimum(seed: int) -> None:
    """More room to manoeuvre cannot make the best plan worse."""
    rng = random.Random(seed)
    supplies, demands, costs = _random_instance(rng)

    tight = transportation(supplies, demands, costs)
    capped_arcs = [
        FlowArc(
            tail=a.tail, head=a.head, unit_cost=a.unit_cost, capacity=rng.randint(1, 4)
        )
        for a in tight.arcs
    ]
    capped = MinCostFlowInstance(nodes=tight.nodes, arcs=capped_arcs)
    relaxed = MinCostFlowInstance(
        nodes=tight.nodes,
        arcs=[
            FlowArc(
                tail=a.tail,
                head=a.head,
                unit_cost=a.unit_cost,
                capacity=(a.capacity or 0) + 3,
            )
            for a in capped_arcs
        ],
    )

    capped_solution = solve(capped)
    relaxed_solution = solve(relaxed)
    if capped_solution.status == "optimal" and relaxed_solution.status == "optimal":
        assert relaxed_solution.total_cost <= capped_solution.total_cost


@pytest.mark.parametrize("seed", range(60))
def test_adding_a_strictly_worse_parallel_arc_changes_nothing(seed: int) -> None:
    """A dominated option must never be taken, and must never shift the optimum."""
    rng = random.Random(seed)
    supplies, demands, costs = _random_instance(rng)
    instance = transportation(supplies, demands, costs)

    dominated = [
        FlowArc(tail=a.tail, head=a.head, unit_cost=a.unit_cost + 50, capacity=None)
        for a in instance.arcs
    ]
    widened = MinCostFlowInstance(
        nodes=instance.nodes, arcs=[*instance.arcs, *dominated]
    )

    assert solve(widened).total_cost == solve(instance).total_cost


@pytest.mark.parametrize("seed", range(60))
def test_shipped_never_exceeds_supply_and_meets_demand(seed: int) -> None:
    rng = random.Random(seed)
    supplies, demands, costs = _random_instance(rng)
    instance = transportation(supplies, demands, costs)
    solution = solve(instance)
    if solution.status != "optimal":
        return

    out: dict[str, int] = {}
    inn: dict[str, int] = {}
    for flow_arc in solution.arc_flows:
        out[flow_arc.tail] = out.get(flow_arc.tail, 0) + flow_arc.flow
        inn[flow_arc.head] = inn.get(flow_arc.head, 0) + flow_arc.flow

    for i, supply in enumerate(supplies):
        assert out.get(f"s{i}", 0) <= supply
    for j, demand in enumerate(demands):
        assert inn.get(f"t{j}", 0) == demand


def _random_instance(
    rng: random.Random,
) -> tuple[list[int], list[int], list[list[int]]]:
    num_sources = rng.randint(2, 4)
    num_sinks = rng.randint(2, 4)
    demands = [rng.randint(1, 6) for _ in range(num_sinks)]
    total_demand = sum(demands)
    supplies = _random_composition(rng, total_demand, num_sources)
    costs = [
        [rng.randint(0, 15) for _ in range(num_sinks)] for _ in range(num_sources)
    ]
    return supplies, demands, costs


def test_every_cost_matrix_of_a_tiny_grid_is_solved_exactly() -> None:
    """No randomness at all: sweep the entire 2x2 cost space over {0,1,2}."""
    supplies, demands = [1, 1], [1, 1]
    for flat in product(range(3), repeat=4):
        costs = [list(flat[:2]), list(flat[2:])]
        instance = transportation(supplies, demands, costs)
        solution = solve(instance)
        assert solution.total_cost == brute_force_minimum(supplies, demands, costs)
        assert certify(instance, solution).optimal
