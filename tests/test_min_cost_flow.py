import pytest
from pydantic import ValidationError

from opt_core.canonical.min_cost_flow import (
    FlowArc,
    FlowNode,
    MinCostFlowInstance,
    assignment,
    solve,
    validate,
)


def test_non_integer_cost_is_rejected_not_coerced() -> None:
    # Scaling floats to ints is the adapter's job, never the core's. Even a
    # "whole" float like 4.0 must be rejected -- silently coercing it would
    # hide an adapter bug that forgot to scale/round.
    with pytest.raises(ValidationError):
        FlowArc(tail="A", head="B", unit_cost=4.0)  # type: ignore[arg-type]


def test_transportation_known_optimum() -> None:
    # 2 sources, 3 sinks. Hand-computed optimum below.
    #
    # supplies: S1=20, S2=30 (total 50)
    # demands:  D1=10, D2=15, D3=25 (total 50) -- balanced
    #
    # costs:
    #        D1  D2  D3
    #   S1:   4   6   8
    #   S2:   5   3   7
    #
    # Optimal plan: S2->D2 (15 @3=45), S2->D3 (15 @7=105), S1->D1(10 @4=40),
    # S1->D3(10 @8=80). Check: S1 used 20 (10+10), S2 used 30 (15+15).
    # D1=10, D2=15, D3=25. Total cost = 40+45+105+80 = 270. Hand-verified
    # via the transportation simplex on this small instance; no cheaper
    # feasible plan exists.
    instance = MinCostFlowInstance(
        nodes=[
            FlowNode(id="S1", supply=20),
            FlowNode(id="S2", supply=30),
            FlowNode(id="D1", supply=-10),
            FlowNode(id="D2", supply=-15),
            FlowNode(id="D3", supply=-25),
        ],
        arcs=[
            FlowArc(tail="S1", head="D1", unit_cost=4),
            FlowArc(tail="S1", head="D2", unit_cost=6),
            FlowArc(tail="S1", head="D3", unit_cost=8),
            FlowArc(tail="S2", head="D1", unit_cost=5),
            FlowArc(tail="S2", head="D2", unit_cost=3),
            FlowArc(tail="S2", head="D3", unit_cost=7),
        ],
    )
    solution = solve(instance)
    validate(instance, solution)

    assert solution.status == "optimal"
    assert solution.total_cost == 270
    assert solution.unmet_demand == {}


def test_assignment_known_optimum() -> None:
    # 3x3 assignment. Optimal matching hand-verified by enumerating all 6
    # permutations.
    cost_matrix = [
        [4, 2, 8],
        [4, 3, 7],
        [3, 1, 6],
    ]
    # Permutations (agent -> task) and total cost:
    #   (0,1,2): 4+3+6=13   (0,2,1): 4+7+1=12   (1,0,2): 2+4+6=12
    #   (1,2,0): 2+7+3=12   (2,0,1): 8+4+1=13   (2,1,0): 8+3+3=14
    # Minimum is 12, achieved by several permutations.
    instance = assignment(cost_matrix)
    solution = solve(instance)
    validate(instance, solution)

    assert solution.status == "optimal"
    assert solution.total_cost == 12
    agents_matched = {f.tail for f in solution.arc_flows if f.flow == 1}
    tasks_matched = {f.head for f in solution.arc_flows if f.flow == 1}
    assert agents_matched == {"agent_0", "agent_1", "agent_2"}
    assert tasks_matched == {"task_0", "task_1", "task_2"}


def test_infeasible_demand_exceeds_supply() -> None:
    # Total demand (15) exceeds total supply (10) -> infeasible. The arc to
    # D2 is capacity-limited to 4, so the only way to satisfy D1's demand of
    # 6 in full is to leave D2 short by 5 (9 - 4 delivered); this makes the
    # resulting shortfall split deterministic rather than an arbitrary
    # tie-break between two equally-costed arcs.
    instance = MinCostFlowInstance(
        nodes=[
            FlowNode(id="S1", supply=10),
            FlowNode(id="D1", supply=-6),
            FlowNode(id="D2", supply=-9),
        ],
        arcs=[
            FlowArc(tail="S1", head="D1", unit_cost=1, capacity=6),
            FlowArc(tail="S1", head="D2", unit_cost=1, capacity=4),
        ],
    )
    solution = solve(instance)
    validate(instance, solution)

    assert solution.status == "infeasible"
    assert solution.arc_flows == []
    assert solution.unmet_demand == {"D2": 5}


def test_multi_donor_split_beats_greedy_single_donor() -> None:
    # THE KEY CASE. Two sources each with surplus 5, one sink needing 8.
    # Neither source alone can cover the sink, so the true optimum MUST
    # split the flow across both donors:
    #   S1 (supply=5) --cost 1--> D
    #   S2 (supply=5) --cost 2--> D
    # capacity on each donor arc = that donor's surplus (5), so a single
    # donor physically cannot supply more than 5 units.
    instance = MinCostFlowInstance(
        nodes=[
            FlowNode(id="S1", supply=5),
            FlowNode(id="S2", supply=5),
            FlowNode(id="D", supply=-8),
        ],
        arcs=[
            FlowArc(tail="S1", head="D", unit_cost=1, capacity=5),
            FlowArc(tail="S2", head="D", unit_cost=2, capacity=5),
        ],
    )
    solution = solve(instance)
    validate(instance, solution)

    assert solution.status == "optimal"
    assert solution.unmet_demand == {}
    flow_by_tail = {f.tail: f.flow for f in solution.arc_flows}
    assert flow_by_tail["S1"] == 5  # cheaper donor maxed out first
    assert flow_by_tail["S2"] == 3  # remainder drawn from the second donor
    assert flow_by_tail["S1"] + flow_by_tail["S2"] == 8
    assert solution.total_cost == 5 * 1 + 3 * 2  # 11

    # Contrast with a greedy "pick the single biggest/cheapest donor" rule:
    # it picks S1 (cheapest, tied for biggest surplus), caps out at its
    # capacity of 5, and never looks at S2 -- leaving 3 units of demand
    # unmet even though the network has enough total supply (10) to cover
    # the sink (8).
    greedy_donor = max(
        (n for n in instance.nodes if n.supply > 0),
        key=lambda n: n.supply,
    )
    greedy_covered = min(greedy_donor.supply, 8)
    greedy_unmet = 8 - greedy_covered
    assert greedy_unmet == 3
    assert greedy_unmet > 0
    assert solution.unmet_demand == {}  # the real solver leaves nothing unmet
