"""Cost providers for the logistics transfer adapter.

Adapter-side, deliberately. A provider that knows about OSRM or a client's rate
card is vendor-specific by nature; putting it in `opt_core` would break the
zero-domain-vocabulary invariant and the standalone-publishability it protects.
The core keeps receiving plain integer arcs and keeps knowing nothing.

Layering
--------
    DistanceProvider          road km between two branches
        v
    TransportCostProvider     c_ab, integer cents per unit
    ShortfallCostProvider     p_b, integer cents per unit
        v
    instance builder -> opt_core -> certificate

A distance is not a cost. Converting one into the other (cost per km, per-SKU
weight, currency) happens here, in the cost layer, never in the optimizer.

THE LINEARITY CONTRACT
----------------------
A unit cost may depend on the lane and on the SKU. It may NOT depend on
quantity.

The model opt_core solves is `min sum c_ab * x_ab + sum p_b * u_b`. If a cost
became a function of quantity, the objective would turn into `sum f_ab(x_ab)`
and min-cost flow would no longer be the right solver — but it would still
return an answer, and `certify()` would still hand back a valid certificate for
the linearised problem. That is the worst failure available here: a silently
wrong plan wearing a proof.

So quantity is absent from these signatures on purpose. Volume discounts and
truck-load breaks are real, and they are exactly the case this contract
excludes: they do not make a richer provider, they mean the model class has
changed and consolidation (see FUTURE_WORK in SPEC.md) is required. Every value
crossing this boundary goes through `_checked`, which enforces a non-negative
int and raises otherwise.
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

Branch = str
Sku = str
Lane = tuple[Branch, Branch]


class LinearityViolation(TypeError):
    """A provider returned something the linear model cannot represent."""


def _checked(value: object, who: str) -> int:
    """Enforce the linearity/scaling contract at the provider boundary."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise LinearityViolation(
            f"{who} returned {value!r} ({type(value).__name__}); providers must "
            "return integer cents. Scaling is the adapter's job — opt_core "
            "refuses to guess a rounding rule."
        )
    if value < 0:
        raise LinearityViolation(f"{who} returned a negative cost {value}")
    return value


# --------------------------------------------------------------------------
# provenance
# --------------------------------------------------------------------------


@dataclass
class Provenance:
    """Which provider supplied each lane's cost, and when.

    A certificate proves optimality for the instance built from whatever the
    providers returned. If a rate card is stale, or a routing call times out and
    something quietly falls back to straight-line distance, the certificate
    stays valid and becomes meaningless. The honest claim is "optimal given
    THESE costs", and that sentence is only auditable if the costs are pinned.
    """

    lanes: dict[Lane, str] = field(default_factory=dict)
    shortfall: str = ""
    notes: list[str] = field(default_factory=list)

    def record(self, lane: Lane, provider_name: str) -> None:
        self.lanes[lane] = provider_name

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for name in self.lanes.values():
            counts[name] = counts.get(name, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


# --------------------------------------------------------------------------
# distance
# --------------------------------------------------------------------------


class DistanceProvider(ABC):
    """Road distance in km. Knows nothing about money."""

    name: str = "distance"

    @abstractmethod
    def distance_km(self, origin: Branch, destination: Branch) -> float | None:
        """None means this provider has no distance for that lane."""

    def matrix(self, branches: list[Branch]) -> dict[Lane, float]:
        """Whole matrix in one go.

        Point queries over a network service are O(branches^2) round trips —
        trivial at six branches, 2,450 lanes at fifty. Providers backed by a
        service override this; the default is the obvious loop.
        """
        out: dict[Lane, float] = {}
        for a in branches:
            for b in branches:
                if a == b:
                    continue
                km = self.distance_km(a, b)
                if km is not None:
                    out[(a, b)] = km
        return out


class StaticTableDistance(DistanceProvider):
    """Deterministic distances from a table. The reproducible test provider.

    Optimization tests must not depend on a live routing service, so this is
    what the suite runs against.
    """

    name = "static-table"

    def __init__(self, table: dict[str, dict[str, float]]) -> None:
        self._table = table

    def distance_km(self, origin: Branch, destination: Branch) -> float | None:
        value = self._table.get(origin, {}).get(destination)
        return None if value is None else float(value)


class HaversineDistance(DistanceProvider):
    """Great-circle distance from coordinates, with a road-winding factor.

    A fallback, explicitly inferior to real routing: it cannot see that
    Klaipeda and Alytus are separated by most of the country's road network.
    Marked as its own provider name so provenance shows when it was used.
    """

    name = "haversine"

    def __init__(
        self, coords: dict[Branch, tuple[float, float]], winding: float = 1.25,
    ) -> None:
        self._coords = coords
        self._winding = winding

    def distance_km(self, origin: Branch, destination: Branch) -> float | None:
        a, b = self._coords.get(origin), self._coords.get(destination)
        if a is None or b is None:
            return None
        lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
        h = (math.sin((lat2 - lat1) / 2) ** 2
             + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
        return 6371.0 * 2 * math.asin(math.sqrt(h)) * self._winding


class OsrmDistance(DistanceProvider):
    """Real road distance from an OSRM server.

    Uses the /table service so the whole matrix costs ONE request rather than
    one per lane. Never contacted by the test suite — `StaticTableDistance` is
    what the tests use, so results stay reproducible offline.
    """

    name = "osrm"

    def __init__(
        self, coords: dict[Branch, tuple[float, float]],
        base_url: str = "http://localhost:5000", timeout: float = 20.0,
    ) -> None:
        self._coords = coords
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._cache: dict[Lane, float] = {}

    def _fetch(self, branches: list[Branch]) -> dict[Lane, float]:
        pts = [b for b in branches if b in self._coords]
        if len(pts) < 2:
            return {}
        coord_str = ";".join(f"{self._coords[b][1]},{self._coords[b][0]}" for b in pts)
        query = urllib.parse.urlencode({"annotations": "distance"})
        url = f"{self._base}/table/v1/driving/{coord_str}?{query}"
        with urllib.request.urlopen(url, timeout=self._timeout) as resp:  # noqa
            payload = json.loads(resp.read().decode())
        if payload.get("code") != "Ok":
            raise RuntimeError(f"OSRM returned {payload.get('code')}")
        metres = payload["distances"]
        out: dict[Lane, float] = {}
        for i, a in enumerate(pts):
            for j, b in enumerate(pts):
                if i == j or metres[i][j] is None:
                    continue
                out[(a, b)] = metres[i][j] / 1000.0
        return out

    def matrix(self, branches: list[Branch]) -> dict[Lane, float]:
        if not self._cache:
            self._cache = self._fetch(branches)
        return dict(self._cache)

    def distance_km(self, origin: Branch, destination: Branch) -> float | None:
        if not self._cache:
            self._cache = self._fetch([origin, destination])
        return self._cache.get((origin, destination))


# --------------------------------------------------------------------------
# transport cost
# --------------------------------------------------------------------------


class TransportCostProvider(ABC):
    """c_ab: integer cents to move ONE unit of `sku` from origin to destination.

    Quantity is deliberately not a parameter — see THE LINEARITY CONTRACT.
    """

    name: str = "transport"

    @abstractmethod
    def unit_cost(self, origin: Branch, destination: Branch, sku: Sku) -> int | None:
        """None means this provider has no rate for that lane (sparse by design)."""

    def matrix(self, branches: list[Branch], sku: Sku) -> dict[Lane, int]:
        out: dict[Lane, int] = {}
        for a in branches:
            for b in branches:
                if a == b:
                    continue
                cost = self.unit_cost(a, b, sku)
                if cost is not None:
                    out[(a, b)] = _checked(cost, f"{self.name}.unit_cost")
        return out


class DistanceBasedTransportCost(TransportCostProvider):
    """cost = road_km * cents_per_km * per-SKU handling factor.

    The distance-to-money conversion lives here, never in the optimizer and
    never inside the distance provider. A per-SKU factor keeps this linear while
    letting a pallet of bricks cost more per km than a tube of sealant.
    """

    name = "distance-based"

    def __init__(
        self, distance: DistanceProvider, cents_per_km: float,
        sku_factor: dict[Sku, float] | None = None,
    ) -> None:
        self._distance = distance
        self._cents_per_km = cents_per_km
        self._sku_factor = sku_factor or {}
        self.name = f"distance-based({distance.name})"

    def unit_cost(self, origin: Branch, destination: Branch, sku: Sku) -> int | None:
        km = self._distance.distance_km(origin, destination)
        if km is None:
            return None
        factor = self._sku_factor.get(sku, 1.0)
        # One stated rounding rule, applied once, at the boundary.
        return max(0, round(km * self._cents_per_km * factor))

    def matrix(self, branches: list[Branch], sku: Sku) -> dict[Lane, int]:
        factor = self._sku_factor.get(sku, 1.0)
        return {
            lane: max(0, round(km * self._cents_per_km * factor))
            for lane, km in self._distance.matrix(branches).items()
        }


class RateCardTransportCost(TransportCostProvider):
    """A client's own negotiated per-unit lane rates, in cents.

    Sparse on purpose: real rate cards cover the lanes a client actually runs
    and say nothing about the rest, which is why `unit_cost` may return None and
    why the chain below exists.
    """

    name = "rate-card"

    def __init__(
        self,
        rates: dict[Lane, int],
        per_sku: dict[tuple[Lane, Sku], int] | None = None,
    ) -> None:
        self._rates = rates
        self._per_sku = per_sku or {}

    def unit_cost(self, origin: Branch, destination: Branch, sku: Sku) -> int | None:
        lane = (origin, destination)
        if (lane, sku) in self._per_sku:
            return _checked(self._per_sku[(lane, sku)], "rate-card")
        if lane in self._rates:
            return _checked(self._rates[lane], "rate-card")
        return None


class ChainedTransportCost(TransportCostProvider):
    """Try providers in order; first one with an answer wins. Records who won.

    This is the tiering: client rate card, then their own fleet cost per km over
    real road distance, then a crude fallback. Without the provenance record a
    silent demotion from tier one to tier three would be invisible.
    """

    name = "chained"

    def __init__(
        self, providers: list[TransportCostProvider], provenance: Provenance,
    ) -> None:
        if not providers:
            raise ValueError("ChainedTransportCost needs at least one provider")
        self._providers = providers
        self._prov = provenance
        self.name = "chain(" + " -> ".join(p.name for p in providers) + ")"

    def unit_cost(self, origin: Branch, destination: Branch, sku: Sku) -> int | None:
        for provider in self._providers:
            cost = provider.unit_cost(origin, destination, sku)
            if cost is not None:
                checked = _checked(cost, f"{provider.name}.unit_cost")
                self._prov.record((origin, destination), provider.name)
                return checked
        return None

    def matrix(self, branches: list[Branch], sku: Sku) -> dict[Lane, int]:
        out: dict[Lane, int] = {}
        for provider in self._providers:
            for lane, cost in provider.matrix(branches, sku).items():
                if lane not in out:
                    out[lane] = _checked(cost, f"{provider.name}.matrix")
                    self._prov.record(lane, provider.name)
        return out


# --------------------------------------------------------------------------
# shortfall cost
# --------------------------------------------------------------------------


class ShortfallCostProvider(ABC):
    """p_b: integer cents for leaving ONE unit of `sku` short at `branch`.

    Quantity is absent for the same reason as in TransportCostProvider. A
    penalty that ramped with quantity ("first ten units are tolerable") is a
    piecewise objective, not a richer provider.
    """

    name: str = "shortfall"

    @abstractmethod
    def unit_shortfall_cost(self, sku: Sku, branch: Branch) -> int:
        ...


class MarginShortfallCost(ShortfallCostProvider):
    """Contribution margin per unit — the tier-one source, readable from the ERP."""

    name = "contribution-margin"

    def __init__(self, margins_cents: dict[Sku, int], default_cents: int = 0) -> None:
        self._margins = margins_cents
        self._default = default_cents

    def unit_shortfall_cost(self, sku: Sku, branch: Branch) -> int:
        return _checked(self._margins.get(sku, self._default), self.name)


class EmergencyPremiumShortfallCost(ShortfallCostProvider):
    """What an emergency replenishment costs over the normal purchase price."""

    name = "emergency-premium"

    def __init__(self, premium_cents: dict[Sku, int], default_cents: int = 0) -> None:
        self._premium = premium_cents
        self._default = default_cents

    def unit_shortfall_cost(self, sku: Sku, branch: Branch) -> int:
        return _checked(self._premium.get(sku, self._default), self.name)


class ConstantShortfallCost(ShortfallCostProvider):
    """A flat business-defined penalty. The deterministic test provider."""

    name = "constant"

    def __init__(self, cents: int) -> None:
        self._cents = _checked(cents, self.name)

    def unit_shortfall_cost(self, sku: Sku, branch: Branch) -> int:
        return self._cents


class CriticalityWeightedShortfallCost(ShortfallCostProvider):
    """Scale a base penalty by per-branch SLA criticality.

    Still one constant per unit for a given (sku, branch), so the model stays
    linear — this is how SLA priority is expressed WITHOUT breaking the
    contract.
    """

    name = "criticality-weighted"

    def __init__(
        self, base: ShortfallCostProvider, branch_weight: dict[Branch, float],
    ) -> None:
        self._base = base
        self._weight = branch_weight
        self.name = f"criticality-weighted({base.name})"

    def unit_shortfall_cost(self, sku: Sku, branch: Branch) -> int:
        base = self._base.unit_shortfall_cost(sku, branch)
        return _checked(max(0, round(base * self._weight.get(branch, 1.0))), self.name)
