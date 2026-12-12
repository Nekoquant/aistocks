#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A 股盘中分析引擎（WorkBuddy 云端定时任务 10:30 / 14:30 调用）

职责：取盘面 -> 算指标 -> 扫突破信号 -> 输出结构化 JSON。
模型不参与判定，只把 JSON 渲染成中文简报 / 回答。

与 check.py 的分工：
    check.py      —— 单只/多只快照 + 涨跌幅/价位/新高新低告警（盘中问答取数用）
    intraday.py   —— 全市场宽度、板块、涨停池、量前100候选池、分时突破信号

用法：
    python3 intraday.py --mode brief          # 盘中简报（指数+宽度+板块+涨停+突破信号+自选）
    python3 intraday.py --mode scan           # 仅突破信号扫描（自选 + 量前100）
    python3 intraday.py --mode scan --symbols 600519,300750   # 指定标的扫描
    python3 intraday.py --mode market         # 仅指数 + 宽度 + 板块（快速版）
    python3 intraday.py --date 2026-11-06 --force   # 调试：指定交易日、忽略时段闸门

输出：JSON 到 stdout（或 --out 指定文件）
退出码：0 成功；2 参数或配置错误

突破信号口径（只做两个，量价维度）：
    信号① vwap_hold —— 现价上穿日内均价线(VWAP)后连续站稳 ≥3 根 5 分钟线（15 分钟），
                      且上穿那根的量比 ≥1.5。解决「涨速只看 1-2 分钟」：单根脉冲拉不动 VWAP。
    信号② momentum  —— 近 5 根 5 分钟线累计涨幅 ≥2%，且这 5 根量能 ≥ 前 20 根均量 ×1.8。
                      把观测窗从 1 分钟拉长到 25 分钟，天然滤掉瞬时异动。

资金口径（诚实声明）：真正的「主力资金净流入」数据源网络不通，拿不到。
    只能用 成交额 / 换手率 / 量能放大 / 涨停封单额 近似「资金活跃度 / 板块迁移」，
    输出里一律用「放量/缩量/资金活跃」表述，绝不写「主力净流入」。
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

# 中国无夏令时，固定 UTC+8
CST = timezone(timedelta(hours=8))

UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/1.0)"}

# 数据源
QT = "https://qt.gtimg.cn/q="
KLINE = ("https://quotes.sina.cn/cn/api/json_v2.php/"
         "CN_MarketDataService.getKLineData?symbol={sym}&scale={scale}&ma=no&datalen={n}")
ALLMK = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")
SECTOR_HY = "https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php"
ZTPOOL = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")

INDEX_CODES = {
    "sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指",
    "sh000688": "科创50", "sh000016": "上证50",
}

# 信号阈值（可调）
SIG1_HOLD = 3      # VWAP 站稳根数（×5 分钟 = 15 分钟）
SIG1_VR = 1.5      # 上穿那根量比
SIG2_RET = 0.02    # 近 5 根累计涨幅
SIG2_VOLR = 1.8    # 5 根量能 / 前 20 根均量
HOT_TOP_N = 100    # 成交量前 N 只


# ---------------------------------------------------------------- 工具

def http_get(url, enc="utf-8", referer="https://finance.sina.com.cn", timeout=15):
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


def limit_band(name: str, sym: str) -> float:
    if sym.startswith("bj"):
        return 30.0
    if sym.startswith("sh688") or sym.startswith("sz30"):
        return 20.0
    if "ST" in name.upper():
        return 5.0
    return 10.0


def session_of(now: datetime) -> str:
    if now.weekday() >= 5:
        return "closed"
    t = now.hour * 60 + now.minute
    if t < 9 * 60 + 30:
        return "pre"
    if t <= 11 * 60 + 30:
        return "open"
    if t < 13 * 60:
        return "lunch"
    if t <= 15 * 60:
        return "open"
    return "closed"


# ---------------------------------------------------------------- 取数

def fetch_quotes(symbols):
    """腾讯快照，返回 {sym: quote}。字段：3现价 4昨收 5今开 32涨跌幅 33高 34低 36量 37成交额(万) 38换手。"""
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
            if len(f) < 40:
                continue
            try:
                out[sym] = {
                    "name": f[1].strip(),
                    "price": _f(f[3]),
                    "pc": _f(f[4]),
                    "open": _f(f[5]),
                    "pct": _f(f[32]),
                    "high": _f(f[33]),
                    "low": _f(f[34]),
                    "volume": _f(f[36]),
                    "amt": _f(f[37]) * 1e4,   # 万元 -> 元
                    "turnover": _f(f[38]),
                }
            except (ValueError, IndexError):
                continue
    return out


def fetch_kline(sym, scale=5, n=60):
    """新浪 K 线，返回 [{day,open,high,low,close,volume}]。scale=5 五分钟，240 日线。"""
    u = KLINE.format(sym=sym, scale=scale, n=n)
    for _ in range(2):
        try:
            t = http_get(u)
            t = t.strip()
            if not t or t == "null":
                return []
            data = json.loads(t)
            return [{
                "day": b["day"],
                "open": _f(b.get("open")),
                "high": _f(b.get("high")),
                "low": _f(b.get("low")),
                "close": _f(b.get("close")),
                "volume": _f(b.get("volume")),
            } for b in data]
        except Exception:
            time.sleep(0.3)
    return []


def fetch_allmarket():
    """全市场快照（56 页并发），返回 rows 列表。"""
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


def fetch_sectors():
    """新浪行业板块，返回 [{name,pct,n,lead,lead_pct,amt}] 按涨跌幅降序。"""
    try:
        t = http_get(SECTOR_HY, enc="gbk")
        body = t[t.index("{"):t.rindex("}") + 1]
        d = json.loads(body)
    except Exception:
        return []
    out = []
    for k, v in d.items():
        f = v.split(",")
        try:
            out.append({
                "name": f[1], "n": int(f[2]), "pct": _f(f[5]),
                "amt": _f(f[7]), "lead": f[12], "lead_pct": _f(f[9]),
            })
        except (ValueError, IndexError):
            continue
    out.sort(key=lambda x: -x["pct"])
    return out


def fetch_ztpool(date_str):
    """东财涨停池，返回 pool 列表。"""
    try:
        t = http_get(ZTPOOL.format(d=date_str), referer="https://quote.eastmoney.com/")
        j = json.loads(t)
        return (j.get("data") or {}).get("pool") or []
    except Exception:
        return []


# ---------------------------------------------------------------- 指标

def _mean(arr):
    if not arr:
        return 0.0
    return sum(arr) / len(arr)


def calc_vwaps(bars):
    """累计日内均价线：VWAP_i = Σ(close×vol)/Σ(vol)。返回与 bars 等长列表。"""
    closes = [b["close"] for b in bars]
    vols = [b["volume"] for b in bars]
    cum_pv = cum_v = 0.0
    vwaps = []
    for c, v in zip(closes, vols):
        cum_pv += c * v
        cum_v += v
        vwaps.append(cum_pv / cum_v if cum_v > 0 else 0.0)
    return vwaps


def signal_vwap(bars):
    """信号①：VWAP 上穿 + 连续站稳 ≥SIG1_HOLD 根，且上穿那根量比 ≥SIG1_VR。"""
    n = len(bars)
    if n < SIG1_HOLD + 1:
        return None
    closes = [b["close"] for b in bars]
    vols = [b["volume"] for b in bars]
    vwaps = calc_vwaps(bars)
    # 当前连续站在 VWAP 上方的根数
    hold = 0
    for k in range(n - 1, -1, -1):
        if closes[k] > vwaps[k]:
            hold += 1
        else:
            break
    if hold < SIG1_HOLD:
        return None
    j = n - hold  # 上穿那根（第一根站上的）
    base = _mean(vols[max(0, j - 20):j])
    if base <= 0:
        return None
    vr = vols[j] / base
    if vr < SIG1_VR:
        return None
    return {"hold": hold, "vr": round(vr, 2), "vwap": round(vwaps[-1], 3)}


def signal_momentum(bars):
    """信号②：近 5 根累计涨幅 ≥SIG2_RET，且这 5 根量能 ≥ 前 20 根均量 ×SIG2_VOLR。"""
    n = len(bars)
    if n < 6:
        return None
    closes = [b["close"] for b in bars]
    vols = [b["volume"] for b in bars]
    i = n - 1
    ret5 = closes[i] / closes[i - 5] - 1 if closes[i - 5] > 0 else 0
    if ret5 < SIG2_RET:
        return None
    vol5 = sum(vols[i - 4:i + 1])
    pre = vols[max(0, i - 25):i - 4]
    base = _mean(pre)
    if base <= 0:
        return None
    ratio = vol5 / base
    if ratio < SIG2_VOLR:
        return None
    return {"ret5": round(ret5 * 100, 2), "vol_ratio": round(ratio, 2)}


# ---------------------------------------------------------------- 宽度

def calc_breadth(rows):
    """全市场涨跌家数分布、中位数、总成交额。"""
    seen, valid = set(), []
    for r in rows:
        code = r.get("code")
        if not code or code in seen:
            continue
        seen.add(code)
        pct = _f(r.get("changepercent"))
        vol = _f(r.get("volume"))
        amt = _f(r.get("amount"))
        name = r.get("name", "")
        sym = r.get("symbol", "")
        # 停牌：无成交且涨跌幅为 0
        if vol == 0 and pct == 0:
            continue
        valid.append({"name": name, "sym": sym, "pct": pct, "amt": amt})

    n = len(valid)
    if n == 0:
        return {"total": 0, "up": 0, "down": 0, "flat": 0,
                "median_pct": 0, "amt_yi": 0, "zt": 0, "dt": 0}

    pcts = sorted(r["pct"] for r in valid)
    up = sum(1 for p in pcts if p > 0)
    down = sum(1 for p in pcts if p < 0)
    flat = n - up - down
    zt = sum(1 for r in valid if r["pct"] >= limit_band(r["name"], r["sym"]) - 0.6)
    dt = sum(1 for r in valid if r["pct"] <= -(limit_band(r["name"], r["sym"]) - 0.6))
    amt = sum(r["amt"] for r in valid)
    return {
        "total": n, "up": up, "down": down, "flat": flat,
        "median_pct": round(pcts[n // 2], 2),
        "amt_yi": round(amt / 1e8, 0),
        "zt": zt, "dt": dt,
    }


def top_by_amount(rows, n=HOT_TOP_N):
    """成交量（额）前 n 只，返回 [{sym,name,pct,amt}]。"""
    seen = set()
    uniq = []
    for r in rows:
        code = r.get("code")
        if not code or code in seen:
            continue
        seen.add(code)
        uniq.append(r)
    uniq.sort(key=lambda r: -_f(r.get("amount")))
    out = []
    for r in uniq[:n]:
        out.append({
            "sym": r.get("symbol", ""), "name": r.get("name", ""),
            "pct": round(_f(r.get("changepercent")), 2),
            "amt_yi": round(_f(r.get("amount")) / 1e8, 2),
        })
    return out


# ---------------------------------------------------------------- 信号扫描

def scan_signals(candidates, day):
    """对候选池并发拉分时，算信号①②。返回信号列表。"""
    quotes = fetch_quotes(list(candidates.keys()))

    def judge(item):
        sym, name = item
        q = quotes.get(sym, {})
        # 已封涨停 / 一字板：无法成交，量比失真，不报
        if q:
            band = limit_band(q.get("name", name), sym)
            if q.get("pct", 0) >= band - 0.5:
                return None
        bars = fetch_kline(sym, scale=5, n=60)
        # 只保留当日（分时 day 格式为 "2026-11-09 09:35:00"，带横线）
        bars = [b for b in bars if b["day"].startswith(day)]
        if len(bars) < 6:
            return None
        s1 = signal_vwap(bars)
        s2 = signal_momentum(bars)
        # 下跌中的站线是超跌反弹，不是向上突破，不报（用户要的是能跟的突破）
        if q.get("pct", 0) <= 0:
            s1 = None
        if not s1 and not s2:
            return None
        res = {
            "sym": sym, "name": q.get("name", name) or name,
            "price": round(q.get("price", bars[-1]["close"]), 2),
            "pct": round(q.get("pct", 0), 2),
            "types": [],
        }
        if s1:
            res["types"].append("vwap_hold")
            res["vwap"] = s1["vwap"]
            res["hold"] = s1["hold"]
            res["vr"] = s1["vr"]
        if s2:
            res["types"].append("momentum")
            res["ret5"] = s2["ret5"]
            res["vol_ratio"] = s2["vol_ratio"]
        return res

    t0 = time.time()
    items = list(candidates.items())
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(judge, items))
    elapsed = time.time() - t0
    signals = [r for r in results if r]
    signals.sort(key=lambda r: -(r.get("vr", 0) + r.get("vol_ratio", 0)))
    return signals, elapsed


# ---------------------------------------------------------------- 采集组装

def collect(day, watch_symbols=None, do_scan=True):
    """采集盘面 + 可选突破信号，返回 dict。候选池 = 自选 + 量前100。"""
    out = {"day": day, "scanned_at": datetime.now(CST).strftime("%H:%M")}

    # 1 指数
    idx_quotes = fetch_quotes(list(INDEX_CODES.keys()))
    indices = []
    for sym, cn in INDEX_CODES.items():
        q = idx_quotes.get(sym)
        if not q:
            continue
        indices.append({
            "name": cn, "close": round(q["price"], 2), "pct": round(q["pct"], 2),
            "open_pct": round((q["open"] / q["pc"] - 1) * 100, 2) if q["pc"] > 0 else 0,
            "amt_yi": round(q["amt"] / 1e8, 0),
        })
    out["indices"] = indices

    # 2 全市场宽度 + 量前100
    rows = fetch_allmarket()
    out["breadth"] = calc_breadth(rows)
    top100 = top_by_amount(rows)          # 全量 100：用于突破扫描
    out["top_amount"] = top100[:10]       # 输出前 10 供展示，省 token

    # 3 行业板块
    sectors = fetch_sectors()
    out["sectors_up"] = sectors[:5]
    out["sectors_down"] = list(reversed(sectors[-5:]))

    # 4 涨停池
    zt = fetch_ztpool(day.replace("-", ""))
    zt_summary = {"count": len(zt)}
    hyb = {}
    for x in zt:
        h = x.get("hybk", "其他")
        hyb[h] = hyb.get(h, 0) + 1
    zt_summary["top_hy"] = sorted(hyb.items(), key=lambda kv: -kv[1])[:6]
    out["zt"] = zt_summary

    # 5 突破信号：自选 + 量前100 合并去重
    if do_scan:
        cand = dict(watch_symbols or {})
        for s in top100:
            if s["sym"] and s["sym"] not in cand:
                cand[s["sym"]] = s["name"]
        signals, elapsed = scan_signals(cand, day)
        out["signals"] = signals
        out["scan_meta"] = {"candidates": len(cand), "seconds": round(elapsed, 1)}

    # 6 自选股状态（简报里单独看自选）
    if watch_symbols:
        wq = fetch_quotes(list(watch_symbols.keys()))
        watch = []
        for sym, alias in watch_symbols.items():
            q = wq.get(sym)
            if not q:
                continue
            item = {"sym": sym, "name": q["name"], "pct": round(q["pct"], 2),
                    "price": round(q["price"], 2)}
            band = limit_band(q["name"], sym)
            if q["pct"] >= band - 0.5:
                item["limit"] = "up"
            elif q["pct"] <= -(band - 0.5):
                item["limit"] = "down"
            watch.append(item)
        out["watch"] = watch

    return out


# ---------------------------------------------------------------- main

def load_watchlist(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="brief", choices=["brief", "scan", "market"])
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json"))
    ap.add_argument("--out", default="")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--date", default="")
    ap.add_argument("--force", action="store_true", help="忽略交易时段闸门")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    now = datetime.now(CST)
    session = session_of(now)
    day = args.date or now.strftime("%Y-%m-%d")

    # 非交易时段静默（除非 --force，用于调试/收盘后复盘）
    if not args.force and session != "open":
        result = {"schema": 2, "day": day, "session": session, "skip": "off_hours"}
        emit(result, args)
        return 0

    if args.mode == "market":
        out = collect(day, do_scan=False)
    elif args.mode == "scan":
        if args.symbols:
            syms = {}
            for s in args.symbols.split(","):
                n = normalize(s)
                if n:
                    syms[n] = ""
        else:
            cfg = load_watchlist(args.config)
            syms = {}
            for s in cfg.get("symbols", []):
                n = normalize(s.get("sym", ""))
                if n:
                    syms[n] = s.get("alias", "")
        signals, elapsed = scan_signals(syms, day)
        out = {"day": day, "signals": signals,
               "scan_meta": {"candidates": len(syms), "seconds": round(elapsed, 1)}}
    else:  # brief
        watch_symbols = {}
        try:
            cfg = load_watchlist(args.config)
            for s in cfg.get("symbols", []):
                n = normalize(s.get("sym", ""))
                if n:
                    watch_symbols[n] = s.get("alias", "") or s.get("sym", "")
        except (OSError, ValueError):
            pass
        out = collect(day, watch_symbols=watch_symbols)

    out["schema"] = 2
    out["session"] = session
    emit(out, args)
    return 0


def emit(obj, args):
    s = json.dumps(obj, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(s)
    else:
        sys.stdout.write(s + "\n")


if __name__ == "__main__":
    sys.exit(main())
