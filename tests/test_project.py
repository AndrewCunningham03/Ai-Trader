"""Repo-wide checks: data integrity, the same rule in all three places, the paper step, page build.

    python3 -m unittest discover -s tests -v
"""
import copy
import datetime as dt
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("backtest", "bot", "live"):
    sys.path.insert(0, str(ROOT / sub))

import backtest as B          # noqa: E402
import paper_step as PS       # noqa: E402
import trend_bot as TB        # noqa: E402
from fx import FX             # noqa: E402
from prices import SERIES     # noqa: E402


class Data(unittest.TestCase):
    def test_months_contiguous_and_aligned(self):
        ms = [m for m, _ in SERIES["SPY"]]
        for k in SERIES:
            self.assertEqual([m for m, _ in SERIES[k]], ms, k)
        for a, b in zip(ms, ms[1:]):
            y, m = map(int, a.split("-"))
            self.assertEqual(b, f"{y + (m == 12)}-{1 if m == 12 else m + 1:02d}")

    def test_monthly_moves_plausible(self):
        limits = {"SPY": 0.20, "EFA": 0.25, "IEF": 0.08}
        for k, rows in SERIES.items():
            for (m0, a), (m1, b) in zip(rows, rows[1:]):
                self.assertLess(abs(b / a - 1), limits[k], f"{k} {m0}->{m1}: {a} -> {b}")

    def test_fx_covers_euro_window(self):
        for m in [m for m, _ in SERIES["SPY"] if "2007-11" <= m <= "2026-11"]:
            self.assertIn(m, FX)
            self.assertTrue(0.8 < FX[m] < 1.7)


class SameRuleEverywhere(unittest.TestCase):
    """The trend rule is written three times (backtest, paper step, live bot). They must agree."""

    def test_backtest_vs_live_vs_paper_every_month(self):
        spy = SERIES["SPY"]
        t = B.Trend()
        for i in range(B.START, B.LAST_FULL + 1):
            bt = t(i)
            month_after = spy[i + 1][0] if i + 1 < len(spy) else "2026-12"
            y, m = map(int, month_after.split("-"))
            today = dt.date(y, m, 1)
            rows = [(f"{mm}-28", p) for mm, p in spy[:i + 1]]
            live = TB.trend_signal(rows, today)["target"]
            self.assertEqual(bt == "SPY", live == "equity", spy[i][0])
            if i >= 12:
                monthly = {s: [[f"{mm}-28", p] for mm, p in SERIES[s][:i + 1]] for s in ("SPY", "EFA", "IEF")}
                sig, _ = PS.signals(monthly, f"{y}-{m:02d}")
                self.assertEqual(sig["trend"], bt, spy[i][0])
                self.assertEqual(sig["dual"], B.pick_dual(i), spy[i][0])

    def test_band_functions_identical(self):
        for close in (95, 97.9, 98.1, 99, 100, 101, 101.9, 102.1, 105):
            for prev in (None, True, False):
                self.assertEqual(B.band_in(close, 100, prev), TB.band_in(close, 100, prev))
                self.assertEqual(B.band_in(close, 100, prev), PS.band_in(close, 100, prev))


def base_input(**kw):
    monthly = {s: [[f"{m}-28", p] for m, p in SERIES[s] if m <= "2026-11"] for s in ("SPY", "EFA", "IEF")}
    inp = {"today": "2026-12-14", "updated": "14 Dec 2026, 21:47", "state": {}, "portfolios": {},
           "quotes": {"SPY": {"price": 700.0, "date": "2026-12-14"}, "EFA": {"price": 98.0, "date": "2026-12-14"},
                      "IEF": {"price": 92.0, "date": "2026-12-14"}},
           "eurusd": 1.08, "dividends": {}, "monthly": monthly}
    inp.update(kw)
    return inp


def apply(out):
    docs = {}
    for w in out["writes"]:
        docs[w["path"]] = w["data"]
    return docs


class PaperStep(unittest.TestCase):
    def test_first_run_opens_three(self):
        out = PS.step(base_input())
        docs = apply(out)
        self.assertEqual(docs["portfolios/hold"]["holding"], "SPY")
        self.assertEqual(docs["portfolios/trend"]["holding"], "SPY")
        self.assertEqual(docs["portfolios/dual"]["holding"], "EFA")
        for pid in ("hold", "trend", "dual"):
            self.assertAlmostEqual(docs["portfolios/" + pid]["valueEUR"], 1995.0, places=1)
            self.assertAlmostEqual(docs["portfolios/" + pid]["value2xEUR"], 1990.0, places=1)
        self.assertEqual(docs["bot/state"]["lastDecisionMonth"], "2026-12")
        self.assertEqual(out["writes"][-1]["path"], "bot/state")  # state written last

    def test_needs_monthly_on_decision_day(self):
        self.assertEqual(PS.step(base_input(monthly=None)), {"needs_monthly": True})

    def test_same_day_rerun_is_idempotent(self):
        first = apply(PS.step(base_input()))
        ports = {k.split("/")[1]: v for k, v in first.items() if k.startswith("portfolios/")}
        again = apply(PS.step(base_input(state=first["bot/state"], portfolios=ports, monthly=None)))
        for pid in ports:
            self.assertEqual(again["portfolios/" + pid]["units"], ports[pid]["units"])

    def test_dividend_reinvested_once(self):
        first = apply(PS.step(base_input()))
        ports = {k.split("/")[1]: v for k, v in first.items() if k.startswith("portfolios/")}
        nxt = dict(today="2026-12-15", state=first["bot/state"], portfolios=copy.deepcopy(ports), monthly=None,
                   quotes={s: {"price": v["price"], "date": "2026-12-15"} for s, v in base_input()["quotes"].items()},
                   dividends={"SPY": [["2026-12-15", 2.0]]})
        out = apply(PS.step(base_input(**nxt)))
        u0, u1 = ports["hold"]["units"], out["portfolios/hold"]["units"]
        self.assertAlmostEqual(u1, u0 * (1 + 2.0 / 700.0))
        self.assertIn("trades/2026-12-15-hold-div-SPY-2026-12-15", out)
        ports2 = {k.split("/")[1]: v for k, v in out.items() if k.startswith("portfolios/")}
        nxt2 = dict(nxt, portfolios=ports2, state=out["bot/state"])
        again = apply(PS.step(base_input(**nxt2)))
        self.assertAlmostEqual(again["portfolios/hold"]["units"], u1)

    def test_switch_charges_costs(self):
        first = apply(PS.step(base_input()))
        ports = {k.split("/")[1]: v for k, v in first.items() if k.startswith("portfolios/")}
        monthly = {s: [[f"{m}-28", p] for m, p in SERIES[s] if m <= "2026-11"] for s in ("SPY", "EFA", "IEF")}
        monthly["SPY"].append(["2026-12-31", 600.0])  # big December drop -> trend goes to bonds in January
        monthly["EFA"].append(["2026-12-31", 98.0])
        monthly["IEF"].append(["2026-12-31", 92.0])
        q = {s: {"price": v["price"], "date": "2027-01-04"} for s, v in base_input()["quotes"].items()}
        q["SPY"]["price"] = 600.0
        out = PS.step(base_input(today="2027-01-04", state=first["bot/state"], portfolios=ports, quotes=q, monthly=monthly))
        docs = apply(out)
        self.assertEqual(docs["portfolios/trend"]["holding"], "IEF")
        before = ports["trend"]["units"] * 600.0 / 1.08
        self.assertAlmostEqual(docs["portfolios/trend"]["valueEUR"], before * (1 - COST2()), places=1)
        self.assertLess(docs["portfolios/trend"]["value2xEUR"], docs["portfolios/trend"]["valueEUR"])

    def test_bad_inputs_rejected(self):
        self.assertIn("error", PS.step(base_input(eurusd=5.0)))
        q = base_input()["quotes"]
        q["EFA"]["date"] = "2026-12-11"
        self.assertIn("error", PS.step(base_input(quotes=q)))
        st = {"prices": {"SPY": {"price": 400.0}}}
        self.assertIn("error", PS.step(base_input(state=st)))

    def test_stale_monthly_rejected(self):
        monthly = {s: [[f"{m}-28", p] for m, p in SERIES[s] if m <= "2026-10"] for s in ("SPY", "EFA", "IEF")}
        self.assertIn("error", PS.step(base_input(monthly=monthly)))


def COST2():
    return 1 - (1 - PS.COST) ** 2


class Build(unittest.TestCase):
    def test_backtest_and_page_reproduce(self):
        committed = (ROOT / "backtest" / "backtest.json").read_text()
        self.assertEqual(json.loads(json.dumps(B.build())), json.loads(committed))
        html = (ROOT / "page" / "index.html").read_text()
        out = subprocess.run([sys.executable, str(ROOT / "build_page.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("<!DOCTYPE html>", html)


if __name__ == "__main__":
    unittest.main()
