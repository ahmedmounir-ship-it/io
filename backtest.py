import os, time, requests
import btc_reader as b

H, FEE, DAYS = 3_600_000, 0.0008, 90  # 1 hour in ms, round-trip fee

def call(path, **params):
    for _ in range(5):
        r = requests.get(b.API + path, params=params, timeout=20)
        if r.status_code != 429:
            break
        time.sleep(2)
    r.raise_for_status()
    time.sleep(0.45)
    return r.json().get("data") or []

def history(path, older, key, **params):  # page back until the exchange runs out
    out, cursor = {}, None
    while True:
        rows = call(path, **params, **({older: cursor} if cursor else {}))
        new = {int(key(r)): r for r in rows if int(key(r)) not in out}
        if not new:
            break
        out.update(new)
        cursor = min(out)
        if cursor < time.time() * 1000 - DAYS * 24 * H:
            break
    return [out[k] for k in sorted(out)]

def load():
    first = lambda r: r[0]
    d = {i: history("market/history-candles", "after", first, instId=i, bar="1H", limit=100)
         for i in (b.SPOT, b.PERP)}
    d["oi"] = history("rubik/stat/contracts/open-interest-history", "end", first,
                      instId=b.PERP, period="1H", limit=100)
    for kind in ("SPOT", "CONTRACTS"):
        d[kind] = history("rubik/stat/taker-volume", "end", first,
                          ccy="BTC", instType=kind, period="1H")
    d["funding"] = history("public/funding-rate-history", "after",
                           lambda r: r["fundingTime"], instId=b.PERP, limit=100)
    return d

def replay(d, t):  # answers the bot's requests with only what was known at hour t
    def get(path, **p):
        if path == "market/candles":
            return [r for r in d[p["instId"]] if int(r[0]) <= t][-300:][::-1]
        if path == "public/funding-rate":
            return [[x for x in d["funding"] if int(x["fundingTime"]) <= t + H][-1]]
        key = p["instType"] if "taker" in path else "oi"
        return [r for r in d[key] if int(r[0]) <= t][-100:]
    return get

def make_trade(r, side):  # same stop and target rules as the bot
    c, price = r["candles"], r["price"]
    atr = sum(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]),
                  abs(c[i]["l"] - c[i - 1]["c"])) for i in range(len(c) - 14, len(c))) / 14
    sign, risk = (1 if side == "LONG" else -1), 1.5 * atr
    far = [p for p in (r["up"] if sign > 0 else r["down"]) if sign * (p - price) >= 1.5 * risk]
    target = (min(far) if sign > 0 else max(far)) if far else price + sign * 2 * risk
    return sign, price, price - sign * risk, target

def outcome(trade, later):  # (result in R after fees, hour it closed)
    sign, entry, stop, target = trade
    for r in later:
        high, low = float(r[2]), float(r[3])
        worst, best = (low, high) if sign > 0 else (high, low)
        exit_ = stop if sign * (worst - stop) <= 0 else target if sign * (best - target) >= 0 else None
        if exit_ is not None:
            return (sign * (exit_ - entry) - FEE * entry) / abs(entry - stop), int(r[0])

def run(d, gate):
    perp = [r for r in d[b.PERP] if r[8] == "1"]
    start = max(int(d["oi"][99][0]), int(d["CONTRACTS"][5][0]), int(d["SPOT"][5][0]),
                int(d["funding"][0]["fundingTime"]), int(perp[299][0]))
    results, busy, hours = [], 0, 0
    for i, row in enumerate(perp):
        t = int(row[0])
        if t < start:
            continue
        hours += 1
        if t < busy:
            continue
        b.get = replay(d, t)
        r = b.analyse()
        side = r["side"] if gate else "LONG" if r["score"] >= 3 else "SHORT" if r["score"] <= -3 else "WAIT"
        if side == "WAIT":
            continue
        done = outcome(make_trade(r, side), perp[i + 1:])
        if not done:
            break  # still open at the end of the data
        results.append((side, done[0]))
        busy = done[1]
    return results, hours

def report(name, results, hours):
    out = [f"{name}: {len(results)} closed trades in {hours / 24:.0f} days"]
    for side in ("ALL", "LONG", "SHORT"):
        x = [v for s, v in results if side in ("ALL", s)]
        if not x:
            continue
        won, lost = sum(v for v in x if v > 0), -sum(v for v in x if v <= 0)
        out.append(f"  {side}: {len(x)} trades, win rate {sum(v > 0 for v in x) / len(x):.0%}, "
                   f"avg {sum(x) / len(x):+.2f}R, profit factor {won / lost if lost else float('inf'):.2f}")
    if len(results) < 30:
        out.append("  Fewer than 30 trades: too few to trust.")
    return "\n".join(out)

if __name__ == "__main__":
    data = load()
    text = "\n\n".join(report(n, *run(data, g)) for n, g in
                       (("With volume filter", True), ("Without volume filter", False)))
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"```\n{text}\n```\n")