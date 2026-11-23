"""Canonical min-cost flow solver.

This module speaks ONLY the language of graphs: nodes, arcs, supply, demand,
cost. It has zero domain vocabulary — nothing naming what flows, where it
flows between, or why; that belongs to whatever adapter builds an instance.
See the project README for the three-layer architecture this invariant
supports.

Min-cost flow subsumes both the transportation problem (many sources, many
sinks, no per-unit assignment restriction) and the assignment problem (a
bipartite 1:1 matching), so both are expressed here as instances of the same
model, solved by a single solver (`solve`). `assignment` is a convenience
constructor only — it builds a `MinCostFlowInstance`, it does not solve
anything on its own.

Unit scaling (e.g. converting float costs/quantities into the integers this
solver requires) and the real-world meaning of "cost" are the ADAPTER's
responsibility, never this core's. This module assumes its inputs are
already integers in whatever unit the adapter chose.
"""

from __future__ import annotations

from typing import Literal

from ortools.graph.python.min_cost_flow import SimpleMinCostFlow
from pydantic import BaseModel, ConfigDict, StrictInt, model_validator

# Capacity ceiling used to stand in for "uncapacitated" arcs, since ortools'
# SimpleMinCostFlow requires every arc to carry a finite integer capacity.
# Chosen well above any plausible total supply so it never binds in practice;
# adapters that need larger flows than this should pass an explicit capacity
# rather than relying on "uncapacitated" arcs.
UNCAPACITATED_CEILING = 10**12


class FlowNode(BaseModel):
    """A node in the flow network.

    supply > 0: a source producing that many units.
    supply < 0: a sink demanding that many units (its magnitude).
    supply == 0: a pure transshipment node.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    # StrictInt rejects floats (even whole ones like 4.0), bools, and
    # numeric strings. Scaling real-world quantities into plain ints is the
    # ADAPTER's job — the core refuses to guess a rounding rule, so a
    # non-int here is a caller bug to raise on, not coerce quietly.
    supply: StrictInt


class FlowArc(BaseModel):
    """A directed arc the flow may traverse, tail -> head.

    capacity=None means uncapacitated (see UNCAPACITATED_CEILING).
    """

    model_config = ConfigDict(frozen=True)

    tail: str
    head: str
    unit_cost: StrictInt  # see FlowNode.supply for why this is strict
    capacity: StrictInt | None = None

    @model_validator(mode="after")
    def _capacity_non_negative(self) -> FlowArc:
        if self.capacity is not None and self.capacity < 0:
            raise ValueError(f"arc {self.tail}->{self.head}: capacity must be >= 0")
        return self


class MinCostFlowInstance(BaseModel):
    """A complete min-cost flow problem: the graph plus supplies/demands."""

    model_config = ConfigDict(frozen=True)

    nodes: list[FlowNode]
    arcs: list[FlowArc]

    @model_validator(mode="after")
    def _arcs_reference_known_nodes(self) -> MinCostFlowInstance:
        node_ids = {n.id for n in self.nodes}
        if len(node_ids) != len(self.nodes):
            raise ValueError("duplicate node id in MinCostFlowInstance.nodes")
        for arc in self.arcs:
            if arc.tail not in node_ids:
                raise ValueError(f"arc references unknown tail node {arc.tail!r}")
            if arc.head not in node_ids:
                raise ValueError(f"arc references unknown head node {arc.head!r}")
        return self


class ArcFlow(BaseModel):
    """The flow assigned to one arc in a solution."""

    model_config = ConfigDict(frozen=True)

    tail: str
    head: str
    flow: int


class MinCostFlowSolution(BaseModel):
    """The result of solving a MinCostFlowInstance."""

    model_config = ConfigDict(frozen=True)

    status: Literal["optimal", "infeasible", "unbalanced"]
    arc_flows: list[ArcFlow]
    total_cost: int
    unmet_demand: dict[str, int]


# Node id used for the dummy node that absorbs a supply/demand imbalance.
# Not a domain concept — purely a modeling artifact of balancing the graph.
_DUMMY_NODE_ID = "__dummy_balance_node__"


def solve(instance: MinCostFlowInstance) -> MinCostFlowSolution:
    """Solve a min-cost flow instance with ortools' SimpleMinCostFlow.

    Imbalance handling: ortools' min-cost flow requires total supply to
    equal total demand. If they differ, a dummy node is added to absorb the
    excess at zero cost:
      - excess supply -> a dummy sink (demand = excess) so surplus source
        capacity has somewhere to go. The instance is still fully
        satisfiable, so status is "optimal" and unmet_demand is empty.
      - excess demand -> a dummy source (supply = excess) so ortools sees a
        balanced graph and can compute a cost-minimizing allocation of the
        scarce real supply. But real demand can never be fully met in this
        case, so the result is reported as status="infeasible" (with
        arc_flows empty) and unmet_demand set to whatever each real demand
        node received from the dummy source.
    The dummy node and any arcs touching it never appear in the returned
    solution's arc_flows.
    """
    total_supply = sum(n.supply for n in instance.nodes if n.supply > 0)
    total_demand = -sum(n.supply for n in instance.nodes if n.supply < 0)
    imbalance = total_supply - total_demand

    node_ids = [n.id for n in instance.nodes]
    supplies = {n.id: n.supply for n in instance.nodes}
    dummy_arcs: list[FlowArc] = []

    if imbalance > 0:
        # Excess supply: dummy sink absorbs it at zero cost from every
        # source, so no real solve constraint is affected.
        node_ids.append(_DUMMY_NODE_ID)
        supplies[_DUMMY_NODE_ID] = -imbalance
        dummy_arcs = [
            FlowArc(tail=n.id, head=_DUMMY_NODE_ID, unit_cost=0, capacity=None)
            for n in instance.nodes
            if n.supply > 0
        ]
    elif imbalance < 0:
        # Excess demand: dummy source feeds every sink at zero cost so the
        # graph balances; flow ortools routes from the dummy source into a
        # real sink is unmet demand at that sink.
        node_ids.append(_DUMMY_NODE_ID)
        supplies[_DUMMY_NODE_ID] = -imbalance
        dummy_arcs = [
            FlowArc(tail=_DUMMY_NODE_ID, head=n.id, unit_cost=0, capacity=None)
            for n in instance.nodes
            if n.supply < 0
        ]

    index_of = {node_id: i for i, node_id in enumerate(node_ids)}
    all_arcs = list(instance.arcs) + dummy_arcs

    smcf = SimpleMinCostFlow()
    arc_handles: list[tuple[int, FlowArc]] = []
    for arc in all_arcs:
        capacity = UNCAPACITATED_CEILING if arc.capacity is None else arc.capacity
        handle = smcf.add_arc_with_capacity_and_unit_cost(
            index_of[arc.tail], index_of[arc.head], capacity, arc.unit_cost
        )
        arc_handles.append((handle, arc))

    for node_id, supply in supplies.items():
        smcf.set_node_supply(index_of[node_id], supply)

    status = smcf.solve()

    if status == smcf.OPTIMAL:
        if imbalance < 0:
            # Real demand exceeds real supply: the balanced solve above is
            # only a device to compute which demand nodes go short under a
            # cost-minimizing allocation of the scarce real supply — the
            # instance itself cannot satisfy all demand, so this is
            # infeasible from the caller's point of view. Flow from the
            # dummy source into a real sink is exactly that sink's
            # shortfall.
            unmet_demand = {
                arc.head: flow
                for handle, arc in arc_handles
                if arc.tail == _DUMMY_NODE_ID and (flow := smcf.flow(handle)) > 0
            }
            return MinCostFlowSolution(
                status="infeasible",
                arc_flows=[],
                total_cost=0,
                unmet_demand=unmet_demand,
            )

        arc_flows = [
            ArcFlow(tail=arc.tail, head=arc.head, flow=smcf.flow(handle))
            for handle, arc in arc_handles
            if arc.tail != _DUMMY_NODE_ID and arc.head != _DUMMY_NODE_ID
        ]
        return MinCostFlowSolution(
            status="optimal",
            arc_flows=arc_flows,
            total_cost=smcf.optimal_cost(),
            unmet_demand={},
        )

    if status == smcf.INFEASIBLE:
        return MinCostFlowSolution(
            status="infeasible",
            arc_flows=[],
            total_cost=0,
            unmet_demand={n.id: -n.supply for n in instance.nodes if n.supply < 0},
        )

    # UNBALANCED (or any other non-optimal status ortools may return) —
    # should not occur since we balance the graph ourselves above, but
    # surface it rather than raising, per the "never throw for a merely
    # infeasible instance" contract.
    return MinCostFlowSolution(
        status="unbalanced",
        arc_flows=[],
        total_cost=0,
        unmet_demand={n.id: -n.supply for n in instance.nodes if n.supply < 0},
    )


def assignment(
    cost_matrix: list[list[int]],
    feasible_mask: list[list[bool]] | None = None,
) -> MinCostFlowInstance:
    """Build a min-cost-flow instance for the assignment problem.

    cost_matrix[i][j] is the cost of assigning agent i to task j.
    feasible_mask[i][j] (default: all True) marks which agent/task pairs may
    be matched; infeasible pairs get no arc.

    Agents become supply-1 nodes ("agent_i"), tasks become demand-1 nodes
    ("task_j"). This is a convenience constructor only: it returns an
    instance for `solve` to run — there is no separate assignment solver.
    """
    num_agents = len(cost_matrix)
    num_tasks = len(cost_matrix[0]) if num_agents else 0
    if any(len(row) != num_tasks for row in cost_matrix):
        raise ValueError("cost_matrix rows must all have the same length")
    if feasible_mask is not None:
        if len(feasible_mask) != num_agents or any(
            len(row) != num_tasks for row in feasible_mask
        ):
            raise ValueError("feasible_mask must have the same shape as cost_matrix")

    nodes = [FlowNode(id=f"agent_{i}", supply=1) for i in range(num_agents)]
    nodes += [FlowNode(id=f"task_{j}", supply=-1) for j in range(num_tasks)]

    arcs: list[FlowArc] = []
    for i in range(num_agents):
        for j in range(num_tasks):
            if feasible_mask is None or feasible_mask[i][j]:
                arcs.append(
                    FlowArc(
                        tail=f"agent_{i}",
                        head=f"task_{j}",
                        unit_cost=cost_matrix[i][j],
                        capacity=1,
                    )
                )

    return MinCostFlowInstance(nodes=nodes, arcs=arcs)


def validate(instance: MinCostFlowInstance, solution: MinCostFlowSolution) -> None:
    """Assert that a solution is internally consistent with its instance.

    Checks flow conservation at every node (accounting for unmet_demand as
    an explicit shortfall), that no arc exceeds its capacity, and that every
    node's demand is either met or reported in unmet_demand. Raises
    AssertionError on any violation. Intended for use in tests and as a
    callable sanity check, not as part of the solve() hot path.
    """
    if solution.status != "optimal":
        assert not solution.arc_flows, (
            f"status={solution.status!r} but arc_flows is non-empty"
        )
        return

    capacity_by_arc: dict[tuple[str, str], int | None] = {}
    for arc in instance.arcs:
        key = (arc.tail, arc.head)
        capacity_by_arc[key] = arc.capacity

    for flow_arc in solution.arc_flows:
        key = (flow_arc.tail, flow_arc.head)
        assert key in capacity_by_arc, f"solution has flow on unknown arc {key}"
        assert flow_arc.flow >= 0, f"negative flow on arc {key}: {flow_arc.flow}"
        cap = capacity_by_arc[key]
        if cap is not None:
            assert flow_arc.flow <= cap, (
                f"arc {key} flow {flow_arc.flow} exceeds capacity {cap}"
            )

    net_flow: dict[str, int] = {n.id: 0 for n in instance.nodes}
    for flow_arc in solution.arc_flows:
        net_flow[flow_arc.tail] -= flow_arc.flow
        net_flow[flow_arc.head] += flow_arc.flow

    for node in instance.nodes:
        shortfall = solution.unmet_demand.get(node.id, 0)
        assert shortfall >= 0, f"node {node.id}: negative unmet_demand {shortfall}"
        # net_flow[node] = inflow - outflow.
        if node.supply > 0:
            # Source: everything that leaves is outflow (no inflow expected).
            # A source need not dispatch its full supply when total supply
            # exceeds total demand, so this is a ceiling, not an equality.
            outflow = -net_flow[node.id]
            assert 0 <= outflow <= node.supply, (
                f"node {node.id}: outflow {outflow} not in [0, supply={node.supply}]"
            )
        elif node.supply == 0:
            # Pure transshipment: whatever comes in must go out.
            assert net_flow[node.id] == 0, (
                f"node {node.id}: transshipment imbalance {net_flow[node.id]}"
            )
        else:
            # Sink: inflow must equal demand actually met (demand minus the
            # reported shortfall), and shortfall can't exceed the demand.
            demand = -node.supply
            assert shortfall <= demand, (
                f"node {node.id}: unmet_demand {shortfall} exceeds demand {demand}"
            )
            expected = -node.supply - shortfall
            assert net_flow[node.id] == expected, (
                f"node {node.id}: flow conservation violated "
                f"(net_flow={net_flow[node.id]}, expected={expected})"
            )
