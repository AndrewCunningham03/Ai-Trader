# Paper trading monitor

A paper-money experiment: can a simple monthly trading rule beat just holding the S&P 500, after costs?

Three portfolios start with €2,000 of virtual money each on 14 December 2026:

| Portfolio | Rule |
|---|---|
| Just hold | Always holds the S&P 500 (SPY). |
| Trend rule | Holds SPY while it closes above its 10-month average, otherwise US government bonds (IEF). |
| Dual momentum | Holds whichever of US (SPY) or international shares (EFA) rose more over 12 months. If neither rose, holds IEF. |

Signals are checked on the first trading day of each month using the previous month's closes. Each buy or sell costs 0.25%, covering spread and currency conversion. **No broker is connected and no real money is involved.**

## Pass or fail, fixed in advance

Verdict on 14 December 2027. A rule counts as a win only if, **with its trading costs doubled**, it either finishes ahead of just holding, or finishes less than 1 percentage point behind with a worst fall at least a third smaller. Otherwise just holding wins. Changing the rules restarts the test.

## Backtest (Feb 2004 – Nov 2026, USD, 0.25% per buy or sell)

| | Yearly return | Worst fall | Trades |
|---|---:|---:|---:|
| Just hold | 10.5% | −51% | 0 |
| Trend rule | 8.4% | −29% | 34 |
| Dual momentum | 8.1% | −22% | 37 |

The rules beat holding from 2004 to 2014 and lagged badly from 2015 to 2026. In euros (2008–2026), the yearly returns were 12.5%, 10.1% and 7.8%. The rules were taken from published research and not tuned on this data.

## Layout

```
backtest/prices.py     Monthly adjusted closes for SPY, EFA, IEF (Alpha Vantage, pulled 14 Dec 2026)
backtest/fx.py         EUR/USD month-end closes (Alpha Vantage)
backtest/backtest.py   Backtest, writes backtest.json
page/template.html     Monitor page source; build_page.py inserts the backtest data
page/index.html        Built page, published as a Claude artifact
bot/daily_run_prompt.md  The instruction the daily scheduled run follows
live/trend_bot.py      Real-money trend bot for a Trading 212 Invest account (see live/LIVE.md)
live/test_trend_bot.py Offline tests with a fake broker
```

**Real money:** see [live/LIVE.md](live/LIVE.md). Demo account first; live mode is locked until a demo run succeeds.

Rebuild:

```bash
cd backtest && python3 backtest.py && cd .. && python3 build_page.py
```

Standard library only. The live page reads its portfolio data from the artifact's database, which the daily run updates, so it only shows live values when opened on claude.ai.

## Limits

- Monthly data only. Real fills, spreads and taxes will differ.
- Dividends are included through adjusted closes; the euro backtest uses month-end exchange rates.
- One price source (Alpha Vantage). Prices weren't cross-checked against a second feed.
- Simulation for learning only. Not financial advice.
