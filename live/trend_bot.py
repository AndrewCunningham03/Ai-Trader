#!/usr/bin/env python3
"""Trend-rule bot for a Trading 212 Invest account.

Rule (same as the paper test): on the first run of each month, look at the S&P 500's
(SPY's) last completed month-end close. If it is above its 10-month average, hold an
S&P 500 UCITS ETF; otherwise hold a US Treasury 7-10 year UCITS ETF.

Real money is at risk. Read LIVE.md first. Standard library only.

    python3 trend_bot.py setup       # find the two ETFs on Trading 212, check prices
    python3 trend_bot.py status      # signal, account, positions; places nothing
    python3 trend_bot.py run --dry-run
    python3 trend_bot.py run         # the monthly job (cron)
"""
import argparse
import base64
import csv
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
STATE = HERE / "state.json"
TRADES = HERE / "trades.csv"
ALERTS = HERE / "alerts.log"
STOP_FILE = HERE / "STOP"

DEFAULT_CONFIG = {
    "budget": 500,                 # most the bot may have invested, in account currency
    "cash_buffer": 0.02,           # keep 2% back so price moves can't make a buy fail
    "quantity_decimals": 2,        # fractional shares, rounded down
    "max_price_gap": 0.03,         # abort if quote and Trading 212 price differ by more
    "live_enabled": False,         # must be set true by hand before live trading
    "signal_symbol": "SPY",
    "instruments": {
        "equity": {"isin": "IE00BFMXXD54", "must_contain": ["S&P 500"],
                   "av_symbol": "VUAG.LON", "t212_ticker": None, "currency": None},
        "bonds": {"isin": "IE00B3VWN518", "must_contain": ["Treasury", "7-10"],
                  "av_symbol": "CBU0.LON", "t212_ticker": None, "currency": None},
    },
}


class Abort(Exception):
    """Stop the run without trading. The message is written to alerts.log."""


class UnknownOrderState(Abort):
    """An order may or may not exist. Never retry automatically."""


# --------------------------------------------------------------------------- helpers

def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return json.loads(json.dumps(default))


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def alert(msg):
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    print("ALERT:", msg, file=sys.stderr)
    with ALERTS.open("a") as f:
        f.write(line + "\n")


def round_down(x, decimals):
    f = 10 ** decimals
    return math.floor(x * f + 1e-9) / f


# --------------------------------------------------------------------------- APIs

class Http:
    def __init__(self, opener=None):
        self.opener = opener or urllib.request.urlopen

    def request(self, url, method="GET", headers=None, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with self.opener(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            return resp.status, dict(resp.headers), (json.loads(raw) if raw.strip() else None)


class T212:
    def __init__(self, env, key, secret, http=None, sleep=time.sleep):
        if env not in ("demo", "live"):
            raise Abort(f"T212_ENV must be demo or live, not {env!r}")
        self.env = env
        self.base = f"https://{env}.trading212.com/api/v0"
        token = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}"}
        self.http = http or Http()
        self.sleep = sleep

    def _call(self, path, method="GET", body=None, retry_on_429=True):
        url = self.base + path
        try:
            return self.http.request(url, method, self.headers, body)[2]
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace") if hasattr(e, "read") else ""
            if e.code == 429 and retry_on_429 and method == "GET":
                self.sleep(10)
                return self._call(path, method, body, retry_on_429=False)
            raise ApiError(e.code, text) from None

    def summary(self):
        return self._call("/equity/account/summary")

    def positions(self):
        return self._call("/equity/positions") or []

    def instruments(self):
        return self._call("/equity/metadata/instruments") or []

    def active_orders(self):
        return self._call("/equity/orders") or []

    def order(self, order_id):
        return self._call(f"/equity/orders/{order_id}")

    def place_market(self, ticker, quantity):
        """POST is not idempotent: a timeout here means the order MAY exist."""
        try:
            return self._call("/equity/orders/market", "POST",
                              {"ticker": ticker, "quantity": quantity, "extendedHours": False},
                              retry_on_429=False)
        except ApiError as e:
            if e.code >= 500:  # server error: the order may still have gone through
                raise UnknownOrderState(f"Server error placing {quantity} {ticker} ({e}). "
                                        "Check the Trading 212 app, then delete pending_unknown in state.json.") from None
            raise
        except Exception as e:  # timeout, connection reset, bad JSON...
            raise UnknownOrderState(
                f"Order for {quantity} {ticker} may or may not have been placed ({e}). "
                "Check the Trading 212 app, then delete pending_unknown in state.json.") from None


class ApiError(Exception):
    def __init__(self, code, text):
        super().__init__(f"HTTP {code}: {text[:300]}")
        self.code, self.text = code, text


class AlphaVantage:
    def __init__(self, key, http=None):
        self.key, self.http = key, http or Http()

    def _get(self, **params):
        params["apikey"] = self.key
        url = "https://www.alphavantage.co/query?" + urllib.parse.urlencode(params)
        data = self.http.request(url)[2]
        if not isinstance(data, dict) or any(k in data for k in ("Note", "Information", "Error Message")):
            raise Abort(f"Alpha Vantage refused {params.get('function')}: {str(data)[:200]}")
        return data

    def monthly_adjusted(self, symbol):
        d = self._get(function="TIME_SERIES_MONTHLY_ADJUSTED", symbol=symbol)
        rows = d.get("Monthly Adjusted Time Series") or {}
        return sorted((day, float(v["5. adjusted close"])) for day, v in rows.items())

    def quote(self, symbol):
        q = self._get(function="GLOBAL_QUOTE", symbol=symbol).get("Global Quote") or {}
        if not q.get("05. price"):
            raise Abort(f"No quote for {symbol}")
        return float(q["05. price"]), q.get("07. latest trading day")

    def fx(self, frm, to):
        if frm == to:
            return 1.0
        r = self._get(function="CURRENCY_EXCHANGE_RATE", from_currency=frm, to_currency=to)
        return float(r["Realtime Currency Exchange Rate"]["5. Exchange Rate"])


# --------------------------------------------------------------------------- rule

def trend_signal(monthly, today):
    """monthly: sorted [(YYYY-MM-DD, adjusted close)]. Uses completed months only."""
    this_month = today.strftime("%Y-%m")
    done = [(d, p) for d, p in monthly if d[:7] < this_month]
    if len(done) < 10:
        raise Abort("Fewer than 10 completed months of signal data")
    prev = (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    if done[-1][0][:7] != prev:
        raise Abort(f"Signal data is stale: last completed month {done[-1][0][:7]}, expected {prev}")
    close = done[-1][1]
    avg = sum(p for _, p in done[-10:]) / 10
    return {"asof": done[-1][0][:7], "close": close, "avg10": avg,
            "target": "equity" if close > avg else "bonds"}


# --------------------------------------------------------------------------- bot

class Bot:
    def __init__(self, cfg, state, t212, av, today=None, sleep=time.sleep, out=print):
        self.cfg, self.state, self.t212, self.av = cfg, state, t212, av
        self.today = today or dt.date.today()
        self.sleep, self.out = sleep, out

    # -- checks ---------------------------------------------------------------
    def preflight(self):
        if STOP_FILE.exists():
            raise Abort("STOP file present: trading disabled")
        if self.state.get("pending_unknown"):
            raise Abort("An earlier order is in an unknown state: " + self.state["pending_unknown"])
        for k, ins in self.cfg["instruments"].items():
            if not ins.get("t212_ticker"):
                raise Abort(f"Run setup first: no Trading 212 ticker for {k}")
        if self.t212.env == "live":
            if not self.cfg.get("live_enabled"):
                raise Abort("Live trading is not enabled in config.json (live_enabled)")
            if not self.state.get("demo_ok"):
                raise Abort("No successful demo run recorded yet: run against demo first")
        tickers = {i["t212_ticker"] for i in self.cfg["instruments"].values()}
        open_orders = [o for o in self.t212.active_orders() if o.get("ticker") in tickers]
        if open_orders:
            raise Abort(f"Open orders already exist for the bot's ETFs: {[o.get('id') for o in open_orders]}")

    def holdings(self):
        by_ticker = {}
        for p in self.t212.positions():
            t = (p.get("instrument") or {}).get("ticker") or p.get("ticker")
            by_ticker[t] = p
        out = {}
        for k, ins in self.cfg["instruments"].items():
            p = by_ticker.get(ins["t212_ticker"])
            if p and float(p.get("quantity") or 0) > 0:
                out[k] = p
        return out

    def price_in_account_ccy(self, key, account_ccy, held=None):
        ins = self.cfg["instruments"][key]
        price, _ = self.av.quote(ins["av_symbol"])
        if not ins.get("currency"):
            raise Abort(f"Run setup first: no currency recorded for {key}")
        ccy = ins["currency"].upper()
        if ccy == "GBX":
            price, ccy = price / 100, "GBP"
        if held and held.get("currentPrice"):
            t212_px = float(held["currentPrice"])
            if (ins.get("currency") or "").upper() == "GBX":
                t212_px /= 100
            if abs(t212_px / price - 1) > self.cfg["max_price_gap"]:
                raise Abort(f"Price check failed for {key}: quote {price:.4f} vs Trading 212 {t212_px:.4f}")
        return price * self.av.fx(ccy, account_ccy)

    # -- orders -----------------------------------------------------------------
    def wait_filled(self, order_id, timeout_s=180):
        waited = 0
        while waited <= timeout_s:
            try:
                o = self.t212.order(order_id)
            except ApiError as e:
                if e.code == 404:  # no longer active: check positions instead
                    return None
                raise
            st = (o or {}).get("status")
            if st == "FILLED":
                return o
            if st in ("CANCELLED", "REJECTED"):
                raise Abort(f"Order {order_id} was {st}")
            self.sleep(10)
            waited += 10
        raise UnknownOrderState(f"Order {order_id} not filled after {timeout_s}s; check the app")

    def qty_held(self, key):
        p = self.holdings().get(key)
        return float(p["quantity"]) if p else 0.0

    def place(self, key, quantity, dry):
        ticker = self.cfg["instruments"][key]["t212_ticker"]
        side = "SELL" if quantity < 0 else "BUY"
        if dry:
            self.out(f"[dry run] would {side} {abs(quantity)} of {ticker}")
            return None
        self._before = self.qty_held(key)
        self.state["pending_unknown"] = f"{side} {abs(quantity)} {ticker} at {dt.datetime.now().isoformat(timespec='seconds')}"
        save_json(STATE, self.state)
        o = self.t212.place_market(ticker, quantity)
        oid = (o or {}).get("id")
        if oid is None:
            raise UnknownOrderState(f"No order id returned for {side} {ticker}: {o}")
        self.state.pop("pending_unknown", None)
        save_json(STATE, self.state)
        before = self._before
        filled = self.wait_filled(oid) or {}
        # Filled orders drop off the active list, so confirm with positions.
        for _ in range(6):
            now = self.qty_held(key)
            if (quantity < 0 and now <= before + quantity + 1e-6) or (quantity > 0 and now >= before + quantity * 0.99):
                break
            self.sleep(10)
        else:
            raise UnknownOrderState(f"Order {oid} ({side} {abs(quantity)} {ticker}) not visible in positions; check the app")
        self.log_trade(side, ticker, quantity, oid, filled)
        return oid

    def log_trade(self, side, ticker, qty, oid, filled):
        new = not TRADES.exists()
        with TRADES.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "env", "side", "ticker", "quantity", "order_id", "filled_quantity", "filled_value"])
            w.writerow([dt.datetime.now().isoformat(timespec="seconds"), self.t212.env, side, ticker,
                        abs(qty), oid, filled.get("filledQuantity", ""), filled.get("filledValue", "")])

    # -- the monthly job ----------------------------------------------------------------
    def run(self, dry=False, force=False):
        month = self.today.strftime("%Y-%m")
        if self.state.get("last_month_done") == month and not force:
            self.out(f"Already acted for {month}; nothing to do.")
            return "done"
        self.preflight()
        sig = trend_signal(self.av.monthly_adjusted(self.cfg["signal_symbol"]), self.today)
        self.out(f"Signal ({sig['asof']}): SPY {sig['close']:.2f} vs 10-month average {sig['avg10']:.2f} -> hold {sig['target']}")
        target, other = sig["target"], ("bonds" if sig["target"] == "equity" else "equity")
        held = self.holdings()

        sale_value = 0.0
        if other in held:
            qty = float(held[other].get("quantityAvailableForTrading") or held[other]["quantity"])
            sale_value = float(held[other]["walletImpact"]["currentValue"])
            self.out(f"Switching: selling all {qty} of {other} (about {sale_value:.2f})")
            self.place(other, -qty, dry)
            if not dry:
                self.sleep(5)
                held = self.holdings()
            else:
                held = {k: v for k, v in held.items() if k != other}

        summary = self.t212.summary()
        ccy = summary["currency"]
        cash = float(summary["cash"]["availableToTrade"])
        if dry:
            cash += sale_value
        invested = float(held[target]["walletImpact"]["currentValue"]) if target in held else 0.0
        room = self.cfg["budget"] - invested
        spend = min(room, cash) * (1 - self.cfg["cash_buffer"])
        self.out(f"Account {ccy}: cash {cash:.2f}, in {target} {invested:.2f}, budget {self.cfg['budget']}, will spend {max(spend, 0):.2f}")

        if spend >= 5:
            price = self.price_in_account_ccy(target, ccy, held.get(target))
            qty = round_down(spend / price, self.cfg.get("quantity_decimals", 2))
            for _ in range(3):
                if qty <= 0:
                    break
                try:
                    self.place(target, qty, dry)
                    break
                except ApiError as e:
                    self.state.pop("pending_unknown", None)  # a 4xx reply means no order was created
                    save_json(STATE, self.state)
                    if "Insufficient" in e.text:
                        qty = round_down(qty * 0.95, self.cfg.get("quantity_decimals", 2))
                        continue
                    raise Abort(f"Buy rejected: {e}")
            else:
                raise Abort("Buy kept failing for lack of funds")
        else:
            self.out("Nothing to buy this month.")

        if not dry:
            self.state["last_month_done"] = month
            self.state["last_signal"] = sig
            if self.t212.env == "demo":
                self.state["demo_ok"] = dt.datetime.now().isoformat(timespec="seconds")
            save_json(STATE, self.state)
        return "traded"


# --------------------------------------------------------------------------- CLI

def clients():
    env = os.environ.get("T212_ENV", "demo")
    need = ["T212_API_KEY", "T212_API_SECRET", "ALPHAVANTAGE_KEY"]
    missing = [n for n in need if not os.environ.get(n)]
    if missing:
        raise Abort("Missing environment variables: " + ", ".join(missing))
    return (T212(env, os.environ["T212_API_KEY"], os.environ["T212_API_SECRET"]),
            AlphaVantage(os.environ["ALPHAVANTAGE_KEY"]))


def cmd_setup(cfg, t212, av):
    found = {}
    for ins in t212.instruments():
        found.setdefault(ins.get("isin"), []).append(ins)
    for key, want in cfg["instruments"].items():
        matches = [m for m in found.get(want["isin"], [])
                   if all(w.lower() in (m.get("name", "") + " " + m.get("shortName", "")).lower()
                          for w in want["must_contain"])]
        print(f"\n{key}: ISIN {want['isin']}")
        if not matches:
            raise Abort(f"No Trading 212 instrument matches {want['isin']} and {want['must_contain']}")
        for i, m in enumerate(matches):
            print(f"  [{i}] {m.get('ticker')}  {m.get('name')}  currency {m.get('currencyCode')}")
        pick = matches[0]
        if len(matches) > 1:
            pick = matches[int(input("  Which listing? number: "))]
        want["t212_ticker"], want["currency"] = pick.get("ticker"), pick.get("currencyCode")
        px, day = av.quote(want["av_symbol"])
        print(f"  Alpha Vantage {want['av_symbol']}: {px} ({day}). Check this matches the price in the "
              f"Trading 212 app for {pick.get('ticker')} (allowing for pence vs pounds).")
    save_json(CONFIG, cfg)
    print("\nSaved config.json. live_enabled stays false until you change it by hand.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["setup", "status", "run"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="act even if this month is already done")
    a = ap.parse_args()
    cfg = load_json(CONFIG, DEFAULT_CONFIG)
    state = load_json(STATE, {})
    try:
        t212, av = clients()
        print(f"Environment: {t212.env.upper()}")
        if a.command == "setup":
            return cmd_setup(cfg, t212, av)
        bot = Bot(cfg, state, t212, av)
        if a.command == "status":
            sig = trend_signal(av.monthly_adjusted(cfg["signal_symbol"]), bot.today)
            print(json.dumps({"signal": sig, "summary": t212.summary(), "holdings": bot.holdings(),
                              "state": state}, indent=2, default=str))
            return
        bot.run(dry=a.dry_run, force=a.force)
    except Abort as e:
        alert(str(e))
        sys.exit(2)
    except ApiError as e:
        alert(f"Trading 212 error: {e}")
        sys.exit(3)


if __name__ == "__main__":
    main()
