#!/usr/bin/env python3
"""Trend-rule bot for a Trading 212 Stocks ISA (or Invest) account, in GBP.

Rule (same as the paper test): once a month, compare SPY's last completed month-end close
with its 10-month average. Switch to the S&P 500 UCITS ETF when the close is more than 2%
above the average, to the US Treasury 7-10y UCITS ETF when more than 2% below; inside the
band, keep the previous choice.

Real money is at risk. Read LIVE.md first. Standard library only; Linux/macOS (uses fcntl).

    python3 trend_bot.py setup       # find the two ETFs, calibrate prices against the app
    python3 trend_bot.py status      # signal, account, positions; places nothing
    python3 trend_bot.py run --dry-run
    python3 trend_bot.py run         # the monthly job (cron)
"""
import argparse
import base64
import csv
import datetime as dt
import fcntl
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
TRADES = HERE / "trades.csv"
ALERTS = HERE / "alerts.log"
STOP_FILE = HERE / "STOP"
LOCK = HERE / "bot.lock"
BAND = 0.02


def state_path(env):
    return HERE / f"state.{env}.json"


DEFAULT_CONFIG = {
    "account_currency": "GBP",
    "budget": 430,                 # most the bot may have invested, in account currency
    "cash_buffer": 0.02,           # keep 2% back so price moves can't make a buy fail
    "min_spend": 20,               # skip top-ups smaller than this
    "quantity_decimals": 2,        # fractional shares, rounded down
    "max_price_drift": 0.15,       # abort if a quote moved more than this since the last fill/setup
    "max_fill_gap": 0.10,          # alert if a buy's value differs this much from plan
    "act_until_day": 7,            # only act in the first N days of the month (unless --force)
    "live_enabled": False,         # must be set true by hand before live trading
    "signal_symbol": "SPY",
    "instruments": {
        "equity": {"isin": "IE00BFMXXD54", "must_contain": ["S&P 500"], "av_symbol": "VUAG.LON",
                   "t212_ticker": None, "currency": None, "quote_scale": None, "price_ref": None},
        "bonds": {"isin": "IE00B3VWN518", "must_contain": ["7-10"], "av_symbol": "CU01.LON",
                  "t212_ticker": None, "currency": None, "quote_scale": None, "price_ref": None},
    },
}


class Abort(Exception):
    """Stop without trading further. The message goes to alerts.log."""


class UnknownOrderState(Abort):
    """An order may or may not exist. Never retry automatically."""


class ApiError(Exception):
    def __init__(self, code, text):
        super().__init__(f"HTTP {code}: {text[:300]}")
        self.code, self.text = code, text


# --------------------------------------------------------------------------- helpers

def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return json.loads(json.dumps(default))
    except json.JSONDecodeError as e:
        raise Abort(f"{path.name} is corrupt ({e}); fix or restore it by hand") from None


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        f.write(json.dumps(data, indent=2))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def alert(msg):
    print("ALERT:", msg, file=sys.stderr)
    with ALERTS.open("a") as f:
        f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}\n")


def round_down(x, decimals):
    f = 10 ** decimals
    return math.floor(x * f + 1e-9) / f


class Throttle:
    """Space calls per key so documented rate limits are never hit."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.last, self.clock, self.sleep = {}, clock, sleep

    def wait(self, key, gap):
        now = self.clock()
        due = self.last.get(key, -1e9) + gap
        if now < due:
            self.sleep(due - now)
        self.last[key] = self.clock()


# --------------------------------------------------------------------------- APIs

class Http:
    def request(self, url, method="GET", headers=None, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw.strip() else None


# seconds between calls, from docs.trading212.com
T212_GAPS = {"summary": 5.5, "positions": 1.2, "instruments": 51, "orders": 5.5,
             "order": 1.2, "history": 3.2, "post": 1.5}


class T212:
    def __init__(self, env, key, secret, http=None, throttle=None):
        if env not in ("demo", "live"):
            raise Abort(f"T212_ENV must be demo or live, not {env!r}")
        self.env = env
        self.base = f"https://{env}.trading212.com/api/v0"
        token = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}"}
        self.http = http or Http()
        self.throttle = throttle or Throttle()

    def _get(self, path, key):
        self.throttle.wait(key, T212_GAPS[key])
        try:
            return self.http.request(self.base + path, "GET", self.headers)
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, e.read().decode(errors="replace")) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise Abort(f"Network error on GET {path}: {e!r}") from None

    def summary(self):
        return self._get("/equity/account/summary", "summary")

    def positions(self):
        return self._get("/equity/positions", "positions") or []

    def instruments(self):
        return self._get("/equity/metadata/instruments", "instruments") or []

    def active_orders(self):
        return self._get("/equity/orders", "orders") or []

    def order(self, order_id):
        return self._get(f"/equity/orders/{order_id}", "order")

    def order_history(self, ticker):
        q = urllib.parse.urlencode({"ticker": ticker, "limit": 20})
        return (self._get(f"/equity/history/orders?{q}", "history") or {}).get("items", [])

    def place_market(self, ticker, quantity):
        """Returns the order dict. Raises ApiError only when Trading 212 definitely refused
        the order; anything ambiguous raises UnknownOrderState."""
        self.throttle.wait("post", T212_GAPS["post"])
        body = {"ticker": ticker, "quantity": quantity, "extendedHours": False}
        try:
            return self.http.request(self.base + "/equity/orders/market", "POST", self.headers, body)
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code in (400, 401, 403, 404, 429):  # refused: no order created
                raise ApiError(e.code, text) from None
            raise UnknownOrderState(f"HTTP {e.code} placing {quantity} {ticker}: the order may exist. "
                                    "Check the Trading 212 app.") from None
        except Exception as e:  # timeout, reset, bad JSON
            raise UnknownOrderState(f"{e!r} placing {quantity} {ticker}: the order may exist. "
                                    "Check the Trading 212 app.") from None


class AlphaVantage:
    def __init__(self, key, http=None, throttle=None):
        self.key, self.http = key, http or Http()
        self.throttle = throttle or Throttle()

    def _get(self, **params):
        self.throttle.wait("av", 1.5)  # free key: 1 request/second, 25/day
        params["apikey"] = self.key
        url = "https://www.alphavantage.co/query?" + urllib.parse.urlencode(params)
        try:
            data = self.http.request(url)
        except Exception as e:
            raise Abort(f"Alpha Vantage {params.get('function')} failed: {e!r}") from None
        if not isinstance(data, dict) or any(k in data for k in ("Note", "Information", "Error Message")):
            raise Abort(f"Alpha Vantage refused {params.get('function')}: {str(data)[:200]}")
        return data

    def monthly_adjusted(self, symbol):
        rows = self._get(function="TIME_SERIES_MONTHLY_ADJUSTED", symbol=symbol).get("Monthly Adjusted Time Series") or {}
        return sorted((day, float(v["5. adjusted close"])) for day, v in rows.items())

    def quote(self, symbol):
        q = self._get(function="GLOBAL_QUOTE", symbol=symbol).get("Global Quote") or {}
        if not q.get("05. price"):
            raise Abort(f"No quote for {symbol}")
        return float(q["05. price"]), q.get("07. latest trading day")


# --------------------------------------------------------------------------- rule

def band_in(close, avg, prev_in, band=BAND):
    r = close / avg
    if prev_in is None:
        return r > 1
    if r > 1 + band:
        return True
    if r < 1 - band:
        return False
    return prev_in


def trend_signal(monthly, today, band=BAND):
    """monthly: sorted [(YYYY-MM-DD, adjusted close)]. Completed months only.
    The band state is rebuilt from the whole history, so no saved state is needed."""
    this_month = today.strftime("%Y-%m")
    done = [(d, p) for d, p in monthly if d[:7] < this_month]
    if len(done) < 10:
        raise Abort("Fewer than 10 completed months of signal data")
    prev = (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    if done[-1][0][:7] != prev:
        raise Abort(f"Signal data is stale: last completed month {done[-1][0][:7]}, expected {prev}")
    closes = [p for _, p in done]
    state = None
    for i in range(9, len(closes)):
        state = band_in(closes[i], sum(closes[i - 9:i + 1]) / 10, state, band)
    avg = sum(closes[-10:]) / 10
    return {"asof": done[-1][0][:7], "close": closes[-1], "avg10": avg, "band": band,
            "target": "equity" if state else "bonds"}


# --------------------------------------------------------------------------- bot

class Bot:
    def __init__(self, cfg, state, t212, av, today=None, sleep=time.sleep, out=print, demo_state=None):
        self.cfg, self.state, self.t212, self.av = cfg, state, t212, av
        self.today = today or dt.date.today()
        self.sleep, self.out = sleep, out
        self.demo_state = demo_state if demo_state is not None else {}
        self.state_file = state_path(t212.env)

    def save(self):
        save_json(self.state_file, self.state)

    # -- checks -----------------------------------------------------------------
    def preflight(self):
        if STOP_FILE.exists():
            raise Abort("STOP file present: trading disabled")
        if self.state.get("pending_unknown"):
            raise Abort("An earlier order is in an unknown state: " + self.state["pending_unknown"])
        for k, ins in self.cfg["instruments"].items():
            for f in ("t212_ticker", "currency", "quote_scale", "price_ref"):
                if not ins.get(f):
                    raise Abort(f"Run setup first: {k}.{f} missing in config.json")
        if self.t212.env == "live":
            if not self.cfg.get("live_enabled"):
                raise Abort("Live trading is not enabled in config.json (live_enabled)")
            if not self.demo_state.get("demo_ok"):
                raise Abort("No demo run with a filled buy recorded yet (state.demo.json)")

    def holdings(self):
        by_ticker = {}
        for p in self.t212.positions():
            by_ticker[(p.get("instrument") or {}).get("ticker") or p.get("ticker")] = p
        return {k: by_ticker[ins["t212_ticker"]] for k, ins in self.cfg["instruments"].items()
                if ins["t212_ticker"] in by_ticker and float(by_ticker[ins["t212_ticker"]].get("quantity") or 0) > 0}

    def quote_acct(self, key):
        """Alpha Vantage price converted to account currency, checked against the last known price."""
        ins = self.cfg["instruments"][key]
        raw, day = self.av.quote(ins["av_symbol"])
        px = raw * ins["quote_scale"]
        drift = abs(px / ins["price_ref"] - 1)
        if drift > self.cfg["max_price_drift"]:
            raise Abort(f"{key} quote {px:.4f} is {drift:.0%} from the last known {ins['price_ref']:.4f}: "
                        "check units/currency, then rerun setup")
        return px

    # -- orders -------------------------------------------------------------------
    def confirm_fill(self, key, oid, before_qty, quantity):
        """Wait until the order is filled. Filled orders leave the active list (404),
        so confirm from order history, then positions."""
        ticker = self.cfg["instruments"][key]["t212_ticker"]
        for _ in range(18):  # ~3 minutes
            try:
                st = (self.t212.order(oid) or {}).get("status")
                if st in ("CANCELLED", "REJECTED"):
                    return st, None
            except ApiError as e:
                if e.code != 404:
                    raise
                for item in self.t212.order_history(ticker):
                    o = item.get("order") or {}
                    if o.get("id") == oid:
                        if o.get("status") == "FILLED":
                            return "FILLED", item
                        if o.get("status") in ("CANCELLED", "REJECTED"):
                            return o["status"], None
                now = float((self.holdings().get(key) or {}).get("quantity") or 0)
                if (quantity < 0 and now <= before_qty + quantity + 1e-6) or (quantity > 0 and now >= before_qty + quantity * 0.99):
                    return "FILLED", None
            self.sleep(10)
        return None, None

    def place(self, key, quantity, dry):
        ticker = self.cfg["instruments"][key]["t212_ticker"]
        side = "SELL" if quantity < 0 else "BUY"
        if dry:
            self.out(f"[dry run] would {side} {abs(quantity)} of {ticker}")
            return None
        before = float((self.holdings().get(key) or {}).get("quantity") or 0)
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        self.state["pending_unknown"] = f"{side} {abs(quantity)} {ticker} sent at {stamp}"
        self.save()
        try:
            o = self.t212.place_market(ticker, quantity)
        except ApiError:
            self.state.pop("pending_unknown", None)  # refused: no order exists
            self.save()
            raise
        oid = (o or {}).get("id")
        if oid is None:
            raise UnknownOrderState(f"No order id returned for {side} {ticker}: {o}")
        self.state["pending_unknown"] = f"{side} {abs(quantity)} {ticker} order {oid} placed at {stamp}; not yet confirmed"
        self.save()
        try:
            status, item = self.confirm_fill(key, oid, before, quantity)
        except Exception as e:
            raise UnknownOrderState(f"Order {oid} placed but confirming it failed ({e!r}); check the app") from None
        if status != "FILLED":
            raise UnknownOrderState(f"Order {oid} ({side} {abs(quantity)} {ticker}) status {status}; check the app")
        self.state.pop("pending_unknown", None)
        self.save()
        fill = (item or {}).get("fill") or {}
        self.log_trade(side, ticker, quantity, oid, fill.get("price", ""))
        return oid

    def log_trade(self, side, ticker, qty, oid, price):
        new = not TRADES.exists()
        with TRADES.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "env", "side", "ticker", "quantity", "order_id", "fill_price"])
            w.writerow([dt.datetime.now().isoformat(timespec="seconds"), self.t212.env, side, ticker, abs(qty), oid, price])

    # -- the monthly job ------------------------------------------------------------------
    def run(self, dry=False, force=False):
        month = self.today.strftime("%Y-%m")
        if self.state.get("last_month_done") == month and not force:
            self.out(f"Already acted for {month}; nothing to do.")
            return "done"
        if not force and (self.today.weekday() >= 5 or self.today.day > self.cfg["act_until_day"]):
            self.out("Outside the trading window (weekdays, first days of the month); nothing to do.")
            return "window"
        self.preflight()
        summary = self.t212.summary()
        ccy = summary["currency"]
        if ccy != self.cfg["account_currency"]:
            raise Abort(f"Account currency is {ccy}, config expects {self.cfg['account_currency']}")
        tickers = {i["t212_ticker"] for i in self.cfg["instruments"].values()}
        if any(o.get("ticker") in tickers for o in self.t212.active_orders()):
            raise Abort("Open orders already exist for the bot's ETFs")

        # All outside data first, so a throttled request can never strand money mid-switch.
        sig = trend_signal(self.av.monthly_adjusted(self.cfg["signal_symbol"]), self.today)
        target = sig["target"]
        other = "bonds" if target == "equity" else "equity"
        price = self.quote_acct(target)
        self.out(f"Signal ({sig['asof']}): SPY {sig['close']:.2f} vs 10-month average {sig['avg10']:.2f} "
                 f"({sig['close'] / sig['avg10'] - 1:+.1%}, band ±{sig['band']:.0%}) -> hold {target}")

        if "bot_cash" not in self.state:
            self.state["bot_cash"] = float(self.cfg["budget"])  # first run: the budget is the bot's money
        if self.state.get("awaiting_proceeds"):  # a sale from an earlier run that settled late
            self.state["bot_cash"] += self.state.pop("awaiting_proceeds")
        held = self.holdings()

        if other in held:
            p = held[other]
            avail, total = float(p.get("quantityAvailableForTrading") or 0), float(p["quantity"])
            if avail + 1e-9 < total:
                raise Abort(f"Only {avail} of {total} {other} can be sold (pie or locked shares)")
            sale_value = float(p["walletImpact"]["currentValue"])
            self.out(f"Switching: selling all {total} of {other} (about {sale_value:.2f} {ccy})")
            cash_before = float(summary["cash"]["availableToTrade"])
            self.place(other, -total, dry)
            if dry:
                cash_now = cash_before + sale_value
            else:
                for _ in range(24):  # proceeds can take a moment to show as tradable cash
                    cash_now = float(self.t212.summary()["cash"]["availableToTrade"])
                    if cash_now >= cash_before + 0.97 * sale_value:
                        break
                    self.sleep(1)
                else:
                    credited = max(0.0, cash_now - cash_before)
                    self.state["bot_cash"] += credited
                    self.state["awaiting_proceeds"] = max(0.0, sale_value - credited)
                    self.save()
                    raise Abort("Sale proceeds not yet available to trade; the next run will buy")
                self.state["bot_cash"] += cash_now - cash_before
                self.save()
            held = {k: v for k, v in held.items() if k != other} if dry else self.holdings()
            summary = {"cash": {"availableToTrade": cash_now}}

        cash = float(summary["cash"]["availableToTrade"])
        invested = float(held[target]["walletImpact"]["currentValue"]) if target in held else 0.0
        bot_cash = self.state["bot_cash"]
        spend = min(self.cfg["budget"] - invested, bot_cash, cash) * (1 - self.cfg["cash_buffer"])
        self.out(f"Account {ccy}: tradable cash {cash:.2f}, bot's cash {bot_cash:.2f}, in {target} {invested:.2f}, "
                 f"budget {self.cfg['budget']}, will spend {max(spend, 0):.2f}")

        if spend >= self.cfg["min_spend"]:
            qty = round_down(spend / price, self.cfg["quantity_decimals"])
            if qty * price > self.cfg["budget"] * 1.05:
                raise Abort(f"Refusing order worth {qty * price:.2f}: above budget")
            for _ in range(3):
                try:
                    self.place(target, qty, dry)
                    break
                except ApiError as e:
                    if "Insufficient" in e.text and qty > 0:
                        qty = round_down(qty * 0.95, self.cfg["quantity_decimals"])
                        continue
                    raise Abort(f"Buy refused: {e}")
            else:
                raise Abort("Buy kept failing for lack of funds")
            if not dry:
                pos = self.holdings().get(target) or {}
                value = float((pos.get("walletImpact") or {}).get("currentValue") or 0) - invested
                self.state["bot_cash"] = max(0.0, bot_cash - value)
                ins = self.cfg["instruments"][target]
                if pos.get("currentPrice"):
                    ins["price_ref"] = float(pos["currentPrice"]) * ins.get("t212_scale", 1)
                    save_json(CONFIG, self.cfg)
                if abs(value / (qty * price) - 1) > self.cfg["max_fill_gap"]:
                    alert(f"Buy value {value:.2f} differs from plan {qty * price:.2f}: check the app")
                if self.t212.env == "demo":
                    self.state["demo_ok"] = dt.datetime.now().isoformat(timespec="seconds")
        else:
            self.out("Nothing to buy this month.")

        if not dry:
            self.state["last_month_done"] = month
            self.state["last_signal"] = sig
            self.save()
        return "traded"


# --------------------------------------------------------------------------- CLI

def clients():
    env = os.environ.get("T212_ENV", "demo")
    missing = [n for n in ("T212_API_KEY", "T212_API_SECRET", "ALPHAVANTAGE_KEY") if not os.environ.get(n)]
    if missing:
        raise Abort("Missing environment variables: " + ", ".join(missing))
    return (T212(env, os.environ["T212_API_KEY"], os.environ["T212_API_SECRET"]),
            AlphaVantage(os.environ["ALPHAVANTAGE_KEY"]))


def cmd_setup(cfg, t212, av, ask=input):
    acct = cfg["account_currency"]
    found = {}
    for ins in t212.instruments():
        found.setdefault(ins.get("isin"), []).append(ins)
    for key, want in cfg["instruments"].items():
        ok_ccy = {"GBP", "GBX"} if acct == "GBP" else {acct}
        matches = [m for m in found.get(want["isin"], [])
                   if (m.get("currencyCode") or "").upper() in ok_ccy
                   and all(w.lower() in (m.get("name", "") + " " + m.get("shortName", "")).lower() for w in want["must_contain"])]
        print(f"\n{key}: ISIN {want['isin']}")
        if not matches:
            raise Abort(f"No {'/'.join(sorted(ok_ccy))} listing on Trading 212 for {want['isin']} {want['must_contain']}")
        for i, m in enumerate(matches):
            print(f"  [{i}] {m.get('ticker')}  {m.get('name')}  {m.get('currencyCode')}")
        pick = matches[0] if len(matches) == 1 else matches[int(ask("  Which listing? number: "))]
        ccy = pick["currencyCode"].upper()
        t212_scale = 0.01 if ccy == "GBX" else 1.0
        raw, day = av.quote(want["av_symbol"])
        app = float(ask(f"  Price of {pick.get('ticker')} in the Trading 212 app, in {acct} (e.g. 106.80): "))
        ratio = raw / app
        if 0.9 < ratio < 1.1:
            scale = 1.0
        elif 90 < ratio < 110:
            scale = 0.01
        else:
            raise Abort(f"Alpha Vantage {want['av_symbol']} {raw} doesn't match the app price {app}: "
                        "wrong listing or currency")
        want.update(t212_ticker=pick["ticker"], currency=ccy, quote_scale=scale, t212_scale=t212_scale,
                    price_ref=raw * scale)
        print(f"  OK: {want['av_symbol']} {raw} ({day}) x {scale} = {raw * scale:.4f} {acct}")
    save_json(CONFIG, cfg)
    print("\nSaved config.json. live_enabled stays false until you change it by hand.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["setup", "status", "run"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="act outside the window / again this month")
    a = ap.parse_args()
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        alert("Another run is in progress; exiting")
        sys.exit(4)
    try:
        cfg = load_json(CONFIG, DEFAULT_CONFIG)
        t212, av = clients()
        print(f"Environment: {t212.env.upper()}")
        if a.command == "setup":
            return cmd_setup(cfg, t212, av)
        state = load_json(state_path(t212.env), {})
        demo_state = state if t212.env == "demo" else load_json(state_path("demo"), {})
        bot = Bot(cfg, state, t212, av, demo_state=demo_state)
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
    except Exception as e:
        alert(f"Unexpected error: {e!r}")
        sys.exit(1)


if __name__ == "__main__":
    main()
