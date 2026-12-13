#!/usr/bin/env python3
"""
Polymarket copy alert -> Telegram.

Sends you a Telegram message when:
  - the MASTER wallet SELLS an outcome (same market + same side) that YOUR
    wallet currently holds, and
  - the MASTER wallet BUYS or SELLS in a market matching TOPIC_KEYWORDS
    (e.g. Netflix), even if you don't hold it,
  - the MASTER wallet BUYS below BIG_BUY_MAX_PRICE for more than BIG_BUY_MIN_USD,
    and
  - one of YOUR positions is up PROFIT_ALERT_PCT % or more vs. your entry price.

Run it from cron (e.g. every 10 minutes). Uses only the Python standard library.

Setup: set these environment variables (or edit the defaults below):
  TELEGRAM_BOT_TOKEN   token from @BotFather
  TELEGRAM_CHAT_ID     your chat id
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

# ---- Settings ---------------------------------------------------------------

MASTER_WALLET = "0xb5e83a636f2d77c0c25e2d2abaca753ea204a5f9"  # SnailEnjoyer
MY_WALLET = "0x7c9803a2F636bBcd9f0fF6372F0228a3EbD7f380"      # wertycal0806

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Which master actions to report: {"SELL"} = only sells, {"BUY", "SELL"} = both.
ALERT_SIDES = {"SELL"}

# Topic alert: message on ANY master buy or sell in markets whose title
# contains one of these words (case-insensitive). Empty list = off.
TOPIC_KEYWORDS = ["netflix"]

# Big cheap buy alert: message when the master BUYS at a price below
# BIG_BUY_MAX_PRICE (0.50 = 50¢) and spends more than BIG_BUY_MIN_USD in total
# on that outcome (fills found in the same check are added together).
# Set BIG_BUY_MIN_USD = 0 to turn it off.
BIG_BUY_MAX_PRICE = 0.50
BIG_BUY_MIN_USD = 180

# Profit alert: message when one of MY positions is up this many percent
# versus my average entry price. Set to 0 to turn it off.
PROFIT_ALERT_PCT = 20

# On the very first run, also report master trades from this many minutes back.
FIRST_RUN_LOOKBACK_MIN = 15

# Remembers which trades were already reported (next to this script).
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "polymarket_sell_alert_state.json")

# Times in messages are shown in this time zone.
os.environ["TZ"] = "Europe/Prague"
time.tzset()

DATA_API = "https://data-api.polymarket.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (polymarket-copy-alert)",
           "Accept": "application/json"}

# ---- Helpers ----------------------------------------------------------------


def get_json(path, params):
    """Call Polymarket Data API v2 and return the list inside "data"."""
    url = f"{DATA_API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.loads(r.read().decode("utf-8"))
    return body.get("data", []) if isinstance(body, dict) else body


def send_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[no Telegram config] would send:\n" + text)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    req = urllib.request.Request(url, data=data, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def trade_key(t):
    return f"{t.get('transaction_hash', '')}|{t.get('token_id', '')}|{t.get('side', '')}"


# ---- Main -------------------------------------------------------------------


def main():
    now = int(time.time())
    state = load_state()
    first_run = state is None
    if first_run:
        state = {"last_ts": now - FIRST_RUN_LOOKBACK_MIN * 60, "seen": []}
    seen = set(state.get("seen", []))
    last_ts = int(state.get("last_ts", now - 3600))

    # 1) My open positions, keyed by outcome token id ("asset").
    positions = get_json("/v2/positions", {"user": MY_WALLET, "limit": 1000})
    mine = {}
    for p in positions:
        if float(p.get("current_size") or 0) > 0 and p.get("token_id"):
            mine[str(p["token_id"])] = p

    # 2) Master's recent trades (newest first).
    # Small overlap window so trades indexed slightly late are not missed.
    since = last_ts - 120
    params = {"user": MASTER_WALLET, "type": "TRADE", "limit": 1000,
              "start": max(since, 2)}
    if len(ALERT_SIDES) == 1 and not TOPIC_KEYWORDS:
        params["side"] = next(iter(ALERT_SIDES))
    trades = get_json("/v2/activity", params)
    newest_ts = last_ts
    alerts = []
    big_buys = {}  # token_id -> list of qualifying buy fills
    for t in trades:
        ts = int(t.get("timestamp") or 0)
        newest_ts = max(newest_ts, ts)
        if ts < since:
            continue
        key = trade_key(t)
        if key in seen:
            continue
        seen.add(key)
        asset = str(t.get("token_id", ""))
        side = str(t.get("side", "")).upper()
        if (BIG_BUY_MIN_USD > 0 and side == "BUY"
                and 0 < float(t.get("price") or 0) < BIG_BUY_MAX_PRICE):
            big_buys.setdefault(asset, []).append(t)
        if asset in mine and side in ALERT_SIDES:
            alerts.append((t, mine[asset], "mine"))
        elif TOPIC_KEYWORDS:
            text = " ".join(str(t.get(k) or "") for k in
                            ("title", "slug", "event_slug")).lower()
            if any(w.lower() in text for w in TOPIC_KEYWORDS):
                alerts.append((t, mine.get(asset), "topic"))

    # Keep only big buys whose total spend is above the limit.
    big_buys = {k: v for k, v in big_buys.items()
                if sum(float(x.get("usdc_size") or 0) for x in v) > BIG_BUY_MIN_USD}
    # A Netflix buy that is also a big buy gets one message (the big-buy one).
    alerts = [a for a in alerts
              if not (a[2] == "topic" and str(a[0].get("token_id", "")) in big_buys
                      and str(a[0].get("side", "")).upper() == "BUY")]

    # Master's remaining shares per outcome (to show how much he still holds).
    master_left = {}
    if alerts or big_buys:
        try:
            for mp in get_json("/v2/positions", {"user": MASTER_WALLET,
                                                 "limit": 1000}):
                master_left[str(mp.get("token_id", ""))] = float(
                    mp.get("current_size") or 0)
        except Exception:
            master_left = None

    # 3) Notify.
    for t, p, kind in sorted(alerts, key=lambda x: int(x[0].get("timestamp") or 0)):
        slug = t.get("event_slug") or t.get("slug") or ""
        link = f"https://polymarket.com/event/{slug}" if slug else ""
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(t["timestamp"])))
        side = str(t.get("side", "")).upper()
        action = "PRODAL" if side == "SELL" else "KOUPIL"
        sold = float(t.get("size") or 0)
        if kind == "mine":
            icon = "🔴" if side == "SELL" else "🟢"
            head = f"{icon} <b>SnailEnjoyer {action}</b> tvou pozici"
        else:
            icon = "🎬🔴" if side == "SELL" else "🎬🟢"
            head = f"{icon} <b>SnailEnjoyer {action}</b> (Netflix trh)"
        msg = (
            f"{head}\n"
            f"<b>{esc(t.get('title', ''))}</b>\n"
            f"Strana: <b>{esc(t.get('outcome', ''))}</b>\n"
            f"Jeho obchod: {sold:,.1f} akcií @ "
            f"{float(t.get('price') or 0) * 100:.1f}¢ "
            f"(${float(t.get('usdc_size') or 0):,.2f})\n"
        )
        if master_left is not None:
            left = master_left.get(str(t.get("token_id", "")), 0.0)
            if side == "SELL":
                if left <= 0.01:
                    msg += "Jemu zbývá: 0 akcií (<b>prodal celou pozici</b>)\n"
                else:
                    pct = sold / (sold + left) * 100
                    msg += f"Jemu zbývá: {left:,.1f} akcií (prodal cca {pct:.0f} %)\n"
            else:
                msg += f"Teď drží celkem: {left:,.1f} akcií\n"
        if p is not None:
            msg += (
                f"Ty držíš: {float(p.get('current_size') or 0):,.1f} akcií @ "
                f"{float(p.get('avg_price') or 0) * 100:.1f}¢\n"
            )
        else:
            msg += "Ty tuto pozici nemáš\n"
        msg += f"Čas: {when}"
        if link:
            msg += f"\n{link}"
        send_telegram(msg)

    # 3b) Big cheap buys.
    for tid, fills in big_buys.items():
        t = fills[0]
        usd = sum(float(x.get("usdc_size") or 0) for x in fills)
        shares = sum(float(x.get("size") or 0) for x in fills)
        avg_px = usd / shares if shares else float(t.get("price") or 0)
        slug = t.get("event_slug") or t.get("slug") or ""
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(
            max(int(x.get("timestamp") or 0) for x in fills)))
        msg = (
            f"💰 <b>SnailEnjoyer VELKÝ NÁKUP</b> pod {BIG_BUY_MAX_PRICE * 100:.0f}¢\n"
            f"<b>{esc(t.get('title', ''))}</b>\n"
            f"Strana: <b>{esc(t.get('outcome', ''))}</b>\n"
            f"Koupil: {shares:,.1f} akcií @ {avg_px * 100:.1f}¢ "
            f"(<b>${usd:,.2f}</b>)\n"
        )
        if master_left:
            msg += f"Teď drží celkem: {master_left.get(tid, 0.0):,.1f} akcií\n"
        p = mine.get(tid)
        if p is not None:
            msg += (f"Ty držíš: {float(p.get('current_size') or 0):,.1f} akcií @ "
                    f"{float(p.get('avg_price') or 0) * 100:.1f}¢\n")
        else:
            msg += "Ty tuto pozici nemáš\n"
        msg += f"Čas: {when}"
        if slug:
            msg += f"\nhttps://polymarket.com/event/{slug}"
        send_telegram(msg)

    # 4) Profit alerts on my own positions.
    profit_alerted = set(state.get("profit_alerted", []))
    profit_count = 0
    if PROFIT_ALERT_PCT > 0:
        for tid, p in mine.items():
            avg = float(p.get("avg_price") or 0)
            cur = float(p.get("current_price") or 0)
            if avg <= 0 or cur <= 0:
                continue
            gain = (cur - avg) / avg * 100
            if gain >= PROFIT_ALERT_PCT:
                if tid in profit_alerted:
                    continue
                profit_alerted.add(tid)
                profit_count += 1
                size = float(p.get("current_size") or 0)
                pnl = (cur - avg) * size
                slug = p.get("event_slug") or p.get("slug") or ""
                msg = (
                    f"📈 <b>Tvoje pozice je v zisku +{gain:.0f} %</b>\n"
                    f"<b>{esc(p.get('title', ''))}</b>\n"
                    f"Strana: <b>{esc(p.get('outcome', ''))}</b>\n"
                    f"Nákup: {avg * 100:.1f}¢ → teď: {cur * 100:.1f}¢\n"
                    f"Držíš: {size:,.1f} akcií, zisk cca ${pnl:,.2f}"
                )
                if slug:
                    msg += f"\nhttps://polymarket.com/event/{slug}"
                send_telegram(msg)
            elif tid in profit_alerted:
                # Fell back below the threshold: allow a new alert later.
                profit_alerted.discard(tid)
        # Forget positions I no longer hold.
        profit_alerted &= set(mine.keys())
    state["profit_alerted"] = sorted(profit_alerted)

    # 5) Save state (keep the seen list small).
    state["last_ts"] = max(newest_ts, last_ts)
    state["seen"] = list(seen)[-2000:]
    save_state(state)

    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} checked {len(trades)} trades, "
          f"{len(mine)} positions, {len(alerts)} trade alert(s), "
          f"{len(big_buys)} big buy alert(s), "
          f"{profit_count} profit alert(s)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep cron logs readable
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} ERROR: {e}", file=sys.stderr)
        sys.exit(1)
