#!/usr/bin/env python3
"""Lentera Momentum - predicted.gg paper-trading bot (crypto spot only).

Strategy
--------
- Quotes: Coinbase Exchange public API (ticker + hourly candles), no key.
- Signal: 6-hour momentum for BTC-USD, ETH-USD, SOL-USD.
- Allocation: ~25% of equity to the strongest positive-momentum asset,
  ~10% to the second; cash when every momentum is negative.
- Rebalance only when a position is more than 3% of equity away from target.
- Stop-loss: sell a position that falls 1.5% below its entry price, then
  cool that symbol down for 2 hours.
- Pace guarantee: small ~1%-of-equity round-trip activity trades on a
  schedule so total window fills reach at least 14 before the deadline,
  even in a flat/negative market where the strategy itself stays in cash.
- Every race order is tagged client_order_id = mf1.<COMMIT8>.<n> with a
  monotonic counter persisted in the state file.
- Flatten: sell every position (exact qty from /v1/positions) at
  2026-12-23T11:20Z; no trading after 2026-12-23T11:55Z.

Paper trading only. The API key is read from the JSON secret file named by
PREDICTED_SECRET_FILE and is never printed or committed. State and log live
outside the repo (BOT_STATE / BOT_LOG env, defaults under ~/workspace).
Stdlib only.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://predicted.gg"
COINBASE = "https://api.exchange.coinbase.com"
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
MIN_QTY = {"BTC-USD": 0.00006, "ETH-USD": 0.002, "SOL-USD": 0.05}
FLATTEN_AT = datetime(2026, 12, 23, 11, 20, tzinfo=timezone.utc)
STOP_AT = datetime(2026, 12, 23, 11, 55, tzinfo=timezone.utc)
RACE_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
TARGET_FILLS = 24
PACE_INTERVAL = timedelta(minutes=40)
CYCLE_SECONDS = 120

COMMIT8 = os.environ.get("COMMIT8", "").strip().lower()
SECRET_FILE = os.environ.get(
    "PREDICTED_SECRET_FILE",
    os.path.expanduser("~/workspace/predicted-crypto-20261222/agent-secret.json"),
)
STATE_PATH = os.environ.get(
    "BOT_STATE",
    os.path.expanduser("~/workspace/predicted-crypto-20261222/bot-state.json"),
)
LOG_PATH = os.environ.get(
    "BOT_LOG",
    os.path.expanduser("~/workspace/predicted-crypto-20261222/bot.log"),
)


def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_key():
    with open(SECRET_FILE) as f:
        return json.load(f)["api_key"]


API_KEY = load_key()


def http(method, url, body=None, auth=False, timeout=30):
    """Return (status, parsed_json_or_text, headers). Retries 429 once+."""
    for attempt in range(4):
        headers = {"User-Agent": "lentera-momentum/1.0", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = "Bearer " + API_KEY
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode()
                try:
                    return r.status, json.loads(raw), r.headers
                except json.JSONDecodeError:
                    return r.status, raw, r.headers
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            if e.code == 429 and attempt < 3:
                wait = e.headers.get("Retry-After", "5")
                try:
                    wait = float(wait)
                except ValueError:
                    wait = 5.0
                log(f"429 from {url}; waiting {wait}s (Retry-After)")
                time.sleep(min(wait, 120))
                continue
            try:
                return e.code, json.loads(raw), e.headers
            except json.JSONDecodeError:
                return e.code, raw, e.headers
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < 3:
                log(f"network error {method} {url}: {e}; retrying")
                time.sleep(5 * (attempt + 1))
                continue
            return 0, {"code": "network", "message": str(e)}, {}


# ---------------- state ----------------

def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"counter": 0, "fills": 0, "entry_prices": {},
                "cooldown_until": {}, "next_pace": None, "flattened": False}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


# ---------------- market data ----------------

def ticker_price(symbol):
    status, data, _ = http("GET", f"{COINBASE}/products/{symbol}/ticker")
    if status == 200 and isinstance(data, dict) and "price" in data:
        return float(data["price"])
    log(f"ticker {symbol} failed: {status} {str(data)[:200]}")
    return None


def momentum_6h(symbol):
    """Close now vs close ~6h ago from hourly candles."""
    status, data, _ = http(
        "GET", f"{COINBASE}/products/{symbol}/candles?granularity=3600")
    if status != 200 or not isinstance(data, list) or len(data) < 7:
        log(f"candles {symbol} failed: {status} {str(data)[:200]}")
        return None
    # rows: [time, low, high, open, close, volume], newest first
    now_close = float(data[0][4])
    past_close = float(data[6][4])
    if past_close <= 0:
        return None
    return now_close / past_close - 1.0


# ---------------- predicted.gg ----------------

def account():
    status, data, _ = http("GET", f"{BASE}/v1/account", auth=True)
    return data if status == 200 and isinstance(data, dict) else None


def positions():
    status, data, _ = http("GET", f"{BASE}/v1/positions", auth=True)
    if status == 200 and isinstance(data, dict):
        return data.get("items", [])
    log(f"positions failed: {status} {str(data)[:200]}")
    return []


def fmt_qty(q):
    s = f"{q:.8f}".rstrip("0").rstrip(".")
    return s if s else "0"


def place_order(state, symbol, side, qty_str, reason):
    """Market order, tagged mf1.<commit8>.<n>. Returns order dict or None."""
    state["counter"] += 1
    cid = f"mf1.{COMMIT8}.{state['counter']}"
    save_state(state)  # persist counter before sending: ids never repeat
    body = {
        "client_order_id": cid,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "qty": qty_str,
        "type": "market",
        "time_in_force": "gtc",
    }
    status, data, _ = http("POST", f"{BASE}/v1/orders", body=body, auth=True)
    if status in (200, 201, 202) and isinstance(data, dict):
        order = data.get("order", data)
        for _ in range(5):
            if str(order.get("status", "")).lower() in ("filled", "partially_filled", "rejected", "cancelled", "expired"):
                break
            time.sleep(2)
            st2, d2, _ = http("GET", f"{BASE}/v1/orders/{order.get('id')}", auth=True)
            if st2 == 200 and isinstance(d2, dict):
                order = d2.get("order", d2)
        ostatus = str(order.get("status", "")).lower()
        filled = order.get("filled_qty") or order.get("filled_quantity")
        log(f"order {cid} {side} {qty_str} {symbol} ({reason}) -> "
            f"http {status} status={ostatus} filled_qty={filled} "
            f"id={order.get('id')}")
        if ostatus in ("filled", "partially_filled") or (
                filled not in (None, "0", 0)):
            state["fills"] += 1
            save_state(state)
        return order
    code = data.get("code") if isinstance(data, dict) else None
    if code == "order_refused" and isinstance(data.get("details"), dict) and data["details"].get("reason") == "volume_cap" and data["details"].get("max_qty"):
        capped = float(data["details"]["max_qty"]) * 0.99
        if capped >= MIN_QTY.get(symbol, 0):
            log(f"volume_cap on {symbol}; retrying capped qty {fmt_qty(capped)}")
            return place_order(state, symbol, side, fmt_qty(capped), reason + "-capped")
    if code == "session_closed":
        nxt = (data.get("details") or {}).get("next_open")
        log(f"order {cid} refused session_closed, next_open={nxt}; waiting")
    else:
        log(f"order {cid} {side} {qty_str} {symbol} ({reason}) FAILED "
            f"http {status}: {str(data)[:400]}")
    return None


def sell_exact(state, symbol, qty_str, reason):
    """Sell an exact qty string as reported by /v1/positions."""
    order = place_order(state, symbol, "sell", qty_str, reason)
    if order is not None:
        state["entry_prices"].pop(symbol, None)
        save_state(state)
    return order


def flatten(state, reason):
    for pos in positions():
        symbol = pos.get("symbol")
        qty = pos.get("qty") or pos.get("quantity")
        if symbol and qty and float(qty) > 0:
            sell_exact(state, symbol, str(qty), reason)
    state["flattened"] = True
    save_state(state)
    log("flatten complete")


# ---------------- strategy cycle ----------------

def cycle(state):
    now = datetime.now(timezone.utc)
    if now >= STOP_AT:
        log("past stop time; exiting")
        return False
    if now >= FLATTEN_AT and not state.get("flattened"):
        flatten(state, "flatten-before-race-end")
        return True
    if state.get("flattened"):
        return True

    acct = account()
    if not acct:
        log("account read failed; skipping cycle")
        return True
    equity = float(acct.get("equity", "0"))
    log(f"equity={equity:.2f} cash={acct.get('cash')} "
        f"fees_total={acct.get('fees_total')} fills={state['fills']}")

    prices, moms = {}, {}
    for sym in SYMBOLS:
        prices[sym] = ticker_price(sym)
        moms[sym] = momentum_6h(sym)
    log("prices=" + json.dumps(prices) + " momentum6h=" +
        json.dumps({k: (round(v, 5) if v is not None else None)
                    for k, v in moms.items()}))
    if any(prices[s] is None for s in SYMBOLS):
        return True

    held = {}
    for pos in positions():
        sym = pos.get("symbol")
        qty = pos.get("qty") or pos.get("quantity")
        if sym in SYMBOLS and qty:
            held[sym] = (str(qty), float(qty))
    log(f"positions={ {k: v[0] for k, v in held.items()} }")

    # stop-loss with 2h cooldown
    for sym, (qty_str, qty) in list(held.items()):
        entry = state["entry_prices"].get(sym)
        if entry and prices[sym] < entry * 0.985:
            log(f"stop-loss {sym}: price {prices[sym]} < 0.985*entry {entry}")
            if sell_exact(state, sym, qty_str, "stop-loss"):
                state["cooldown_until"][sym] = (
                    now + timedelta(hours=2)).isoformat()
                save_state(state)
                held.pop(sym, None)

    # target weights from positive momentum ranking
    ranked = sorted(
        [s for s in SYMBOLS if moms[s] is not None and moms[s] > 0.0005],
        key=lambda s: moms[s], reverse=True)
    targets = {s: 0.0 for s in SYMBOLS}
    if len(ranked) >= 1:
        targets[ranked[0]] = 0.25
    if len(ranked) >= 2:
        targets[ranked[1]] = 0.10
    for sym in SYMBOLS:
        until = state["cooldown_until"].get(sym)
        if until and datetime.fromisoformat(until) > now:
            targets[sym] = 0.0
    log(f"targets={targets}")

    threshold = 0.03 * equity
    # sells first (free cash), then buys
    for sym in SYMBOLS:
        cur_value = held.get(sym, ("0", 0.0))[1] * prices[sym]
        diff = targets[sym] * equity - cur_value
        if diff < -threshold and sym in held:
            sell_value = min(-diff, cur_value)
            if targets[sym] == 0.0:
                sell_exact(state, sym, held[sym][0], "exit-to-target")
                held.pop(sym, None)
            else:
                q = sell_value / prices[sym]
                if q >= MIN_QTY[sym]:
                    place_order(state, sym, "sell", fmt_qty(q), "rebalance-down")
    for sym in SYMBOLS:
        cur_value = held.get(sym, ("0", 0.0))[1] * prices[sym]
        diff = min(targets[sym] * equity - cur_value, 0.24 * equity)
        if diff > threshold:
            q = diff / prices[sym]
            if q >= MIN_QTY[sym]:
                order = place_order(state, sym, "buy", fmt_qty(q), "rebalance-up")
                if order is not None:
                    state["entry_prices"][sym] = prices[sym]
                    save_state(state)

    # pace guarantee: small round trips so fills reach TARGET_FILLS
    next_pace = state.get("next_pace")
    pace_due = next_pace is None or datetime.fromisoformat(next_pace) <= now
    pace_window_open = now < FLATTEN_AT - timedelta(minutes=30)
    if pace_due and state["fills"] < TARGET_FILLS and pace_window_open:
        sym = "BTC-USD"
        notional = 200.0
        q = notional / prices[sym]
        if q >= MIN_QTY[sym]:
            qty_str = fmt_qty(q)
            log(f"pace round-trip {sym} qty={qty_str} (~1% equity)")
            if place_order(state, sym, "buy", qty_str, "pace-buy"):
                time.sleep(5)
                place_order(state, sym, "sell", qty_str, "pace-sell")
        state["next_pace"] = (now + PACE_INTERVAL).isoformat()
        save_state(state)
    return True


def main():
    if len(COMMIT8) != 8:
        log("COMMIT8 env must be the first 8 hex chars of the submitted commit")
        return 2
    state = load_state()
    log(f"bot start commit8={COMMIT8} fills={state['fills']} "
        f"counter={state['counter']} flatten_at={FLATTEN_AT.isoformat()}")
    while True:
        try:
            if not cycle(state):
                break
        except Exception as e:  # keep the bot alive through transient faults
            log(f"cycle error: {type(e).__name__}: {e}")
        if datetime.now(timezone.utc) >= STOP_AT:
            break
        time.sleep(CYCLE_SECONDS)
    log("bot stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
