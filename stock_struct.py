#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""个股级结构信号（2026-12-17）。

从 data/mood.json 已有涨停池明细派生三个字段，不新增数据源：
  limit_up_amount  涨停封单额（元）—— 来自涨停池 fund
  board_height     连板高度 lbc（1=首板，2+=连板）
  rebound_flag     反包标记 —— 昨日炸板/未封或收阴，今日涨停（近似口径，见下）

反包口径说明：
  价投三天/花匠秀说的「反包」= 前一日被砸（炸板/收阴/跌停），次日涨停收复。
  mood.json 有 broken_top（炸板池）与 ladder_full（涨停池），因此：
    - 昨日在该股 broken_top 里（曾涨停未封住）→ 今日涨停 = 反包 ✓
    - 昨日不在涨停池（说明昨日没封住/收阴）→ 今日涨停 = 反包 ✓（宽口径）
  宽口径会包含「昨日根本没碰板」的票，因此另给 rebound_strict 只保留
  昨日炸板池明确命中的。两个都输出，消费方按需取。

用法:
  python stock_struct.py            # 用 mood.json 最新交易日
  python stock_struct.py --date 20261217
  python stock_struct.py --print    # 打印摘要
输出: data/stock_struct.json
"""
import argparse
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
MOOD = os.path.join(HERE, "data", "mood.json")
OUT = os.path.join(HERE, "data", "stock_struct.json")


def flatten_ladder(day):
    """涨停池 dict{b板位:[{code,name,lbc,fund,zbc,...}]} → {code: item}"""
    out = {}
    for lvl, lst in (day.get("ladder_full") or {}).items():
        for it in lst or []:
            code = str(it.get("code") or "").strip()
            if not code:
                continue
            e = dict(it)
            e["lbc"] = e.get("lbc") or int(lvl) if str(lvl).isdigit() else e.get("lbc")
            out[code] = e
    return out


def broken_set(day):
    out = set()
    for it in day.get("broken_top") or []:
        c = str(it.get("code") or "").strip()
        if c:
            out.add(c)
    return out


def build(mood, target=None):
    days = mood.get("days") or {}
    keys = sorted(days.keys())
    if not keys:
        return None
    di = keys[-1] if not target else (str(target) if str(target) in days else keys[-1])
    day = days[di]
    prev = days[keys[keys.index(di) - 1]] if keys.index(di) > 0 else {}

    today_zt = flatten_ladder(day)
    prev_zt = flatten_ladder(prev)
    prev_broken = broken_set(prev)

    out = {}
    for code, it in today_zt.items():
        fund = it.get("fund")
        lbc = it.get("lbc") or 1
        # 反包：今日涨停 且（昨日炸板 或 昨日未涨停）
        strict = code in prev_broken
        wide = strict or (bool(prev) and code not in prev_zt)
        out[code] = {
            "code": code,
            "name": it.get("name") or "",
            "limit_up_amount": fund,
            "board_height": lbc,
            "rebound_flag": bool(wide),
            "rebound_strict": bool(strict),
            "zbc": it.get("zbc"),
            "hybk": it.get("hybk"),
            "in_watch": bool(it.get("in_watch")),
            "ref_date": di,
        }
    # 全市场封单/连板统计（给量能档位与情绪补充）
    funds = sorted([v["limit_up_amount"] for v in out.values() if v["limit_up_amount"]], reverse=True)
    heights = {}
    for v in out.values():
        heights[str(v["board_height"])] = heights.get(str(v["board_height"]), 0) + 1
    return {
        "schema": 1,
        "date": di,
        "prev_date": keys[keys.index(di) - 1] if keys.index(di) > 0 else "",
        "note": "反包宽口径=今日涨停且昨日未封板/炸板；strict=昨日明确在炸板池。价格数据来自 mood.json 涨停池，不新增抓取。",
        "stats": {
            "zt_count": len(out),
            "max_board": max([v["board_height"] for v in out.values()] or [0]),
            "board_dist": heights,
            "top_fund": funds[0] if funds else None,
            "median_fund": funds[len(funds) // 2] if funds else None,
            "rebound_wide": sum(1 for v in out.values() if v["rebound_flag"]),
            "rebound_strict": sum(1 for v in out.values() if v["rebound_strict"]),
        },
        "stocks": out,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="目标交易日 YYYYMMDD，默认 mood.json 最新")
    ap.add_argument("--print", action="store_true", help="打印摘要")
    args = ap.parse_args()
    try:
        mood = json.load(open(MOOD, encoding="utf-8"))
    except (OSError, ValueError) as e:
        print("[struct] mood.json 读取失败: %s" % e)
        return 1
    res = build(mood, args.date)
    if not res:
        print("[stock_struct] mood.json 无交易日数据")
        return 1
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    s = res["stats"]
    print("[struct] %s 涨停%d 最高%d板 封单Top %.2f亿" % (
        res["date"], s["zt_count"], s["max_board"],
        (s.get("top_fund") or 0) / 1e8))
    if args.print:
        print("  连板梯队:", s["board_dist"])
        print("  反包 宽=%d 严=%d" % (s["rebound_wide"], s["rebound_strict"]))
        print("  Top5 封单:")
        tops = sorted([v for v in res["stocks"].values() if v["limit_up_amount"]],
                      key=lambda x: -x["limit_up_amount"])[:5]
        for v in tops:
            print("    %s %-8s %d板 封单%.2f亿%s" % (
                v["code"], v["name"], v["board_height"],
                v["limit_up_amount"] / 1e8,
                " [反包]" if v["rebound_flag"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
