"""实时两市成交额 / 指数快照 —— 固定源：腾讯行情 qt.gtimg.cn。

背景（2026-12-23）：
  desk.py 盘中模式读 q.json 的 breadth.amt_yi，但 q.json 在 15:15 被 review.py
  覆写成龙虎榜 schema（无 breadth 字段），次日开盘前量能恒为「未知」；新闻稿
  （同花顺 iFinD / 经济观察网）是突发事件式，不是定时接口，不能做决策输入。

本模块用腾讯行情的固定字段直接取两市实时成交额：
  qt.gtimg.cn/q=sh000001,sz399001
  f[3] 现价  f[32] 涨跌幅%  f[37] 成交额(万元)  f[30] 行情时间 YYYYMMDDHHMMSS
  两市成交额 = (沪市 + 深市) / 1e4 亿元；不含北交所（与 mood.json 历史口径一致）。

用法：
  python live_amt.py            # 写 data/live_amt.json
  python live_amt.py --print    # 同时打印摘要
"""
import argparse
import collections
import concurrent.futures
import datetime
import json
import os
import statistics
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "live_amt.json")
CURVE = os.path.join(HERE, "data", "amt_curve.json")
M5_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m5,,320"
URL = "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006,sh000688"
ALLMK = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=init")
ZTPOOL = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")
ZBPOOL = ("https://push2ex.eastmoney.com/getTopicZBPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/", "Accept-Encoding": "identity"}
INDEX_NAME = {"000001": "上证指数", "399001": "深证成指", "399006": "创业板指", "000688": "科创50"}
TOTAL_MIN = 245  # 9:25 集合竞价 5 分钟 + 9:30-11:30 + 13:00-15:00


def _f(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def elapsed_min(now=None):
    """当前时刻已计入的交易分钟数（9:25 集合竞价起算，首窗 5 分钟）。"""
    now = now or datetime.datetime.now()
    t = now.hour * 60 + now.minute
    if t < 9 * 60 + 25:
        return 0
    if t <= 9 * 60 + 30:
        return 5
    if t <= 11 * 60 + 30:
        return 5 + (t - (9 * 60 + 30))
    if t < 13 * 60:
        return 125
    if t <= 15 * 60:
        return 125 + min(t - 13 * 60, 120)
    return TOTAL_MIN


def _elapsed_of_hm(hm):
    """HHMM -> 已交易分钟数（与 elapsed_min 同口径）。"""
    try:
        t = int(hm[:2]) * 60 + int(hm[2:])
    except Exception:
        return None
    if t <= 9 * 60 + 30:
        return 5
    if t <= 11 * 60 + 30:
        return 5 + (t - (9 * 60 + 30))
    if t < 13 * 60:
        return 125
    return min(125 + (t - 13 * 60), TOTAL_MIN)


def build_curve():
    """用腾讯近 8 个交易日沪深 5 分钟成交量，算每个时点的历史累计占比中位数。

    A 股日内成交前高后低，按分钟线性外推会把早盘成交量放大近一倍
    （10:25 实测占全天约 43.6%，线性只按 24.5% 算 -> 虚高到 2 万亿）。
    改为实测额 / 历史同窗累计占比，曲线按日缓存，样本不足 3 日退回线性。
    """
    by_day = collections.defaultdict(lambda: collections.defaultdict(float))
    for code in ("sh000001", "sz399001"):
        try:
            req = urllib.request.Request(M5_URL % code, headers=UA)
            raw = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
            rows = json.loads(raw)["data"][code]["m5"]
        except Exception:
            continue
        for r in rows:
            ts = str(r[0])
            if len(ts) < 12:
                continue
            em = _elapsed_of_hm(ts[8:12])
            if em:
                by_day[ts[:8]][em] += _f(r[5])
    days = {d: v for d, v in by_day.items() if sum(v.values()) > 0}
    if len(days) < 3:
        return None
    ratios = {}
    for em in range(5, TOTAL_MIN + 1, 5):
        vals = []
        for v in days.values():
            tot = sum(v.values())
            cum = sum(a for k, a in v.items() if k <= em)
            vals.append(cum / tot)
        ratios[str(em)] = round(statistics.median(vals), 4)
    return {"updated": datetime.datetime.now().strftime("%Y-%m-%d"),
            "days": len(days), "ratio": ratios}


def load_curve(force=False):
    """当天缓存直接复用，跨天或缺失才重算。"""
    if not force and os.path.exists(CURVE):
        try:
            c = json.load(open(CURVE, encoding="utf-8"))
            if c.get("updated") == datetime.date.today().isoformat() and len(c.get("ratio", {})) >= 40:
                return c
        except Exception:
            pass
    c = build_curve()
    if c:
        os.makedirs(os.path.dirname(CURVE), exist_ok=True)
        with open(CURVE, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=2)
    return c


def project_amount(amt_yi, mins, curve=None):
    """按历史同窗累计占比折算全天成交额；样本不足才退回线性。"""
    if amt_yi is None or not mins or mins < 15:
        return None, None
    c = curve or load_curve()
    if c and c.get("ratio"):
        key = str(min(TOTAL_MIN, max(5, (mins // 5) * 5)))
        ratio = c["ratio"].get(key)
        if ratio and ratio >= 0.05:
            return round(amt_yi / ratio, 0), {"method": "历史同窗占比", "days": c.get("days"), "ratio": ratio}
    return round(amt_yi * TOTAL_MIN / mins, 0), {"method": "线性", "days": 0, "ratio": round(mins / TOTAL_MIN, 4)}


def regime_of(amount_yi):
    """与 desk.py / regime.py 同一套量能四档阈值。"""
    if amount_yi is None or amount_yi <= 0:
        return {"code": "unknown", "label": "量能未知", "max_themes": 0, "max_targets": 0}
    if amount_yi < 13000:
        return {"code": "tight", "label": "<1.3万亿", "max_themes": 1, "max_targets": 2}
    if amount_yi < 15000:
        return {"code": "low", "label": "1.3-1.5万亿", "max_themes": 1, "max_targets": 2}
    if amount_yi < 18000:
        return {"code": "mid", "label": "1.5-1.8万亿", "max_themes": 2, "max_targets": 4}
    if amount_yi < 20000:
        return {"code": "easy", "label": "1.8-2万亿", "max_themes": 2, "max_targets": 4}
    return {"code": "trend", "label": ">2万亿", "max_themes": 3, "max_targets": 4}


def fetch():
    req = urllib.request.Request(URL, headers=UA)
    raw = urllib.request.urlopen(req, timeout=12).read().decode("gbk", "ignore")
    quotes = {}
    for line in raw.strip().split("\n"):
        body = line.split('"')
        if len(body) < 2 or "~" not in body[1]:
            continue
        f = body[1].split("~")
        if len(f) < 38:
            continue
        code = f[2]
        ts = f[30] if len(f) > 30 else ""
        quotes[code] = {
            "name": INDEX_NAME.get(code, f[1]),
            "price": _f(f[3]),
            "pct": _f(f[32]),
            "amt_wan": _f(f[37]),
            "ts": ts,
        }
    sh = quotes.get("000001", {})
    sz = quotes.get("399001", {})
    sh_yi = sh.get("amt_wan", 0.0) / 1e4
    sz_yi = sz.get("amt_wan", 0.0) / 1e4
    amt_yi = round(sh_yi + sz_yi, 1) if (sh or sz) else None
    mins = elapsed_min()
    # 开盘前 15 分钟成交高度集中，不做全天折算；之后按历史同窗占比折算
    proj, proj_meta = project_amount(amt_yi, mins)
    ts = sh.get("ts") or sz.get("ts") or ""
    day = ("%s-%s-%s" % (ts[:4], ts[4:6], ts[6:8])) if len(ts) >= 8 else ""
    now = datetime.datetime.now()
    return {
        "date": day,
        "as_of": ("%s:%s:%s" % (ts[8:10], ts[10:12], ts[12:14])) if len(ts) >= 14 else "",
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "腾讯行情 qt.gtimg.cn（sh000001+sz399001 成交额字段）",
        "sh_yi": round(sh_yi, 1),
        "sz_yi": round(sz_yi, 1),
        "amount_yi": amt_yi,
        "elapsed_min": mins,
        "projected_yi": proj,
        "projection": proj_meta,
        "indices": [
            {"code": k, "name": v["name"], "price": v["price"], "pct": v["pct"]}
            for k, v in quotes.items()
        ],
        "is_today": day == now.strftime("%Y-%m-%d"),
        "regime": ({"code": "opening", "label": "盘前竞价", "desc": "竞价不判涨停门槛，09:30 后按三闸门确认",
                    "max_themes": 0, "max_targets": 0}
                   if mins and mins < 15 else regime_of(proj if proj is not None else amt_yi)),
    }


def fetch_breadth():
    """新浪全市场 56 页并发，取今日涨跌家数 / 中位数 / 涨停数 / 成交额（元）。"""
    def page(p):
        for _ in range(2):
            try:
                req = urllib.request.Request(ALLMK.format(p=p), headers=UA)
                t = urllib.request.urlopen(req, timeout=8).read().decode("gbk", "ignore").strip()
                if not t or t == "null":
                    return []
                return json.loads(t)
            except Exception:
                time.sleep(0.2)
        return []

    with concurrent.futures.ThreadPoolExecutor(10) as ex:
        pages = list(ex.map(page, range(1, 61)))
    seen, valid = set(), []
    for rows in pages:
        for r in rows:
            code = r.get("code")
            if not code or code in seen:
                continue
            seen.add(code)
            # 与 market_mood.py 的 breadth 口径一致：剔除北交所 bj
            if str(r.get("symbol") or "").startswith("bj"):
                continue
            pct, vol = _f(r.get("changepercent")), _f(r.get("volume"))
            if vol == 0 and pct == 0:
                continue
            valid.append((pct, _f(r.get("amount")), r.get("name", ""), r.get("symbol", "")))
    if not valid:
        return None
    pcts = sorted(x[0] for x in valid)
    up = sum(1 for p in pcts if p > 0)
    down = sum(1 for p in pcts if p < 0)
    zt = sum(1 for p, a, n, s in valid if p >= (19.8 if (s.startswith("sz30") or s.startswith("sh68")) else 9.8))
    return {
        "total": len(valid), "up": up, "down": down,
        "flat": len(valid) - up - down,
        "breadth": round(up / max(up + down, 1) * 100, 1),
        "median_pct": round(pcts[len(pcts) // 2], 2),
        "drop5_count": sum(1 for p in pcts if p <= -5),
        "rise5_count": sum(1 for p in pcts if p >= 5),
        "amt_yi": round(sum(x[1] for x in valid) / 1e8, 1),
        "zt": zt,
    }


def fetch_limit_pools(day=None):
    """实时涨停池/炸板池（东财 push2ex，与 mood.json 的 zt_count/zb_rate/max_lbc 同源同口径）。

    返回 {zt, zb, zb_rate_pct, max_lbc}；任一池失败返回 None，不编数字。
    """
    d = (day or datetime.date.today().strftime("%Y%m%d")).replace("-", "")
    hdr = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/",
           "Accept-Encoding": "identity"}
    out = {}
    for key, url in (("zt", ZTPOOL), ("zb", ZBPOOL)):
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url.format(d=d), headers=hdr),
                                         timeout=10).read().decode("utf-8", "ignore")
            data = (json.loads(raw) or {}).get("data") or {}
            pool = data.get("pool") or []
            out[key] = int(data.get("tc") if data.get("tc") is not None else len(pool))
            if key == "zt":
                out["max_lbc"] = max((int(x.get("lbc") or 0) for x in pool), default=0)
        except Exception:
            return None
    zt, zb = out.get("zt") or 0, out.get("zb") or 0
    if zt + zb <= 0:
        return None
    out["zb_rate_pct"] = round(zb / (zt + zb) * 100, 1)
    out["source"] = "东财涨停池/炸板池（push2ex 实时）"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", dest="do_print", action="store_true")
    ap.add_argument("--breadth", action="store_true", help="同时抓全市场涨跌家数与涨停/炸板池（约3秒）")
    args = ap.parse_args()
    res = fetch()
    if args.breadth:
        try:
            res["breadth"] = fetch_breadth()
        except Exception as e:
            res["breadth"] = None
            res["breadth_error"] = str(e)[:80]
        try:
            res["limit"] = fetch_limit_pools(res.get("date"))
        except Exception as e:
            res["limit"] = None
            res["limit_error"] = str(e)[:80]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    if args.do_print:
        print("[live_amt] %s %s 沪%.1f亿 + 深%.1f亿 = %.1f亿 | 折算%s亿 | %s" % (
            res["date"], res["as_of"], res["sh_yi"], res["sz_yi"],
            res["amount_yi"] or 0, res["projected_yi"], res["regime"]["label"]))
        if res.get("breadth"):
            b = res["breadth"]
            print("  宽度 涨%d/跌%d 中位数%+.2f%% 涨停%d 跌超5%% %d家 全市场%.1f亿" % (
                b["up"], b["down"], b["median_pct"], b["zt"],
                b.get("drop5_count") or 0, b["amt_yi"]))
        if res.get("limit"):
            lm = res["limit"]
            print("  涨停池 %d家 / 炸板 %d家 = 炸板率%.1f%% · 最高%d板" % (
                lm["zt"], lm["zb"], lm["zb_rate_pct"], lm.get("max_lbc") or 0))
    # R2 最终标的：盘中滚动（每 5 分钟一次，09:35 起），异常静默。
    # 2026-12-24 复盘结论：对方 R2 卡片是盘中滚动口径（其「09:25竞价」一栏实为发布时实时价），
    # 盘前竞价口径选不出同类标的，故不再在 09:20-09:40 出盘前清单。
    try:
        import datetime as _dt
        import r2 as _r2
        _now = _dt.datetime.now(_r2.CST)
        if _r2.session_of(_now) == "open" and _now.minute % 5 == 0:
            _r2.capture(do_print=args.do_print, do_push=True)
    except Exception as _e:
        sys.stderr.write("[live_amt] r2 intraday skipped: %s\n" % str(_e)[:100])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
