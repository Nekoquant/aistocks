# -*- coding: utf-8 -*-
"""板块成交额份额 20 日基线（真 Δ 口径）—— 由全A日K成交额 + 东财概念标签聚合。

一路向北 R2 卡片上的「板块 份额 25.31% · Δ+5.19pp 对 20 日基线」需要逐日板块份额。
本脚本一次性抓全A日K（新浪 scale=240，30 根），按概念聚合每日成交额占比，
写入 data/sector_share_baseline.json（r2.share_delta 直接读）。

用法：python build_share_baseline.py [--force]
"""
import argparse
import concurrent.futures as cf
import json
import os
import statistics
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
CACHE = os.path.join(HERE, "data", "kline_all.json")
OUT = os.path.join(HERE, "data", "sector_share_baseline.json")
H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/",
     "Accept-Encoding": "identity"}
QDK = ("https://quotes.sina.cn/cn/api/json_v2.php/"
       "CN_MarketDataService.getKLineData?symbol=%s&scale=240&ma=no&datalen=30")


def _get(u):
    return urllib.request.urlopen(urllib.request.Request(u, headers=H), timeout=12).read().decode("utf-8", "replace")


def fetch_kline(sym):
    for _ in range(2):
        try:
            t = _get(QDK % sym).strip()
            if t.startswith("["):
                arr = json.loads(t)
                out = []
                for x in arr:
                    v = float(x["volume"])
                    amt = v * (float(x["high"]) + float(x["low"]) + float(x["close"])) / 3.0
                    out.append((x["day"][:10], amt))
                return sym, out
        except Exception:
            time.sleep(0.3)
    return sym, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    import timeline as T
    rows = T.fetch_allmarket()
    syms = [r["symbol"] for r in rows
            if r.get("symbol", "").startswith(("sh60", "sz00", "sz30", "sh688"))]
    kl = {}
    if not args.force and os.path.exists(CACHE):
        try:
            kl = json.load(open(CACHE, encoding="utf-8")).get("klines") or {}
        except Exception:
            kl = {}
    todo = [s for s in syms if s not in kl]
    print("[base] universe=%d cached=%d todo=%d" % (len(syms), len(kl), len(todo)), flush=True)
    t0 = time.time()
    done = 0
    with cf.ThreadPoolExecutor(8) as ex:
        for sym, v in ex.map(fetch_kline, todo):
            done += 1
            if v:
                kl[sym] = v
            if done % 1000 == 0:
                print("[base] %d/%d %.0fs" % (done, len(todo), time.time() - t0), flush=True)
                json.dump({"klines": kl}, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"klines": kl}, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    print("[base] klines=%d %.0fs" % (len(kl), time.time() - t0), flush=True)

    tags = {}
    for p in (os.path.join(HERE, "data", "em_boards.json"),
              os.path.join(HERE, "data", "ths_concepts.json")):
        try:
            tags = (json.load(open(p, encoding="utf-8")) or {}).get("tags") or {}
        except Exception:
            tags = {}
        if tags:
            break
    if not tags:
        print("[base] 缺少概念标签，先跑 em_boards.py")
        return 1
    day_tot = {}
    day_sec = {}
    for sym, arr in kl.items():
        code = sym[2:]
        ns = tags.get(code)
        if not ns:
            continue
        for day, amt in arr:
            day_tot[day] = day_tot.get(day, 0.0) + amt
            d = day_sec.setdefault(day, {})
            for n in ns:
                d[n] = d.get(n, 0.0) + amt
    days = {}
    for day, tot in day_tot.items():
        if tot <= 0:
            continue
        days[day] = {n: round(a / tot * 100, 3) for n, a in day_sec.get(day, {}).items()}
    days = dict(sorted(days.items()))
    json.dump({"schema": 2, "days": days}, open(OUT, "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))
    print("[base] days=%d 首=%s 末=%s concepts=%d" % (
        len(days), list(days)[0], list(days)[-1], len(days[list(days)[-1]])), flush=True)


if __name__ == "__main__":
    main()
