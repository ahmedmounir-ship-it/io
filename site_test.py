import os
import backtest as t
import btc_reader as b

def share(rows, ts, hours):  # buy minus sell over the last N hours
    x = [r for r in rows if int(r[0]) <= ts][-hours:]
    return sum(float(r[2]) - float(r[1]) for r in x)

def run(d, hours, need_agree):
    perp = [r for r in d[b.PERP] if r[8] == "1"]
    start = max(int(d["SPOT"][hours - 1][0]), int(d["CONTRACTS"][hours - 1][0]), int(perp[14][0]))
    results, busy, seen = [], 0, 0
    for i, row in enumerate(perp):
        ts = int(row[0])
        if ts < start:
            continue
        seen += 1
        if ts < busy:
            continue
        spot, fut = share(d["SPOT"], ts, hours), share(d["CONTRACTS"], ts, hours)
        if spot == 0 or (need_agree and spot * fut <= 0):
            continue
        c = [dict(h=float(r[2]), l=float(r[3]), c=float(r[4])) for r in perp[i - 14:i + 1]]
        side = "LONG" if spot > 0 else "SHORT"
        trade = t.make_trade(dict(candles=c, price=c[-1]["c"], up=[], down=[]), side)
        done = t.outcome(trade, perp[i + 1:])
        if not done:
            break
        results.append((side, done[0]))
        busy = done[1]
    return results, seen

if __name__ == "__main__":
    data = t.load()
    text = "\n\n".join(t.report(f"{name}, {h}h", *run(data, h, agree))
                       for name, agree in (("Spot+futures agree", True), ("Follow spot", False))
                       for h in (1, 6, 24))
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"```\n{text}\n```\n")