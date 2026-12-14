"""Offline tests: a fake Trading 212 and a fake Alpha Vantage. No network.

    python3 -m unittest -v test_trend_bot.py
"""
import copy
import datetime as dt
import io
import json
import tempfile
import unittest
import urllib.error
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
    def __init__(self, monthly, prices, fail_quote=False):
        self.monthly, self.prices, self.fail_quote = monthly, prices, fail_quote
        self.calls = 0

    def monthly_adjusted(self, symbol):
        self.calls += 1
        return self.monthly

    def quote(self, symbol):
        self.calls += 1
        if self.fail_quote:
            raise tb.Abort("Alpha Vantage refused GLOBAL_QUOTE: rate limit")
        return self.prices[symbol], "2026-12-01"


class FakeT212:
    """Fills market orders immediately; filled orders leave the active list (404 on GET)."""

    def __init__(self, env="demo", cash=1000.0, ccy="GBP", prices=None, positions=None,
                 post_error=None, insufficient_times=0, cash_lag=0, locked=None, history_error=False):
        self.env, self.cash, self.ccy = env, cash, ccy
        self.prices = prices or {"VUAG": 100.0, "CU01": 50.0}
        self.pos = dict(positions or {})
        self.locked = locked or {}
        self.next_id, self.posted, self.history = 1, [], {}
        self.post_error, self.insufficient_times = post_error, insufficient_times
        self.cash_lag, self.pending_cash, self.history_error = cash_lag, 0.0, history_error

    def summary(self):
        if self.pending_cash and self.cash_lag <= 0:
            self.cash += self.pending_cash
            self.pending_cash = 0.0
        self.cash_lag -= 1
        return {"currency": self.ccy, "cash": {"availableToTrade": self.cash}}

    def positions(self):
        return [{"instrument": {"ticker": t}, "quantity": q,
                 "quantityAvailableForTrading": q - self.locked.get(t, 0),
                 "currentPrice": self.prices[t], "walletImpact": {"currentValue": q * self.prices[t]}}
                for t, q in self.pos.items() if q > 1e-9]

    def active_orders(self):
        return []

    def order(self, oid):
        raise tb.ApiError(404, "not found")

    def order_history(self, ticker):
        if self.history_error:
            raise tb.ApiError(500, "boom")
        return [{"order": {"id": i, "status": "FILLED"}, "fill": {"price": p}}
                for i, (t, p) in self.history.items() if t == ticker]

    def place_market(self, ticker, quantity):
        self.posted.append((ticker, quantity))
        if self.post_error:
            raise self.post_error
        cost = quantity * self.prices[ticker]
        if quantity > 0 and (cost > self.cash or self.insufficient_times):
            self.insufficient_times = max(0, self.insufficient_times - 1)
            raise tb.ApiError(400, '{"code":"InsufficientResources"}')
        if quantity < 0 and self.pos.get(ticker, 0) + quantity < -1e-9:
            raise tb.ApiError(400, '{"code":"SellingEquityNotOwned"}')
        if quantity < 0 and self.cash_lag:
            self.pending_cash += -cost
        else:
            self.cash -= cost
        self.pos[ticker] = self.pos.get(ticker, 0) + quantity
        oid = self.next_id
        self.next_id += 1
        self.history[oid] = (ticker, self.prices[ticker])
        return {"id": oid, "status": "NEW"}


CFG = copy.deepcopy(tb.DEFAULT_CONFIG)
CFG["instruments"]["equity"].update(t212_ticker="VUAG", currency="GBP", av_symbol="VUAG", quote_scale=1.0, price_ref=100.0)
CFG["instruments"]["bonds"].update(t212_ticker="CU01", currency="GBP", av_symbol="CU01", quote_scale=1.0, price_ref=50.0)
CFG["budget"] = 500

UP = months(14, step=5.0)       # rising strongly: well above the average -> equity
DOWN = months(14, step=-5.0)    # falling strongly: well below -> bonds
TODAY = dt.date(2026, 12, 1)    # a Tuesday


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self._saved = (tb.HERE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG)
        tb.HERE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG = d, d / "trades.csv", d / "alerts.log", d / "STOP", d / "config.json"

    def tearDown(self):
        tb.HERE, tb.TRADES, tb.ALERTS, tb.STOP_FILE, tb.CONFIG = self._saved
        self.tmp.cleanup()

    def bot(self, t212, monthly=UP, cfg=None, state=None, prices=None, today=TODAY, demo_state=None, av=None):
        av = av or FakeAV(monthly, prices or {"VUAG": 100.0, "CU01": 50.0})
        return tb.Bot(copy.deepcopy(cfg or CFG), state if state is not None else {}, t212, av,
                      today=today, sleep=lambda s: None, out=lambda *a: None, demo_state=demo_state)


class Signal(unittest.TestCase):
    def test_rising_is_equity(self):
        self.assertEqual(tb.trend_signal(UP, TODAY)["target"], "equity")

    def test_falling_is_bonds(self):
        self.assertEqual(tb.trend_signal(DOWN, TODAY)["target"], "bonds")

    def test_partial_month_ignored(self):
        self.assertEqual(tb.trend_signal(UP + [("2026-12-01", 1.0)], TODAY)["target"], "equity")

    def test_stale_data_aborts(self):
        with self.assertRaises(tb.Abort):
            tb.trend_signal(months(14, end="2026-10"), TODAY)

    def test_short_history_aborts(self):
        with self.assertRaises(tb.Abort):
            tb.trend_signal(months(9), TODAY)

    def test_band_keeps_previous_choice(self):
        # long rise (in), then a dip to just under the average but inside the 2% band: stay in
        data = months(20, step=2.0)
        closes = [p for _, p in data]
        avg = sum(closes[-10:-1] + [closes[-1]]) / 10
        dipped = data[:-1] + [(data[-1][0], avg * 0.99)]
        self.assertEqual(tb.trend_signal(dipped, TODAY)["target"], "equity")
        crashed = data[:-1] + [(data[-1][0], avg * 0.90)]
        self.assertEqual(tb.trend_signal(crashed, TODAY)["target"], "bonds")

    def test_band_function(self):
        self.assertTrue(tb.band_in(101, 100, None))
        self.assertFalse(tb.band_in(99, 100, None))
        self.assertTrue(tb.band_in(99, 100, True))     # inside band: keep
        self.assertFalse(tb.band_in(101, 100, False))  # inside band: keep
        self.assertTrue(tb.band_in(103, 100, False))
        self.assertFalse(tb.band_in(97, 100, True))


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
        self.bot(t, monthly=DOWN, state={"bot_cash": 10.0}).run()
        self.assertEqual(t.posted[0], ("VUAG", -4.0))
        self.assertEqual(t.posted[1][0], "CU01")
        self.assertAlmostEqual(t.posted[1][1], round(410 * 0.98 / 50 - 0.005, 2), places=2)

    def test_no_switch_no_sell(self):
        t = FakeT212(cash=0, positions={"VUAG": 4.9})
        self.bot(t, state={"bot_cash": 0.0}).run()
        self.assertEqual(t.posted, [])

    def test_once_per_month(self):
        t = FakeT212(cash=1000)
        state = {}
        self.bot(t, state=state).run()
        n = len(t.posted)
        self.assertEqual(self.bot(t, state=state).run(), "done")
        self.assertEqual(len(t.posted), n)

    def test_weekend_and_late_month_do_nothing(self):
        t = FakeT212(cash=1000)
        self.assertEqual(self.bot(t, today=dt.date(2026, 12, 5)).run(), "window")   # Saturday
        self.assertEqual(self.bot(t, today=dt.date(2026, 12, 15)).run(), "window")  # mid-month
        self.assertEqual(t.posted, [])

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

    def test_quote_failure_before_any_order(self):
        t = FakeT212(cash=10, positions={"VUAG": 4.0})
        av = FakeAV(DOWN, {}, fail_quote=True)
        with self.assertRaises(tb.Abort):
            self.bot(t, av=av).run()
        self.assertEqual(t.posted, [])  # nothing sold

    def test_unit_mismatch_aborts_first_buy(self):
        t = FakeT212(cash=100000)
        with self.assertRaises(tb.Abort):
            self.bot(t, prices={"VUAG": 1.0, "CU01": 50.0}).run()  # pence vs pounds slip
        self.assertEqual(t.posted, [])

    def test_only_spends_bots_cash(self):
        # position fell to 300; you have 5,000 of your own cash; bot's cash is 0
        t = FakeT212(cash=5000, positions={"VUAG": 3.0})
        self.bot(t, state={"bot_cash": 0.0}).run()
        self.assertEqual(t.posted, [])

    def test_sale_cash_lag(self):
        t = FakeT212(cash=0, positions={"VUAG": 4.0}, cash_lag=100)
        state = {"bot_cash": 0.0}
        with self.assertRaises(tb.Abort):
            self.bot(t, monthly=DOWN, state=state).run()
        self.assertEqual(t.posted, [("VUAG", -4.0)])
        self.assertNotIn("last_month_done", state)
        t.cash_lag = 0  # proceeds arrive
        state2 = json.loads((tb.HERE / "state.demo.json").read_text())
        self.bot(t, monthly=DOWN, state=state2).run()
        self.assertEqual(t.posted[-1][0], "CU01")

    def test_locked_shares_abort(self):
        t = FakeT212(cash=0, positions={"VUAG": 4.0}, locked={"VUAG": 1.0})
        with self.assertRaises(tb.Abort):
            self.bot(t, monthly=DOWN).run()
        self.assertEqual(t.posted, [])

    def test_account_currency_checked(self):
        t = FakeT212(cash=1000, ccy="EUR")
        with self.assertRaises(tb.Abort):
            self.bot(t).run()
        self.assertEqual(t.posted, [])

    def test_stop_file(self):
        tb.STOP_FILE.write_text("")
        t = FakeT212(cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t).run()
        self.assertEqual(t.posted, [])

    def test_ambiguous_post_blocks_future_runs(self):
        t = FakeT212(cash=1000, post_error=tb.UnknownOrderState("timed out"))
        with self.assertRaises(tb.UnknownOrderState):
            self.bot(t).run()
        state = json.loads((tb.HERE / "state.demo.json").read_text())
        self.assertIn("pending_unknown", state)
        t.post_error = None
        with self.assertRaises(tb.Abort):
            self.bot(t, state=state).run()
        self.assertEqual(len(t.posted), 1)  # never re-sent

    def test_refused_sell_clears_pending(self):
        t = FakeT212(cash=0, positions={"VUAG": 4.0}, post_error=tb.ApiError(400, '{"code":"InstrumentNotFound"}'))
        state = {}
        with self.assertRaises(tb.ApiError):
            self.bot(t, monthly=DOWN, state=state).run()
        self.assertNotIn("pending_unknown", state)

    def test_error_after_order_is_unknown_not_rejected(self):
        t = FakeT212(cash=1000, history_error=True)
        t.positions_orig = t.positions
        calls = {"n": 0}

        def flaky_positions():
            calls["n"] += 1
            if calls["n"] > 2:
                raise tb.Abort("Network error on GET /equity/positions")
            return t.positions_orig()
        t.positions = flaky_positions
        with self.assertRaises(tb.UnknownOrderState):
            self.bot(t).run()
        self.assertEqual(len(t.posted), 1)


class LiveLock(Base):
    def test_live_needs_flag(self):
        t = FakeT212(env="live", cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t, demo_state={"demo_ok": "x"}).run()
        self.assertEqual(t.posted, [])

    def test_live_needs_demo_buy(self):
        cfg = copy.deepcopy(CFG)
        cfg["live_enabled"] = True
        t = FakeT212(env="live", cash=1000)
        with self.assertRaises(tb.Abort):
            self.bot(t, cfg=cfg, demo_state={}).run()
        self.assertEqual(t.posted, [])

    def test_demo_then_live_same_month(self):
        demo_state = {}
        self.bot(FakeT212(cash=1000), state=demo_state).run()
        self.assertIn("demo_ok", demo_state)
        cfg = copy.deepcopy(CFG)
        cfg["live_enabled"] = True
        live = FakeT212(env="live", cash=1000)
        self.bot(live, cfg=cfg, state={}, demo_state=demo_state).run()  # separate state: not blocked
        self.assertEqual(len(live.posted), 1)

    def test_demo_without_buy_does_not_unlock(self):
        state = {"bot_cash": 0.0}
        self.bot(FakeT212(cash=0, positions={"VUAG": 5.0}), state=state).run()
        self.assertNotIn("demo_ok", state)

    def test_env_name_checked(self):
        with self.assertRaises(tb.Abort):
            tb.T212("real", "k", "s")


class Http408(unittest.TestCase):
    def _t212(self, code):
        class H:
            def request(self, url, method="GET", headers=None, body=None):
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b"{}"))
        return tb.T212("demo", "k", "s", http=H(), throttle=tb.Throttle(sleep=lambda s: None))

    def test_408_and_5xx_are_unknown(self):
        for code in (408, 500, 502, 504):
            with self.assertRaises(tb.UnknownOrderState):
                self._t212(code).place_market("VUAG", 1)

    def test_400_is_refusal(self):
        with self.assertRaises(tb.ApiError):
            self._t212(400).place_market("VUAG", 1)


class ThrottleTest(unittest.TestCase):
    def test_spacing(self):
        now = [0.0]
        slept = []
        th = tb.Throttle(clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
        th.wait("summary", 5.5)
        th.wait("summary", 5.5)
        self.assertAlmostEqual(slept[0], 5.5)


if __name__ == "__main__":
    unittest.main()
