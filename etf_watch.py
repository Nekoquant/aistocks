#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
宽基 ETF 协同放量 · 盘中观察引擎（生产版）

职责（纯逻辑层）：取公开行情 -> 算 20 日同窗放量基准 -> 跨品种协同打分
                 -> 输出结构化 JSON。不渲染、不推送、不落状态。
渲染由云端任务提示词负责，判定与展示严格分离。

三种模式（同一套取数与打分，只改输出切片）：
    --mode brief   给 10:30 / 14:30 盘中简报用：当日至今汇总 + 较强异常窗口
    --mode alert   给 15 分钟告警用：只判「上一个完整 15 分钟槽」，命中才出 signals
    --mode scan    全天窗口表（回放 / 调试，等价 2026-11-13 评估原型）

用法：
    python3 etf_watch.py --mode brief --out etf.json
    python3 etf_watch.py --mode alert --out e.json
    python3 etf_watch.py --mode scan --day 2026-11-12
    python3 etf_watch.py --mode alert --day 2026-11-12 --slot 10:15 --force  # 回放

输出：JSON 到 stdout 或 --out。退出码 0 成功、2 参数错误。

硬边界（不可越过）：
    1. 公开行情无法识别下单账户。本引擎不宣称、不推断任何机构身份，
       也不把「协同放量」表述成「资金流入 / 净买入」的事实。
    2. 二级市场买卖只是换手，不改变基金总份额；「偏买/偏卖超额」是
       成交额相对历史同窗中位数的差额估算，不是实际申赎或资金流。
    3. 数据缺失一律 skip / 标「该数据不可用」，绝不编数字、不外推。
       东财 push2 系在云端沙箱实测不通，主源固定为新浪。
    4. 仅为行情异动提示，不构成投资建议，不判断板块或指数方向。

时段与去重：
    - session_of() 沿用 intraday.py 口径；收盘后给 10 分钟宽限（15:10 前），
      让 15:05 那一轮能判到 14:45~15:00 的尾盘槽。
    - alert 模式由「当前时刻」算出唯一的上一个完整 15 分钟槽
      (slot_start, slot_end]，窗口按收盘时刻严格归属，相邻两轮不重叠、不遗漏，
      因此无需任何状态文件即可天然去重（幂等）。
    - 留 3 分钟 K 线闭合缓冲，且 cron 设在每小时 05/20/35/50 分，
      可吸收平台调度器实测存在的最多约 87 秒提前唤起。
"""

import argparse
import json
import os
import statistics as st
import sys
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
UA = {
    "User-Agent": "Mozilla/5.0 (compatible; ashare-etf-watch/1.0)",
    "Referer": "https://finance.sina.com.cn/",
}
KL = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
      "?symbol={sym}&scale=5&ma=no&datalen=1000")

# 清单外置（etf_list.json），此处仅作拉取失败/损坏时的兜底，保证降级可用。
FALLBACK_ETF = {
    "沪深300":  ["sh510300", "sh510310", "sh510330", "sz159919"],
    "上证50":   ["sh510050", "sh510100", "sh510710"],
    "中证500":  ["sh510500", "sh510580", "sz159922"],
    "中证1000": ["sh512100", "sz159845", "sh560010"],
    "科创50":   ["sh588000", "sh588080"],
    "创业板":   ["sz159915", "sz159952", "sz159949"],
    "深证100":  ["sz159901"],
    "上证180":  ["sh510180"],
    "中证A500": ["sz159338", "sh512050", "sz159352", "sh560510"],
    "中证800":  ["sh515800"],
}

# 判定阈值（与 2026-11-13 评估原型一致，回放结果可复现）
VOL_MULT = 1.8          # 当前窗口成交额 / 过去 20 日同窗中位数
LOOKBACK = 20           # 基准交易日数
MIN_SAMPLES = 10        # 同窗基准最少样本数
MIN_ETF_OK = 18         # 25 只里至少 18 只有数据，否则判数据不可用
WORKERS = 8             # 取数并发

STRONG_SCORE = 70
STRONG_DIR_MIN = 4
STRONG_IDX_MIN = 2
STRONG_PREV_MIN = 2

# 偏卖侧独立口径（弱提示；报告已说明跑路侧无法盘中确证，故更保守）
SELL_N_MIN = 6
SELL_IDX_MIN = 2
SELL_YI_MIN = 3.0
SELL_DOMINANCE = 1.5

CLOSE_BUFFER_MIN = 3    # K 线闭合缓冲（分钟）
SLOT_MIN = 15           # 告警时间槽（分钟）

DISCLAIMER = "仅为公开行情的协同放量统计，不识别任何机构身份，不构成投资建议。"
NOTE = ("偏买/偏卖超额 = 当前成交额相对过去 20 日同窗中位数的差额估算，"
        "不是实际资金流或申赎；净买入估算不能归因到任何机构。")


# ---------------------------------------------------------------- 配置

def load_groups(path):
    """读外置清单；缺失/损坏/过小则退回内置，返回 (groups, source)。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            g = json.load(f).get("groups") or {}
        clean = {}
        for k, v in g.items():
            if not isinstance(v, list):
                continue
            cs = [str(x) for x in v
                  if str(x)[:2] in ("sh", "sz") and str(x)[2:].isdigit() and len(str(x)) == 8]
            if cs:
                clean[str(k)] = cs
        if len(clean) >= 5 and sum(len(v) for v in clean.values()) >= 15:
            return clean, "file"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return dict(FALLBACK_ETF), "fallback"


# ---------------------------------------------------------------- 取数

def fetch(sym, tries=2):
    u = KL.format(sym=sym)
    for i in range(tries):
        try:
            req = urllib.request.Request(u, headers=UA)
            raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
            return json.loads(raw) if raw.strip() and raw.strip() != "null" else []
        except Exception:
            if i == tries - 1:
                return []
            time.sleep(0.4)
    return []


def build(rows):
    """{day: {HH:MM: (amount, open, close, high, low)}}，amount 单位元。"""
    out = defaultdict(dict)
    for x in rows:
        try:
            d, t = x["day"].split(" ")
            out[d][t[:5]] = (float(x["amount"]), float(x["open"]),
                             float(x["close"]), float(x["high"]), float(x["low"]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return out


def fetch_panels(symbols):
    panels = {}
    with ThreadPoolExecutor(WORKERS) as ex:
        for sym, rows in zip(symbols, ex.map(fetch, symbols)):
            if rows:
                panels[sym] = build(rows)
    return panels


# ---------------------------------------------------------------- 打分

def direction(o, c, h, l):
    """收盘位置 + 阴阳定方向；上下部 35% 为阈值。"""
    pos = (c - l) / (h - l) if h > l else 0.5
    if c > o and pos >= 0.65:
        return "buy"
    if c < o and pos <= 0.35:
        return "sell"
    return "neutral"


def scan_windows(panels, sym2idx, target):
    """算全天窗口。strong 口径与评估原型逐字一致，额外补 n_sell 字段。"""
    ref = max(panels.values(), key=lambda p: len(p))
    days = sorted(ref)
    if target not in ref:
        return None, days
    hist = [d for d in days if d < target][-LOOKBACK:]

    win = defaultdict(lambda: {"hits": [], "buy_yi": 0.0, "sell_yi": 0.0})
    for sym, panel in panels.items():
        if target not in panel:
            continue
        for t, (amt, o, c, h, l) in panel[target].items():
            base = [panel[d][t][0] for d in hist if t in panel[d]]
            if len(base) < MIN_SAMPLES:
                continue
            med = st.median(base)
            if med <= 0 or amt / med < VOL_MULT:
                continue
            dr = direction(o, c, h, l)
            excess = max(0.0, amt - med)
            w = win[t]
            w["hits"].append({"sym": sym, "idx": sym2idx.get(sym, ""),
                              "ratio": round(amt / med, 2), "dir": dr,
                              "excess_yi": round(excess / 1e8, 3)})
            if dr == "buy":
                w["buy_yi"] += excess / 1e8
            elif dr == "sell":
                w["sell_yi"] += excess / 1e8

    ts = sorted(win)
    windows = []
    for i, t in enumerate(ts):
        w = win[t]
        hits = w["hits"]
        n_all = len(panels)
        idxs = {x["idx"] for x in hits}
        buys = [x for x in hits if x["dir"] == "buy"]
        sells = [x for x in hits if x["dir"] == "sell"]
        prev_buys = len([x for x in win[ts[i - 1]]["hits"]
                         if x["dir"] == "buy"]) if i > 0 else 0
        score = (60 * min(1, (len(buys) / n_all) / 0.30)
                 + 20 * min(1, len(idxs) / 4)
                 + 20 * min(1, prev_buys / 4))
        strong = (score >= STRONG_SCORE and len(buys) >= STRONG_DIR_MIN
                  and len(idxs) >= STRONG_IDX_MIN and prev_buys >= STRONG_PREV_MIN)
        windows.append({
            "t": t, "n_hit": len(hits), "n_buy": len(buys), "n_sell": len(sells),
            "n_idx": len(idxs), "indices": sorted(idxs), "prev_buy": prev_buys,
            "buy_yi": round(w["buy_yi"], 2), "sell_yi": round(w["sell_yi"], 2),
            "score": round(score), "strong": strong,
            "top": sorted(hits, key=lambda z: -z["ratio"])[:6],
        })

    total = {
        "buy_yi": round(sum(x["buy_yi"] for x in windows), 2),
        "sell_yi": round(sum(x["sell_yi"] for x in windows), 2),
        "net_yi": round(sum(x["buy_yi"] - x["sell_yi"] for x in windows), 2),
        "actual_yi": round(sum(panel[target][t][0] for panel in panels.values()
                               if target in panel for t in panel[target]) / 1e8, 2),
    }
    return {"windows": windows, "total": total, "hist_days": len(hist)}, days


# ---------------------------------------------------------------- 时段 / 时间槽

def session_of(now):
    """沿用 intraday.py 口径，两端各给宽限以覆盖首尾时间槽。

    - 上午收盘后宽限到 11:40：让 11:35 那一轮判到 (11:15, 11:30] 的上午尾盘槽，
      否则 11:15~11:30 的窗口无人认领（11:50 已落进午休）。
    - 下午收盘后宽限到 15:10：让 15:05 那一轮判到 (14:45, 15:00] 的尾盘槽，
      这是公开总结里「尾盘集中」最关键的 15 分钟。
    """
    if now.weekday() >= 5:
        return "closed"
    t = now.hour * 60 + now.minute
    if t < 9 * 60 + 30:
        return "pre"
    if t <= 11 * 60 + 40:
        return "open"
    if t < 13 * 60:
        return "lunch"
    if t <= 15 * 60 + 10:
        return "open"
    return "closed"


def slot_bounds(now, force_slot=""):
    """返回 (start_HHMM, end_HHMM, 'HH:MM-HH:MM')，唯一的上一个完整 15 分钟槽。"""
    if force_slot:
        h, m = [int(x) for x in force_slot.split(":")]
        end = h * 60 + m
    else:
        anchor = now - timedelta(minutes=CLOSE_BUFFER_MIN)
        m = anchor.hour * 60 + anchor.minute
        end = (m // SLOT_MIN) * SLOT_MIN
    start = end - SLOT_MIN
    fmt = lambda x: "%02d:%02d" % (x // 60, x % 60)
    return fmt(start), fmt(end), "%s-%s" % (fmt(start), fmt(end))


# ---------------------------------------------------------------- 模式输出

def _base(mode, day, now, session, groups, list_source, n_etf):
    return {
        "schema": 1, "mode": mode, "day": day,
        "session": session, "at": now.strftime("%H:%M"),
        "n_etf": n_etf, "n_index": len(groups), "list_source": list_source,
        "data_ok": True, "skip": "", "note": NOTE, "disclaimer": DISCLAIMER,
    }


def _off(mode, day, now, session, groups, list_source, reason, n_etf=0):
    """降级输出：字段与正常输出同构，渲染层只需判 skip 即可 SILENT。"""
    out = _base(mode, day, now, session, groups, list_source, n_etf)
    out["data_ok"] = False
    out["skip"] = reason
    out["signals"] = []
    return out


def run(args, now):
    groups, list_source = load_groups(args.list)
    sym2idx = {s: k for k, v in groups.items() for s in v}
    symbols = list(sym2idx)
    session = session_of(now)

    if not args.force and session != "open":
        return _off(args.mode, args.day or now.strftime("%Y-%m-%d"), now, session,
                    groups, list_source, "off_hours")

    panels = fetch_panels(symbols)
    if len(panels) < MIN_ETF_OK:
        return _off(args.mode, args.day or now.strftime("%Y-%m-%d"), now, session,
                    groups, list_source, "data_unavailable", len(panels))

    ref = max(panels.values(), key=lambda p: len(p))
    days = sorted(ref)
    target = args.day or days[-1]
    # 实盘（未指定 --day）必须拿到当天数据，绝不拿昨日窗口冒充今日
    if not args.day and target != now.strftime("%Y-%m-%d"):
        return _off(args.mode, now.strftime("%Y-%m-%d"), now, session,
                    groups, list_source, "not_trading_today")

    scanned = scan_windows(panels, sym2idx, target)
    if scanned[0] is None:
        return _off(args.mode, target, now, session, groups, list_source,
                    "no_data_for_day")
    result, _ = scanned

    out = _base(args.mode, target, now, session, groups, list_source, len(panels))
    out["hist_days"] = result["hist_days"]
    out["total"] = result["total"]

    windows = result["windows"]

    if args.mode == "scan":
        out["windows"] = windows
        return out

    if args.mode == "brief":
        # 排除尚未闭合的最后一根 K（成交额未完整，会系统性低估放量）
        cutoff = (now - timedelta(minutes=CLOSE_BUFFER_MIN)).strftime("%H:%M")
        vis = [w for w in windows if args.day or w["t"] <= cutoff]
        strong = [w for w in vis if w["strong"]]
        out["as_of"] = cutoff if not args.day else "收盘"
        out["summary"] = {
            "actual_yi": result["total"]["actual_yi"],
            "buy_yi": result["total"]["buy_yi"],
            "sell_yi": result["total"]["sell_yi"],
            "net_yi": result["total"]["net_yi"],
            "n_strong": len(strong),
            "strong_times": [w["t"] for w in strong],
        }
        out["windows"] = vis[-12:]
        return out

    # ---- alert：只判上一个完整 15 分钟槽，一个槽最多一条推送 ----
    s_start, s_end, slot_label = slot_bounds(now, args.slot)
    out["slot"] = slot_label
    picked = [w for w in windows if s_start < w["t"] <= s_end]

    # 候选：偏买「较强异常」优先于偏卖「弱提示」（跑路侧无法盘中确证，故降级）
    cands = []
    for w in picked:
        if w["strong"]:
            cands.append((2, w, "偏买", "较强异常"))
        elif (w["n_sell"] >= SELL_N_MIN and w["n_idx"] >= SELL_IDX_MIN
              and w["sell_yi"] >= SELL_YI_MIN
              and w["n_sell"] >= w["n_buy"] * SELL_DOMINANCE):
            cands.append((1, w, "偏卖", "弱提示"))

    if not cands:
        out["skip"] = "no_signal"
        out["signals"] = []
        return out

    # 取优先级最高、评分最高、时间最新的一条；其余只作为上下文，不另发推送
    cands.sort(key=lambda c: (c[0], c[1]["score"], c[1]["t"]), reverse=True)
    _, w, d, lv = cands[0]
    same_dir = sorted(c[1]["t"] for c in cands if c[2] == d)
    mixed = any(c[2] != d for c in cands)
    sig = {
        "key": "%s|%s|%s" % (target, w["t"], "buy" if d == "偏买" else "sell"),
        "t": w["t"], "dir": d, "level": lv,
        "n_hit": w["n_hit"], "n_buy": w["n_buy"], "n_sell": w["n_sell"],
        "n_idx": w["n_idx"], "indices": w["indices"],
        "buy_yi": w["buy_yi"], "sell_yi": w["sell_yi"], "score": w["score"],
        "n_windows": len(same_dir), "windows": same_dir,
        "mixed": mixed,
        "top": [{"sym": x["sym"], "ratio": x["ratio"]} for x in w["top"][:3]],
    }
    if mixed:
        sig["mixed_note"] = "该 15 分钟内买/卖方向反复，不宜作单向解读"
    out["signals"] = [sig]
    return out


# ---------------------------------------------------------------- main

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="scan", choices=["brief", "alert", "scan"])
    ap.add_argument("--list", default=os.path.join(here, "etf_list.json"))
    ap.add_argument("--out", default="")
    ap.add_argument("--day", default="", help="回放指定交易日 YYYY-MM-DD")
    ap.add_argument("--slot", default="", help="回放指定槽结束时刻 HH:MM，如 10:15")
    ap.add_argument("--force", action="store_true", help="忽略交易时段闸门")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    now = datetime.now(CST)
    try:
        out = run(args, now)
    except Exception as e:                       # 取数异常一律降级，不编数字
        out = _off(args.mode, args.day or now.strftime("%Y-%m-%d"), now, "error",
                   {}, "fallback", "data_unavailable")
        print("etf_watch: %s: %s" % (type(e).__name__, e), file=sys.stderr)

    s = json.dumps(out, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(s)
    else:
        sys.stdout.write(s + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
