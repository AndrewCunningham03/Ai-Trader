"""Offline tests: a fake Trading 212 and a fake Alpha Vantage. No network.

    python3 -m unittest -v test_trend_bot.py
"""
import copy
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import trend_bot as tb


def months(n, end="2026-11", start_price=100.0, step=1.0):
    y, m = map(int, end.split("-"))
    out = []
    for i in range(n):
        out.append((f"{y:04d}-{m:02d}-28", start_price + step * (n - 1 - i)))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return sorted(out)


class FakeAV:
    def __init__(self, monthly, prices, fx=1.0):
        self.monthly, self.prices, self.rate = monthly, prices, fx

    def monthly_adjusted(self, symbol):
        return self.monthly

    def quote(self, symbol):
        return self.prices[symbol], "2026-12-01"

    def fx(self, frm, to):
        return 1.0 if frm == to else self.rate


class FakeT212:
    """Fills market orders immediately at the given price; removes them from the active list."""

    def __init__(self, env="demo", cash=1000.0, ccy="EUR", prices=None, positions=None,
                 fail_post=None, insufficient_times=0):
        self.env, self.cash, self.ccy = env, cash, ccy
        self.prices = prices or {"VUAG": 100.0, "CBU0": 50.0}
        self.pos = dict(positions or {})
        self.orders, self.next_id, self.posted = {}, 1, []
        self.fail_post, self.insufficient_times = fail_post, insufficient_times

    def summary(self):
        inv = sum(q * self.prices[t] for t, q in self.pos.items())
        return {"currency": self.ccy, "cash": {"availableToTrade": self.cash}, "totalValue": self.cash + inv}

    def positions(self):
        return [{"instrument": {"ticker": t}, "quantity": q, "quantityAvailableForTrading": q,
                 "currentPrice": self.prices[t], "walletImpact": {"currentValue": q * self.prices[t]}}
                for t, q in self.pos.items() if q > 0]

    def active_orders(self):
        return []

    def order(self, oid):
        raise tb.ApiError(404, "not active")

    def place_market(self, ticker, quantity):
        self.posted.append((ticker, quantity))
        if self.fail_post == "timeout":
            raise tb.UnknownOrderState("timed out")
        cost = quantity * self.prices[ticker]
        if quantity > 0 and cost > self.cash:
            raise tb.ApiError(400, '{"code":"InsufficientResources"}')
        if self.insufficient_times:
            self.insufficient_times -= 1
            raise tb.ApiError(400, '{"code":"InsufficientResources"}')
        if quantity < 0 and self.pos.get(ticker, 0) + quantity < -1e-9:
            raise tb.ApiError(400, '{"code":"SellingEquityNotOwned"}')
        self.cash -= cost
        self.pos[ticker] = self.pos.get(ticker, 0) + quantity
        oid = self.next_id
        self.next_id += 1
        return {"id": oid, "status": "FILLED"}


CFG = copy.deepcopy(tb.DEFAULT_CONFIG)
CFG["instruments"]["equity"].update(t212_ticker="VUAG", currency="EUR", av_symbol="VUAG")
CFG["instruments"]["bonds"].update(t212_ticker="CBU0", currency="EUR", av_symbol="CBU0")

UP = months(12, step=1.0)       # rising: last close above average -> equity
DOWN = months(12, step=-1.0)    # falling: last close below average -> bonds
TODAY = dt.date(2026, 12, 1)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self._paths = (tb.STATE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG)
        tb.STATE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG = (
            d / "state.json", d / "trades.csv", d / "alerts.log", d / "STOP", d / "config.json")

    def tearDown(self):
        tb.STATE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG = self._paths
        self.tmp.cleanup()

    def bot(self, t212, monthly=UP, cfg=None, state=None, prices=None):
        av = FakeAV(monthly, prices or {"VUAG": 100.0, "CBU0": 50.0})
        return tb.Bot(copy.deepcopy(cfg or CFG), state if state is not None else {}, t212, av,
                      today=TODAY, sleep=lambda s: None, out=lambda *a: None)


class Signal(unittest.TestCase):
    def test_rising_is_equity(self):
        self.assertEqual(tb.trend_signal(UP, TODAY)["target"], "equity")

    def test_falling_is_bonds(self):
        self.assertEqual(tb.trend_signal(DOWN, TODAY)["target"], "bonds")

    def test_partial_month_ignored(self):
        data = UP + [("2026-12-01", 1.0)]  # a crash in the current, unfinished month
        self.assertEqual(tb.trend_signal(data, TODAY)["target"], "equity")

    def test_stale_data_aborts(self):
        with self.assertRaises(tb.Abort):
            tb.trend_signal(months(12, end="2026-10"), TODAY)

    def test_short_history_aborts(self):
        with self.assertRaises(tb.Abort):
            tb.trend_signal(months(9), TODAY)

    def test_average_is_last_ten(self):
        s = tb.trend_signal(UP, TODAY)
        closes = [p for _, p in UP][-10:]
        self.assertAlmostEqual(s["avg10"], sum(closes) / 10)


class Trading(Base):
    def test_first_buy_respects_budget_and_buffer(self):
        t = FakeT212(cash=1000)
        self.bot(t).run()
        (ticker, qty), = t.posted
        self.assertEqual(ticker, "VUAG")
        self.assertLessEqual(qty * 100, 500 * 0.98 + 1e-9)
        self.assertGreater(qty * 100, 480)

    def test_cash_smaller_than_budget(self):
        t = FakeT212(cash=200)
        self.bot(t).run()
        self.assertLessEqual(t.posted[0][1] * 100, 200)

    def test_switch_sells_then_buys(self):
        t = FakeT212(cash=10, positions={"VUAG": 4.0})
        self.bot(t, monthly=DOWN).run()
        self.assertEqual(t.posted[0], ("VUAG", -4.0))
        self.assertEqual(t.posted[1][0], "CBU0")
        self.assertEqual(t.pos["VUAG"], 0)

    def test_no_switch_no_sell(self):
        t = FakeT212(cash=0, positions={"VUAG": 4.9})
        self.bot(t).run()
        self.assertEqual(t.posted, [])

    def test_once_per_month(self):
        t = FakeT212(cash=1000)
        state = {}
        self.bot(t, state=state).run()
        n = len(t.posted)
        self.assertEqual(self.bot(t, state=state).run(), "done")
        self.assertEqual(len(t.posted), n)

    def test_dry_run_places_nothing(self):
        t = FakeT212(cash=10, positions={"VUAG": 4.0})
        state = {}
        self.bot(t, monthly=DOWN, state=state).run(dry=True)
        self.assertEqual(t.posted, [])
        self.assertNotIn("last_month_done", state)

    def test_insufficient_funds_shrinks_and_retries(self):
        t = FakeT212(cash=1000, insufficient_times=1)
        self.bot(t).run()
        self.assertEqual(len(t.posted), 2)
        self.assertLess(t.posted[1][1], t.posted[0][1])
        self.assertGreater(t.pos["VUAG"], 0)

    def test_timeout_blocks_future_runs(self):
        t = FakeT212(cash=1000, fail_post="timeout")
        state = {}
        with self.assertRaises(tb.UnknownOrderState):
            self.bot(t, state=state).run()
        self.assertIn("pending_unknown", json.loads(tb.STATE.read_text()))
        t.fail_post = None
        with self.assertRaises(tb.Abort):
            self.bot(t, state=json.loads(tb.STATE.read_text())).run()
        self.assertEqual(len(t.posted), 1)  # never re-sent

    def test_price_mismatch_aborts(self):
        t = FakeT212(cash=1000, positions={"VUAG": 1.0})
        with self.assertRaises(tb.Abort):
            self.bot(t, prices={"VUAG": 120.0, "CBU0": 50.0}).run()
        self.assertEqual(t.posted, [])

    def test_stop_file(self):
        tb.STOP_FILE.write_text("")
        t = FakeT212(cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t).run()
        self.assertEqual(t.posted, [])

    def test_gbx_quote_converted(self):
        cfg = copy.deepcopy(CFG)
        cfg["instruments"]["equity"]["currency"] = "GBX"
        t = FakeT212(cash=1000, ccy="GBP", prices={"VUAG": 100.0, "CBU0": 50.0})
        self.bot(t, cfg=cfg, prices={"VUAG": 10000.0, "CBU0": 50.0}).run()  # 10000p = £100
        self.assertAlmostEqual(t.posted[0][1], 4.9, places=2)


class LiveLock(Base):
    def test_live_needs_flag(self):
        t = FakeT212(env="live", cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t, state={"demo_ok": "x"}).run()
        self.assertEqual(t.posted, [])

    def test_live_needs_demo_run(self):
        cfg = copy.deepcopy(CFG)
        cfg["live_enabled"] = True
        t = FakeT212(env="live", cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t, cfg=cfg).run()
        self.assertEqual(t.posted, [])

    def test_demo_run_unlocks_live(self):
        state = {}
        self.bot(FakeT212(cash=1000), state=state).run()
        self.assertIn("demo_ok", state)
        cfg = copy.deepcopy(CFG)
        cfg["live_enabled"] = True
        live = FakeT212(env="live", cash=1000)
        state.pop("last_month_done")
        self.bot(live, cfg=cfg, state=state).run()
        self.assertEqual(len(live.posted), 1)

    def test_env_name_checked(self):
        with self.assertRaises(tb.Abort):
            tb.T212("real", "k", "s")


if __name__ == "__main__":
    unittest.main()
