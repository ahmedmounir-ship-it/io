import csv, io, os, zipfile, requests
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import backtest as t
import site_test as s
import btc_reader as b

URL, DAYS = "https://data.binance.vision/data/", 365

def rows(path):  # one zipped csv from Binance's public archive
    r = requests.get(URL + path, timeout=60)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content))
    text = z.read(z.namelist()[0]).decode()
    return [x for x in csv.reader(io.StringIO(text)) if x[0][:1].isdigit()]

def ms(x):  # some files use microseconds
    x = int(x)
    return x // 1000 if x > 10**14 else x

def load():
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(n) for n in range(DAYS + 15, 0, -1)]
    months = sorted({f"{d:%Y-%m}" for d in days})
    with ThreadPoolExecutor(16) as pool:
        def fetch(pattern, keys):
            return [x for f in pool.map(lambda k: rows(pattern.format(k)), keys) for x in f]
        spot = fetch("spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-{}.zip", days)
        perp = fetch("futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-{}.zip", days)
        oi = fetch("futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-{}.zip", days)
        fund = fetch("futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-{}.zip", months)
    d = {}
    for name, kind, data in ((b.SPOT, "SPOT", spot), (b.PERP, "CONTRACTS", perp)):
        data = sorted(data, key=lambda x: ms(x[0]))
        d[name] = [[ms(x[0]), x[1], x[2], x[3], x[4], x[5], x[5], x[7], "1"] for x in data]
        d[kind] = [[ms(x[0]), float(x[5]) - float(x[9]), float(x[9])] for x in data]
    stamp = lambda v: int(datetime.fromisoformat(v).replace(tzinfo=timezone.utc).timestamp() * 1000)
    d["oi"] = sorted([stamp(x[0]), 0, x[2]] for x in oi if x[0][14:19] == "00:00" and x[2])
    d["funding"] = sorted(({"fundingTime": ms(x[0]), "fundingRate": x[2]} for x in fund),
                          key=lambda x: x["fundingTime"])
    print(f"Loaded {len(d[b.PERP])} candles, {len(d['oi'])} open interest points, "
          f"{len(d['funding'])} funding rates")
    return d

KEYS = {}  # timestamps of each list, for fast lookup

def upto(data, ts, n):
    keys = KEYS.get(id(data))
    if keys is None:
        keys = KEYS[id(data)] = [int(x["fundingTime"] if isinstance(x, dict) else x[0]) for x in data]
    i = bisect_right(keys, ts)
    return data[max(0, i - n):i]

def replay(d, ts):
    def get(path, **p):
        if path == "market/candles":
            return upto(d[p["instId"]], ts, 300)[::-1]
        if path == "public/funding-rate":
            return upto(d["funding"], ts + t.H, 1)
        return upto(d[p["instType"] if "taker" in path else "oi"], ts, 100)
    return get

t.replay = replay
normal = t.make_trade
t.make_trade = lambda r, side: normal(r, "SHORT" if side == "LONG" else "LONG")  # opposite
s.share = lambda data, ts, n: sum(float(x[2]) - float(x[1]) for x in upto(data, ts, n))

def part(d, begin, end, warm=300):  # one slice, with warm-up hours before it
    KEYS.clear()
    lo, hi = begin - warm * t.H, end
    return {k: [x for x in v if lo <= (x["fundingTime"] if k == "funding" else int(x[0])) < hi]
            for k, v in d.items()}

def main():
    d = load()
    last = d[b.PERP][-1][0] + t.H
    year = last - DAYS * 24 * t.H
    quarter = DAYS * 24 * t.H // 4
    periods = [("Full year", year, last)]
    for i in range(4):
        a = year + i * quarter
        periods.append((f"Quarter from {date.fromtimestamp(a / 1000)}", a, a + quarter))
    out = ["OPPOSITE SIGNALS"]
    for label, a, z in periods:
        x = part(d, a, z)
        move = float(upto(x[b.PERP], z, 1)[0][4]) / float(upto(x[b.PERP], a, 1)[0][4]) - 1
        out.append(f"===== {label}: BTC {move:+.0%} =====")
        out.append(t.report("Bot, with volume filter", *t.run(x, True)))
        out.append(t.report("Bot, without volume filter", *t.run(x, False)))
        out.append(t.report("Website, spot+futures agree 1h", *s.run(part(d, a, z, 14), 1, True)))
    text = "\n".join(out)
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"```\n{text}\n```\n")

if __name__ == "__main__":
    main()