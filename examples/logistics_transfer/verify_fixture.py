"""Verify seed_v2's designed classes actually make greedy fail, before it is run.

Replicates the TS catalogue exactly, runs the greedy from recommendTransfer
verbatim, and compares against the optimum of Objective P (shortfall priced high
enough to force coverage wherever coverage is possible, then minimum transport).
The transportation LP is totally unimodular, so the LP optimum is integral.
"""
import math

from scipy.optimize import linprog

B = ["VLN-01", "KAU", "KLP", "SIA", "PNV", "ALY"]
KM = {
 "VLN-01": {"KAU":102,"KLP":311,"SIA":214,"PNV":135,"ALY":105},
 "KAU": {"VLN-01":102,"KLP":217,"SIA":142,"PNV":109,"ALY":70},
 "KLP": {"VLN-01":311,"KAU":217,"SIA":162,"PNV":253,"ALY":280},
 "SIA": {"VLN-01":214,"KAU":142,"KLP":162,"PNV":80,"ALY":205},
 "PNV": {"VLN-01":135,"KAU":109,"KLP":253,"SIA":80,"ALY":175},
 "ALY": {"VLN-01":105,"KAU":70,"KLP":280,"SIA":205,"PNV":175},
}
LEADS = [14, 7, 21]
CAT = []
seq = 0

def add(klass, rate, delta, vendor):
    global seq
    seq += 1
    CAT.append(
        dict(
            sku=f"V2-{klass}-{seq:02d}",
            klass=klass,
            rate=rate,
            delta=delta,
            lead=LEADS[vendor],
        )
    )


def u(v):
    return {b: v for b in B}


for i in range(6):
    r = 4 + i
    rt = u(r)
    rt["ALY"] = r + 2
    add("A", rt, {"VLN-01": 5, "KAU": 80 + 5 * i, "KLP": 0, "SIA": 0,
                  "PNV": 0, "ALY": -(30 + 2 * i)}, i % 3)

for i in range(8):
    r = 6 + i
    need = 40 + 5 * i
    rt = u(r)
    rt["ALY"] = r + 3
    add("B", rt, {"VLN-01": 10, "KAU": need + 20, "KLP": need * 4, "SIA": 5,
                  "PNV": 5, "ALY": -need}, i % 3)

for i in range(6):
    r = 8 + i
    need = 120 + 10 * i
    rt = u(r)
    rt["PNV"] = r + 4
    add("C", rt, {"VLN-01": round(need * 0.33), "KAU": round(need * 0.42),
                  "KLP": 0, "SIA": round(need * 0.38), "PNV": -need,
                  "ALY": 0}, i % 3)

for i in range(6):
    r = 5 + i
    rt = u(r)
    rt["SIA"] = r + 2
    rt["PNV"] = r + 2
    rt["ALY"] = r + 3
    add("D", rt, {"VLN-01": 30, "KAU": 40, "KLP": 0, "SIA": -40,
                  "PNV": -50, "ALY": -60}, i % 3)

for i in range(4):
    add("E", u(0), {"VLN-01": 120 + 10 * i, "KAU": 40, "KLP": 25, "SIA": 0,
                    "PNV": 0, "ALY": 0}, i % 3)

for i in range(4):
    add("F", u(7 + i), {"VLN-01": 150, "KAU": 0, "KLP": 0, "SIA": 0,
                        "PNV": 0, "ALY": -(35 + 5 * i)}, i % 3)

for i in range(6):
    add("G", u(3 + i), {"VLN-01": 40, "KAU": 35, "KLP": 30, "SIA": 25,
                        "PNV": 20, "ALY": 15}, i % 3)


def state(item):
    out = {}
    for b in B:
        rate = item["rate"][b]
        delta = item["delta"][b]
        floor = math.ceil(rate * item["lead"])
        on_hand = max(0, floor + delta)
        out[b] = dict(
            rate=rate,
            floor=floor,
            on_hand=on_hand,
            surplus=max(0, delta),
            need=max(0, -delta),
            days=(on_hand / rate) if rate > 0 else 1e9,
        )
    return out


def greedy(st):
    """Verbatim recommendTransfer: donors by surplus desc, one donor per recipient."""
    donors = sorted(
        [b for b in B if st[b]["surplus"] > 0], key=lambda b: -st[b]["surplus"]
    )
    surplus = {b: st[b]["surplus"] for b in B}
    # Same key the adapter now uses: EXACT days, then branch id. Sorting on a
    # rounded days value manufactures ties that get broken by database row order.
    recips = sorted(
        [b for b in B if st[b]["need"] > 0], key=lambda b: (st[b]["days"], b)
    )
    moved = 0
    cost = 0
    for r in recips:
        d = next((x for x in donors if x != r and surplus[x] > 0), None)
        if d is None:
            continue
        m = min(st[r]["need"], surplus[d])
        if m <= 0:
            continue
        surplus[d] -= m
        moved += m
        cost += m * KM[d][r]
    return moved, cost


def optimal(st):
    """Objective P with p large: cover all you can, then minimise unit-km."""
    ds = [b for b in B if st[b]["surplus"] > 0]
    rs = [b for b in B if st[b]["need"] > 0]
    if not ds or not rs:
        return 0, 0
    big = 10**6
    cols = [(d, r) for d in ds for r in rs if d != r]
    cols += [("_Z", r) for r in rs]
    c = [(KM[d][r] if d != "_Z" else big) for (d, r) in cols]
    a_ub = [[1 if cd == d else 0 for (cd, _) in cols] for d in ds]
    b_ub = [st[d]["surplus"] for d in ds]
    a_eq = [[1 if cr == r else 0 for (_, cr) in cols] for r in rs]
    b_eq = [st[r]["need"] for r in rs]
    res = linprog(c, A_ub=a_ub, b_ub=b_ub, A_eq=a_eq, b_eq=b_eq,
                  bounds=(0, None), method="highs")
    assert res.status == 0, res.message
    pairs = list(zip(cols, res.x, strict=True))
    moved = sum(v for (col, v) in pairs if col[0] != "_Z")
    cost = sum(v * KM[col[0]][col[1]] for (col, v) in pairs if col[0] != "_Z")
    return round(moved), round(cost)


header = (
    f"{'class':<6}{'skus':>5}{'greedy u':>10}{'opt u':>8}"
    f"{'greedy u-km':>13}{'opt u-km':>10}{'waste':>9}  verdict"
)
print(header)
print("-" * 82)
totals = {}
for k in "ABCDEFG":
    items = [i for i in CAT if i["klass"] == k]
    gm = gc = om = oc = 0
    for it in items:
        st = state(it)
        a, b_ = greedy(st)
        c_, d_ = optimal(st)
        gm += a
        gc += b_
        om += c_
        oc += d_
    waste = (gc / oc - 1) * 100 if oc else 0
    if gm < om:
        v = f"greedy under-delivers {om - gm}u"
    elif gc > oc:
        v = f"greedy overspends {waste:.0f}%"
    elif gm == om == 0:
        v = "no transfer needed (correct)"
    else:
        v = "greedy == optimal (control holds)"
    print(
        f"{k:<6}{len(items):>5}{gm:>10}{om:>8}{gc:>13}{oc:>10}{waste:>8.0f}%  {v}"
    )
    totals[k] = (gm, om, gc, oc)

GM = sum(t[0] for t in totals.values())
OM = sum(t[1] for t in totals.values())
GC = sum(t[2] for t in totals.values())
OC = sum(t[3] for t in totals.values())
print("-" * 82)
print(
    f"{'ALL':<6}{len(CAT):>5}{GM:>10}{OM:>8}{GC:>13}{OC:>10}"
    f"{(GC / OC - 1) * 100:>8.0f}%"
)
print(
    f"\nGreedy leaves {OM - GM} units of coverable need unmet and spends "
    f"{GC - OC:,} extra unit-km ({(GC / OC - 1) * 100:.0f}% over optimal)."
)
