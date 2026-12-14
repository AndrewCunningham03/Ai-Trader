# Daily bot run

The bot runs as a Claude scheduled task ("Paper trading bot – daily close"), every weekday at 21:47 Irish time, after the US market closes. Below is the exact instruction each run receives. It fetches prices from the Alpha Vantage connector and writes to the monitor page's database. It never contacts a broker.

Changing these rules restarts the test.

---

You are running Andrew's PAPER-ONLY trading bot. No real money, no broker, no orders: never contact Alpaca or any broker. You only fetch prices and update a database behind his monitor page.

Monitor page (artifact) slug: a40b90b1-f5f6-4789-a1ec-9a8c73d3ba38
Database tools: mcp__claude-artifacts__db_get / db_list / db_write (load with ToolSearch). Every write to an existing document needs ifVersion from a fresh read. Send one db_write at a time.
Price tools: Alpha Vantage connector (mcp__Alpha_Vantage_MCP_Server__*, load with ToolSearch). Free key: wait at least 1.5 seconds between calls, at most ~10 calls per run.
Do all arithmetic in Python via Bash (no network needed), never in your head.

STEP 1 – Read state. db_get "bot/state" and db_list "portfolios". Note versions.

STEP 2 – Today's prices. Call GLOBAL_QUOTE for SPY, EFA, IEF (datatype json). Take "price" and "latest trading day". Today's New York date = current date in America/New_York. If SPY's latest trading day is not today's New York date, the market was closed: merge into bot/state {updated: "<Dublin date and time> – market closed, nothing to do"} and stop.
Call CURRENCY_EXCHANGE_RATE from EUR to USD; eurusd = Exchange Rate (dollars per euro).

STEP 3 – Monthly decision, only if bot/state.lastDecisionMonth is missing or differs from the current month (YYYY-MM, New York date):
 a. Call TIME_SERIES_MONTHLY_ADJUSTED (json) for SPY, EFA, IEF. Use the "adjusted close" column. DROP any row dated in the current month (it is a partial month). Sort the remaining completed months oldest to newest.
 b. Let p = completed adjusted closes. spy = SPY last; spy_sma10 = mean of SPY's last 10; X_12m = last / value 12 months earlier (13th from the end) - 1 for each symbol. asof = YYYY-MM of the last completed month.
 c. trend = "SPY" if spy > spy_sma10 else "IEF". dual = "IEF" if max(spy_12m, efa_12m) <= 0, else "SPY" if spy_12m >= efa_12m else "EFA".
 d. Targets: hold -> SPY always; trend -> trend; dual -> dual.
 e. For each portfolio id in [hold, trend, dual]:
   - If its document doesn't exist: open it. eurIn = 2000. cost = eurIn*0.0025. units = (eurIn-cost)*eurusd/price[target]. Write portfolios/<id> {name, holding: target, units, cashEUR: 0, startEUR: 2000, started: today, valueEUR}, and a trade doc (below) with action "Buy", reason "Opening position".
   - Else if holding != target: sell then buy at today's prices. eur = units*price[old]/eurusd; c1 = eur*0.0025; eur2 = eur - c1; c2 = eur2*0.0025; newUnits = (eur2-c2)*eurusd/price[target]. Write two trade docs ("Sell" old, "Buy" target; costEUR c1 and c2; reason). Update the portfolio doc.
   - Else no trade.
 f. Trade docs: path "trades/t<seq>" with seq = bot/state.nextSeq then +1 each: {seq, date, portfolio, action, symbol, price, units, costEUR (2dp), reason}. Afterwards save nextSeq.
 g. Data fingerprint: build the JSON {"SPY": [[month, adjclose], ...], "EFA": [...], "IEF": [...]} of the last 13 completed months used, serialised with sorted keys and no spaces; dataHash = first 16 hex characters of its SHA-256. Also write it to decisions/<YYYY-MM> as {month, asof, rows, dataHash, trend, dual}.
 h. Merge into bot/state: signal {asof, spy, spy_sma10, spy_12m, efa_12m, ief_12m, trend, dual, dataHash}, lastDecisionMonth.

STEP 4 – Mark to market. For each portfolio: valueEUR = units*price[holding]/eurusd + cashEUR, rounded to 2dp. Update each portfolio doc. Write history/<YYYY-MM-DD> (set) {date, hold, trend, dual}.
Merge into bot/state: {updated, eurusd, prices: {SPY:{price,date}, EFA:{...}, IEF:{...}}, nextSeq}.

STEP 5 – Report. If any trade happened, end with a short summary. Otherwise one line: the three values and which is ahead.

If a price call fails or is rate-limited: retry once after 20 seconds; if still failing, merge into bot/state {updated: "<Dublin date and time> – price fetch failed, will retry next run"} and stop without changing portfolios. Never invent or estimate prices. Never change the rules above.
