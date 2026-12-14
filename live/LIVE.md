# Running the trend rule with real money (Trading 212 Stocks ISA, GBP)

**Read this first.** In the 2004–2026 backtest, just holding the S&P 500 beat the trend rule: 10.5% a year against 9.5% with the band. The rule's advantage was smaller crashes, not higher returns. The band was chosen after looking at the data, which flatters it. The paper test's verdict isn't due until December 2027, and even then one year proves little. Only put in money you could lose. This is not financial or tax advice.

## What the bot does

Once a month it compares the S&P 500's (SPY's) last completed month-end close with its 10-month average.

- **More than 2% above:** hold the S&P 500 UCITS ETF (default: Vanguard S&P 500 UCITS ETF Acc, ISIN IE00BFMXXD54, LSE line in GBP).
- **More than 2% below:** hold the US Treasury 7-10 year UCITS ETF (default: iShares $ Treasury Bond 7-10yr UCITS ETF Acc, ISIN IE00B3VWN518, LSE line in GBP).
- **In between:** keep the current holding.

The signal is computed from SPY, the series the backtest used, but the bot trades the UK-available UCITS versions. UK retail investors can't buy US-listed ETFs. Confirm both ISINs on Vanguard's and iShares' websites before going live.

The bond fund is **not currency-hedged**. Part of its return is GBP/USD movement, which often helps in a crash but not always. The GBP-hedged class (Acc, ISIN IE000R4RN8C3) follows the backtest's "bonds" more closely. If you prefer it, change `isin` and `av_symbol` in `config.json` before `setup`.

## Why a Stocks ISA in GBP

- **No tax paperwork.** In an ISA, each switch isn't a capital gains disposal and there's no reportable fund income to declare. In an Invest account, every switch has to be tracked, including the 30-day rule if the signal flips back quickly.
- **No currency fee.** A GBP account buying GBP-priced funds avoids Trading 212's FX fee on each trade.
- **The API works with it.** Trading 212's API supports Invest and Stocks ISA accounts.
- **Check your own position.** You live in Northern Ireland and work in the Republic, so confirm your residence position with an accountant before assuming there's no Irish angle.

## Safety features

- **Demo first.** Live mode is refused until two things are done: a demo run has bought successfully (`state.demo.json` → `demo_ok`), and you've set `"live_enabled": true` in `config.json` by hand.
- **Separate state for demo and live.** A demo run never blocks or unlocks the live month.
- **Lock.** Only one run can happen at a time; a second exits with code 4.
- **Trading window.** It acts only on weekdays in the first 7 days of the month, once a month.
- **Data first.** It fetches all prices before any order, so a throttled data request can't leave money stranded mid-switch.
- **Price checks.** Prices are calibrated against the Trading 212 app during `setup`. A quote more than 15% from the last known price aborts the run, which catches pence-vs-pounds slips. There's also a hard cap on order value at 105% of the budget.
- **Only its own money.** It spends at most `budget` (default £430), and only cash that belongs to the bot. That cash is the budget, plus its own sale proceeds, minus its own buys. Your other cash and holdings are never touched. It skips top-ups under £20.
- **No duplicate orders.** On a timeout, 408 or 5xx error, or any failure after an order was accepted, it records `pending_unknown` and refuses to trade until you've checked the app and cleared it.
- **Waits for sale proceeds.** After a sell, it waits for the proceeds to become tradable before buying. If they don't arrive, the next run buys.
- **Rate limits respected.** Calls are spaced to Trading 212's documented limits and Alpha Vantage's 1 request per second.
- **Kill switch.** A file called `STOP` in this folder halts all trading.
- **Records.** Orders go to `trades.csv`, problems to `alerts.log`.

## Setup, step by step

1. **Python 3.10+** on a Linux or macOS machine that will run it. Nothing to install.
2. **Alpha Vantage key.** Get a free key at alphavantage.co. The free tier allows 25 requests a day; the bot uses about 3 a month.
3. **Trading 212 demo API key.** In the app: switch to the **Practice** account, open a Stocks ISA there if offered (or use Invest for the demo), and set the account currency to **GBP**. Then go to Settings → API and create a key with permissions for account, portfolio, orders (execute), history and metadata. If your machine has a fixed IP, restrict the key to it.
4. **Put the keys in a file called `env.sh`** in this folder, run `chmod 600 env.sh`, and never commit it (`.gitignore` already excludes it):
   ```bash
   export T212_ENV=demo
   export T212_API_KEY=...
   export T212_API_SECRET=...
   export ALPHAVANTAGE_KEY=...
   ```
5. **Run the tests:** `python3 -m unittest -v test_trend_bot.py`. All should pass.
6. **Setup:** `. ./env.sh && python3 trend_bot.py setup`.
   - It finds both ETFs' GBP listings by ISIN and asks you which listing if there's more than one.
   - It then asks you to type each fund's price **as shown in the Trading 212 app**, and checks it against Alpha Vantage. A mismatch stops it.
   - If Alpha Vantage doesn't know `CU01.LON`, `setup` stops. Ask me to find the right symbol.
7. **Look before acting:** `python3 trend_bot.py status`, then `python3 trend_bot.py run --dry-run --force`. Use `--force` outside the first week of the month.
8. **Demo run:** `python3 trend_bot.py run --force`. Check the trade in the Practice account.
9. **Go live:**
   - Create a **live** API key, IP-restricted if you can.
   - Edit `env.sh`: set `T212_ENV=live` and use the live key and secret.
   - Set `"live_enabled": true` in `config.json`.
   - Fund the ISA with your budget.
   - Run `python3 trend_bot.py run --dry-run --force`, then `python3 trend_bot.py run --force`.
10. **Schedule it** at 15:10 UK time on days 1–7 of each month. The bot skips weekends itself, and acts only once a month:
    ```cron
    CRON_TZ=Europe/London
    10 15 1-7 * *  cd /path/to/ai-trader/live && . ./env.sh && python3 trend_bot.py run >> run.log 2>&1
    ```
    Don't add a weekday field to that line. With both day-of-month and day-of-week set, cron runs when *either* matches.

## When something goes wrong

- **Exit code 2, 3 or 1:** read `alerts.log`.
- **Exit code 4:** another run was still going.
- **`pending_unknown` in `state.live.json`:**
  1. Open the Trading 212 app and check whether the order went through.
  2. If it filled, check that `bot_cash` in the state file still makes sense.
  3. Delete the `pending_unknown` line and run again.
- **Stop everything:** `touch STOP`. To leave completely, delete `STOP`, sell in the app, and remove the cron line.

## Known limits

- **Market orders only.** That's all the live API allows. A small spread is paid on each trade.
- **Buy sizes use Alpha Vantage's quote.** Trading 212 has no price endpoint for funds you don't hold, so the bot sizes buys from Alpha Vantage's last close, checked against your calibration.
- **Tested only against a fake broker.** The first contact with the real Trading 212 API is your demo run, so watch it closely.
