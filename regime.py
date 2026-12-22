#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""量能档位 + focus 到期复核（2026-12-17）。

一路向北upupup 的量能分档（外汇/成交额）：
  1.3万亿 抱团1-2个 / 1.5万亿 强题材只支持1个 / 1.8-2万亿 easy / 2万亿以上 做趋势
本模块把当日两市成交额映射成档位标签，供收评/盯盘推送引用。

focus 到期复核：focus 是手工存量叙事（铁律：focus 组手工维护，脚本不得自动改），
因此这里只「产出复核清单」，不写 watchlist。每 10 个交易日提示一次：
  - 该票是否还在当前主线（题材榜/板块 top3）
  - 近 10 日涨幅、是否进入过涨停池
  - 建议：保留 / 复核

用法:
  python regime.py --print
输出: data/regime.json（仅供展示，不进 watchlist）
"""
import argparse
import json
import os
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))


def load(p):
    try:
        return json.load(open(os.path.join(HERE, p), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def band(amt_yi):
    """成交额(亿元) → 档位。"""
    if amt_yi is None:
        return {"label": "未知", "desc": "成交额缺失，不做档位判断", "code": "unknown"}
    if amt_yi < 13000:
        return {"label": "<1.3万亿", "code": "tight",
                "desc": "存量博弈，抱团1-2个，题材难扩散（一路向北口径）"}
    if amt_yi < 15000:
        return {"label": "1.3-1.5万亿", "code": "low",
                "desc": "勉强支持1个强题材，忌分散"}
    if amt_yi < 18000:
        return {"label": "1.5-1.8万亿", "code": "mid",
                "desc": "题材有溢价，龙头可持"}
    if amt_yi < 20000:
        return {"label": "1.8-2万亿", "code": "easy",
                "desc": "easy 模式，主线+分支可共振"}
    return {"label": ">2万亿", "code": "trend",
            "desc": "增量入场，才适合做趋势波段"}


def focus_review(watch, mood, candidates, days=10):
    groups = watch.get("groups") or {}
    focus = [k for k, v in groups.items() if v == "focus"]
    alias = {str(s.get("sym")): s.get("alias", "") for s in watch.get("symbols") or []}
    mdays = mood.get("days") or {}
    mkeys = sorted(mdays.keys())
    recent = mkeys[-days:]
    # 近 N 日上过涨停池的 focus 票
    zt_hit = {}
    for d in recent:
        day = mdays[d]
        allst = {}
        for lst in (day.get("ladder_full") or {}).values():
            for it in lst or []:
                allst[str(it.get("code"))] = it
        for c in focus:
            if c in allst:
                zt_hit.setdefault(c, []).append(d)
    # 主线票集合
    main = {c.get("code") for c in (candidates.get("candidates") or [])
            if c.get("is_mainline")}
    out = []
    for c in focus:
        out.append({
            "code": c, "name": alias.get(c, ""),
            "in_mainline": c in main,
            "limitup_days": zt_hit.get(c, []),
            "action": "保留" if (c in main or zt_hit.get(c)) else "复核",
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--days", type=int, default=10, help="focus 复核窗口（交易日）")
    args = ap.parse_args()

    mood = load("data/mood.json")
    watch = load("watchlist.json")
    cand = load("data/candidates.json")
    days = sorted((mood.get("days") or {}).keys())
    today = days[-1] if days else ""
    day = (mood.get("days") or {}).get(today, {})
    amt = day.get("vol_amt_yi")
    prev = day.get("vol_amt_prev_yi")
    bandinfo = band(amt)
    bandinfo.update({
        "amount_yi": amt,
        "prev_yi": prev,
        "chg_yi": (amt - prev) if (amt and prev) else None,
        "source": day.get("vol_amt_source") or "",
        "date": today,
    })
    review = focus_review(watch, mood, cand, args.days)
    out = {
        "schema": 1,
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "regime": bandinfo,
        "focus_review": review,
        "note": "focus 组铁律：手工维护，本模块只产出复核清单不写 watchlist。",
    }
    path = os.path.join(HERE, "data", "regime.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    if args.print:
        chg = bandinfo.get("chg_yi")
        print("量能 %s（%s亿，前值%s亿，%s）" % (
            bandinfo["label"], amt, prev,
            ("%+.0f" % chg) if chg else "?"))
        print("  档位：%s" % bandinfo["desc"])
        print("focus 复核（%d只，窗口%d交易日）：" % (len(review), args.days))
        for r in review:
            print("  %s %-8s %s  主线%s  近%d日涨停%d次" % (
                r["code"], r["name"], r["action"],
                "✓" if r["in_mainline"] else "✗",
                args.days, len(r["limitup_days"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
