import html, os, requests
import btc_reader as b

CSS = """body{margin:0;padding:14px;background:#0d1117;color:#e6edf3;font:15px/1.45 system-ui}
.card{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:14px;margin:0 auto 12px;max-width:560px}
h1{font-size:34px;margin:4px 0}h2{font-size:13px;margin:0 0 8px;color:#8b949e;text-transform:uppercase}
.LONG{color:#3fb950}.SHORT{color:#f85149}.WAIT{color:#d29922}
table{width:100%;border-collapse:collapse}td{padding:5px 0;border-bottom:1px solid #21262d}
td+td{text-align:right}ul{margin:0;padding-left:18px}"""

def advice(r):
    t, hi, lo = r["trade"], f"{r['high']:,.0f}", f"{r['low']:,.0f}"
    bull = sum(w.startswith("+") for w in r["why"])
    bear = sum(w.startswith("-") for w in r["why"])
    backed = not any("NOT backed" in w for w in r["why"])
    summary = (f"{bull} signals point up, {bear} point down. Spot volume "
               f"{'supports' if backed else 'does not support'} a move.")
    if not t:
        steps = ["No trade now.",
                 f"Check again on a 1h close above {hi} or below {lo}.",
                 "Do not chase the first spike."]
    else:
        verb = "Buy" if t["side"] == "LONG" else "Short"
        steps = [f"{verb} near {t['entry']:,}.",
                 f"Stop at {t['stop']:,}. Do not move it further away.",
                 f"Take profit at {t['target']:,}.",
                 "Risk no more than 1% of the account.",
                 "Skip it if price is already halfway to the target."]
    return summary, steps

def card(title, body):
    return f"<div class=card><h2>{title}</h2>{body}</div>"

def table(rows):
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in row) + "</tr>"
        for row in rows) + "</table>"

def bullets(items):
    return "<ul>" + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ul>"

def build(r, log, stamp):
    summary, steps = advice(r)
    done = [x for x in log if x["result"] != "open"]
    wins = sum(x["result"] == "win" for x in done)
    rate = f"{wins}/{len(done)} wins ({wins / len(done):.0%})" if done else "No closed signals yet"
    if len(done) < 30:
        rate += ". Too few to trust yet."
    levels = [("Short liquidations (est.)", f"{p:,.0f}") for p in reversed(r["up"])]
    levels += [("24h high", f"{r['high']:,.0f}"), ("PRICE", f"{r['price']:,.0f}"),
               ("24h low", f"{r['low']:,.0f}")]
    levels += [("Long liquidations (est.)", f"{p:,.0f}") for p in reversed(r["down"])]
    levels.sort(key=lambda x: -float(x[1].replace(",", "")))
    history = [(x["side"], f"{int(x['entry']):,}", x["result"]) for x in log[-10:]][::-1]
    return ("<!doctype html><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>BTC reader</title><style>{CSS}</style>"
            + card(f"Updated {stamp}", f"<h1 class={r['side']}>{r['side']}</h1>"
                   f"<div>BTC {r['price']:,.0f} · score {r['score']:+d}/5</div>")
            + card("Conclusion", html.escape(summary))
            + card("Recommendation", bullets(steps))
            + card("Levels", table(levels))
            + card("Readings", bullets(r["why"]))
            + card("Results", html.escape(rate) + (table(history) if history else "")))

def main():
    got, orig = {}, b.analyse
    def keep():
        got["r"] = orig()
        return got["r"]
    b.analyse = keep
    before = open(b.STATE).read() if os.path.exists(b.STATE) else ""
    b.main()
    r, log = got["r"], b.update_log({**got["r"], "trade": None})
    stamp = b.message(r, log).splitlines()[0].split("| ")[-1] + " Cairo"
    os.makedirs("docs", exist_ok=True)
    with open("docs/index.html", "w") as f:
        f.write(build(r, log, stamp))
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    changed = before != open(b.STATE).read()
    if token and chat and (changed or os.getenv("FORCE") == "1"):
        with open("docs/index.html", "rb") as f:
            res = requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
                                data={"chat_id": chat}, files={"document": ("btc.html", f)}, timeout=30)
        if not res.ok:
            raise SystemExit(f"Telegram failed: {res.status_code}")

if __name__ == "__main__":
    main()