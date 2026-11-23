"""Cost providers, the linearity contract, and lane aggregation.

The contract test is the important one. A provider that returns a
quantity-dependent or fractional cost would turn the objective into something
min-cost flow does not solve, while `certify()` kept returning valid
certificates for the linearised problem — a wrong plan wearing a proof. The
boundary has to reject it rather than round it.
"""

from __future__ import annotations

from typing import Any

import pytest
from providers import (
    ChainedTransportCost,
    ConstantShortfallCost,
    CriticalityWeightedShortfallCost,
    DistanceBasedTransportCost,
    HaversineDistance,
    LinearityViolation,
    MarginShortfallCost,
    Provenance,
    RateCardTransportCost,
    StaticTableDistance,
    TransportCostProvider,
)
from solve_transfer import (
    TransferPlan,
    aggregate_lanes,
    plan_network,
    solve_sku,
)

TABLE: dict[str, dict[str, float]] = {
    "KAU": {"ALY": 70, "PNV": 109},
    "ALY": {"KAU": 70, "PNV": 175},
    "PNV": {"KAU": 109, "ALY": 175},
}
COORDS: dict[str, tuple[float, float]] = {
    "KAU": (54.8985, 23.9036),
    "ALY": (54.3963, 24.0458),
    "PNV": (55.7348, 24.3579),
}


# --------------------------------------------------------------------------
# the linearity contract
# --------------------------------------------------------------------------


class _FloatProvider(TransportCostProvider):
    name = "bad-float"

    def unit_cost(self, origin: str, destination: str, sku: str) -> int | None:
        return 12.5  # type: ignore[return-value]


class _NegativeProvider(TransportCostProvider):
    name = "bad-negative"

    def unit_cost(self, origin: str, destination: str, sku: str) -> int | None:
        return -5


def test_fractional_cost_is_rejected_not_rounded() -> None:
    chain = ChainedTransportCost([_FloatProvider()], Provenance())
    with pytest.raises(LinearityViolation):
        chain.unit_cost("KAU", "ALY", "SKU-1")


def test_negative_cost_is_rejected() -> None:
    chain = ChainedTransportCost([_NegativeProvider()], Provenance())
    with pytest.raises(LinearityViolation):
        chain.unit_cost("KAU", "ALY", "SKU-1")


def test_providers_take_no_quantity_argument() -> None:
    """Quantity is absent by design; this pins it so nobody helpfully adds it."""
    import inspect

    params = inspect.signature(TransportCostProvider.unit_cost).parameters
    assert "quantity" not in params
    assert set(params) == {"self", "origin", "destination", "sku"}

    shortfall_params = inspect.signature(
        ConstantShortfallCost.unit_shortfall_cost).parameters
    assert "quantity" not in shortfall_params


def test_criticality_weighting_stays_integral_and_linear() -> None:
    base = ConstantShortfallCost(1000)
    weighted = CriticalityWeightedShortfallCost(base, {"ALY": 2.5, "PNV": 0.5})
    assert weighted.unit_shortfall_cost("SKU-1", "ALY") == 2500
    assert weighted.unit_shortfall_cost("SKU-1", "PNV") == 500
    assert weighted.unit_shortfall_cost("SKU-1", "KAU") == 1000
    # Still one constant per unit -> the model stays linear.
    assert isinstance(weighted.unit_shortfall_cost("SKU-1", "ALY"), int)


# --------------------------------------------------------------------------
# distance and conversion
# --------------------------------------------------------------------------


def test_static_table_is_sparse_and_exact() -> None:
    d = StaticTableDistance(TABLE)
    assert d.distance_km("KAU", "ALY") == 70
    assert d.distance_km("KAU", "KLP") is None


def test_distance_is_converted_to_money_in_the_cost_layer() -> None:
    cost = DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2)
    assert cost.unit_cost("KAU", "ALY", "SKU-1") == 140
    # A per-SKU handling factor keeps this linear while letting a heavy item
    # cost more per km than a light one.
    heavy = DistanceBasedTransportCost(
        StaticTableDistance(TABLE), cents_per_km=2, sku_factor={"BRICK": 3.0})
    assert heavy.unit_cost("KAU", "ALY", "BRICK") == 420
    assert heavy.unit_cost("KAU", "ALY", "SEALANT") == 140


def test_haversine_is_plausible_but_not_road_distance() -> None:
    d = HaversineDistance(COORDS)
    km = d.distance_km("KAU", "ALY")
    assert km is not None and 55 < km < 95  # real road distance is 70


def test_matrix_agrees_with_point_queries() -> None:
    cost = DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2)
    branches = ["KAU", "ALY", "PNV"]
    matrix = cost.matrix(branches, "SKU-1")
    for a in branches:
        for b in branches:
            if a == b:
                continue
            assert matrix.get((a, b)) == cost.unit_cost(a, b, "SKU-1")


# --------------------------------------------------------------------------
# chaining and provenance
# --------------------------------------------------------------------------


def test_chain_prefers_the_rate_card_and_records_who_answered() -> None:
    prov = Provenance()
    chain = ChainedTransportCost(
        [
            RateCardTransportCost({("KAU", "ALY"): 55}),
            DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2),
        ],
        prov,
    )
    assert chain.unit_cost("KAU", "ALY", "SKU-1") == 55      # tier one
    assert chain.unit_cost("KAU", "PNV", "SKU-1") == 218     # fell through
    assert prov.lanes[("KAU", "ALY")] == "rate-card"
    assert prov.lanes[("KAU", "PNV")].startswith("distance-based")


def test_chain_returns_none_when_no_provider_covers_the_lane() -> None:
    prov = Provenance()
    chain = ChainedTransportCost([RateCardTransportCost({})], prov)
    assert chain.unit_cost("KAU", "KLP", "SKU-1") is None
    assert not prov.lanes


def test_a_silent_demotion_is_visible_in_provenance() -> None:
    """A quiet fall-back to a worse source must not be invisible."""
    prov = Provenance()
    chain = ChainedTransportCost(
        [
            RateCardTransportCost({("KAU", "ALY"): 55}),
            DistanceBasedTransportCost(HaversineDistance(COORDS), cents_per_km=2),
        ],
        prov,
    )
    for a, b in [("KAU", "ALY"), ("KAU", "PNV"), ("PNV", "ALY")]:
        chain.unit_cost(a, b, "SKU-1")
    summary = prov.summary()
    assert summary["rate-card"] == 1
    assert any("haversine" in name for name in summary)


# --------------------------------------------------------------------------
# solve + lane aggregation
# --------------------------------------------------------------------------


def _state() -> dict[str, object]:
    return {
        "skus": [
            {
                "sku": "SKU-1", "margin_cents": 5000,
                "branches": [
                    {"branch": "KAU", "surplus": 100, "need": 0},
                    {"branch": "PNV", "surplus": 40, "need": 0},
                    {"branch": "ALY", "surplus": 0, "need": 60},
                ],
            },
            {
                "sku": "SKU-2", "margin_cents": 5000,
                "branches": [
                    {"branch": "KAU", "surplus": 30, "need": 0},
                    {"branch": "PNV", "surplus": 0, "need": 0},
                    {"branch": "ALY", "surplus": 0, "need": 25},
                ],
            },
        ]
    }


def _plan() -> TransferPlan:
    prov = Provenance()
    transport = ChainedTransportCost(
        [DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2)], prov)
    shortfall = MarginShortfallCost({"SKU-1": 5000, "SKU-2": 5000})
    return plan_network(_state(), transport, shortfall, prov)


def test_solution_is_certified_and_uses_the_near_donor() -> None:
    plan = _plan()
    assert plan.fully_certified
    assert plan.decided == 2
    # KAU (70km) is nearer than PNV (175km) and has enough, so all 60 come
    # from KAU — the exact call the greedy gets wrong.
    lane = next(lane for lane in plan.lanes if lane.origin == "KAU")
    assert lane.destination == "ALY"
    assert lane.total_units == 85


def test_lane_aggregation_preserves_every_sku_decision() -> None:
    plan = _plan()
    from_lanes = {(m.sku, m.origin, m.destination, m.qty)
                  for lane in plan.lanes for m in lane.movements}
    from_skus = {(m.sku, m.origin, m.destination, m.qty)
                 for r in plan.sku_results for m in r.movements}
    assert from_lanes == from_skus, "aggregation must not lose or invent movements"


def test_lane_totals_equal_sku_totals() -> None:
    """The lane view is a presentation layer; it cannot change the arithmetic."""
    plan = _plan()
    assert (sum(lane.transport_cents for lane in plan.lanes)
            == sum(r.transport_cents for r in plan.sku_results))
    assert (sum(lane.total_units for lane in plan.lanes)
            == sum(m.qty for r in plan.sku_results for m in r.movements))


def test_lane_carries_the_certificate_of_its_underlying_solutions() -> None:
    plan = _plan()
    assert all(lane.all_certified for lane in plan.lanes)
    assert all(lane.cost_source.startswith("distance-based") for lane in plan.lanes)


def test_sku_with_no_shortage_produces_no_decision() -> None:
    branches: list[dict[str, Any]] = [
        {"branch": "KAU", "surplus": 50, "need": 0},
        {"branch": "ALY", "surplus": 10, "need": 0},
    ]
    prov = Provenance()
    transport = ChainedTransportCost(
        [DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2)], prov)
    assert solve_sku("SKU-9", branches, transport, ConstantShortfallCost(100)) is None
    assert not aggregate_lanes([], prov)


def test_shortfall_is_priced_when_the_network_is_short() -> None:
    branches: list[dict[str, Any]] = [
        {"branch": "KAU", "surplus": 10, "need": 0},
        {"branch": "ALY", "surplus": 0, "need": 50},
    ]
    prov = Provenance()
    transport = ChainedTransportCost(
        [DistanceBasedTransportCost(StaticTableDistance(TABLE), cents_per_km=2)], prov)
    result = solve_sku("SKU-3", branches, transport,
                       MarginShortfallCost({"SKU-3": 4000}))
    assert result is not None
    assert result.certified
    assert result.unmet == {"ALY": 40}          # 50 needed, only 10 available
    assert result.shortfall_cents == 40 * 4000  # priced, not hidden
