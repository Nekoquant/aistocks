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
import concurrent.futures
import datetime
import json
import os
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "live_amt.json")
URL = "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006,sh000688"
ALLMK = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=init")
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
    # 开盘前 15 分钟成交高度集中，线性外推会严重虚高，只报实测额、不臆造全天折算
    proj = round(amt_yi * TOTAL_MIN / mins, 0) if (amt_yi is not None and mins >= 15) else None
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
        "indices": [
            {"code": k, "name": v["name"], "price": v["price"], "pct": v["pct"]}
            for k, v in quotes.items()
        ],
        "is_today": day == now.strftime("%Y-%m-%d"),
        "regime": ({"code": "opening", "label": "开盘初", "max_themes": 0, "max_targets": 0}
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
        "median_pct": round(pcts[len(pcts) // 2], 2),
        "amt_yi": round(sum(x[1] for x in valid) / 1e8, 1),
        "zt": zt,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", dest="do_print", action="store_true")
    ap.add_argument("--breadth", action="store_true", help="同时抓全市场涨跌家数（新浪，约2秒）")
    args = ap.parse_args()
    res = fetch()
    if args.breadth:
        try:
            res["breadth"] = fetch_breadth()
        except Exception as e:
            res["breadth"] = None
            res["breadth_error"] = str(e)[:80]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    if args.do_print:
        print("[live_amt] %s %s 沪%.1f亿 + 深%.1f亿 = %.1f亿 | 折算%s亿 | %s" % (
            res["date"], res["as_of"], res["sh_yi"], res["sz_yi"],
            res["amount_yi"] or 0, res["projected_yi"], res["regime"]["label"]))
        if res.get("breadth"):
            b = res["breadth"]
            print("  宽度 涨%d/跌%d 中位数%+.2f%% 涨停%d 全市场%.1f亿" % (
                b["up"], b["down"], b["median_pct"], b["zt"], b["amt_yi"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
