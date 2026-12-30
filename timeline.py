#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分钟级面板快照 · 当日回放 · 同口径分位基线（2026-12-23，L1+L2）。

设计纪律：
  1. 只追加，不覆盖。逐分钟快照写 data/timeline.jsonl；每日成交额前 300 名单写
     data/top300/YYYY-MM-DD.json，供次日计算 fixed_top300_prev_amount_weighted。
  2. 冷启动缺样本一律显式跳过（status="insufficient"），绝不臆造 p90 或代理读数。
  3. 取数异常全部吞掉并标 partial/data_ok=False，绝不影响主盯盘进程。
  4. 不写 watchlist.json，不发推送，不预测涨跌、不识别资金身份。

用法：
  python timeline.py --capture                  # 单次采集（测试/补点）
  python timeline.py --replay 2026-12-22        # 当日时轴回放 + 状态切换
  python timeline.py --baseline                 # 重算 5 分钟窗口 × 60 日同口径分位
  python timeline.py --export-day               # 导出最近交易日 data/timeline.json 供看板
"""
import argparse
import datetime
import json
import os
import statistics as st
import sys
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
TL_PATH = os.path.join(DATA, "timeline.jsonl")
TOP300_DIR = os.path.join(DATA, "top300")
BASE_PATH = os.path.join(DATA, "timeline_baseline.json")
DAY_PATH = os.path.join(DATA, "timeline.json")

CST = datetime.timezone(datetime.timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/1.0)",
      "Referer": "https://finance.sina.com.cn/", "Accept-Encoding": "identity"}
QT = "https://qt.gtimg.cn/q="
ALLMK = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")
ZTPOOL = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")
ZBPOOL = ("https://push2ex.eastmoney.com/getTopicZBPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={d}&_=1")

INDEX_CODES = ["sh000001", "sz399001", "sz399006", "sh000688", "sh000016",
               "sh000300", "sh000905", "sh000852", "sz399303"]
TOP300_N = 300
SLOT_MIN = 5
MIN_BASELINE_DAYS = 20      # 少于 20 个交易日同口径样本则跳过分位
TARGET_BASELINE_DAYS = 60   # 目标窗口 60 日
MIN_PROXY_COVER = 250       # 前 300 篮子当日至少 250 只有效才算代理可读


def http_get(url, enc="utf-8", timeout=12):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, "ignore")


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _r(x, n=2):
    try:
        return round(float(x), n)
    except (TypeError, ValueError):
        return None


def session_of(now):
    """auction=集合竞价 09:15-09:25；open=连续交易；其余 None。"""
    t = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        return None
    if 9 * 60 + 15 <= t <= 9 * 60 + 25:
        return "auction"
    if (9 * 60 + 30 <= t <= 11 * 60 + 30) or (13 * 60 <= t <= 15 * 60):
        return "open"
    return None


def slot_of(now):
    """对齐到 5 分钟窗口（11:30/15:00 归自身）。"""
    hm = now.strftime("%H:%M")
    h, m = [int(x) for x in hm.split(":")]
    if hm in ("11:30", "15:00", "09:25"):
        return hm
    q = (m // SLOT_MIN) * SLOT_MIN
    return "%02d:%02d" % (h, q)


def fetch_allmarket():
    """全A快照（56 页并发），失败页跳过。"""
    def page(p):
        for _ in range(2):
            try:
                t = http_get(ALLMK.format(p=p), timeout=12).strip()
                if t and t != "null":
                    return json.loads(t)
            except Exception:
                pass
        return []
    with ThreadPoolExecutor(8) as ex:
        pages = list(ex.map(page, range(1, 60)))
    seen, rows = set(), []
    for pg in pages:
        for x in pg:
            code = x.get("code")
            if code and code not in seen:
                seen.add(code)
                rows.append(x)
    return rows


def calc_breadth(rows):
    """全A宽度 + 成交额前300明细（用于次日加权代理）。"""
    valid = []
    for r in rows:
        try:
            pct = _f(r.get("changepercent"))
            vol = _f(r.get("volume"))
            amt = _f(r.get("amount"))
            if vol == 0 and pct == 0:
                continue
            valid.append({"sym": r.get("symbol", ""), "code": r.get("code", ""),
                          "name": r.get("name", ""), "pct": pct, "amt": amt})
        except Exception:
            continue
    n = len(valid)
    if n == 0:
        return None
    pcts = sorted(x["pct"] for x in valid)
    up = sum(1 for p in pcts if p > 0)
    down = sum(1 for p in pcts if p < 0)
    flat = n - up - down
    nonflat = up + down
    amt_tot = sum(x["amt"] for x in valid)
    by_amt = sorted(valid, key=lambda x: -x["amt"])[:TOP300_N]
    return {
        "total": n, "up": up, "down": down, "flat": flat,
        "nonflat": nonflat,
        "up_ratio_pct": _r(up / nonflat * 100, 1) if nonflat else None,
        "median_pct": _r(pcts[n // 2], 2),
        "mean_pct": _r(sum(pcts) / n, 2),
        "drop5_count": sum(1 for p in pcts if p <= -5),
        "rise5_count": sum(1 for p in pcts if p >= 5),
        "amt_yi": _r(amt_tot / 1e8, 0),
        "amt_weighted_pct": _r(sum(x["pct"] * x["amt"] for x in valid) / amt_tot, 2)
                            if amt_tot > 0 else None,
        "coverage_pct": _r(n / 5600 * 100, 1),
        "top300": [{"sym": x["sym"], "code": x["code"], "amt": x["amt"], "pct": x["pct"]}
                   for x in by_amt],
    }


def fetch_indices():
    try:
        raw = http_get(QT + ",".join(INDEX_CODES), enc="gbk", timeout=10)
    except Exception:
        return []
    out = []
    for line in raw.strip().split("\n"):
        if '="' not in line:
            continue
        p = line.split('="', 1)[1].split('"')[0].split("~")
        if len(p) < 6:
            continue
        price, prev = _f(p[3]), _f(p[4])
        if prev <= 0 or price <= 0:
            continue
        out.append({"name": p[1], "pct": _r((price / prev - 1) * 100, 2)})
    return out


def fetch_limit_pools(day):
    """东财涨停/炸板池；任一项失败返回 None，不编数字。"""
    d = day.replace("-", "")
    out = {}
    for key, url in (("zt", ZTPOOL), ("zb", ZBPOOL)):
        try:
            j = json.loads(http_get(url.format(d=d), timeout=10))
            data = j.get("data") or {}
            pool = data.get("pool") or []
            out[key] = int(data.get("tc") or len(pool))
            if key == "zt":
                out["max_lbc"] = max((int(x.get("lbc") or 0) for x in pool), default=0)
        except Exception:
            out[key] = None
    zt, zb = out.get("zt"), out.get("zb")
    return {"zt": zt, "zb": zb, "max_lbc": out.get("max_lbc"),
            "zb_rate_pct": _r(zb / (zt + zb) * 100, 1) if (zt is not None and zb is not None and (zt + zb) > 0) else None}


def fetch_etf_window(day, hm):
    """复用 etf_watch 的 5 分钟窗口口径，取截至 hm 的最新窗口超额净额。"""
    try:
        import etf_watch as ew
        groups, _ = ew.load_groups(os.path.join(HERE, "etf_list.json"))
        sym2idx = {s: g for g, ss in groups.items() for s in ss}
        symbols = list(sym2idx)
        panels = ew.fetch_panels(symbols)
        if len(panels) < ew.MIN_ETF_OK:
            return {"status": "insufficient", "reason": "ETF面板不足 %d/%d" % (len(panels), ew.MIN_ETF_OK)}
        res, _ = ew.scan_windows(panels, sym2idx, day)
        if not res:
            return {"status": "insufficient", "reason": "当日无ETF窗口"}
        wins = [w for w in res["windows"] if w["t"] <= hm]
        if not wins:
            return {"status": "insufficient", "reason": "当前时点尚无闭合窗口"}
        w = wins[-1]
        return {"status": "ok", "t": w["t"],
                "buy_yi": w["buy_yi"], "sell_yi": w["sell_yi"],
                "net_yi": _r(w["buy_yi"] - w["sell_yi"], 2),
                "n_strong": int(w.get("strong") or 0), "n_hit": w["n_hit"]}
    except Exception as e:
        return {"status": "insufficient", "reason": "%s: %s" % (type(e).__name__, e)}


def save_top300(day, top300):
    """每日成交额前 300 名单落盘，供次日 fixed_top300_prev_amount_weighted。"""
    os.makedirs(TOP300_DIR, exist_ok=True)
    path = os.path.join(TOP300_DIR, day + ".json")
    if len(top300) < MIN_PROXY_COVER:
        return False
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"day": day, "n": len(top300), "rows": top300}, f, ensure_ascii=False)
    os.replace(tmp, path)
    return True


def prev_top300(day):
    """取当前日之前最近一份前 300 名单；没有则 None。"""
    if not os.path.isdir(TOP300_DIR):
        return None
    cands = sorted(f[:-5] for f in os.listdir(TOP300_DIR)
                   if f.endswith(".json") and f[:-5] < day)
    if not cands:
        return None
    try:
        return json.load(open(os.path.join(TOP300_DIR, cands[-1] + ".json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None


def calc_market_proxy(day, breadth, prev):
    """双口径方向代理：全A成交额加权 vs 对方 fixed_top300_prev_amount_weighted。"""
    out = {
        "all_a_amt_weighted_pct": (breadth or {}).get("amt_weighted_pct"),
        "fixed_top300_prev_amount_weighted": None,
        "status": "insufficient",
        "reason": "缺前一交易日成交额前300名单（冷启动，需实盘积累1日后自动启用）",
    }
    if not breadth:
        return out
    if not prev:
        return out
    cur = {x["code"]: x["pct"] for x in (breadth.get("top300") or [])}
    rows = prev.get("rows") or []
    num, den, cnt = 0.0, 0.0, 0
    for r in rows:
        c = r.get("code")
        w = _f(r.get("amt"))
        if c in cur and w > 0:
            num += cur[c] * w
            den += w
            cnt += 1
    if cnt < MIN_PROXY_COVER or den <= 0:
        out["reason"] = "前300篮子当日有效样本 %d/%d，不足 %d" % (cnt, TOP300_N, MIN_PROXY_COVER)
        return out
    out["fixed_top300_prev_amount_weighted"] = _r(num / den, 2)
    out["status"] = "ok"
    out["reason"] = "固定前300按前一日成交额加权（%d只有效，基准日 %s）" % (cnt, prev.get("day"))
    return out


def append_record(rec):
    """追加一行，同一 ts 覆盖最后一行（幂等）。"""
    os.makedirs(DATA, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
    last = ""
    if os.path.exists(TL_PATH):
        with open(TL_PATH, "r", encoding="utf-8") as f:
            for l in f:
                if l.strip():
                    last = l
    if last:
        try:
            if json.loads(last).get("ts") == rec["ts"]:
                with open(TL_PATH, "r+", encoding="utf-8") as f:
                    f.seek(0, os.SEEK_END)
                    pos = f.tell()
                    f.seek(max(0, pos - len(last.encode("utf-8")) - 1))
                    f.truncate()
                    f.write(line)
                return
        except Exception:
            pass
    with open(TL_PATH, "a", encoding="utf-8") as f:
        f.write(line)


def read_records(day=None):
    if not os.path.exists(TL_PATH):
        return []
    out = []
    with open(TL_PATH, "r", encoding="utf-8") as f:
        for l in f:
            if not l.strip():
                continue
            try:
                r = json.loads(l)
                if day is None or r.get("day") == day:
                    out.append(r)
            except ValueError:
                continue
    return out


def collect(now=None, signals=None, force=False):
    """采集一个时点并落盘；返回快照 dict。"""
    now = now or datetime.datetime.now(CST)
    sess = session_of(now)
    if not sess and not force:
        return {"schema": 1, "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
                "session": "off", "skip": "off_hours"}
    day = now.strftime("%Y-%m-%d")
    hm = now.strftime("%H:%M")
    slot = slot_of(now)
    rec = {
        "schema": 1, "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
        "day": day, "hm": hm, "slot": slot, "session": sess,
        "data_ok": False, "partial": [],
    }
    # 1) 全A宽度（竞价时段未开盘，跳过）
    breadth = None
    if sess == "open" or force:
        try:
            rows = fetch_allmarket()
            breadth = calc_breadth(rows)
            if breadth:
                rec["breadth"] = {k: v for k, v in breadth.items() if k != "top300"}
                save_top300(day, breadth.get("top300") or [])
            else:
                rec["partial"].append("breadth_empty")
        except Exception as e:
            rec["partial"].append("breadth:%s" % type(e).__name__)
    else:
        rec["partial"].append("auction_no_breadth")

    # 2) 指数
    idxs = []
    try:
        idxs = fetch_indices()
        if idxs:
            rec["indices"] = idxs
            rec["idx_avg_pct"] = _r(st.mean([x["pct"] for x in idxs]), 2)
    except Exception as e:
        rec["partial"].append("indices:%s" % type(e).__name__)

    # 3) 涨停/炸板
    try:
        lim = fetch_limit_pools(day)
        if lim.get("zt") is not None or lim.get("zb") is not None:
            rec["limit"] = lim
    except Exception as e:
        rec["partial"].append("limit:%s" % type(e).__name__)

    # 4) ETF 5 分钟窗口（每 5 分钟对齐重算；其余分钟沿用最近一条）
    last = None
    if os.path.exists(TL_PATH):
        with open(TL_PATH, "r", encoding="utf-8") as f:
            for l in reversed(f.readlines()[-40:]):
                try:
                    r = json.loads(l)
                    if r.get("day") == day and r.get("etf", {}).get("status") == "ok":
                        last = r["etf"]
                        break
                except Exception:
                    continue
    if sess == "open" and (hm.endswith(("0", "5")) or slot in ("11:30", "15:00")):
        etf = fetch_etf_window(day, hm)
        if etf.get("status") != "ok" and last:
            etf = dict(last, reused=True)
    else:
        etf = dict(last, reused=True) if last else {"status": "insufficient", "reason": "尚无ETF窗口"}
    rec["etf"] = etf

    # 5) 双口径 market_proxy
    rec["market_proxy"] = calc_market_proxy(day, breadth, prev_top300(day))

    # 6) 本轮推送信号对齐
    if signals is not None:
        rec["signals"] = {
            "count": len(signals),
            "rules": sorted({s.get("rule", "?") for s in signals})[:12],
            "names": [s.get("name") or s.get("sym") for s in signals[:8]],
        }
    rec["data_ok"] = bool((breadth and sess == "open") or idxs or rec.get("limit"))
    # 实时 T/R：用本轮快照的宽度 + 涨停池刷新 sentiment.json 的 live（每轮分钟快照同步更新）
    if sess == "open" or force:
        try:
            import sentiment_index as _si
            _si.apply_live_snapshot(rec)
        except Exception as _e:
            rec["partial"].append("senttr:%s" % type(_e).__name__)
    append_record(rec)
    # L3：每 5 分钟对齐时点触发逐 5 分钟滚动演算（desk.py 只读 timeline.jsonl）
    if sess == "open" and (hm.endswith(("0", "5")) or slot in ("11:30", "15:00")):
        try:
            import desk as _desk
            _desk.run_rolling()
        except Exception as _e:
            rec["partial"].append("desk:%s" % type(_e).__name__)
    return rec


def calc_baseline():
    """按 5 分钟 slot × 交易日算同口径分位；不足 MIN_BASELINE_DAYS 天跳过。"""
    recs = read_records()
    by_key = defaultdict(lambda: defaultdict(list))
    auction_days = set()
    for r in recs:
        day, slot = r.get("day"), r.get("slot")
        if not day or not slot:
            continue
        if r.get("session") == "auction":
            auction_days.add(day)
            continue
        if r.get("session") != "open":
            continue
        b = r.get("breadth") or {}
        l = r.get("limit") or {}
        e = r.get("etf") or {}
        vals = {
            "up_ratio_pct": b.get("up_ratio_pct"),
            "median_pct": b.get("median_pct"),
            "idx_avg_pct": r.get("idx_avg_pct"),
            "etf_net_yi": e.get("net_yi") if e.get("status") == "ok" else None,
            "zb_rate_pct": l.get("zb_rate_pct"),
            "zt": l.get("zt"),
        }
        for k, v in vals.items():
            if v is not None:
                by_key[(slot, k)][day].append(v)
    days_all = sorted({r.get("day") for r in recs if r.get("day")})
    slots = {}
    enough = 0
    for (slot, k), dm in by_key.items():
        samples = [st.mean(vs) for vs in dm.values()]
        if len(samples) < MIN_BASELINE_DAYS:
            continue
        samples.sort()
        n = len(samples)
        q = lambda p: _r(samples[min(n - 1, int(round((n - 1) * p)))], 2)
        slots.setdefault(slot, {})[k] = {"n_days": n, "p10": q(0.10), "p50": q(0.50), "p90": q(0.90)}
        enough += 1
    status = "ok" if slots else "insufficient"
    out = {
        "schema": 1, "status": status,
        "generated_at": datetime.datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "sample_days": len(days_all), "required_days": MIN_BASELINE_DAYS,
        "target_days": TARGET_BASELINE_DAYS,
        "auction_history_n": len(auction_days),
        "auction_baseline": "ok" if len(auction_days) >= MIN_BASELINE_DAYS else "insufficient",
        "metric_count": enough, "slots": slots,
        "note": "不足 %d 个交易日同口径样本时跳过分位，不臆造 p90" % MIN_BASELINE_DAYS,
    }
    with open(BASE_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


def export_day(day=None):
    """导出最近交易日（或指定日）快照序列供看板消费。"""
    if day is None:
        # 2026-12-30 修正：原先直接 read_records(None) 会返回全部历史日（多日混在一起），
        # 这里先定位最近交易日，再只取该日记录。
        days = sorted({r.get("day") for r in read_records() if r.get("day")})
        if days:
            day = days[-1]
    recs = read_records(day) if day else []
    slim = [{k: v for k, v in r.items() if k != "indices"} for r in recs]
    # 合并 desk.py 逐 5 分钟演算结论（按时点对齐）
    desk_map = {}
    dp = os.path.join(DATA, "desk_timeline.jsonl")
    if os.path.exists(dp):
        with open(dp, "r", encoding="utf-8") as f:
            for l in f:
                try:
                    d = json.loads(l)
                    if day is None or d.get("day") == day:
                        desk_map[d.get("hm")] = d
                except ValueError:
                    continue
    for r in slim:
        r["desk"] = desk_map.get(r.get("hm"))
    out = {"schema": 1, "day": day or (recs[-1]["day"] if recs else ""),
           "generated": datetime.datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
           "n": len(slim), "records": slim}
    with open(DAY_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return out


def replay(day, hm_from=None, hm_to=None):
    recs = [r for r in read_records(day) if r.get("session") in ("auction", "open")]
    if hm_from:
        recs = [r for r in recs if r["hm"] >= hm_from]
    if hm_to:
        recs = [r for r in recs if r["hm"] <= hm_to]
    print("时轴回放 %s · %d 条快照" % (day, len(recs)))
    print("%-5s %-7s %7s %7s %7s %6s %6s %8s %8s %s" % (
        "时点", "时段", "上涨占比", "中位%", "指数均%", "涨停", "炸板", "ETF净亿", "代理300", "推送信号"))
    for r in recs:
        b = r.get("breadth") or {}
        l = r.get("limit") or {}
        e = r.get("etf") or {}
        mp = r.get("market_proxy") or {}
        sg = r.get("signals") or {}
        def f(v, n=1):
            return ("%.*f" % (n, v)) if isinstance(v, (int, float)) else "-"
        print("%-5s %-7s %7s %7s %7s %6s %6s %8s %8s %s" % (
            r["hm"], r["session"], f(b.get("up_ratio_pct")), f(b.get("median_pct")),
            f(r.get("idx_avg_pct")), f(l.get("zt"), 0), f(l.get("zb"), 0),
            f(e.get("net_yi")) if e.get("status") == "ok" else "-",
            f(mp.get("fixed_top300_prev_amount_weighted")),
            sg.get("count", "-")))
    return recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capture", action="store_true", help="单次采集")
    ap.add_argument("--replay", metavar="DATE", help="当日时轴回放 YYYY-MM-DD")
    ap.add_argument("--from", dest="hm_from", help="回放起始 HH:MM")
    ap.add_argument("--to", dest="hm_to", help="回放结束 HH:MM")
    ap.add_argument("--baseline", action="store_true", help="重算同口径分位基线")
    ap.add_argument("--export-day", action="store_true", help="导出最近交易日快照")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    if args.replay:
        replay(args.replay, args.hm_from, args.hm_to)
    elif args.baseline:
        print(json.dumps(calc_baseline(), ensure_ascii=False, indent=2))
    elif args.export_day:
        o = export_day()
        print("exported %s n=%d" % (o["day"], o["n"]))
    else:
        r = collect(force=args.force)
        print(json.dumps({k: v for k, v in r.items() if k != "indices"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
