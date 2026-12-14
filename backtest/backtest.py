import json, math
from prices import SERIES
from fx import FX

months = [m for m, _ in SERIES["SPY"]]
P = {k: [v for _, v in s] for k, s in SERIES.items()}
for k in P:
    assert [m for m, _ in SERIES[k]] == months
last_full = months.index("2026-11")  # Dec 2026 is partial: not used for returns


def sma(p, i, n=10):
    return sum(p[i - n + 1:i + 1]) / n


def ret12(p, i):
    return p[i] / p[i - 12] - 1


def pick_trend(i):
    return "SPY" if P["SPY"][i] > sma(P["SPY"], i) else "IEF"


def pick_dual(i):
    s, e = ret12(P["SPY"], i), ret12(P["EFA"], i)
    if max(s, e) <= 0:  # absolute momentum: stocks fell over 12 months -> bonds
        return "IEF"
    return "SPY" if s >= e else "EFA"


def pick_hold(i):
    return "SPY"


def run(picker, start, end, cost_side, eur=False):
    """Decide at month-end i, earn month i+1. start/end are decision indices.
    eur=True: returns as seen by a euro investor (USD asset, converted at month-end EUR/USD)."""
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
    cagr = eqs[-1] ** (12 / n) - 1
    mu = sum(rets) / n
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (n - 1))
    vol = sd * math.sqrt(12)
    peak, mdd = 1.0, 0.0
    for e in eqs:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return dict(cagr=cagr, vol=vol, sharpe=(mu * 12) / vol, mdd=mdd,
                switches=switches, years=n / 12, growth=eqs[-1])


START = 12  # needs 12 months of history
SPLIT = months.index("2014-12")
strategies = {"Buy and hold S&P 500": pick_hold,
              "Trend (10-month average)": pick_trend,
              "Dual momentum": pick_dual}

result = {"periods": {}, "curves": {}, "sensitivity": {}}
for label, (a, b) in {"full": (START, last_full), "first": (START, SPLIT),
                      "second": (SPLIT, last_full)}.items():
    result["periods"][label] = {
        "from": months[a + 1], "to": months[b]}
    for name, f in strategies.items():
        c, s = run(f, a, b, 0.0025)
        result["periods"][label][name] = stats(c, s)
        if label == "full":
            result["curves"][name] = [[m, round(e * 2000, 2), h] for m, e, h in c]

for cost in (0.0, 0.001, 0.0025, 0.005, 0.01):
    result["sensitivity"][str(cost)] = {
        n: stats(*run(f, START, last_full, cost))["cagr"] for n, f in strategies.items()}

# Euro investor's view, from the first month with FX data
E0 = months.index("2007-11")
result["euro"] = {"from": months[E0 + 1], "to": months[last_full]}
for name, f in strategies.items():
    c, s = run(f, E0, last_full, 0.0025, eur=True)
    result["euro"][name] = stats(c, s)
    c2, s2 = run(f, E0, last_full, 0.005, eur=True)
    result["euro"][name]["cagr_2x"] = stats(c2, s2)["cagr"]
    c3, _ = run(f, E0, last_full, 0.0025, eur=False)
    result["euro"][name]["cagr_usd_same_window"] = stats(c3, s)["cagr"]

# Current signals from the last complete month (Nov 2026)
i = last_full
result["signal"] = {
    "asof": months[i],
    "spy": P["SPY"][i], "spy_sma10": sma(P["SPY"], i),
    "spy_12m": ret12(P["SPY"], i), "efa_12m": ret12(P["EFA"], i),
    "ief_12m": ret12(P["IEF"], i),
    "trend": pick_trend(i), "dual": pick_dual(i)}
result["last_prices"] = {k: [months[-1], P[k][-1]] for k in P}

json.dump(result, open("backtest.json", "w"), indent=1)

for label, d in result["periods"].items():
    print(f"\n== {label}: {d['from']} to {d['to']}")
    for n in strategies:
        s = d[n]
        print(f"{n:28s} CAGR {s['cagr']*100:6.2f}%  vol {s['vol']*100:5.1f}%  "
              f"Sharpe {s['sharpe']:.2f}  maxDD {s['mdd']*100:6.1f}%  switches {s['switches']}")
print("\n== euro view", result["euro"]["from"], "to", result["euro"]["to"])
for n in strategies:
    e = result["euro"][n]
    print(f"{n:28s} EUR CAGR {e['cagr']*100:5.2f}% (2x costs {e['cagr_2x']*100:5.2f}%, USD same window {e['cagr_usd_same_window']*100:5.2f}%)  maxDD {e['mdd']*100:6.1f}%  Sharpe {e['sharpe']:.2f}")
print("\ncost sensitivity (CAGR):")
for c, d in result["sensitivity"].items():
    print(c, {k: round(v * 100, 2) for k, v in d.items()})
print("\nsignal", json.dumps(result["signal"], indent=1))
