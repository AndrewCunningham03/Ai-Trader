"""Monthly backtest: buy and hold vs the trend rule (with a 2% band) vs dual momentum.

    python3 backtest/backtest.py      # from anywhere; writes backtest/backtest.json

Decide at month-end close i, earn month i -> i+1. Costs are charged per buy or sell.
"""
import json
import math
from pathlib import Path

from fx import FX
from prices import SERIES

HERE = Path(__file__).resolve().parent
OUT = HERE / "backtest.json"
BAND = 0.02
COST = 0.0025

months = [m for m, _ in SERIES["SPY"]]
P = {k: [v for _, v in s] for k, s in SERIES.items()}
for k in P:
    assert [m for m, _ in SERIES[k]] == months, k
LAST_FULL = months.index("2026-11")  # Dec 2026 is a partial month: never used for returns
START = 12                           # needs 12 months of history
SPLIT = months.index("2014-12")


def sma(p, i, n=10):
    return sum(p[i - n + 1:i + 1]) / n


def ret12(p, i):
    return p[i] / p[i - 12] - 1


def band_in(close, avg, prev_in, band=BAND):
    """Trend rule with a band. prev_in None (no history) falls back to close > avg."""
    r = close / avg
    if prev_in is None:
        return r > 1
    if r > 1 + band:
        return True
    if r < 1 - band:
        return False
    return prev_in


class Trend:
    def __init__(self, n=10, band=BAND):
        self.n, self.band, self.prev = n, band, None

    def __call__(self, i):
        self.prev = band_in(P["SPY"][i], sma(P["SPY"], i, self.n), self.prev, self.band)
        return "SPY" if self.prev else "IEF"


def pick_dual(i):
    s, e = ret12(P["SPY"], i), ret12(P["EFA"], i)
    if max(s, e) <= 0:
        return "IEF"
    return "SPY" if s >= e else "EFA"


def pick_hold(i):
    return "SPY"


def run(picker, start, end, cost_side=COST, eur=False):
    eq, curve, held, switches = 1.0, [], None, 0
    for i in range(start, end):
        want = picker(i)
        if want != held:
            eq *= (1 - cost_side) * (1 if held is None else (1 - cost_side))
            switches += 0 if held is None else 1
            held = want
        eq *= P[held][i + 1] / P[held][i]
        if eur:
            eq *= FX[months[i]] / FX[months[i + 1]]
        curve.append((months[i + 1], eq, held))
    return curve, switches


def stats(curve, switches):
    eqs = [1.0] + [e for _, e, _ in curve]
    rets = [eqs[k + 1] / eqs[k] - 1 for k in range(len(eqs) - 1)]
    n = len(rets)
    mu = sum(rets) / n
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (n - 1))
    peak, mdd = 1.0, 0.0
    for e in eqs:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return dict(cagr=eqs[-1] ** (12 / n) - 1, vol=sd * math.sqrt(12),
                sharpe=(mu * 12) / (sd * math.sqrt(12)),  # no risk-free rate subtracted
                mdd=mdd, switches=switches, years=n / 12, growth=eqs[-1])


def strategies():
    # fresh objects each time: the band rule carries state
    return {"Buy and hold S&P 500": pick_hold,
            "Trend (10-month average, 2% band)": Trend(),
            "Dual momentum": pick_dual}


def build():
    result = {"periods": {}, "curves": {}, "sensitivity": {}, "variants": {}}
    for label, (a, b) in {"full": (START, LAST_FULL), "first": (START, SPLIT),
                          "second": (SPLIT, LAST_FULL)}.items():
        result["periods"][label] = {"from": months[a + 1], "to": months[b]}
        for name, f in strategies().items():
            c, s = run(f, a, b)
            result["periods"][label][name] = stats(c, s)
            if label == "full":
                result["curves"][name] = [[m, round(e * 2000, 2), h] for m, e, h in c]

    for cost in (0.0, 0.001, 0.0025, 0.005, 0.01):
        result["sensitivity"][str(cost)] = {
            n: stats(*run(f, START, LAST_FULL, cost))["cagr"] for n, f in strategies().items()}

    # How fragile is the trend rule? Average length 6-12 months, with and without the band.
    for n in range(6, 13):
        for band in (0.0, BAND):
            s = stats(*run(Trend(n, band), START, LAST_FULL))
            result["variants"][f"{n}m{'_band' if band else ''}"] = {"cagr": s["cagr"], "mdd": s["mdd"], "switches": s["switches"]}

    e0 = months.index("2007-11")
    result["euro"] = {"from": months[e0 + 1], "to": months[LAST_FULL]}
    for name in strategies():
        s = stats(*run(strategies()[name], e0, LAST_FULL, eur=True))
        s["cagr_2x"] = stats(*run(strategies()[name], e0, LAST_FULL, 2 * COST, eur=True))["cagr"]
        result["euro"][name] = s

    # Live signal: band state as of the last complete month
    t = Trend()
    for i in range(START, LAST_FULL + 1):
        t(i)
    i = LAST_FULL
    result["signal"] = {
        "asof": months[i], "spy": P["SPY"][i], "spy_sma10": sma(P["SPY"], i),
        "band": BAND, "spy_12m": ret12(P["SPY"], i), "efa_12m": ret12(P["EFA"], i),
        "ief_12m": ret12(P["IEF"], i), "trend": "SPY" if t.prev else "IEF", "dual": pick_dual(i)}
    result["note"] = ("The 2% band was added on 14 Dec 2026 after reviewing several variants on this same data, "
                      "so its backtest result is flattered. The original 10-month rule without a band is in 'variants' as 10m.")
    return result


def main():
    result = build()
    OUT.write_text(json.dumps(result, indent=1))
    for label, d in result["periods"].items():
        print(f"\n== {label}: {d['from']} to {d['to']}")
        for n in strategies():
            s = d[n]
            print(f"{n:36s} CAGR {s['cagr']*100:6.2f}%  maxDD {s['mdd']*100:6.1f}%  Sharpe(no rf) {s['sharpe']:.2f}  switches {s['switches']}")
    print("\nTrend variants (CAGR / maxDD / switches):")
    for k, v in result["variants"].items():
        print(f"  {k:9s} {v['cagr']*100:5.2f}%  {v['mdd']*100:6.1f}%  {v['switches']}")
    print("\nsignal", json.dumps(result["signal"]))


if __name__ == "__main__":
    main()
