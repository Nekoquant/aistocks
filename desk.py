#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""UPPUP 简单机器思维交易台 · 我方复刻（2026-12-23）。

照一路向北upupup 12-22 公开的框架搭决策层：
  8 项原料 → 简单机器决策引擎（市场开关 → 方向判断 → 因子筛选 → 涨跌确认）
           → 只输出「可以做（0~N 个标的）」或「不能做（退出持仓·禁止买入）」

核心设计原则（学他的，不是抄结论）：
  1. 方向判断（情报层）与能不能下手（决策层）彻底分开：
     「网安是超级中线」和「今天 RISK OFF 禁止新买」可以同时成立。
  2. 三闸门全 TRUE 才允许开仓；任一 FALSE 即 RISK OFF，不看个股多好看。
  3. 量能是硬约束，决定最多能开几个题材、几只标的；量能未知按最严处理。
  4. 只读现有数据文件，不写 watchlist.json，不发推送，不预测点位/概率。

闸门口径（对应 12-22 界面上的 市场方向 / 参与度宽度 / 压力 三项）：
  market_direction : temp.T >= 35 且 repair.R >= -30
  breadth_ok       : mood.breadth >= 40 且 up > down
  pressure_ok      : zb_rate <= 35 且 sentiment.force.net_yi >= -10（压力正常）

量能档位（一路向北硬阈值，来自 regime.py）：
  <1.3万亿  tight : 1 题材 / 2 标的，拒绝趋势
  1.3-1.5   low   : 1 题材 / 2 标的
  1.5-1.8   mid   : 2 题材 / 3 标的
  1.8-2.0   easy  : 2 题材 / 4 标的
  >2万亿    trend : 3 题材 / 4 标的，才允许趋势
  未知      unknown: 1 题材 / 0 标的（保守，禁新买）

用法:
  python desk.py --print
  python desk.py --date 20261222 --print
输出: data/desk.json
"""
import argparse
import datetime
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# 闸门阈值（可按需调整，集中在一处）
GATE_T_MIN = 35.0          # 情绪温度下限
GATE_R_MIN = -30.0         # 修复指数下限
GATE_BREADTH_MIN = 40.0    # 赚钱广度下限
GATE_ZBR_MAX = 35.0        # 炸板率上限（%）
GATE_FORCE_MIN = -10.0     # 神秘力量净额估算下限（亿元）

# 量能档位 → (最多题材数, 最多标的数, 是否允许趋势)
REGIME_CAP = {
    "tight":   (1, 2, False),
    "low":     (1, 2, False),
    "mid":     (2, 3, False),
    "easy":    (2, 4, False),
    "trend":   (3, 4, True),
    "unknown": (1, 0, False),
}

# 8 项原料 → 我方数据源对照
INPUT_MAP = [
    ("神秘力量 T/R", "data/sentiment.json", "temp.T / repair.R / force.net_yi"),
    ("热轮机动板块强度历史", "data/sector.json + data/theme_state.json", "sectors / rank_change / days"),
    ("点三三负量化因子", "data/sentiment.json + data/mood.json", "force.net_yi / zb_rate / drop5_count"),
    ("连板梯队领涨结构", "data/mood.json + data/stock_struct.json", "ladder_full / board_height / limit_up_amount"),
    ("事件驱动一字定方向", "data/news.json + data/sector.json", "themes / jtcsm / kpl_topic / prediction"),
    ("科技情报(全球新闻/X/付费研报)", None, "未接入，见 gaps"),
    ("平台热度", "data/hot.json + data/news.json", "rows / jtcsm.heat / kpl_topic.hot"),
    ("行情数据", "data/mood.json + data/regime.json", "breadth / up / down / vol_amt_yi"),
]


def load(rel):
    try:
        return json.load(open(os.path.join(HERE, rel), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def norm_date(s):
    return str(s or "").replace("-", "")


def day_of(d, key="date"):
    """取 dict 里的最新日期字段，兼容 20261222 / 2026-12-22。"""
    return norm_date(d.get(key)) if isinstance(d, dict) else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="目标交易日 YYYYMMDD，默认 mood.json 最新日")
    ap.add_argument("--print", dest="do_print", action="store_true")
    args = ap.parse_args()

    mood = load("data/mood.json")
    sent = load("data/sentiment.json")
    sector = load("data/sector.json")
    theme_state = load("data/theme_state.json")
    regime = load("data/regime.json")
    cand = load("data/candidates.json")
    struct = load("data/stock_struct.json")
    news = load("data/news.json")
    hot = load("data/hot.json")

    mdays = mood.get("days") or {}
    date = norm_date(args.date) or (sorted(mdays.keys())[-1] if mdays else "")
    day = mdays.get(date, {})
    ds = "%s-%s-%s" % (date[:4], date[4:6], date[6:8]) if len(date) == 8 else date

    # ---------- 原料新鲜度 ----------
    dates = {
        "mood": date,
        "sentiment": day_of(sent),
        "sector": day_of(sector),
        "theme_state": (sorted((theme_state.get("days") or {}).keys())[-1]
                        if (theme_state.get("days") or {}) else ""),
        "regime": day_of(regime.get("regime") or {}, "date"),
        "candidates": day_of(cand, "sector_date"),
        "stock_struct": day_of(struct),
        "news": day_of(news),
        "hot": day_of(hot),
    }
    gaps = []
    for name, path, usage in INPUT_MAP:
        if path is None:
            gaps.append("原料缺口：%s —— 我方未接入，方向判断只用公开题材榜/新闻/平台热度" % name)
    for k, v in dates.items():
        if v and norm_date(v) != date:
            gaps.append("数据滞后：%s 日期=%s，目标日=%s（决策按滞后数据处理）" % (k, v, date))
        elif not v:
            gaps.append("数据缺失：%s" % k)
    cstats = cand.get("stats") or {}
    if (cstats.get("theme_mainline_count") or 0) > 0 and not (cstats.get("mainline_candidate_count") or 0):
        gaps.append("映射缺口：candidate.py 的题材→板块映射表未覆盖当日主线（多为消费/防御类），is_mainline 全为 0")

    # ---------- 闸门 1：市场开关 ----------
    temp = (sent.get("temp") or {}).get("T")
    rep = (sent.get("repair") or {}).get("R")
    force = sent.get("force") or {}
    net_yi = force.get("net_yi")
    breadth = day.get("breadth")
    up, down = day.get("up"), day.get("down")
    zbr = day.get("zb_rate")

    g_dir = (temp is not None and rep is not None
             and temp >= GATE_T_MIN and rep >= GATE_R_MIN)
    g_bread = (breadth is not None and up is not None and down is not None
               and breadth >= GATE_BREADTH_MIN and up > down)
    g_press = (zbr is not None and net_yi is not None
               and zbr <= GATE_ZBR_MAX and net_yi >= GATE_FORCE_MIN)

    gates = {
        "market_direction": {
            "ok": bool(g_dir), "label": "市场方向",
            "T": temp, "R": rep,
            "threshold": "T>=%s 且 R>=%s" % (GATE_T_MIN, GATE_R_MIN),
        },
        "breadth_participation": {
            "ok": bool(g_bread), "label": "参与度宽度",
            "breadth": breadth, "up": up, "down": down,
            "threshold": "breadth>=%s 且 上涨>下跌" % GATE_BREADTH_MIN,
        },
        "pressure": {
            "ok": bool(g_press), "label": "压力（True=压力可控）",
            "zb_rate": zbr, "force_net_yi": net_yi,
            "threshold": "炸板率<=%s%% 且 神秘力量净额估算>=%s亿" % (GATE_ZBR_MAX, GATE_FORCE_MIN),
        },
    }

    # 量能档位：优先 mood 的 vol_amt_yi，其次 regime.json
    amt = day.get("vol_amt_yi") or (regime.get("regime") or {}).get("amount_yi")
    if amt is None:
        reg = {"code": "unknown", "label": "量能未知", "desc": "两市成交额缺失，按最严档处理，禁止趋势与新买"}
    else:
        if amt < 13000:
            reg = {"code": "tight", "label": "<1.3万亿", "desc": "拒绝趋势，仅1个题材+1-2只抱团"}
        elif amt < 15000:
            reg = {"code": "low", "label": "1.3-1.5万亿", "desc": "勉强支持1个强题材，忌分散"}
        elif amt < 18000:
            reg = {"code": "mid", "label": "1.5-1.8万亿", "desc": "题材有溢价，龙头可持"}
        elif amt < 20000:
            reg = {"code": "easy", "label": "1.8-2万亿", "desc": "easy模式，主线+分支可共振"}
        else:
            reg = {"code": "trend", "label": ">2万亿", "desc": "增量入场，才适合做趋势波段"}
    reg["amount_yi"] = amt
    reg["source"] = day.get("vol_amt_source") or "mood.json"
    max_themes, max_targets, trend_ok = REGIME_CAP.get(reg["code"], (1, 0, False))

    risk_on = all(v["ok"] for v in gates.values()) and max_targets > 0
    verdict = "RISK_ON" if risk_on else "RISK_OFF"
    action = ("可以做（最多 %d 个题材 / %d 只标的）" % (max_themes, max_targets)
              if risk_on else "不能做：退出持仓·禁止买入")
    blocked = [v["label"] + "未通过" for v in gates.values() if not v["ok"]]
    if max_targets == 0:
        blocked.append("量能档位为「%s」，禁止新买" % reg["label"])

    # ---------- 闸门 2：方向判断（情报层，与能否下手分开） ----------
    news_themes = {x.get("name"): (x.get("count") or 0) for x in (news.get("themes") or [])}
    sec_by_name = {s.get("name"): s for s in (sector.get("sectors") or [])}
    dirs = []
    for t in (cand.get("theme_mainlines") or []):
        name = t.get("theme") or ""
        rank = t.get("rank_now")
        climb = t.get("climb") or 0
        # 题材排名分(0~40) + 爬升分(0~20) + 新闻提及(0~20) + 板块表现(0~20)
        score = (max(0, (288 - rank) / 288.0) * 40 if rank else 0) + min(climb, 250) / 250.0 * 20
        score += min(news_themes.get(name, 0), 10) / 10.0 * 20
        matched = [s for sn, s in sec_by_name.items() if sn and (sn in name or name in sn)]
        best_pct = max((s.get("pct") or 0) for s in matched) if matched else 0
        score += min(max(best_pct, 0), 5) / 5.0 * 20
        dirs.append({
            "theme": name, "rank_now": rank, "climb": climb,
            "news_hits": news_themes.get(name, 0),
            "related_sectors": [s.get("name") for s in matched[:3]],
            "sector_pct": best_pct, "score": round(score, 1),
        })
    # 叠加当日新闻提及前列但题材榜未收录的方向
    for name, cnt in sorted(news_themes.items(), key=lambda x: -x[1])[:8]:
        if cnt >= 3 and not any(d["theme"] == name for d in dirs):
            matched = [s for sn, s in sec_by_name.items() if sn and (sn in name or name in sn)]
            dirs.append({
                "theme": name, "rank_now": None, "climb": None,
                "news_hits": cnt, "related_sectors": [s.get("name") for s in matched[:3]],
                "sector_pct": max((s.get("pct") or 0) for s in matched) if matched else 0,
                "score": round(min(cnt, 10) / 10.0 * 20, 1),
            })
    dirs.sort(key=lambda x: -x["score"])
    direction = dirs[:max(3, max_themes)]  # 观察方向至少留3条，开仓按 max_themes 截断

    # ---------- 闸门 3 & 4：因子筛选 + 涨跌确认 ----------
    # 按一路向北四步链路：方向判断 → 因子筛选，标的必须优先落在已选方向内
    active = direction[:max_themes]
    active_themes = {d["theme"] for d in active}
    active_sectors = {sn for d in active for sn in (d.get("related_sectors") or [])}
    st = struct.get("stocks") or {}
    pool = []
    for c in (cand.get("candidates") or []):
        code, name = c.get("code"), c.get("name") or ""
        s = st.get(code) or {}
        fund = s.get("limit_up_amount") or 0
        bh = s.get("board_height") or 0
        reb = s.get("rebound_strict") or s.get("rebound_flag") or False
        main = bool(c.get("is_mainline"))
        ths, secs = c.get("themes") or [], c.get("from_sectors") or []
        in_dir = bool((set(ths) & active_themes) or (set(secs) & active_sectors))
        score = (5 if in_dir else 0) + (3 if main else 0) + (2 if fund >= 1e8 else 0) \
                + (1 if bh >= 1 else 0) + (1 if reb else 0)
        pool.append({
            "code": code, "name": name, "pct": c.get("pct"),
            "sectors": secs, "themes": ths,
            "is_mainline": main, "in_direction": in_dir,
            "limit_up_amount": fund or None,
            "board_height": bh or None, "rebound": bool(reb),
            "score": score,
        })
    pool.sort(key=lambda x: (-x["score"], -(x.get("pct") or 0)))
    targets = pool[:max_targets] if risk_on else []
    for t in targets:
        t["confirm"] = "涨停/强势确认" if (t.get("pct") or 0) >= 5 else "待确认"

    # ---------- 8 项原料状态 ----------
    inputs = []
    for name, path, usage in INPUT_MAP:
        if path is None:
            inputs.append({"project": name, "source": None, "status": "MISSING", "usage": usage})
            continue
        files = [x.strip() for x in path.split("+")]
        ds_ = [dates.get(os.path.basename(f).replace(".json", "")) for f in files]
        d0 = next((x for x in ds_ if x), "")
        fresh = (norm_date(d0) == date)
        inputs.append({
            "project": name,
            "source": files,
            "date": d0,
            "status": "FRESH" if fresh else ("STALE" if d0 else "MISSING"),
            "usage": usage,
        })

    out = {
        "schema": 1,
        "date": ds,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "framework": "UPPUP 简单机器思维交易台（我方复刻，只读现有数据，不写 watchlist）",
        "verdict": verdict,
        "action": action,
        "trend_allowed": bool(trend_ok and risk_on),
        "gates": gates,
        "regime": reg,
        "limits": {"max_themes": max_themes, "max_targets": max_targets},
        "blocked_reasons": blocked,
        "direction": direction,
        "targets": targets,
        "inputs": inputs,
        "gaps": gaps,
        "disclaimer": "本模块仅对公开行情数据做规则化汇总，不预测涨跌、不给买卖建议、不识别资金身份；「神秘力量」为成交额相对20日中位数的测算，非实际净买入。",
    }
    path = os.path.join(HERE, "data", "desk.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    if args.do_print:
        print("[desk] %s  %s · %s" % (out["date"], verdict, action))
        for k, v in gates.items():
            print("  %-8s %s  %s" % (v["label"], "✓" if v["ok"] else "✗",
                                    json.dumps({a: b for a, b in v.items()
                                                if a not in ("ok", "label", "threshold")},
                                               ensure_ascii=False)))
        print("  量能 %s（%s亿）｜上限 %d题材/%d标的" % (
            reg["label"], amt if amt is not None else "?", max_themes, max_targets))
        print("  观察方向:", [(d["theme"], d["score"]) for d in direction[:5]])
        print("  可以做:", [(t["code"], t["name"], t["score"]) for t in targets] or "无")
        print("  原料:", len([i for i in inputs if i["status"] == "FRESH"]), "FRESH /",
              len([i for i in inputs if i["status"] == "STALE"]), "STALE /",
              len([i for i in inputs if i["status"] == "MISSING"]), "MISSING")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
