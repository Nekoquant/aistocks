# -*- coding: utf-8 -*-
"""「小红书指数」可验证性检验。

命题（来自网络流传说法）：
  「小红书三类人（白富美/宝妈/贫穷 follower）一月买黄金、六月买光模块、
    九月买半导体，且买入时点一定是行情最危险的时候。」

本脚本把这个叙事翻译成可证伪的统计问题：
  Q1 这三个「买入月」在历史上是否系统性偏坏？（月末买入 → 持有 5/20/60 日）
  Q2 2026 年这三次的实际结果如何？T0 是否真在顶部附近？
  Q3 与「随机月份买入」基线相比，差异是否超出噪音？

数据源：
  A股/ETF : web.ifzq.gtimg.cn fqkline（前复权日K），失败回落新浪
  美股 ETF: web.ifzq.gtimg.cn usfqkline（usSOXX，费半代理）
用法：
  python xhs_index_check.py            # 全量检验
  python xhs_index_check.py --json     # 机器可读
"""
import json
import os
import sys
import time
import urllib.request
from statistics import mean, median

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "xhs_index_cache.json")
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
N_BARS = 4000


def http_get(url, retries=3):
    for i in range(retries):
        try:
            return urllib.request.urlopen(
                urllib.request.Request(url, headers=UA), timeout=20
            ).read().decode("utf-8", "ignore")
        except Exception:
            if i < retries - 1:
                time.sleep(0.4 * (i + 1))
    return ""


def secid(code):
    """东财 secid：沪 1.，深 0.，美股 ETF 105.。"""
    if code.startswith("us"):
        return "105." + code[2:]
    return ("1." if code.startswith("sh") else "0.") + code[2:]


def secid(code):
    return code


WINDOWS = [("%d-01-01" % y, "%d-12-31" % (y + 1)) for y in range(2010, 2027, 2)]


def fetch_kline(code):
    """返回 [{d,o,c,h,l}]，按日期升序。

    腾讯 fqkline（A股/ETF）/ usfqkline（美股，代码需加 .OQ）两年一段拉取，
    单段上限 640 根，按日期合并去重。实测相邻段重叠日收盘价完全一致。
    东财 push2his 全历史为一次尝试，失败即回落。
    """
    us = code.startswith("us")
    api = "usfqkline" if us else "fqkline"
    sym = (code + ".OQ") if us else code
    got = {}
    for beg, end in WINDOWS:
        url = ("https://web.ifzq.gtimg.cn/appstock/app/%s/get?param=%s,day,%s,%s,640,qfq"
               % (api, sym, beg, end))
        raw = http_get(url)
        try:
            node = json.loads(raw)["data"][sym]
            bars = node.get("qfqday") or node.get("day") or []
        except Exception:
            bars = []
        for b in bars:
            try:
                d = b[0]
                if len(d) == 10 and d >= beg and d <= end:
                    got[d] = {"d": d, "o": float(b[1]), "c": float(b[2]),
                              "h": float(b[3]), "l": float(b[4]),
                              "v": float(b[5]) if len(b) > 5 else 0.0}
            except (TypeError, ValueError):
                continue
        time.sleep(0.15)
    if len(got) > 200:
        return [got[k] for k in sorted(got)]
    # 回落：新浪（仅 A 股）
    if us:
        return []
    try:
        u = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/x/CN_MarketDataService.getKLineData"
             "?symbol=%s&scale=240&ma=no&datalen=1023" % code)
        raw = http_get(u)
        arr = json.loads(raw[raw.index("(") + 1:raw.rindex(")")])
        return [{"d": b["day"], "o": float(b["open"]), "c": float(b["close"]),
                 "h": float(b["high"]), "l": float(b["low"]),
                 "v": float(b.get("volume") or 0)} for b in arr]
    except Exception:
        return []    # 新浪回落
    try:
        u = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/x/CN_MarketDataService.getKLineData"
             "?symbol=%s&scale=240&ma=no&datalen=%d" % (code, N_BARS))
        raw = http_get(u)
        arr = json.loads(raw[raw.index("(") + 1:raw.rindex(")")])
        return [{"d": b["day"], "o": float(b["open"]), "c": float(b["close"]),
                 "h": float(b["high"]), "l": float(b["low"]),
                 "v": float(b.get("volume") or 0)} for b in arr]
    except Exception:
        return []


def load_cache():
    if os.path.exists(CACHE):
        try:
            with open(CACHE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def get_series(code, cache, refresh=False):
    if not refresh and code in cache and len(cache[code]) > 200:
        return cache[code]
    bars = fetch_kline(code)
    if bars:
        cache[code] = bars
    return bars


def pct(a, b):
    return (a / b - 1.0) * 100.0 if b else float("nan")


def month_end_idx(bars, ym):
    """返回该月最后一个交易日在该序列中的下标；无该月数据返回 None。"""
    idx = [i for i, b in enumerate(bars) if b["d"][:7] == ym]
    return idx[-1] if idx else None


def months_of(bars):
    seen = []
    for b in bars:
        ym = b["d"][:7]
        if not seen or seen[-1] != ym:
            seen.append(ym)
    return seen


def eval_point(bars, i, horizons=(5, 20, 60)):
    """以 bars[i] 收盘为 T0，返回后续收益 / 回撤 / 顶部距离。

    前复权序列在很早的年份可能出现 0 或负价（分红/拆分累积调整），
    这类点直接返回 None，避免污染统计。
    """
    c0 = bars[i]["c"]
    if c0 <= 0:
        return None
    r = {}
    for h in horizons:
        j = i + h
        r["r%d" % h] = pct(bars[j]["c"], c0) if j < len(bars) and bars[j]["c"] > 0 else None
    # T0 后 20 日最大回撤（自 T0 收盘，用收盘价口径）
    seg = [b["c"] for b in bars[i + 1:i + 21] if b["c"] > 0]
    r["dd20"] = (min(seg) / c0 - 1) * 100 if seg else None
    # 前 60 日涨幅（追高程度）
    r["pre60"] = pct(c0, bars[i - 60]["c"]) if i >= 60 and bars[i - 60]["c"] > 0 else None
    # T0 距 250 日最高收盘的距离（0 = 就在最高点）
    win = [b["c"] for b in bars[max(0, i - 250):i + 1] if b["c"] > 0]
    hi = max(win) if win else c0
    r["hi_gap"] = (c0 / hi - 1) * 100
    # T0 之后 60 日内是否出现过比 T0 更高的收盘（= 还没见顶）
    fwd = [b["c"] for b in bars[i + 1:i + 61] if b["c"] > 0]
    r["broke_high"] = bool(fwd) and max(fwd) > c0
    return r


CASES = [
    # (标签, 代码, 买入月, 说明)
    ("黄金ETF", "sh518880", 1, "小红书一月买黄金"),
    ("中际旭创", "sz300308", 6, "小红书六月买光模块"),
    ("新易盛", "sz300502", 6, "小红书六月买光模块"),
    ("半导体ETF", "sh512480", 9, "小红书九月买费半（A股映射）"),
    ("芯片ETF", "sz159995", 9, "小红书九月买费半（A股映射）"),
    ("费半SOXX", "usSOXX", 9, "小红书九月买费半（原始标的）"),
]


def main():
    as_json = "--json" in sys.argv
    refresh = "--refresh" in sys.argv
    cache = load_cache()
    out = {"generated": time.strftime("%Y-%m-%d %H:%M"), "cases": [], "baseline": {}}
    lines = []

    for label, code, month, note in CASES:
        bars = get_series(code, cache, refresh)
        if len(bars) < 300:
            out["cases"].append({"label": label, "code": code, "error": "no data"})
            lines.append("%-10s %-9s 数据不足" % (label, code))
            continue
        # 该月所有年份的点
        pts = []
        for ym in months_of(bars):
            if int(ym[5:7]) != month:
                continue
            i = month_end_idx(bars, ym)
            if i is None or i < 61 or i + 5 >= len(bars):
                continue
            ev = eval_point(bars, i)
            if ev is None:
                continue
            ev["ym"] = ym
            ev["close"] = bars[i]["c"]
            pts.append(ev)
        # 全样本所有月末基线
        base = []
        for ym in months_of(bars):
            i = month_end_idx(bars, ym)
            if i is None or i < 61 or i + 5 >= len(bars):
                continue
            ev = eval_point(bars, i)
            if ev is not None:
                base.append(ev)
        out["baseline"][code] = {
            "n": len(base),
            "r20_mean": mean([b["r20"] for b in base if b["r20"] is not None]),
            "r20_win": 100.0 * sum(1 for b in base if (b["r20"] or 0) > 0) / len(base),
            "dd20_median": median([b["dd20"] for b in base if b["dd20"] is not None]),
            "hi_gap_median": median([b["hi_gap"] for b in base if b["hi_gap"] is not None]),
        }
        case = {
            "label": label, "code": code, "month": month, "note": note,
            "n_years": len(pts),
            "r20_mean": mean([p["r20"] for p in pts if p["r20"] is not None]) if pts else None,
            "r20_win": 100.0 * sum(1 for p in pts if (p["r20"] or 0) > 0) / len(pts) if pts else None,
            "r60_mean": mean([p["r60"] for p in pts if p["r60"] is not None]) if pts else None,
            "dd20_median": median([p["dd20"] for p in pts if p["dd20"] is not None]) if pts else None,
            "hi_gap_median": median([p["hi_gap"] for p in pts if p["hi_gap"] is not None]) if pts else None,
            "top_hit": 100.0 * sum(1 for p in pts if not p["broke_high"]) / len(pts) if pts else None,
            "points": pts[-4:],  # 最近 4 年明细，供核对
        }
        out["cases"].append(case)
        b = out["baseline"][code]
        lines.append(
            "%-10s n=%2d  R20均%+6.2f%%(胜率%3.0f%%)  R60均%+7.2f%%  "
            "DD20中位%+6.2f%%  距年高%+5.1f%%  60日未破顶%3.0f%%   [全月末基线 R20均%+5.2f%% 胜率%3.0f%%]"
            % (label, case["n_years"], case["r20_mean"] or 0, case["r20_win"] or 0,
               case["r60_mean"] or 0, case["dd20_median"] or 0,
               case["hi_gap_median"] or 0, case["top_hit"] or 0,
               b["r20_mean"], b["r20_win"]))

    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)

    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    else:
        print("生成时间 %s   样本=各标的历年的该月月末收盘买入，持有 5/20/60 交易日\n"
              % out["generated"])
        for ln in lines:
            print(ln)
        print("\n注：R20=20日收益，DD20=买入后20日最大回撤，"
              "「60日未破顶」=买入后60日内再未创出更高收盘（近似见顶）")


if __name__ == "__main__":
    main()
