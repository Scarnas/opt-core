"""Solver-independent optimality certificates for min-cost flow.

`min_cost_flow.validate` answers "is this flow legal?" — conservation,
capacity, demand accounted for. That is feasibility, not optimality: a
valid-but-expensive flow passes it. This module answers the harder
question, "is this flow the cheapest one?", and answers it with a witness
that can be rechecked by anyone without running or trusting the solver.

The mathematics
---------------
For a feasible flow x on a network with integer arc costs, define the
residual network: arc (i,j) with flow f and capacity u contributes a
forward residual arc (i,j) of cost +c when f < u (more can be pushed), and
a backward residual arc (j,i) of cost -c when f > 0 (flow can be undone).

Theorem (negative cycle optimality criterion). A feasible flow is of
minimum cost if and only if its residual network contains no directed
cycle of negative total cost.

Equivalently (complementary slackness / LP duality): x is optimal iff there
exist node potentials pi with reduced cost

    c_pi(i,j) = c(i,j) + pi(i) - pi(j) >= 0

for every residual arc (i,j). The two forms are the same statement; the
potentials are what a single-source Bellman-Ford computes when it does not
find a negative cycle.

So this module runs Bellman-Ford over the residual network with every
distance initialised to zero (equivalent to a virtual super-source feeding
every node at zero cost, which makes the search global rather than
reachability-limited from one root).

  - No negative cycle  -> the flow is optimal, and the resulting distance
    vector IS the certificate: a third party can verify optimality in O(E)
    by checking the reduced-cost inequality above, with no solver involved.
  - A negative cycle    -> the flow is NOT optimal, and the cycle is a
    machine-checkable disproof: pushing flow around it strictly lowers the
    cost, and the amount saved per unit is reported.

This is deliberately not a re-run of the solver. It shares no code path
with ortools, so agreement between the two is genuine independent
corroboration rather than a tautology.

Domain vocabulary: none, by the same invariant the rest of the core obeys.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .min_cost_flow import (
    _DUMMY_NODE_ID,
    UNCAPACITATED_CEILING,
    FlowArc,
    MinCostFlowInstance,
    MinCostFlowSolution,
)


class ImprovingCycle(BaseModel):
    """A negative-cost residual cycle: a disproof of optimality."""

    model_config = ConfigDict(frozen=True)

    nodes: list[str]
    """The cycle as a node sequence; the last node links back to the first."""

    total_cost: int
    """Sum of residual arc costs around the cycle. Strictly negative."""

    savings_per_unit: int
    """How much one unit of flow pushed around the cycle saves (= -total_cost)."""


class Certificate(BaseModel):
    """The verdict on a solution, plus the witness that establishes it."""

    model_config = ConfigDict(frozen=True)

    optimal: bool
    potentials: dict[str, int] = {}
    """Node potentials pi satisfying c(i,j) + pi(i) - pi(j) >= 0 on every
    residual arc. Present only when optimal is True. This is the witness:
    re-checking it is a linear scan, independent of any solver."""

    improving_cycle: ImprovingCycle | None = None
    """Present only when optimal is False: the counterexample."""

    residual_arcs_checked: int = 0
    reason: str = ""
    """Set when no verdict was possible (e.g. the solution was infeasible)."""


class CertificationError(AssertionError):
    """The solution is not even feasible, so optimality is not yet a question."""


def _rebuild_balanced(
    instance: MinCostFlowInstance, solution: MinCostFlowSolution
) -> tuple[list[str], list[FlowArc], list[int]]:
    """Reconstruct the balanced network and the full flow vector.

    `solve` strips the dummy balancing node from the solution it returns, so
    an optimal solution to an excess-supply instance looks like sources that
    simply held back. To certify, the dummy has to be put back: its arc
    flows are exactly each source's undispatched supply, which is fully
    determined by the real arc flows, so nothing is guessed here.

    Returns (node_ids, arcs, flows) with flows[k] the flow on arcs[k].
    """
    if len(solution.arc_flows) != len(instance.arcs):
        raise CertificationError(
            f"solution has {len(solution.arc_flows)} arc flows but instance has "
            f"{len(instance.arcs)} arcs; they must correspond positionally"
        )
    for arc, flow_arc in zip(instance.arcs, solution.arc_flows, strict=True):
        if (arc.tail, arc.head) != (flow_arc.tail, flow_arc.head):
            raise CertificationError(
                f"arc/flow mismatch: instance arc {arc.tail}->{arc.head} vs "
                f"solution flow {flow_arc.tail}->{flow_arc.head}"
            )

    node_ids = [n.id for n in instance.nodes]
    arcs = list(instance.arcs)
    flows = [fa.flow for fa in solution.arc_flows]

    total_supply = sum(n.supply for n in instance.nodes if n.supply > 0)
    total_demand = -sum(n.supply for n in instance.nodes if n.supply < 0)
    imbalance = total_supply - total_demand

    if imbalance > 0:
        outflow: dict[str, int] = {n.id: 0 for n in instance.nodes}
        inflow: dict[str, int] = {n.id: 0 for n in instance.nodes}
        for arc, flow in zip(arcs, flows, strict=True):
            outflow[arc.tail] += flow
            inflow[arc.head] += flow
        node_ids.append(_DUMMY_NODE_ID)
        for node in instance.nodes:
            if node.supply > 0:
                held_back = node.supply + inflow[node.id] - outflow[node.id]
                if held_back < 0:
                    raise CertificationError(
                        f"node {node.id} dispatches more than its supply"
                    )
                arcs.append(
                    FlowArc(
                        tail=node.id, head=_DUMMY_NODE_ID, unit_cost=0, capacity=None
                    )
                )
                flows.append(held_back)

    return node_ids, arcs, flows


def _assert_feasible(
    node_ids: list[str],
    arcs: list[FlowArc],
    flows: list[int],
    supplies: dict[str, int],
) -> None:
    """Independent feasibility check on the balanced network.

    Optimality is only meaningful for a feasible flow, so this is checked
    first and from scratch rather than by calling validate() — a certificate
    that leaned on the same code it is meant to corroborate would be worth
    less. Unlike validate(), this handles parallel arcs, since arcs are
    indexed by position rather than by (tail, head).
    """
    for arc, flow in zip(arcs, flows, strict=True):
        if flow < 0:
            raise CertificationError(f"negative flow on {arc.tail}->{arc.head}: {flow}")
        cap = UNCAPACITATED_CEILING if arc.capacity is None else arc.capacity
        if flow > cap:
            raise CertificationError(
                f"arc {arc.tail}->{arc.head} flow {flow} exceeds capacity {cap}"
            )

    net: dict[str, int] = {nid: 0 for nid in node_ids}
    for arc, flow in zip(arcs, flows, strict=True):
        net[arc.tail] -= flow
        net[arc.head] += flow

    for nid in node_ids:
        # After balancing, every node must move exactly its supply/demand.
        if net[nid] != -supplies[nid]:
            raise CertificationError(
                f"node {nid}: conservation violated (net inflow {net[nid]}, "
                f"expected {-supplies[nid]})"
            )


def _residual_arcs(
    arcs: list[FlowArc], flows: list[int]
) -> list[tuple[str, str, int]]:
    """Residual network as (tail, head, cost) triples."""
    residual: list[tuple[str, str, int]] = []
    for arc, flow in zip(arcs, flows, strict=True):
        cap = UNCAPACITATED_CEILING if arc.capacity is None else arc.capacity
        if flow < cap:
            residual.append((arc.tail, arc.head, arc.unit_cost))
        if flow > 0:
            residual.append((arc.head, arc.tail, -arc.unit_cost))
    return residual


def certify(
    instance: MinCostFlowInstance, solution: MinCostFlowSolution
) -> Certificate:
    """Prove or disprove that `solution` is a minimum-cost flow for `instance`.

    Raises CertificationError if the solution is not feasible (optimality is
    not yet a well-posed question in that case). Otherwise returns a
    Certificate: either optimal with the node potentials that witness it, or
    non-optimal with the negative-cost cycle that refutes it.
    """
    if solution.status != "optimal":
        return Certificate(
            optimal=False,
            reason=(
                f"solution status is {solution.status!r}; optimality is only "
                "defined for a feasible flow"
            ),
        )

    node_ids, arcs, flows = _rebuild_balanced(instance, solution)

    supplies = {n.id: n.supply for n in instance.nodes}
    if _DUMMY_NODE_ID in node_ids:
        total_supply = sum(s for s in supplies.values() if s > 0)
        total_demand = -sum(s for s in supplies.values() if s < 0)
        supplies[_DUMMY_NODE_ID] = -(total_supply - total_demand)

    _assert_feasible(node_ids, arcs, flows, supplies)

    residual = _residual_arcs(arcs, flows)

    # Bellman-Ford from a virtual super-source: every distance starts at 0,
    # which is exactly the effect of a zero-cost arc into every node. This
    # makes the negative-cycle search global rather than limited to what is
    # reachable from an arbitrary root.
    dist: dict[str, int] = {nid: 0 for nid in node_ids}
    pred: dict[str, str | None] = {nid: None for nid in node_ids}

    updated_node: str | None = None
    for _round in range(len(node_ids)):
        updated_node = None
        for tail, head, cost in residual:
            if dist[tail] + cost < dist[head]:
                dist[head] = dist[tail] + cost
                pred[head] = tail
                updated_node = head
        if updated_node is None:
            break
    else:
        # Still relaxing after |V| rounds: a negative cycle exists.
        if updated_node is not None:
            return Certificate(
                optimal=False,
                improving_cycle=_extract_cycle(updated_node, pred, residual),
                residual_arcs_checked=len(residual),
            )

    # No negative cycle. dist is a valid potential vector; verify the
    # reduced-cost inequality explicitly rather than trusting the loop above.
    for tail, head, cost in residual:
        if cost + dist[tail] - dist[head] < 0:
            raise CertificationError(
                f"internal: residual arc {tail}->{head} has negative reduced cost "
                "after Bellman-Ford converged"
            )

    return Certificate(
        optimal=True,
        potentials={nid: dist[nid] for nid in node_ids if nid != _DUMMY_NODE_ID},
        residual_arcs_checked=len(residual),
    )


def _extract_cycle(
    start: str,
    pred: dict[str, str | None],
    residual: list[tuple[str, str, int]],
) -> ImprovingCycle:
    """Walk the predecessor chain back into the negative cycle and read it off."""
    node: str = start
    for _ in range(len(pred)):
        parent = pred[node]
        if parent is None:
            break
        node = parent

    cycle = [node]
    walker = pred[node]
    while walker is not None and walker != node:
        cycle.append(walker)
        walker = pred[walker]
    cycle.reverse()

    cheapest: dict[tuple[str, str], int] = {}
    for tail, head, cost in residual:
        key = (tail, head)
        if key not in cheapest or cost < cheapest[key]:
            cheapest[key] = cost

    total = 0
    for index, head in enumerate(cycle):
        tail = cycle[index - 1]
        total += cheapest.get((tail, head), 0)

    return ImprovingCycle(
        nodes=cycle, total_cost=total, savings_per_unit=-total
    )
