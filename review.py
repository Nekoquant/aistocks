#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A 股收盘复盘引擎（WorkBuddy 云端定时任务，每天两次）

    python3 review.py --mode close        # 15:15 收盘复盘
    python3 review.py --mode lhb          # 17:30 龙虎榜复盘
    python3 review.py --mode close --date 2026-11-06 --force   # 调试历史日期

与盘中脚本的分工：
    check.py      —— 单只快照 + 涨跌幅/价位告警（盘中问答取数）
    intraday.py   —— 盘中简报 + 突破信号（10:30 / 14:30）
    review.py     —— 收盘复盘（15:15）+ 龙虎榜（17:30）

输出：JSON 到 stdout（或 --out 指定文件），模型只负责渲染成中文报告。

诚实口径（不可违背）：
    - 主力资金净流入拿不到，只写「放量/缩量/资金活跃」，绝不写「主力净流入」。
    - 严格首板必须区分 首板 / 二波起板 / 连板。
    - MA888 必须前复权（close ÷ f），不复权结论会相反。
    - 跌停池接口经常返空，用全市场快照按各板阈值反算兜底。
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/1.0)"}

# 数据源
QT = "https://qt.gtimg.cn/q="
KLINE = ("https://quotes.sina.cn/cn/api/json_v2.php/"
         "CN_MarketDataService.getKLineData?symbol={sym}&scale={scale}&ma=no&datalen={n}")
ALLMK = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")
SECTOR_HY = "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php"
SECTOR_GN = "https://vip.stock.finance.sina.com.cn/q/view/newFLJK.php?param=class"
NODE_MEMBER = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               "Market_Center.getHQNodeData?page=1&num={n}&sort=changepercent&asc=0&node={node}")
ZTPOOL = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")
ZBPOOL = ("https://push2ex.eastmoney.com/getTopicZBPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")
QFQ = "https://finance.sina.com.cn/realstock/company/{sym}/qfq.js"
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"

INDEX_CODES = {
    "sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指",
    "sh000688": "科创50", "sh000016": "上证50",
    "sh000300": "沪深300", "sh000905": "中证500", "sh000852": "中证1000",
}

# 复盘阈值
FIRST_WIN = 20        # 严格首板前溯交易日数
ROT_VOLR = 1.2        # 轮动判定：段量占比 ≥ 全天均值 ×1.2
ROT_OVERLAP = 1       # 轮动判定：与新封 TOP3 行业重合 ≤1
LHB_TOP_N = 15        # 龙虎榜席位明细重点分析的净买入前 N 只


# ---------------------------------------------------------------- 工具

def http_get(url, enc="utf-8", referer="https://finance.sina.com.cn", timeout=20):
    req = urllib.request.Request(url, headers={**UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, "ignore")


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def normalize(raw: str) -> str:
    s = raw.strip().lower()
    if not s:
        return ""
    if re.fullmatch(r"(sh|sz|bj)\d{6}", s):
        return s
    if not re.fullmatch(r"\d{6}", s):
        return ""
    if s.startswith(("6", "9")):
        return "sh" + s
    if s.startswith(("0", "2", "3")):
        return "sz" + s
    if s.startswith(("4", "8", "920")):
        return "bj" + s
    return ""


def prefix(code) -> str:
    c = str(code).zfill(6)
    if c.startswith(("60", "68", "90")):
        return "sh"
    if c.startswith(("00", "30", "20")):
        return "sz"
    if c.startswith(("92", "8", "4")):
        return "bj"
    return "sh"


def limit_band(name: str, sym: str) -> float:
    if sym.startswith("bj"):
        return 30.0
    if sym.startswith("sh688") or sym.startswith("sz30"):
        return 20.0
    if "ST" in name.upper():
        return 5.0
    return 10.0


# ---------------------------------------------------------------- 取数

def fetch_quotes(symbols):
    """腾讯快照，返回 {sym: quote}。额外含字段43振幅 amp。"""
    out = {}
    BATCH = 60
    for i in range(0, len(symbols), BATCH):
        chunk = symbols[i:i + BATCH]
        try:
            text = http_get(QT + ",".join(chunk), enc="gbk", referer="https://gu.qq.com/")
        except Exception:
            continue
        for line in text.splitlines():
            m = re.match(r'v_([a-z]{2}\d{6})="(.*)";?\s*$', line.strip())
            if not m:
                continue
            sym, body = m.group(1), m.group(2)
            f = body.split("~")
            if len(f) < 45:
                continue
            try:
                out[sym] = {
                    "name": f[1].strip(),
                    "price": _f(f[3]), "pc": _f(f[4]), "open": _f(f[5]),
                    "pct": _f(f[32]), "high": _f(f[33]), "low": _f(f[34]),
                    "volume": _f(f[36]), "amt": _f(f[37]) * 1e4,
                    "turnover": _f(f[38]), "amp": _f(f[43]),
                    "lt_mv": _f(f[44]) * 1e4, "total_mv": _f(f[45]) * 1e4,
                }
            except (ValueError, IndexError):
                continue
    return out


def fetch_kline(sym, scale=240, n=1000):
    """新浪 K 线，返回 [{day,open,high,low,close,volume}]。scale=5 分时、240 日线。"""
    u = KLINE.format(sym=sym, scale=scale, n=n)
    for _ in range(3):
        try:
            t = http_get(u).strip()
            if not t or t == "null":
                return []
            data = json.loads(t)
            return [{
                "day": b["day"], "open": _f(b.get("open")), "high": _f(b.get("high")),
                "low": _f(b.get("low")), "close": _f(b.get("close")),
                "volume": _f(b.get("volume")),
            } for b in data]
        except Exception:
            time.sleep(0.3)
    return []


def fetch_allmarket():
    """全市场快照，返回 rows。"""
    def page(p):
        u = ALLMK.format(p=p)
        for _ in range(2):
            try:
                t = http_get(u).strip()
                if not t or t == "null":
                    return []
                return json.loads(t)
            except Exception:
                time.sleep(0.2)
        return []

    with ThreadPoolExecutor(10) as ex:
        pages = list(ex.map(page, range(1, 61)))
    rows = []
    for p in pages:
        rows.extend(p)
    return rows


def fetch_sectors(gn=False):
    """新浪行业/概念板块。返回 [{code,name,n,pct,amt,lead,lead_pct}] 按涨跌幅降序。"""
    u = SECTOR_GN if gn else SECTOR_HY
    try:
        t = http_get(u, enc="gbk")
        body = t[t.index("{"):t.rindex("}") + 1]
        d = json.loads(body)
    except Exception:
        return []
    out = []
    for k, v in d.items():
        f = v.split(",")
        try:
            out.append({
                "code": k, "name": f[1], "n": int(f[2]), "pct": _f(f[5]),
                "amt": _f(f[7]), "lead": f[12], "lead_pct": _f(f[9]),
            })
        except (ValueError, IndexError):
            continue
    out.sort(key=lambda x: -x["pct"])
    return out


def fetch_sector_members(node, n=200):
    """板块成分股（按涨跌幅降序），返回 rows。"""
    try:
        t = http_get(NODE_MEMBER.format(n=n, node=node)).strip()
        if not t or t == "null":
            return []
        return json.loads(t)
    except Exception:
        return []


def fetch_ztpool(date_str, zb=False):
    """东财涨停池/炸板池，返回 pool 列表。"""
    u = (ZBPOOL if zb else ZTPOOL).format(d=date_str)
    try:
        t = http_get(u, referer="https://quote.eastmoney.com/")
        j = json.loads(t)
        return (j.get("data") or {}).get("pool") or []
    except Exception:
        return []


def fetch_qfq(sym):
    """新浪前复权因子，返回 sorted [{d, f}]。历史价 = close ÷ f。"""
    try:
        t = http_get(QFQ.format(sym=sym), enc="gbk")
        body = t[t.index("{"):t.rindex("}") + 1]
        j = json.loads(body)
        return sorted([(x["d"], _f(x["f"])) for x in (j or {}).get("data", [])],
                      key=lambda z: z[0])
    except Exception:
        return []


def fetch_global():
    """隔夜外盘：美股三指数 + 港股恒指。返回 [{name,close,pct}]。"""
    codes = {"usDJI": "道琼斯", "usIXIC": "纳斯达克", "usINX": "标普500", "hkHSI": "恒生指数"}
    out = []
    try:
        t = http_get(QT + ",".join(codes.keys()), enc="gbk", referer="https://gu.qq.com/")
        for line in t.splitlines():
            m = re.match(r'v_([A-Za-z]+)="(.*)";?\s*$', line.strip())
            if not m:
                continue
            sym, body = m.group(1), m.group(2)
            if sym not in codes:
                continue
            f = body.split("~")
            if len(f) < 33:
                continue
            out.append({"name": codes[sym], "close": _f(f[3]), "pct": _f(f[32])})
    except Exception:
        pass
    return out


def fetch_lhb(date_str):
    """龙虎榜榜单，返回 rows（按净买入额降序）。"""
    u = (f"{DC}?reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=ALL"
         f"&filter=(TRADE_DATE%3D%27{date_str}%27)&pageNumber=1&pageSize=200"
         f"&sortColumns=BILLBOARD_NET_AMT&sortTypes=-1&source=WEB&client=WEB")
    try:
        j = json.loads(http_get(u, referer="https://data.eastmoney.com/"))
        return (j.get("result") or {}).get("data") or []
    except Exception:
        return []


def fetch_lhb_seats(date_str, side):
    """龙虎榜营业部明细。side: 'BUY'/'SELL'。返回 rows。"""
    rpt = f"RPT_BILLBOARD_DAILYDETAILS{side}"
    out, page = [], 1
    while True:
        u = (f"{DC}?reportName={rpt}&columns=ALL"
             f"&filter=(TRADE_DATE%3D%27{date_str}%27)&pageNumber={page}&pageSize=500"
             f"&sortColumns=BUY&sortTypes=-1&source=WEB&client=WEB")
        try:
            j = json.loads(http_get(u, referer="https://data.eastmoney.com/"))
        except Exception:
            break
        data = (j.get("result") or {}).get("data") or []
        out.extend(data)
        if len(data) < 500:
            break
        page += 1
        if page > 5:
            break
    return out


# ---------------------------------------------------------------- 指标

def _mean(arr):
    return sum(arr) / len(arr) if arr else 0.0


def _ema(arr, n):
    k = 2 / (n + 1)
    e = arr[0]
    out = [e]
    for v in arr[1:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def adjust_close(bars, fac):
    """前复权收盘价序列。fac = sorted [(d, f)]，历史价 = close ÷ f。"""
    adj = []
    for b in bars:
        d = b["day"][:10]
        f = 1.0
        for dd, ff in fac:
            if dd <= d:
                f = ff
            else:
                break
        adj.append(b["close"] / f if f > 0 else b["close"])
    return adj


def calc_tech(bars, fac):
    """技术面：MA5/10/20/60/888 + MACD(12,26,9)。输入已前复权收盘序列。"""
    n = len(bars)
    def ma(m):
        return round(_mean(bars[-m:]), 2) if n >= m else None
    if n < 60:
        return None
    e12 = _ema(bars, 12)
    e26 = _ema(bars, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = _ema(dif, 9)
    hist = [(a - b) * 2 for a, b in zip(dif, dea)]
    return {
        "ma5": ma(5), "ma10": ma(10), "ma20": ma(20), "ma60": ma(60),
        "ma888": ma(888),
        "dif": round(dif[-1], 4), "dea": round(dea[-1], 4),
        "hist": round(hist[-1], 4), "hist_prev": round(hist[-2], 4),
    }


# ---------------------------------------------------------------- 宽度/涨跌停

def calc_breadth(rows):
    """涨跌家数分布 + 中位涨跌幅 + 总成交额。"""
    seen, valid = set(), []
    for r in rows:
        code = r.get("code")
        if not code or code in seen:
            continue
        seen.add(code)
        pct = _f(r.get("changepercent"))
        vol = _f(r.get("volume"))
        if vol == 0 and pct == 0:
            continue
        valid.append({"name": r.get("name", ""), "sym": r.get("symbol", ""),
                      "pct": pct, "amt": _f(r.get("amount"))})
    n = len(valid)
    if n == 0:
        return {"total": 0, "up": 0, "down": 0, "flat": 0, "median_pct": 0, "amt_yi": 0}
    pcts = sorted(r["pct"] for r in valid)
    up = sum(1 for p in pcts if p > 0)
    down = sum(1 for p in pcts if p < 0)
    return {
        "total": n, "up": up, "down": down, "flat": n - up - down,
        "median_pct": round(pcts[n // 2], 2),
        "amt_yi": round(sum(r["amt"] for r in valid) / 1e8, 0),
    }


def calc_limit_stats(rows):
    """精确涨跌停（按各板阈值反算，兜底跌停池返空）。容差 0.6pp。"""
    zt_n = dt_n = 0
    dt_list = []
    for r in rows:
        pct = _f(r.get("changepercent"))
        name = r.get("name", "")
        sym = r.get("symbol", "")
        band = limit_band(name, sym)
        if pct >= band - 0.6:
            zt_n += 1
        elif pct <= -(band - 0.6):
            dt_n += 1
            dt_list.append({"name": name, "pct": round(pct, 2)})
    dt_list.sort(key=lambda x: x["pct"])
    return {"zt": zt_n, "dt": dt_n, "dt_list": dt_list[:30]}


# ---------------------------------------------------------------- 涨停池 / 首板

def board_ladder(zt):
    """连板梯队 + 封板时段分布 + 炸板统计。"""
    ladder = [x for x in zt if x.get("lbc", 1) >= 2]
    ladder.sort(key=lambda x: -x["lbc"])
    seg_zt = Counter()
    for x in zt:
        seg_zt[seg_of(x["fbt"])] += 1
    hyb = Counter(x.get("hybk", "其他") for x in zt)
    return {
        "ladder": [{
            "name": x.get("n", ""), "lbc": x.get("lbc", 1),
            "hybk": x.get("hybk", ""), "fund_yi": round(_f(x.get("fund")) / 1e8, 2),
            "fbt": x.get("fbt", 0), "zbc": x.get("zbc", 0),
        } for x in ladder[:12]],
        "seg_dist": {str(k): v for k, v in sorted(seg_zt.items())},
        "top_hy": hyb.most_common(8),
    }


def seg_of(t):
    """封板时间（如 92500/100300）→ 时段索引 0-7。"""
    t = int(t or 0)
    mins = (t // 10000) * 60 + (t // 100) % 100
    edges = [(570, 600), (600, 630), (630, 660), (660, 690),
             (780, 810), (810, 840), (840, 870), (870, 901)]
    for i, (a, b) in enumerate(edges):
        if a <= mins < b:
            return i
    return 0 if mins < 570 else 7


def is_limit_close(prev_close, close, band):
    if prev_close <= 0:
        return False
    return (close / prev_close - 1) * 100 >= band - 0.5


def strict_first_board(zt, day):
    """严格首板：lbc==1 且前 20 交易日无涨停。返回 (first, second, new) 三档。day 为带横线日期。"""
    cands = [x for x in zt if x.get("lbc", 1) == 1]

    def judge(x):
        code = str(x.get("c", "")).zfill(6)
        sym = prefix(code) + code
        k = fetch_kline(sym, scale=240, n=40)
        band = limit_band(x.get("n", ""), sym)
        # 过滤掉指定日之后（历史复盘时），并去掉最后一天（当日）
        hist = [b for b in k if b["day"][:10] <= day]
        if len(hist) < FIRST_WIN + 1:
            return (x, "new", 0)
        hist = hist[:-1][-FIRST_WIN:]
        cnt = 0
        for i in range(1, len(hist)):
            if is_limit_close(hist[i - 1]["close"], hist[i]["close"], band):
                cnt += 1
        return (x, "first" if cnt == 0 else "second", cnt)

    first, second, new = [], [], []
    if cands:
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(judge, cands))
        for x, kind, cnt in res:
            item = {"name": x.get("n", ""), "code": str(x.get("c", "")).zfill(6),
                    "hybk": x.get("hybk", ""), "pct": round(_f(x.get("zdp")), 2),
                    "fbt": x.get("fbt", 0), "fund_yi": round(_f(x.get("fund")) / 1e8, 2)}
            if kind == "first":
                first.append(item)
            elif kind == "second":
                item["prev_limits"] = cnt
                second.append(item)
            else:
                new.append(item)
    return {"first": first, "second": second, "new": new}


# ---------------------------------------------------------------- 板块分化

def sector_detail(sector, members):
    """板块内部分化：上涨占比 + 中位 + P90-P10 极差 + 首尾。"""
    ps = sorted([_f(m.get("changepercent")) for m in members], reverse=True)
    if not ps:
        return None
    n = len(ps)
    up = sum(1 for p in ps if p > 0)
    def q(f):
        i = min(n - 1, max(0, int((n - 1) * f)))
        return ps[i]
    p90, p10 = q(0.1), q(0.9)
    return {
        "name": sector["name"], "pct": sector["pct"], "n": n,
        "up_ratio": round(up / n * 100, 0), "median": round(ps[n // 2], 2),
        "p90": round(p90, 2), "p10": round(p10, 2), "range": round(p90 - p10, 2),
        "top": [(m.get("name", ""), round(_f(m.get("changepercent")), 2))
                for m in members[:3]],
        "bottom": [(m.get("name", ""), round(_f(m.get("changepercent")), 2))
                   for m in members[-3:]],
    }


# ---------------------------------------------------------------- 分时八段

def intraday_segments(sym, day):
    """指数分时八段。返回 [{seg,pct,vol_share}] 与全天量。day 为带横线日期。"""
    bars = fetch_kline(sym, scale=5, n=60)
    bars = [b for b in bars if b["day"].startswith(day)]
    if len(bars) < 48:
        return [], 0
    bounds = [(0, 6), (6, 12), (12, 18), (18, 24),
              (24, 30), (30, 36), (36, 42), (42, 48)]
    labels = ["09:30-10:00", "10:00-10:30", "10:30-11:00", "11:00-11:30",
              "13:00-13:30", "13:30-14:00", "14:00-14:30", "14:30-15:00"]
    tot = sum(b["volume"] for b in bars)
    out = []
    prev = None
    for (s, e), lb in zip(bounds, labels):
        sub = bars[s:e]
        if not sub:
            continue
        base = prev if prev else sub[0]["open"]
        vol = sum(b["volume"] for b in sub)
        out.append({
            "seg": lb, "pct": round((sub[-1]["close"] / base - 1) * 100, 2),
            "vol_share": round(vol / tot * 100, 1) if tot > 0 else 0,
        })
        prev = sub[-1]["close"]
    return out, tot


def rotation_judge(zt, segs):
    """轮动判定：某时段新封 >0 + 与全天封板 TOP3 行业重合 ≤1 + 段量占比 ≥ 均值 ×1.2。"""
    # 全天封板行业 TOP3
    hyb = Counter(x.get("hybk", "") for x in zt)
    top3 = {h for h, _ in hyb.most_common(3)}
    avg_share = 100.0 / 8
    # 每段新封（首封时间落该段的）
    seg_new = defaultdict(set)
    for x in zt:
        seg_new[seg_of(x["fbt"])].add(x.get("hybk", ""))
    rotations = []
    for i, seg in enumerate(segs):
        new_hy = seg_new.get(i, set())
        overlap = len(new_hy & top3)
        if new_hy and overlap <= ROT_OVERLAP and seg["vol_share"] >= avg_share * ROT_VOLR:
            rotations.append({
                "seg": seg["seg"], "new_hy": sorted(new_hy),
                "vol_share": seg["vol_share"],
            })
    return rotations


# ---------------------------------------------------------------- close 模式

def collect_close(day, date_str, watch_symbols):
    out = {"day": day, "mode": "close",
           "generated_at": datetime.now(CST).strftime("%H:%M")}

    # 1 指数（含沪深300/500/1000）
    idx = fetch_quotes(list(INDEX_CODES.keys()))
    indices = []
    for sym, cn in INDEX_CODES.items():
        q = idx.get(sym)
        if not q:
            continue
        indices.append({
            "name": cn, "close": round(q["price"], 2), "pct": round(q["pct"], 2),
            "open_pct": round((q["open"] / q["pc"] - 1) * 100, 2) if q["pc"] > 0 else 0,
            "high": round(q["high"], 2), "low": round(q["low"], 2),
            "amp": round(q["amp"], 2), "amt_yi": round(q["amt"] / 1e8, 0),
        })
    out["indices"] = indices

    # 2 全市场宽度 + 精确涨跌停
    rows = fetch_allmarket()
    out["breadth"] = calc_breadth(rows)
    out["limit"] = calc_limit_stats(rows)

    # 3 涨停池 + 连板梯队 + 严格首板
    zt = fetch_ztpool(date_str)
    zb = fetch_ztpool(date_str, zb=True)
    out["zt_count"] = len(zt)
    out["zb_count"] = len(zb)
    out["blow_rate"] = round(len(zb) / (len(zt) + len(zb)) * 100, 1) if (len(zt) + len(zb)) else 0
    out["ladder"] = board_ladder(zt)
    out["first_board"] = strict_first_board(zt, day)

    # 4 板块强弱 + 内部分化（红盘前3 + 绿盘后3）
    sectors = fetch_sectors(gn=False)
    out["sectors_up"] = sectors[:5]
    out["sectors_down"] = list(reversed(sectors[-5:]))
    detail_targets = sectors[:3] + sectors[-3:]
    details = []
    for s in detail_targets:
        members = fetch_sector_members(s["code"])
        d = sector_detail(s, members)
        if d:
            details.append(d)
    out["sector_detail"] = details

    # 5 分时八段 + 轮动判定
    out["seg_sh"] = intraday_segments("sh000001", day)[0]
    out["seg_cyb"] = intraday_segments("sz399006", day)[0]
    segs = out["seg_sh"] or out["seg_cyb"]
    out["rotation"] = rotation_judge(zt, segs)

    # 6 自选技术面（MA888 前复权 + MACD）
    techs = []
    if watch_symbols:
        with ThreadPoolExecutor(8) as ex:
            techs = list(ex.map(
                lambda item: tech_one(item[0], item[1], day),
                watch_symbols))
        techs = [t for t in techs if t]
    out["tech"] = techs

    # 7 隔夜外盘
    out["global"] = fetch_global()

    return out


def tech_one(sym, alias, day):
    k = fetch_kline(sym, scale=240, n=1000)
    k = [b for b in k if b["day"][:10] <= day]
    if len(k) < 60:
        return None
    fac = fetch_qfq(sym)
    adj = adjust_close(k, fac)
    t = calc_tech(adj, fac)
    if not t:
        return None
    close = k[-1]["close"]
    prev_close = k[-2]["close"] if len(k) >= 2 else close
    t.update({
        "sym": sym, "alias": alias,
        "close": round(close, 2),
        "pct": round((close / prev_close - 1) * 100, 2) if prev_close > 0 else 0,
        "dev_ma888": round((close / t["ma888"] - 1) * 100, 2) if t["ma888"] else None,
        "vol_ratio": round(k[-1]["volume"] / (_mean([b["volume"] for b in k[-6:-1]]) or 1), 2),
        "nqfq": len(fac),
    })
    return t


# ---------------------------------------------------------------- lhb 模式

def seat_kind(name):
    if "机构专用" in name:
        return "机构"
    if "股通专用" in name:
        return "北向"
    return "游资"


def collect_lhb(day, date_str):
    out = {"day": day, "mode": "lhb",
           "generated_at": datetime.now(CST).strftime("%H:%M")}

    # 龙虎榜接口 TRADE_DATE 用带横线日期
    board = fetch_lhb(day)
    # 去重：同一代码可能因多个上榜原因出现多条，保留净买入额最大的一条
    seen = {}
    for x in board:
        code = str(x.get("SECURITY_CODE", "")).zfill(6)
        if code not in seen or _f(x.get("BILLBOARD_NET_AMT")) > _f(seen[code].get("BILLBOARD_NET_AMT")):
            seen[code] = x
    board = sorted(seen.values(), key=lambda x: -_f(x.get("BILLBOARD_NET_AMT")))
    out["lhb_count"] = len(board)

    # 榜单概览（全部，按净买入降序）
    overview = []
    for x in board:
        overview.append({
            "name": x.get("SECURITY_NAME_ABBR", ""),
            "code": str(x.get("SECURITY_CODE", "")).zfill(6),
            "pct": round(_f(x.get("CHANGE_RATE")), 2),
            "close": round(_f(x.get("CLOSE_PRICE")), 2),
            "reason": (x.get("EXPLANATION") or "").strip(),
            "buy_yi": round(_f(x.get("BILLBOARD_BUY_AMT")) / 1e8, 2),
            "sell_yi": round(_f(x.get("BILLBOARD_SELL_AMT")) / 1e8, 2),
            "net_yi": round(_f(x.get("BILLBOARD_NET_AMT")) / 1e8, 2),
            "d1": round(_f(x.get("D1_CLOSE_ADJCHRATE")), 2),
            "d5": round(_f(x.get("D5_CLOSE_ADJCHRATE")), 2),
        })
    out["lhb_overview"] = overview

    # 首次涨停标注：上榜股里涨停的，判定严格首板（仅股票，跳过转债/基金）
    limit_names = {}
    for x in board:
        code = str(x.get("SECURITY_CODE", "")).zfill(6)
        name = x.get("SECURITY_NAME_ABBR", "")
        sym = normalize(code)
        if not sym:
            continue
        if _f(x.get("CHANGE_RATE")) >= limit_band(name, sym) - 0.5:
            limit_names[code] = name
    first_hits = []
    if limit_names:
        def hit(item):
            code, name = item
            sym = normalize(code)
            k = fetch_kline(sym, scale=240, n=40)
            hist = [b for b in k if b["day"][:10] <= day]
            if len(hist) < FIRST_WIN + 1:
                return (name, code, "new")
            hist = hist[:-1][-FIRST_WIN:]
            cnt = 0
            for i in range(1, len(hist)):
                if is_limit_close(hist[i - 1]["close"], hist[i]["close"], limit_band(name, sym)):
                    cnt += 1
            return (name, code, "first" if cnt == 0 else "second")
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(hit, list(limit_names.items())))
        for name, code, kind in res:
            first_hits.append({"name": name, "code": code, "kind": kind})
    out["first_limit_hits"] = first_hits

    # 席位性质：净买入前 N 的，聚合机构/北向/游资
    top_codes = [str(x.get("SECURITY_CODE", "")).zfill(6)
                 for x in board[:LHB_TOP_N]]
    seats = fetch_lhb_seats(day, "BUY")
    seat_by_code = defaultdict(list)
    for s in seats:
        code = str(s.get("SECURITY_CODE", "")).zfill(6)
        seat_by_code[code].append(s)
    seat_summary = []
    for code in top_codes:
        lst = seat_by_code.get(code, [])
        if not lst:
            continue
        kind_counter = Counter(seat_kind(s.get("OPERATEDEPT_NAME", "")) for s in lst)
        seat_summary.append({
            "code": code,
            "seats": [{
                "name": s.get("OPERATEDEPT_NAME", ""),
                "kind": seat_kind(s.get("OPERATEDEPT_NAME", "")),
                "net_yi": round(_f(s.get("NET")) / 1e8, 2),
            } for s in sorted(lst, key=lambda z: -_f(z.get("NET")))[:5]],
            "kind_stat": dict(kind_counter),
        })
    out["seat_detail"] = seat_summary

    return out


# ---------------------------------------------------------------- main

def should_run(mode, now, force):
    if force:
        return None
    if now.weekday() >= 5:
        return "weekend"
    t = now.hour * 60 + now.minute
    if mode == "close" and t < 15 * 60:
        return "before_close"
    if mode == "lhb" and t < 17 * 60 + 30:
        return "before_lhb"
    return None


def load_watchlist(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def emit(obj, args):
    s = json.dumps(obj, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(s)
    else:
        sys.stdout.write(s + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="close", choices=["close", "lhb"])
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json"))
    ap.add_argument("--out", default="")
    ap.add_argument("--date", default="")
    ap.add_argument("--force", action="store_true", help="忽略时段闸门（调试/历史复盘）")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    now = datetime.now(CST)
    day = args.date or now.strftime("%Y-%m-%d")
    date_str = day.replace("-", "")

    gate = should_run(args.mode, now, args.force)
    if gate:
        result = {"schema": 1, "day": day, "mode": args.mode, "skip": gate}
        emit(result, args)
        return 0

    if args.mode == "lhb":
        out = collect_lhb(day, date_str)
    else:
        watch_symbols = []
        try:
            cfg = load_watchlist(args.config)
            for s in cfg.get("symbols", []):
                sym = normalize(str(s.get("sym", "")))
                if sym:
                    watch_symbols.append((sym, s.get("alias", "") or s.get("sym", "")))
        except (OSError, ValueError):
            pass
        out = collect_close(day, date_str, watch_symbols)

    out["schema"] = 1
    emit(out, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
