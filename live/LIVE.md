# Running the trend rule with real money (Trading 212)

**Read this first.** In the 2004–2026 backtest, just holding the S&P 500 beat the trend rule (8.4% against 10.5% a year). The rule's advantage was smaller crashes, not higher returns. The paper test's verdict isn't due until December 2027. Only put in money you could lose. This is not financial advice.

## What the bot does

Once a month it checks whether the S&P 500 (SPY) closed last month above its 10-month average.

- **Above:** hold the S&P 500 UCITS ETF (default: Vanguard S&P 500 UCITS ETF Acc, ISIN IE00BFMXXD54).
- **Below:** hold the US Treasury 7-10 year UCITS ETF (default: iShares $ Treasury Bond 7-10yr UCITS ETF Acc, ISIN IE00B3VWN518).

It signals from SPY, the same series the backtest used, but trades the UK/EU-available UCITS versions. US-listed ETFs can't be bought by UK retail investors. Confirm both ISINs yourself on the fund providers' sites before going live.

## Safety features

- **Demo first.** Live mode is refused until a full run has succeeded on your Trading 212 **demo** account, *and* you set `"live_enabled": true` in `config.json` by hand.
- **Budget cap.** It never has more than `budget` (default 500, in your account currency) invested. It keeps 2% back so price moves can't make a buy fail.
- **One action per month.** A second run in the same month does nothing.
- **No duplicate orders.** If an order request times out or the server errors, the bot doesn't retry. It records `pending_unknown` and refuses to trade until you've checked the app and removed it.
- **Price cross-check.** It aborts if the Alpha Vantage price and Trading 212's price differ by more than 3%.
- **Stale-data guard.** It won't trade if last month's close is missing.
- **Kill switch.** Create a file called `STOP` in this folder and it won't trade.
- **Only its own funds.** It only ever touches its two ETFs. Other holdings are ignored.
- **Records.** Every order goes to `trades.csv`, and every problem to `alerts.log`.

## Setup, step by step

1. **Python 3.10+** on the machine that will run it. Nothing to install.
2. **Alpha Vantage key.** Get a free key at alphavantage.co. Your own key is needed here; the connector in Claude doesn't carry over.
3. **Trading 212 demo API key.** In the app: switch to the **Practice** account, then Settings → API. Create a key with permissions for account, portfolio, orders (execute) and metadata. If your machine has a fixed IP address, restrict the key to it.
4. **Put the keys in environment variables**, never in files you commit:
   ```bash
   export T212_ENV=demo
   export T212_API_KEY=...
   export T212_API_SECRET=...
   export ALPHAVANTAGE_KEY=...
   ```
5. **Run the tests:** `python3 -m unittest -v test_trend_bot.py`. All 21 should pass.
6. **Setup:** `python3 trend_bot.py setup`. It finds both ETFs on Trading 212 by ISIN, saves their tickers and currencies to `config.json`, and shows a price. Check that price against the app; Trading 212 may quote in pence (GBX). If your account currency is GBP, set `budget` in pounds.
7. **Look before acting:** `python3 trend_bot.py status`, then `python3 trend_bot.py run --dry-run`.
8. **Demo run:** `python3 trend_bot.py run`. Check the trade in the Practice account. This records `demo_ok` in `state.json`.
9. **Go live:**
   - Create a **live** API key, ideally IP-restricted, with no withdrawal permissions (the API has none).
   - Set `T212_ENV=live` and the live key and secret.
   - Set `"live_enabled": true` in `config.json`.
   - Fund the Invest account with the amount you've chosen.
   - Run `python3 trend_bot.py run --dry-run`, then `python3 trend_bot.py run`.
10. **Schedule it** for the first few weekdays of each month at 14:10 UK time (LSE open; Alpha Vantage has last month's close by then). Running on several days is safe, because it acts only once a month:
    ```cron
    10 14 1-4 * 1-5  cd /path/to/ai-trader/live && . ./env.sh && python3 trend_bot.py run >> run.log 2>&1
    ```
    Here `env.sh` holds the four `export` lines. Keep it out of git; `.gitignore` already excludes it.

## When something goes wrong

- **Exit code 2 or 3:** check `alerts.log`.
- **`pending_unknown` in state.json:** open the Trading 212 app. See whether the order went through and fix the position by hand if needed. Then delete that line and run again.
- **Stop everything:** `touch STOP`. To leave completely, delete `STOP`, sell in the app, and remove the cron line.

## Known limits

- Market orders only, which is all the live API allows. A small spread is paid on each trade.
- Trading 212 has no price endpoint for funds you don't hold, so the buy size uses Alpha Vantage's quote, converted to your account currency.
- Code tested offline against a fake broker. The first contact with the real Trading 212 API is your demo run, so watch it closely.
- In an Invest account, gains are taxable. Keep `trades.csv` for your tax return.
