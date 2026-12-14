# Ai-Trader: paper trading monitor

A paper-money experiment: can a simple monthly trading rule beat just holding the S&P 500, after costs?

Three portfolios start with €2,000 of virtual money each on 14 December 2026:

| Portfolio | Rule |
|---|---|
| Just hold | Always holds the S&P 500 (SPY). |
| Trend rule | Switches to SPY when its month-end close is more than 2% above its 10-month average, and to US government bonds (IEF) when more than 2% below. In between, it keeps its current choice. |
| Dual momentum | Holds whichever of US (SPY) or international shares (EFA) rose more over 12 months. If neither rose, holds IEF. |

Signals are checked on the first trading day of each month using the previous month's closes. Dividends are reinvested. Each buy or sell costs 0.25%, covering spread and currency conversion. **The paper test uses no broker and no real money.**

## Pass or fail, fixed in advance

The verdict is on 14 December 2027. With **trading costs doubled for every portfolio**, a rule counts as a win if it finishes ahead of just holding, or less than 1 percentage point behind with a worst fall at least a third smaller. Otherwise just holding wins. Changing the rules restarts the test.

Treat this as a systems check and an early signal, not proof. On past data, the trend rule passed this test in only 11% of 12-month periods (dual momentum 24%), because in calm years it simply matches holding. The real evidence is the long backtest plus several years of live record.

## Backtest (Feb 2004 – Nov 2026, USD, 0.25% per buy or sell)

| | Yearly return | Worst fall | Switches |
|---|---:|---:|---:|
| Just hold | 10.5% | −51% | 0 |
| Trend rule (2% band) | 9.5% | −20% | 18 |
| Dual momentum | 8.1% | −22% | 37 |

- **The rules beat holding before 2015 and fell behind after.** From 2004 to 2014 they beat holding. From 2015 to 2026 they lagged: holding made 13.1% a year, the trend rule 8.4%.
- **The band was added after looking at the data.** It was chosen on 14 December 2026, after comparing several versions on this same data, so its result is flattered. Without the band, the 10-month rule made 8.4% a year with a −29% worst fall.
- **Results depend on the average length.** `backtest.json` → `variants` shows lengths from 6 to 12 months, with and without the band.
- **Sharpe ratios don't subtract a risk-free rate.**

## Layout

```
backtest/prices.py        Monthly adjusted closes for SPY, EFA, IEF (Alpha Vantage, pulled 14 Dec 2026)
backtest/fx.py            EUR/USD month-end closes (Alpha Vantage)
backtest/backtest.py      Backtest; writes backtest/backtest.json
bot/paper_step.py         The nightly paper-test maths: JSON in, database writes out
bot/daily_run_prompt.md   The exact instruction the nightly scheduled run follows (embeds paper_step.py)
page/template.html        Monitor page source; build_page.py inserts the backtest data
page/index.html           Built page, published as a Claude artifact
live/trend_bot.py         Real-money trend bot for a Trading 212 Stocks ISA (see live/LIVE.md)
tests/test_project.py     Data checks, same-rule-everywhere checks, paper step, page build
live/test_trend_bot.py    Offline tests of the live bot with a fake broker
```

## Commands

```bash
python3 backtest/backtest.py && python3 build_page.py      # rebuild results and page
python3 -m unittest discover -s tests -v                   # project tests
(cd live && python3 -m unittest -v test_trend_bot.py)      # live bot tests
```

Standard library only. GitHub Actions runs all tests on every push.

## Data notes

The price data was copied from Alpha Vantage's monthly adjusted series. A few months repeat a value exactly: SPY in October and November 2010, IEF from August to October 2010, and EUR/USD in October and November 2013. Those repeats are in Alpha Vantage's own output, not copying errors. All prices come from one source, with no cross-check against a second feed.

## Limits

- Monthly data only. Real fills, spreads and taxes will differ.
- Simulation for learning only. Not financial advice.
