"""Mechanically enforce the invariants that prose cannot.

Run by scripts/check.sh, which is the one command that says whether this repo
is healthy. Every check here exists because breaking it produces a plausible
but WRONG system rather than an obvious failure — that is the bar for being in
this file. Style opinions belong in ruff, not here.

    python scripts/check_invariants.py
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "src" / "opt_core"
EXAMPLE = ROOT / "examples" / "logistics_transfer"

failures: list[str] = []


def fail(check: str, detail: str) -> None:
    failures.append(f"[{check}] {detail}")


# --------------------------------------------------------------------------
# 1. the core speaks no domain vocabulary
# --------------------------------------------------------------------------
# Load-bearing, not stylistic: it is what lets the same core serve logistics,
# clinics or any future niche unmodified, and what keeps it publishable alone.
# Word boundaries matter — "transshipment" is graph theory and must not trip
# the "shipment" pattern.

DOMAIN_WORDS = [
    "warehouse", "sku", "inventory", "stock", "branch", "donor", "recipient",
    "supplier", "truck", "pallet", "vehicle", "lane", "freight", "shipment",
    "cargo", "depot", "logistics", "osrm", "erp", "odoo", "rate card",
    "lead time", "safety stock", "reorder",
]
_ALTERNATION = "|".join(w.replace(" ", r"\s+") for w in DOMAIN_WORDS)
DOMAIN_RE = re.compile(r"\b(" + _ALTERNATION + r")\b", re.I)

for path in sorted(CORE.rglob("*.py")):
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        hit = DOMAIN_RE.search(line)
        if hit:
            fail("core-vocabulary",
                 f"{path.relative_to(ROOT)}:{lineno} says {hit.group(0)!r} — "
                 f"the core must speak only nodes/arcs/supply/demand/cost")

# --------------------------------------------------------------------------
# 2. the dependency arrow points one way
# --------------------------------------------------------------------------
# Adapters import the core. The core importing an adapter would end
# standalone-publishability immediately.

for path in sorted(CORE.rglob("*.py")):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            if name.split(".")[0] in {"providers", "solve_transfer", "examples"}:
                fail("dependency-direction",
                     f"{path.relative_to(ROOT)} imports {name!r} — the core must "
                     "never import an adapter")

# --------------------------------------------------------------------------
# 3. the linearity contract: no quantity in a cost provider
# --------------------------------------------------------------------------
# A cost that varies with quantity turns the objective into sum f_ab(x_ab),
# which min-cost flow does not solve — while certify() keeps returning valid
# certificates for the linearised problem. A wrong plan wearing a proof.

COST_METHODS = {"unit_cost", "unit_shortfall_cost"}
providers_py = EXAMPLE / "providers.py"
if not providers_py.exists():
    fail("linearity", "examples/logistics_transfer/providers.py is missing")
else:
    tree = ast.parse(providers_py.read_text())
    seen = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in COST_METHODS:
            seen += 1
            args = {a.arg for a in node.args.args}
            args |= {a.arg for a in node.args.kwonlyargs}
            banned = args & {"quantity", "qty", "units", "volume", "weight"}
            if banned:
                fail("linearity",
                     f"{node.name}() takes {sorted(banned)} — unit costs may depend "
                     "on lane and SKU, never on quantity (see SPEC.md section 6)")
    if seen == 0:
        fail("linearity", "no unit_cost/unit_shortfall_cost methods found at all")

# --------------------------------------------------------------------------
# 4. the proof is not bypassed
# --------------------------------------------------------------------------
# The product claim is that every recommendation is proved optimal. An adapter
# that stopped calling certify() would still produce plausible output.

solve_py = EXAMPLE / "solve_transfer.py"
if not solve_py.exists():
    fail("certification", "examples/logistics_transfer/solve_transfer.py is missing")
else:
    source = solve_py.read_text()
    if "certify(" not in source:
        fail("certification", "solve_transfer.py never calls certify() — every "
                              "recommendation must ship with its proof")
    if "validate(" not in source:
        fail("certification", "solve_transfer.py never calls validate()")

# --------------------------------------------------------------------------
# 5. the guard tests still exist
# --------------------------------------------------------------------------
# These encode the failure modes that already bit us once. Deleting one to make
# a build green is the specific thing this check is here to catch.

REQUIRED_TESTS = {
    "tests/test_certificate.py": [
        "test_certificate_rejects_a_feasible_but_suboptimal_flow",
        "test_matches_exhaustive_minimum_on_small_instances",
        "test_certificate_witness_survives_independent_recheck",
    ],
    "tests/test_transfer_providers.py": [
        "test_fractional_cost_is_rejected_not_rounded",
        "test_providers_take_no_quantity_argument",
        "test_lane_aggregation_preserves_every_sku_decision",
        "test_lane_totals_equal_sku_totals",
        "test_a_silent_demotion_is_visible_in_provenance",
    ],
}
for rel, names in REQUIRED_TESTS.items():
    path = ROOT / rel
    if not path.exists():
        fail("guard-tests", f"{rel} is missing")
        continue
    source = path.read_text()
    for name in names:
        if f"def {name}" not in source:
            fail("guard-tests", f"{rel} no longer defines {name}()")

# --------------------------------------------------------------------------

if failures:
    print(f"INVARIANTS FAILED ({len(failures)})\n")
    for f in failures:
        print(f"  {f}")
    print("\nThese are load-bearing. Do not weaken a check to make it pass —")
    print("if one genuinely no longer applies, say so explicitly and change the")
    print("spec first (examples/logistics_transfer/SPEC.md).")
    sys.exit(1)

print("invariants OK — core vocabulary clean, dependency arrow one-way, "
      "linearity contract held, proof not bypassed, guard tests present")
