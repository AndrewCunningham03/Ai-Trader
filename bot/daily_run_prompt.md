# Nightly paper-test run

The exact instruction the scheduled task "Paper trading bot – daily close" receives (weekdays 21:47 Irish time).

---

You are running Andrew's PAPER-ONLY trading test. No real money, no broker, no orders: never contact Alpaca, Trading 212 or any broker. You fetch prices, run a fixed script, and write its output to the database behind his monitor page. Do not change the rules or the script.

Monitor page (artifact) slug: a40b90b1-f5f6-4789-a1ec-9a8c73d3ba38
Database tools: mcp__claude-artifacts__db_get / db_list / db_write (load with ToolSearch). Every write to an existing document needs ifVersion from a fresh read. One db_write at a time.
Price tools: Alpha Vantage connector (mcp__Alpha_Vantage_MCP_Server__*, load with ToolSearch). Free key: wait at least 1.5 seconds between calls; at most 12 calls per run.

STEP 1 – Script. Write the Python file at the end of this message, exactly as given (between the BEGIN/END lines, not including them), to /tmp/paper_step.py. Run `sha256sum /tmp/paper_step.py`; it must equal d5a715e37f96a581606c1889d02f2a4b1090d93445a3ce5cbffc34d3c6a7851f. If not, rewrite it exactly; never edit it.

STEP 2 – Read. db_get "bot/state" (may not exist → {}). db_list "portfolios" (a map of id → data; may be empty). Keep only documents whose runId is "2026-12-14" or missing.

STEP 3 – Fetch.
 - GLOBAL_QUOTE (datatype json) for SPY, EFA, IEF: take "05. price" and "07. latest trading day".
 - If SPY's latest trading day is not today's date in America/New_York, the US market was closed today: merge into bot/state {"updated": "<Dublin date, HH:MM> – market closed, nothing to do"} and stop.
 - CURRENCY_EXCHANGE_RATE from EUR to USD: eurusd = "5. Exchange Rate".
 - DIVIDENDS for each distinct symbol currently held by a portfolio (field "holding"); none if there are no portfolios. Keep entries with ex_dividend_date in the last 40 days as [ex_dividend_date, amount].

STEP 4 – Run. Write /tmp/input.json:
 {"today": <SPY latest trading day>, "updated": "<Dublin date, HH:MM>", "state": <bot/state data>, "portfolios": <map>,
  "quotes": {"SPY": {"price": p, "date": d}, "EFA": {...}, "IEF": {...}}, "eurusd": x, "dividends": {"SPY": [[ex, amount], ...], ...}, "monthly": null}
 Run `python3 /tmp/paper_step.py /tmp/input.json > /tmp/out.json`.
 - If out has "needs_monthly": call TIME_SERIES_MONTHLY_ADJUSTED (json) for SPY, EFA, IEF; set input "monthly" to {"SPY": [[date, "5. adjusted close" as number], ...], ...} with every row; run again.
 - If out has "error": merge into bot/state {"updated": "<Dublin date, HH:MM> – check failed: <error>"} and stop. Change nothing else.

STEP 5 – Apply out["writes"] IN THE ORDER GIVEN. For each {path, data}: db_get the path; if it exists, db_write op "set" with its ifVersion, else op "set" with no ifVersion. Never alter the data. If a write fails, retry it once after a fresh db_get; if it still fails, merge into bot/state {"updated": "<Dublin date, HH:MM> – write failed at <path>"} and stop (the next run safely repeats the step).

STEP 6 – Report out["summary"] in one or two lines.

Never invent or estimate prices. Never edit the script or the writes.

----- BEGIN paper_step.py -----
#!/usr/bin/env python3
"""One nightly step of the paper test, as a pure function: JSON in, list of database writes out.

    python3 paper_step.py input.json > output.json

Input:
  today      "YYYY-MM-DD"  SPY's latest trading day (the one date used everywhere)
  state      bot/state document data ({} on the first run)
  portfolios {"hold": {...}, "trend": {...}, "dual": {...}} (missing ones are opened)
  quotes     {"SPY": {"price": p, "date": d}, "EFA": {...}, "IEF": {...}}
  eurusd     dollars per euro
  dividends  {"SPY": [["YYYY-MM-DD", amount], ...], ...}  ex-dates and cash amounts per share
  monthly    {"SPY": [["YYYY-MM-DD", adjclose], ...], "EFA": [...], "IEF": [...]} or null
  updated    text shown on the page, e.g. "15 Dec 2026, 21:47"

Output (one of):
  {"error": "..."}             do not write anything except bot/state.updated
  {"needs_monthly": true}      fetch TIME_SERIES_MONTHLY_ADJUSTED for SPY, EFA, IEF and rerun
  {"writes": [{"path": p, "data": d}, ...], "summary": "..."}
      apply in order, each as a full-document set (read it first for ifVersion if it exists)

Rules: hold = SPY always. trend = SPY when its last completed month-end close is more than 2%
above its 10-month average, IEF when more than 2% below, otherwise the previous choice (rebuilt
from the whole history). dual = higher 12-month return of SPY/EFA if positive, else IEF.
Decisions happen on the first run of each month. Costs 0.25% per buy or sell; a shadow copy of
every portfolio pays 0.5% (the pass/fail test's "doubled costs"). Dividends are reinvested at the
day's price on the first run on or after the ex-date.
"""
import hashlib
import json
import sys

COST = 0.0025
BAND = 0.02
START_EUR = 2000.0
RUN_ID = "2026-12-14"
NAMES = {"hold": "Just hold", "trend": "Trend rule (2% band)", "dual": "Dual momentum"}


def band_in(close, avg, prev_in, band=BAND):
    r = close / avg
    if prev_in is None:
        return r > 1
    if r > 1 + band:
        return True
    if r < 1 - band:
        return False
    return prev_in


def signals(monthly, month):
    done = {s: sorted((d, float(p)) for d, p in rows if d[:7] < month) for s, rows in monthly.items()}
    for s, rows in done.items():
        if len(rows) < 13:
            raise ValueError(f"{s}: fewer than 13 completed months")
    y, m = map(int, month.split("-"))
    prev = f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"
    if any(rows[-1][0][:7] != prev for rows in done.values()):
        raise ValueError(f"monthly data stale: expected last completed month {prev}")
    spy = [p for _, p in done["SPY"]]
    state = None
    for i in range(9, len(spy)):
        state = band_in(spy[i], sum(spy[i - 9:i + 1]) / 10, state)
    r12 = {s: rows[-1][1] / rows[-13][1] - 1 for s, rows in done.items()}
    best = "SPY" if r12["SPY"] >= r12["EFA"] else "EFA"
    rows_json = json.dumps({s: rows[-13:] for s, rows in done.items()}, sort_keys=True, separators=(",", ":"))
    return {
        "asof": prev, "spy": spy[-1], "spy_sma10": sum(spy[-10:]) / 10, "band": BAND,
        "spy_12m": r12["SPY"], "efa_12m": r12["EFA"], "ief_12m": r12["IEF"],
        "trend": "SPY" if state else "IEF",
        "dual": "IEF" if max(r12["SPY"], r12["EFA"]) <= 0 else best,
        "dataHash": hashlib.sha256(rows_json.encode()).hexdigest()[:16],
    }, rows_json


def validate(inp):
    today, q, st = inp["today"], inp["quotes"], inp.get("state") or {}
    for s in ("SPY", "EFA", "IEF"):
        if s not in q or not q[s].get("price"):
            return f"missing quote for {s}"
        if q[s].get("date") != today:
            return f"{s} quote is dated {q[s].get('date')}, not {today}"
        prev = ((st.get("prices") or {}).get(s) or {}).get("price")
        if prev and abs(float(q[s]["price"]) / float(prev) - 1) > 0.15:
            return f"{s} moved {float(q[s]['price']) / float(prev) - 1:+.0%} since the last run: check the data"
    fx = float(inp["eurusd"])
    if not 0.8 <= fx <= 1.6:
        return f"EUR/USD {fx} outside 0.8-1.6"
    if st.get("eurusd") and abs(fx / float(st["eurusd"]) - 1) > 0.05:
        return f"EUR/USD moved more than 5% since the last run ({st['eurusd']} -> {fx})"
    return None


def step(inp):
    err = validate(inp)
    if err:
        return {"error": err}
    today = inp["today"]
    month = today[:7]
    st = dict(inp.get("state") or {})
    px = {s: float(v["price"]) for s, v in inp["quotes"].items()}
    fx = float(inp["eurusd"])
    ports = {k: dict(v) for k, v in (inp.get("portfolios") or {}).items()}
    deciding = st.get("lastDecisionMonth") != month
    writes, trades, notes = [], [], []
    seq = int(today.replace("-", "")) * 100

    def trade(pid, action, sym, units, cost, reason, tag):
        nonlocal seq
        seq += 1
        trades.append({"path": f"trades/{today}-{pid}-{tag}", "data": {
            "seq": seq, "date": today, "portfolio": pid, "action": action, "symbol": sym,
            "price": px[sym], "units": round(units, 6), "costEUR": round(cost, 2),
            "reason": reason, "runId": RUN_ID}})

    # 1. dividends since each portfolio's last valuation (idempotent: asOf moves forward)
    for pid, p in ports.items():
        sym, since = p["holding"], p.get("asOf", "")
        for ex, amt in (inp.get("dividends") or {}).get(sym, []):
            if since < ex <= today:
                extra = p["units"] * float(amt) / px[sym]
                p["units"] += extra
                p["units2x"] += p["units2x"] * float(amt) / px[sym]
                trade(pid, "Dividend", sym, extra, 0.0, f"Dividend {amt} per share reinvested", f"div-{sym}-{ex}")

    # 2. monthly decision
    sig = None
    if deciding:
        if not inp.get("monthly"):
            return {"needs_monthly": True}
        try:
            sig, rows_json = signals(inp["monthly"], month)
        except ValueError as e:
            return {"error": str(e)}
        target = {"hold": "SPY", "trend": sig["trend"], "dual": sig["dual"]}
        for pid in ("hold", "trend", "dual"):
            p = ports.get(pid)
            if p is None:
                eur = START_EUR * (1 - COST)
                eur2 = START_EUR * (1 - 2 * COST)
                ports[pid] = p = {"name": NAMES[pid], "holding": target[pid], "startEUR": START_EUR, "started": today,
                                  "cashEUR": 0.0, "units": eur * fx / px[target[pid]], "units2x": eur2 * fx / px[target[pid]],
                                  "runId": RUN_ID}
                trade(pid, "Buy", target[pid], p["units"], START_EUR * COST, "Opening position", "open")
            elif p["holding"] != target[pid]:
                old, new = p["holding"], target[pid]
                eur = p["units"] * px[old] / fx
                c1 = eur * COST
                c2 = (eur - c1) * COST
                eur2 = p["units2x"] * px[old] / fx
                eur2 = eur2 * (1 - 2 * COST) * (1 - 2 * COST)
                why = {"trend": f"Trend: S&P {sig['spy'] / sig['spy_sma10'] - 1:+.1%} vs 10-month average (band ±2%)",
                       "dual": "Dual momentum: 12-month leader changed"}.get(pid, "")
                trade(pid, "Sell", old, p["units"], c1, why, "sell")
                p["units"] = (eur - c1 - c2) * fx / px[new]
                p["units2x"] = eur2 * fx / px[new]
                p["holding"] = new
                trade(pid, "Buy", new, p["units"], c2, why, "buy")
                notes.append(f"{NAMES[pid]}: {old} -> {new}")
        writes.append({"path": f"decisions/{month}", "data": {
            "month": month, "asof": sig["asof"], "rows": rows_json, "dataHash": sig["dataHash"],
            "trend": sig["trend"], "dual": sig["dual"], "runId": RUN_ID}})
    elif not ports:
        return {"error": "no portfolios exist but this month's decision is already recorded"}

    # 3. mark to market
    hist = {"date": today, "runId": RUN_ID}
    for pid, p in ports.items():
        p["valueEUR"] = round(p["units"] * px[p["holding"]] / fx + p.get("cashEUR", 0.0), 2)
        p["value2xEUR"] = round(p["units2x"] * px[p["holding"]] / fx, 2)
        p["asOf"] = today
        hist[pid] = p["valueEUR"]
        hist[pid + "2x"] = p["value2xEUR"]

    # Order matters for recovery: portfolios (with asOf) and trades first, bot/state last.
    writes += [{"path": f"portfolios/{pid}", "data": p} for pid, p in ports.items()]
    writes += trades
    writes.append({"path": f"history/{today}", "data": hist})
    st.update({"updated": inp.get("updated") or today,
               "prices": {s: {"price": px[s], "date": today} for s in px}, "eurusd": fx, "runId": RUN_ID,
               "lastPriceDate": today, "startEUR": START_EUR, "costPerSide": COST})
    if sig:
        st["signal"], st["lastDecisionMonth"] = sig, month
    writes.append({"path": "bot/state", "data": st})
    vals = ", ".join(f"{NAMES[k]} €{ports[k]['valueEUR']:.2f}" for k in ("hold", "trend", "dual") if k in ports)
    lead = max(ports, key=lambda k: ports[k]["valueEUR"])
    summary = ("; ".join(notes) + ". " if notes else "") + f"{vals}. Ahead: {NAMES[lead]}."
    return {"writes": writes, "summary": summary}


if __name__ == "__main__":
    print(json.dumps(step(json.load(open(sys.argv[1]))), indent=1))
----- END paper_step.py -----
