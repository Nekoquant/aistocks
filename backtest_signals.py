# -*- coding: utf-8 -*-
"""异动信号有效性回测（规则回放法）。

背景：push_state.json 每日重置、alert.log 只记成功与否，本地没有历史推送
正文明细；PushPlus 开放接口需独立 access-key（发送 token 无权调用）。
因此采用「规则回放」：用候选股历史日K + 东财历史资金流重建各规则的历史
触发点，再统计 T+1/T+3/T+5 收益与胜率，判断哪类信号报了不涨。

数据源：
  日K(前复权) : web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=<code>,day,,,120,qfq
                返回 [日期,开,收,高,低,量(手)]
  历史资金流 : push2his.eastmoney.com/api/qt/stock/fflow/daykline/get
                klines: 日期,主力净额,小单,中单,大单,超大单,主力净占比,...
  基准        : sh000300 沪深300

用法：
  python backtest_signals.py            # 全量回测（带缓存）
  python backtest_signals.py --refresh  # 强制重拉行情
  python backtest_signals.py --json     # 输出完整 JSON
"""
import json
import os
import sys
import time
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "backtest_cache.json")
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}

BENCH = "sh000300"
WINDOW = 90          # 拉取天数
EVAL_DAYS = 60       # 回放最近 60 个交易日（留 T+5 余量）


def http_get(url, retries=3, sleep=0.12):
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            return urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
        except Exception:
            if i < retries - 1:
                time.sleep(0.35 * (i + 1))
    return ""


def secid(code):
    return ("1." if code.startswith("sh") else "0.") + code[2:]


def fetch_kline(code):
    """腾讯优先；腾讯限流(501)时回落新浪——2026-12-04 实测连续拉 277 只后
    腾讯全返 501，新浪同批可用。两源都是前复权日K，口径一致。"""
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq"
           % (code, WINDOW))
    raw = http_get(url)
    try:
        node = json.loads(raw)["data"][code]
        bars = node.get("qfqday") or node.get("day") or []
        out = []
        for b in bars:
            out.append({"d": b[0], "o": float(b[1]), "c": float(b[2]),
                        "h": float(b[3]), "l": float(b[4]), "v": float(b[5])})
        if out:
            return out
    except Exception:
        pass
    # 新浪回落：x([{day,open,high,low,close,volume}, ...])
    try:
        u = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/x/CN_MarketDataService.getKLineData"
             "?symbol=%s&scale=240&ma=no&datalen=%d" % (code, WINDOW))
        raw = http_get(u)
        arr = json.loads(raw[raw.index("(") + 1:raw.rindex(")")])
        return [{"d": b["day"], "o": float(b["open"]), "c": float(b["close"]),
                 "h": float(b["high"]), "l": float(b["low"]),
                 "v": float(b["volume"])} for b in arr]
    except Exception:
        return []


def fetch_flow(code):
    url = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?"
           "secid=%s&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
           "&klt=101&lmt=%d" % (secid(code), WINDOW))
    raw = http_get(url)
    try:
        klines = json.loads(raw)["data"]["klines"]
        out = {}
        for line in klines:
            f = line.split(",")
            out[f[0]] = {"net": float(f[1]), "pct_flow": float(f[6])}
        return out
    except Exception:
        return {}


def load_cache(refresh=False):
    if not refresh and os.path.exists(CACHE):
        try:
            return json.load(open(CACHE, encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)


def sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def macd_series(closes):
    """返回 (dif, dea) 数组，与 closes 等长。"""
    ema12 = ema26 = closes[0]
    difs, deas = [], []
    dea = 0.0
    for c in closes:
        ema12 = c * 2 / 13 + ema12 * 11 / 13
        ema26 = c * 2 / 27 + ema26 * 25 / 27
        dif = ema12 - ema26
        dea = dif * 2 / 10 + dea * 8 / 10
        difs.append(dif)
        deas.append(dea)
    return difs, deas


def build_signals(bars, flows):
    """在历史序列上复现各规则，返回 [{i, date, rule, pct, volr, net, flowpct}]。"""
    if len(bars) < 35:
        return []
    closes = [b["c"] for b in bars]
    vols = [b["v"] for b in bars]
    difs, deas = macd_series(closes)
    out = []
    start = max(35, len(bars) - EVAL_DAYS)
    end = len(bars) - 6           # 留 T+5 数据
    for i in range(start, end):
        d = bars[i]["d"]
        prev = closes[i - 1]
        pct = (closes[i] / prev - 1) * 100 if prev else 0
        v5 = sma(vols[max(0, i - 5):i], 5)
        volr = vols[i] / v5 if v5 else 0
        flow = flows.get(d, {})
        net = flow.get("net", 0)
        fp = flow.get("pct_flow", 0)
        # flow-dyn：主力净流入 >= 2亿 且 净占比 >= 15%
        if net >= 2e8 and fp >= 15:
            out.append({"i": i, "d": d, "rule": "flow-dyn", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
        # dyn_pct：动态池涨跌 >= 5%
        if pct >= 5:
            out.append({"i": i, "d": d, "rule": "dyn_pct", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
        # pct：个股涨跌告警（focus/watch 阈值不一，统一取 5%）
        if pct >= 5:
            out.append({"i": i, "d": d, "rule": "pct", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
        # ma20_up：收盘上穿 MA20
        ma20 = sma(closes[max(0, i - 19):i + 1], 20)
        pma20 = sma(closes[max(0, i - 20):i], 20)
        if ma20 and pma20 and closes[i] > ma20 and prev <= pma20:
            out.append({"i": i, "d": d, "rule": "ma20_up", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
        # volup 近似：日线放量上涨（真实 volup 用 5 分钟 K，历史拿不到，
        # 这里用「涨幅>=2% 且量>=5日均量1.5倍」近似，结论只作参考）
        if pct >= 2 and volr >= 1.5:
            out.append({"i": i, "d": d, "rule": "volup_like", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
        # macd 金叉（日线）
        if difs[i] > deas[i] and difs[i - 1] <= deas[i - 1]:
            out.append({"i": i, "d": d, "rule": "macd_gold", "pct": pct,
                        "volr": volr, "net": net, "fp": fp})
    return out


def evaluate(signals, bars, bench_bars):
    """给每个信号算 T+1/T+3/T+5 收益与超额。"""
    bench_map = {b["d"]: b["c"] for b in bench_bars}
    bdates = [b["d"] for b in bench_bars]
    for s in signals:
        i = s["i"]
        c0 = bars[i]["c"]
        for n in (1, 3, 5):
            j = i + n
            if j >= len(bars):
                s["r%d" % n] = None
                continue
            ret = (bars[j]["c"] / c0 - 1) * 100
            s["r%d" % n] = round(ret, 2)
            # 基准同期
            d0, d1 = bars[i]["d"], bars[j]["d"]
            if d0 in bench_map and d1 in bench_map:
                s["e%d" % n] = round(ret - (bench_map[d1] / bench_map[d0] - 1) * 100, 2)
            else:
                s["e%d" % n] = None
    return signals


def stat(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return {"n": 0}
    win = sum(1 for v in vals if v > 0) / len(vals) * 100
    sv = sorted(vals)
    return {"n": len(vals), "win": round(win, 1),
            "avg": round(sum(vals) / len(vals), 2),
            "med": round(sv[len(sv) // 2], 2)}


def summarize(all_sig, title, filt=None):
    rows = [s for s in all_sig if (filt is None or filt(s))]
    by = defaultdict(list)
    for s in rows:
        by[s["rule"]].append(s)
    print("\n### %s（样本 %d 个触发点）" % (title, len(rows)))
    print("%-12s %6s %8s %8s %8s %8s %8s" %
          ("规则", "次数", "T1胜率", "T1均", "T3均", "T5均", "T5超额"))
    for rule, grp in sorted(by.items(), key=lambda x: -len(x[1])):
        s1 = stat(grp, "r1")
        s3 = stat(grp, "r3")
        s5 = stat(grp, "r5")
        e5 = stat(grp, "e5")
        print("%-12s %6d %7s%% %7s%% %7s%% %7s%% %7s%%" %
              (rule, len(grp), s1.get("win", "-"), s1.get("avg", "-"),
               s3.get("avg", "-"), s5.get("avg", "-"), e5.get("avg", "-")))
    return {r: {"n": len(g), "t1": stat(g, "r1"), "t3": stat(g, "r3"),
                "t5": stat(g, "r5"), "e5": stat(g, "e5")} for r, g in by.items()}


def main():
    refresh = "--refresh" in sys.argv
    as_json = "--json" in sys.argv
    cache = load_cache(refresh)

    # 样本池：默认今日 push_state 推过的股票；--pool watchlist 用全候选池扩大样本
    if "--pool" in sys.argv:
        wl = json.load(open(os.path.join(HERE, "watchlist.json"), encoding="utf-8"))
        codes = sorted({("sh" if s["sym"].startswith(("6", "5")) else "sz") + s["sym"]
                        for s in wl.get("symbols", []) if str(s.get("sym", "")).isdigit()})
        print("样本池：%d 只（watchlist 全候选池）" % len(codes))
    else:
        state = json.load(open(os.path.join(HERE, "push_state.json"), encoding="utf-8"))
        codes = sorted({x.split("|", 1)[0] for x in state.get("sent", []) if x.split("|", 1)[0]})
        print("样本池：%d 只（今日 push_state 推过的股票）" % len(codes))
    if "--fill" in sys.argv:
        need = [c for c in codes if c in cache and not cache[c].get("bars")]
    else:
        need = [c for c in [BENCH] + codes if c not in cache]
    if need:
        print("拉取历史数据：%d 只 ..." % len(need))
    for k, c in enumerate(need):
        bars = fetch_kline(c)
        flows = fetch_flow(c) if c != BENCH else {}
        cache[c] = {"bars": bars, "flows": flows}
        if (k + 1) % 20 == 0:
            print("  已拉 %d/%d" % (k + 1, len(need)))
        time.sleep(0.12)
    if need:
        save_cache(cache)

    bench = cache[BENCH]["bars"]
    all_sig = []
    bad = 0
    for c in codes:
        d = cache.get(c, {})
        bars, flows = d.get("bars", []), d.get("flows", {})
        if not bars:
            bad += 1
            continue
        sigs = build_signals(bars, flows)
        all_sig.extend(evaluate(sigs, bars, bench))

    print("有效样本 %d 只（%d 只无数据），回放触发点 %d 个" %
          (len(codes) - bad, bad, len(all_sig)))

    out = {"meta": {"codes": len(codes), "signals": len(all_sig),
                    "window": EVAL_DAYS}, "summary": {}}

    out["summary"]["原始"] = summarize(all_sig, "原始规则")

    # 筛选优化：针对资金榜/动态池类信号
    print("\n=== 筛选条件对比（只看 flow-dyn + dyn_pct）===")
    base = [s for s in all_sig if s["rule"] in ("flow-dyn", "dyn_pct")]
    filters = [
        ("原始", lambda s: True),
        ("涨幅<=7%", lambda s: s["pct"] <= 7),
        ("涨幅 2~7%", lambda s: 2 <= s["pct"] <= 7),
        ("量比>=1.5", lambda s: s["volr"] >= 1.5),
        ("涨幅<=7%且量比>=1.5", lambda s: s["pct"] <= 7 and s["volr"] >= 1.5),
        ("前日主力净流入>0", lambda s: True),   # 占位，见下方专门处理
    ]
    for name, fn in filters[:-1]:
        rows = [s for s in base if fn(s)]
        s1, s3, s5 = stat(rows, "r1"), stat(rows, "r3"), stat(rows, "r5")
        e5 = stat(rows, "e5")
        print("%-22s 次数=%3d  T1胜=%5s%%  T1均=%6s%%  T3均=%6s%%  T5均=%6s%%  超额=%6s%%" %
              (name, len(rows), s1.get("win", "-"), s1.get("avg", "-"),
               s3.get("avg", "-"), s5.get("avg", "-"), e5.get("avg", "-")))
        out["summary"]["filter_" + name] = {"n": len(rows), "t1": s1, "t3": s3,
                                              "t5": s5, "e5": e5}

    if as_json:
        print("\n===JSON===")
        print(json.dumps(out, ensure_ascii=False))

    json.dump({"meta": out["meta"], "summary": out["summary"],
               "signals": all_sig},
              open(os.path.join(HERE, "data", "backtest_result.json"), "w",
                   encoding="utf-8"), ensure_ascii=False)
    print("\n明细已写入 data/backtest_result.json")


if __name__ == "__main__":
    main()
