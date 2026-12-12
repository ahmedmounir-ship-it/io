import csv, json, os, statistics as st, requests
from datetime import datetime, timedelta, timezone

API, SPOT, PERP = "https://www.okx.com/api/v5/", "BTC-USDT", "BTC-USDT-SWAP"
STATE, LOG = "btc_reader_state.json", "btc_reader_signals.csv"
COLS = ["ts", "side", "entry", "stop", "target", "result"]

def get(path, **params):
    r = requests.get(API + path, params=params, timeout=20)
    r.raise_for_status()
    j = r.json()
    if j["code"] != "0" or not j["data"]:
        raise RuntimeError(f"OKX {path}: {j.get('msg') or 'no data'}")
    return j["data"]

def candles(inst):  # closed 1h candles, oldest first
    rows = get("market/candles", instId=inst, bar="1H", limit=300)
    return [dict(ts=int(r[0]), h=float(r[2]), l=float(r[3]), c=float(r[4]), usd=float(r[7]))
            for r in reversed(rows) if r[8] == "1"]

def delta(inst_type, hours=6):  # taker (buy - sell) / total
    rows = sorted(get("rubik/stat/taker-volume", ccy="BTC", instType=inst_type, period="1H"),
                  key=lambda r: int(r[0]))[-hours:]
    sell, buy = sum(float(r[1]) for r in rows), sum(float(r[2]) for r in rows)
    return (buy - sell) / (buy + sell)

def liq_map(c, oi):  # ESTIMATE: where leverage opened on rising OI would liquidate
    levels = {}
    for i in range(1, len(c)):
        a, b = oi.get(c[i - 1]["ts"]), oi.get(c[i]["ts"])
        if a is None or b is None or b <= a:
            continue
        later = c[i + 1:]
        low = min((x["l"] for x in later), default=float("inf"))
        high = max((x["h"] for x in later), default=0)
        for lev, w in ((10, .2), (25, .35), (50, .3), (100, .15)):
            long_liq = c[i]["c"] * (1 - 1 / lev + .005)
            short_liq = c[i]["c"] * (1 + 1 / lev - .005)
            for price, alive in ((long_liq, low > long_liq), (short_liq, high < short_liq)):
                if alive:
                    k = round(price / 250) * 250
                    levels[k] = levels.get(k, 0) + (b - a) * w
    return levels

def clusters(levels, price, above):
    side = [(p, v) for p, v in levels.items() if (p > price) == above]
    return sorted(p for p, _ in sorted(side, key=lambda x: -x[1])[:3])

def analyse():
    c, spot = candles(PERP), candles(SPOT)
    oi = {int(r[0]): float(r[2]) for r in get(
        "rubik/stat/contracts/open-interest-history", instId=PERP, period="1H", limit=100)}
    funding = float(get("public/funding-rate", instId=PERP)[0]["fundingRate"])
    price, score, why = c[-1]["c"], 0, []

    def add(points, text):
        nonlocal score
        score += points
        why.append(f"{'+' if points > 0 else '-' if points < 0 else '.'} {text}")

    common = [x for x in c if x["ts"] in oi]
    p0, p1 = common[-5], common[-1]
    dp, doi = p1["c"] / p0["c"] - 1, oi[p1["ts"]] / oi[p0["ts"]] - 1
    if dp > 0:
        add(1 if doi > 0 else 0, f"4h price up, OI {doi:+.1%}: {'new longs' if doi > 0 else 'shorts closing'}")
    else:
        add(-1 if doi > 0 else 0, f"4h price down, OI {doi:+.1%}: {'new shorts' if doi > 0 else 'longs closing'}")
    for name, kind in (("spot", "SPOT"), ("futures", "CONTRACTS")):
        d = delta(kind)
        add(1 if d > .03 else -1 if d < -.03 else 0, f"{name} taker delta 6h {d:+.1%}")
    add(1 if funding < -.0001 else -1 if funding > .0003 else 0, f"funding {funding:+.4%}")
    k, ema = 2 / 51, c[0]["c"]
    for x in c:
        ema += k * (x["c"] - ema)
    add(1 if price > ema else -1, f"price {'above' if price > ema else 'below'} 1h EMA50 {ema:,.0f}")

    s = {x["ts"]: x["usd"] for x in spot}
    pairs = [(s[x["ts"]], x["usd"]) for x in c if x["ts"] in s]
    share = lambda w: sum(a for a, _ in w) / sum(b for _, b in w)
    now = share(pairs[-6:])
    normal = st.median(share(pairs[i - 6:i]) for i in range(6, len(pairs) + 1))
    backed = now >= normal
    why.append(f". spot/futures volume {now:.1%} vs normal {normal:.1%}: {'backed' if backed else 'NOT backed'}")

    atr = st.mean(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]),
                      abs(c[i]["l"] - c[i - 1]["c"])) for i in range(len(c) - 14, len(c)))
    levels = liq_map(c, oi)
    up, down = clusters(levels, price, True), clusters(levels, price, False)
    side = "LONG" if score >= 3 and backed else "SHORT" if score <= -3 and backed else "WAIT"
    trade = None
    if side != "WAIT":
        sign = 1 if side == "LONG" else -1
        risk = 1.5 * atr
        far = [p for p in (up if sign > 0 else down) if sign * (p - price) >= 1.5 * risk]
        target = (min(far) if sign > 0 else max(far)) if far else price + sign * 2 * risk
        trade = dict(ts=c[-1]["ts"], side=side, entry=round(price), stop=round(price - sign * risk),
                     target=round(target), result="open")
    day = c[-24:]
    return dict(price=price, score=score, side=side, why=why, up=up, down=down, trade=trade, candles=c,
                high=max(x["h"] for x in day), low=min(x["l"] for x in day))

def update_log(r):
    rows = []
    if os.path.exists(LOG):
        with open(LOG) as f:
            rows = list(csv.DictReader(f))
    for t in rows:
        if t["result"] != "open":
            continue
        sign = 1 if t["side"] == "LONG" else -1
        for x in (x for x in r["candles"] if x["ts"] > int(t["ts"])):
            worst, best = (x["l"], x["h"]) if sign > 0 else (x["h"], x["l"])
            if sign * (worst - float(t["stop"])) <= 0:      # stop checked first
                t["result"] = "loss"
            elif sign * (best - float(t["target"])) >= 0:
                t["result"] = "win"
            if t["result"] != "open":
                break
    if r["trade"] and not any(t["result"] == "open" for t in rows):
        rows.append(r["trade"])
    with open(LOG, "w", newline="") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        w.writerows(rows)
    return rows

def message(r, rows):
    cairo = datetime.now(timezone(timedelta(hours=2)))  # winter time
    fmt = lambda v: ", ".join(f"{p:,.0f}" for p in v) or "none"
    out = [f"BTC {r['price']:,.0f} | {r['side']} | score {r['score']:+d}/5 | {cairo:%d %b %H:%M}"]
    t = r["trade"]
    if t:
        out.append(f"Entry {t['entry']:,} | Stop {t['stop']:,} | Target {t['target']:,}")
    out += [f"24h range: {r['low']:,.0f} - {r['high']:,.0f}",
            f"Est. liquidations above: {fmt(r['up'])}",
            f"Est. liquidations below: {fmt(r['down'])}", *r["why"]]
    done = [x for x in rows if x["result"] != "open"]
    if done:
        wins = sum(x["result"] == "win" for x in done)
        out.append(f"Track record: {wins}/{len(done)} wins")
    return "\n".join(out)

def main():
    r = analyse()
    rows = update_log(r)
    text = message(r, rows)
    print(text)
    last = None
    if os.path.exists(STATE):
        with open(STATE) as f:
            last = json.load(f).get("side")
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat and (r["side"] != last or os.getenv("FORCE") == "1"):
        res = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                            data={"chat_id": chat, "text": text}, timeout=20)
        if not res.ok:
            raise SystemExit(f"Telegram failed: {res.status_code}")
    with open(STATE, "w") as f:
        json.dump({"side": r["side"]}, f)

if __name__ == "__main__":
    main()