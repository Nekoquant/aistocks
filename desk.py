#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""UPPUP 简单机器思维交易台 · 我方复刻（2026-12-23）。

照一路向北upupup 12-22 公开的框架搭决策层：
  8 项原料 → 简单机器决策引擎（市场开关 → 方向判断 → 因子筛选 → 涨跌确认）
           → 只输出「可以做（0~N 个标的）」或「不能做（退出持仓·禁止买入）」

**盘中模式（--intraday）才是决策主用**：他 12-22 的信号是 15:27 尾盘时点给出，
11:25 已因二六三被按跌停提前判「今天没有做短必要」。盘后给 RISK OFF 无意义。
盘中数据来自 intraday.py→q.json（宽度/量能/涨停/指数）与 etf_watch.py→etf.json
（5 分钟窗口成交额超额测算，14:21 可算，不依赖份额法——份额法约 23:00 才发布）。

口径澄清（12-23 用户追问后更正）：
  他的「神秘力量」是市场情绪 T/R 代理（market_action_proxy 等），不是我方的
  「宽基 ETF+指数 5 分钟窗口成交额相对 20 日同窗中位数超额」。两者口径不同，
  数值不可直接比对；结论可以相互印证。

核心设计原则：
  1. 方向判断（情报层）与能不能下手（决策层）彻底分开。
  2. 三闸门全 TRUE 且量能允许才 RISK ON；任一 FALSE 即禁止新买。
  3. 量能是硬约束，盘中按交易进度折算全天成交额再套阈值；未知按最严处理。
  4. 只读现有数据文件，不写 watchlist.json，不发推送，不预测点位/概率。

盘后闸门（--close，仅归档/次日准备用）：
  T>=35 且 R>=-30 / breadth>=40 且 up>down / zb_rate<=35 且 force.net_yi>=-10
盘中闸门（--intraday）：
  市场方向 : 指数均值>=-0.3% 且 涨跌中位数>=-0.5%
  宽度     : 全A上涨占比>=40% 且 涨跌中位数>=-1.0%
  压力     : ETF 协同偏卖超额净额>=-10亿 且 涨停数>=15
宽度阈值按我方全A口径自标定（盘中9+收盘10个样本，40%在过渡带下沿，与盘后
GATE_BREADTH_MIN 统一）；不套用对方 45.3%——他那个读数经12-22逆向更接近
大市值核心池（流通市值前450~500）口径，直接套全A会系统性过严。

量能档位：1.3/1.5/1.8-2/2万亿 → 最多 1/1/2/3 个题材、2/2/4/4 只标的。

逐 5 分钟滚动演算（--rolling，2026-12-23 L3）：
  读 timeline.py 的分钟级面板快照 + timeline_baseline.json 同口径分位，
  每 5 分钟输出 RISK ON/OFF 与三闸门分项；增强闸门（竞价压力、涨跌停比例 p90）
  仅在同口径样本 >=20 个交易日时纳入，否则显式标 skipped_insufficient、不参与判定。
  --replay DATE 输出当日 5 分钟时轴的状态切换点。

用法:
  python desk.py --intraday --print   # 盘中决策主用（10:10/14:10）
  python desk.py --rolling --print    # 逐 5 分钟滚动演算（timeline 每 5 分钟调用）
  python desk.py --replay 2026-12-22  # 当日开关切换回放
  python desk.py --print              # 盘后归档
输出: data/desk.json（rolling 模式另写 data/desk_timeline.jsonl）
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
GATE_INTRADAY_UP_RATIO_MIN = 40.0  # 盘中全A上涨占比下限（与盘后 GATE_BREADTH_MIN 统一）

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


def trading_minutes(hhmm):
    """当日已交易分钟数（9:30-11:30 / 13:00-15:00，共 240 分钟）。"""
    try:
        h, m = [int(x) for x in hhmm.split(":")[:2]]
    except Exception:
        return None
    t = h * 60 + m
    if t < 570 or t > 900:
        return None
    if t <= 690:
        return t - 570
    if t < 780:
        return 120
    return 120 + min(t - 780, 120)


def run_intraday(do_print=False):
    """盘中决策模式：只用 intraday.py→q.json 与 etf_watch.py→etf.json 的实时时点数据。"""
    q = load("q.json")
    etf = load("etf.json")
    b = q.get("breadth") or {}
    idxs = q.get("indices") or []
    zt = q.get("zt") or {}
    summary = etf.get("summary") or {}
    at = q.get("scanned_at") or etf.get("as_of") or ""
    hhmm = (at.split()[-1] if " " in at else at)[:5]
    mins = trading_minutes(hhmm)
    amt = b.get("amt_yi")
    amt_proj = round(amt * 240.0 / mins, 0) if (amt and mins and mins >= 15) else None
    if amt_proj and not (5000 <= amt_proj <= 50000):
        amt_proj = None

    up, down = b.get("up"), b.get("down")
    med = b.get("median_pct")
    up_ratio = round(up / (up + down) * 100, 1) if (up is not None and down and (up + down) > 0) else None
    idx_pcts = [x.get("pct") for x in idxs if isinstance(x.get("pct"), (int, float))]
    idx_avg = round(sum(idx_pcts) / len(idx_pcts), 2) if idx_pcts else None
    net_yi = summary.get("net_yi")
    zt_cnt = zt.get("count") or b.get("zt")

    g_dir = (idx_avg is not None and med is not None and idx_avg >= -0.3 and med >= -0.5)
    g_bread = (up_ratio is not None and med is not None
               and up_ratio >= GATE_INTRADAY_UP_RATIO_MIN and med >= -1.0)
    g_press = (net_yi is not None and zt_cnt is not None and net_yi >= -10.0 and zt_cnt >= 15)
    gates = {
        "market_direction": {
            "ok": bool(g_dir), "label": "市场方向",
            "indices_avg_pct": idx_avg, "median_pct": med,
            "threshold": "指数均值>=-0.3% 且 涨跌中位数>=-0.5%",
        },
        "breadth_participation": {
            "ok": bool(g_bread), "label": "参与度/宽度",
            "up_ratio_pct": up_ratio, "up": up, "down": down, "median_pct": med,
            "caliber": "全A沪深涨跌家数（剔除平盘）",
            "threshold": "全A上涨占比>=40% 且 涨跌中位数>=-1.0%",
        },
        "pressure": {
            "ok": bool(g_press), "label": "压力（True=压力可控）",
            "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "ETF协同偏卖超额净额>=-10亿 且 涨停数>=15",
        },
    }

    cap_amt = amt_proj if amt_proj is not None else amt
    if cap_amt is None:
        reg = {"code": "unknown", "label": "量能未知", "desc": "盘中成交额缺失，按最严档禁止新买"}
    elif cap_amt < 13000:
        reg = {"code": "tight", "label": "<1.3万亿(折算)", "desc": "拒绝趋势，仅1个题材+1-2只抱团"}
    elif cap_amt < 15000:
        reg = {"code": "low", "label": "1.3-1.5万亿(折算)", "desc": "勉强支持1个强题材，忌分散"}
    elif cap_amt < 18000:
        reg = {"code": "mid", "label": "1.5-1.8万亿(折算)", "desc": "题材有溢价，龙头可持"}
    elif cap_amt < 20000:
        reg = {"code": "easy", "label": "1.8-2万亿(折算)", "desc": "easy模式，主线+分支可共振"}
    else:
        reg = {"code": "trend", "label": ">2万亿(折算)", "desc": "增量入场，才适合做趋势波段"}
    reg.update({"amount_yi": amt, "projected_yi": amt_proj, "elapsed_min": mins,
                "source": "q.json.breadth.amt_yi（按交易进度折算全天）"})
    max_themes, max_targets, trend_ok = REGIME_CAP.get(reg["code"], (1, 0, False))
    risk_on = all(v["ok"] for v in gates.values()) and max_targets > 0
    verdict = "RISK_ON" if risk_on else "RISK_OFF"
    action = ("可以做（最多 %d 个题材 / %d 只标的）" % (max_themes, max_targets)
              if risk_on else "不能做：禁止新买 / 优先处理退出 / 空仓等待")
    blocked = [v["label"] + "未通过" for v in gates.values() if not v["ok"]]
    if max_targets == 0:
        blocked.append("量能档位为「%s」，禁止新买" % reg["label"])

    gaps = []
    if not at:
        gaps.append("盘中时点缺失：q.json.scanned_at / etf.json.as_of 均为空")
    if etf.get("skip") or not etf.get("data_ok"):
        gaps.append("etf.json 不可用，压力闸门缺 ETF 协同口径")
    if amt_proj is None:
        gaps.append("成交额折算失败，量能按最严档处理")
    gaps.append("份额法净申赎盘中不可得（约23:00发布），本模式只用成交额超额口径，不依赖份额法")
    gaps.append("方向层（题材榜/板块/新闻）为日级快照，盘中沿用前一日，仅作观察不做买点")

    out = {
        "schema": 1, "mode": "intraday", "as_of": at,
        "date": q.get("day") or etf.get("day") or "",
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "framework": "UPPUP 简单机器思维交易台 · 盘中决策模式（只读 q.json/etf.json，不写 watchlist）",
        "verdict": verdict, "action": action,
        "trend_allowed": bool(trend_ok and risk_on),
        "gates": gates, "regime": reg,
        "limits": {"max_themes": max_themes, "max_targets": max_targets},
        "blocked_reasons": blocked,
        "direction": [], "targets": [],
        "inputs": [
            {"project": "盘中量能/宽度/指数", "source": "q.json", "date": q.get("day"), "status": "FRESH" if q else "MISSING"},
            {"project": "ETF协同放量超额（非份额法）", "source": "etf.json", "date": etf.get("day"), "status": "FRESH" if etf.get("data_ok") else "MISSING"},
            {"project": "题材/板块/新闻（日级参考）", "source": "candidates.json / sector.json / news.json", "status": "STALE_BY_DESIGN"},
        ],
        "gaps": gaps,
        "disclaimer": "本模块仅对公开行情数据做规则化汇总，不预测涨跌、不给买卖建议、不识别资金身份；「神秘力量」为成交额相对20日中位数的测算，非实际净买入，且与一路向北的同名项目口径不同。",
    }
    path = os.path.join(HERE, "data", "desk.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    if do_print:
        print("[desk:盘中 %s] %s · %s" % (at or "?", verdict, action))
        for v in gates.values():
            print("  %-8s %s  %s" % (v["label"], "✓" if v["ok"] else "✗",
                                    json.dumps({a: x for a, x in v.items()
                                                if a not in ("ok", "label", "threshold")},
                                               ensure_ascii=False)))
        print("  量能 当日%s亿 / 折算%s亿（%d分钟）｜上限 %d题材/%d标的" % (
            amt, amt_proj, mins or 0, max_themes, max_targets))
    return 0


def rolling_gates(rec, baseline):
    """由 timeline 快照算三闸门 + 两个样本充足才启用的增强闸门。"""
    b = rec.get("breadth") or {}
    lim = rec.get("limit") or {}
    etf = rec.get("etf") or {}
    mp = rec.get("market_proxy") or {}
    idx_avg = rec.get("idx_avg_pct")
    med = b.get("median_pct")
    up_ratio = b.get("up_ratio_pct")
    zt_cnt = lim.get("zt")
    zb_rate = lim.get("zb_rate_pct")
    net_yi = etf.get("net_yi") if etf.get("status") == "ok" else None

    g_dir = (idx_avg is not None and med is not None and idx_avg >= -0.3 and med >= -0.5)
    g_bread = (up_ratio is not None and med is not None
               and up_ratio >= GATE_INTRADAY_UP_RATIO_MIN and med >= -1.0)
    g_press = (net_yi is not None and zt_cnt is not None and net_yi >= -10.0 and zt_cnt >= 15)
    gates = {
        "market_direction": {
            "ok": bool(g_dir), "label": "市场方向",
            "indices_avg_pct": idx_avg, "median_pct": med,
            "threshold": "指数均值>=-0.3% 且 涨跌中位数>=-0.5%",
        },
        "breadth_participation": {
            "ok": bool(g_bread), "label": "参与度/宽度",
            "up_ratio_pct": up_ratio, "up": b.get("up"), "down": b.get("down"),
            "median_pct": med, "caliber": "全A沪深涨跌家数（剔除平盘）",
            "threshold": "全A上涨占比>=40% 且 涨跌中位数>=-1.0%",
        },
        "pressure": {
            "ok": bool(g_press), "label": "压力（True=压力可控）",
            "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "ETF 5分钟窗口超额净额>=-10亿 且 涨停数>=15",
        },
    }
    slots = (baseline or {}).get("slots") or {}
    base = slots.get(rec.get("slot") or "", {}).get("zb_rate_pct")
    if base and base.get("n_days", 0) >= 20 and zb_rate is not None and base.get("p90") is not None:
        gates["limit_pressure_p90"] = {
            "ok": bool(zb_rate <= base["p90"]), "label": "涨跌停压力(60日p90)",
            "zb_rate_pct": zb_rate, "p90": base["p90"], "n_days": base["n_days"],
            "threshold": "炸板率<=同口径60日p90",
        }
    else:
        gates["limit_pressure_p90"] = {
            "ok": None, "status": "skipped_insufficient", "label": "涨跌停压力(60日p90)",
            "zb_rate_pct": zb_rate, "reason": "同口径样本不足20日，跳过该闸门",
        }
    if rec.get("session") == "auction":
        n_auc = (baseline or {}).get("auction_history_n") or 0
        if n_auc >= 20 and up_ratio is not None:
            gates["auction_pressure"] = {
                "ok": bool(up_ratio >= 40.0), "label": "竞价压力",
                "up_ratio_pct": up_ratio, "auction_history_n": n_auc,
                "threshold": "竞价上涨占比>=40%（同口径历史已足）",
            }
        else:
            gates["auction_pressure"] = {
                "ok": None, "status": "skipped_insufficient", "label": "竞价压力",
                "up_ratio_pct": up_ratio, "auction_history_n": n_auc,
                "reason": "竞价同口径样本 %d/20，跳过该闸门" % n_auc,
            }
    return gates, mp


def run_rolling(do_print=False):
    """逐 5 分钟滚动演算：读 timeline.jsonl 最新快照 + timeline_baseline.json。"""
    import timeline as tl
    recs = tl.read_records()
    rec = recs[-1] if recs else {}
    try:
        baseline = json.load(open(os.path.join(HERE, "data", "timeline_baseline.json"), encoding="utf-8"))
    except (OSError, ValueError):
        baseline = {"status": "insufficient", "slots": {}, "auction_history_n": 0}
    gates, mp = rolling_gates(rec, baseline)
    active = [v for v in gates.values() if v.get("ok") is not None]
    skipped = [v["label"] for v in gates.values() if v.get("ok") is None]
    mins = trading_minutes(rec.get("hm", ""))
    amt = (rec.get("breadth") or {}).get("amt_yi")
    amt_proj = round(amt * 240.0 / mins, 0) if (amt and mins and mins >= 15) else None
    if amt_proj and not (5000 <= amt_proj <= 50000):
        amt_proj = None
    cap_amt = amt_proj if amt_proj is not None else (amt if rec.get("hm") == "15:00" else None)
    if cap_amt is None:
        reg = {"code": "unknown", "label": "量能未知", "desc": "盘中成交额缺失，按最严档禁止新买",
               "amount_yi": amt, "projected_yi": amt_proj, "elapsed_min": mins}
    else:
        for lo, hi, code, label, desc in (
            (0, 13000, "tight", "<1.3万亿(折算)", "拒绝趋势，仅1个题材+1-2只抱团"),
            (13000, 15000, "low", "1.3-1.5万亿(折算)", "勉强支持1个强题材，忌分散"),
            (15000, 18000, "mid", "1.5-1.8万亿(折算)", "题材有溢价，龙头可持"),
            (18000, 20000, "easy", "1.8-2万亿(折算)", "easy模式，主线+分支可共振"),
            (20000, 1e12, "trend", ">2万亿(折算)", "增量入场，才适合做趋势波段"),
        ):
            if lo <= cap_amt < hi:
                reg = {"code": code, "label": label, "desc": desc,
                       "amount_yi": amt, "projected_yi": amt_proj, "elapsed_min": mins}
                break
    max_themes, max_targets, trend_ok = REGIME_CAP.get(reg["code"], (1, 0, False))
    risk_on = bool(active) and all(v["ok"] for v in active) and max_targets > 0
    verdict = "RISK_ON" if risk_on else "RISK_OFF"
    action = ("可以做（最多 %d 个题材 / %d 只标的）" % (max_themes, max_targets)
              if risk_on else "不能做：禁止新买 / 优先处理退出 / 空仓等待")
    gaps = []
    if skipped:
        gaps.append("同口径样本不足，已跳过闸门：%s（不参与判定，不臆造阈值）" % "、".join(skipped))
    if mp.get("status") != "ok":
        gaps.append("market_proxy fixed_top300_prev_amount_weighted 冷启动：%s" % mp.get("reason"))
    if (rec.get("etf") or {}).get("status") != "ok":
        gaps.append("ETF 5分钟窗口超额不可用，压力闸门按缺数据否决")
    out = {
        "schema": 2, "mode": "rolling", "date": rec.get("day", ""),
        "as_of": rec.get("ts", ""), "slot": rec.get("slot", ""),
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "framework": "UPPUP 简单机器思维交易台 · 逐5分钟滚动演算（L3）",
        "verdict": verdict, "action": action,
        "trend_allowed": bool(trend_ok and risk_on),
        "gates": gates, "skipped_gates": skipped,
        "regime": reg, "limits": {"max_themes": max_themes, "max_targets": max_targets},
        "market_proxy": mp,
        "baseline_status": baseline.get("status", "insufficient"),
        "blocked_reasons": [v["label"] + "未通过" for v in active if not v["ok"]],
        "direction": [], "targets": [],
        "gaps": gaps,
        "disclaimer": "本模块仅对公开行情数据做规则化汇总，不预测涨跌、不给买卖建议、不识别资金身份。",
    }
    with open(os.path.join(HERE, "data", "desk.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    # 追加 5 分钟闸门序列，供看板时轴回放
    if rec.get("day") and rec.get("hm"):
        row = {"ts": rec["ts"], "day": rec["day"], "hm": rec["hm"],
               "slot": rec.get("slot"), "verdict": verdict,
               "gates": {k: (v.get("ok") if v.get("ok") is not None else "SKIP")
                         for k, v in gates.items()},
               "up_ratio_pct": (rec.get("breadth") or {}).get("up_ratio_pct"),
               "etf_net_yi": (rec.get("etf") or {}).get("net_yi"),
               "proxy300": mp.get("fixed_top300_prev_amount_weighted"),
               "signals": (rec.get("signals") or {}).get("count", 0)}
        p = os.path.join(HERE, "data", "desk_timeline.jsonl")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    if do_print:
        print("[desk:滚动 %s %s] %s · %s" % (rec.get("day", "?"), rec.get("hm", "?"), verdict, action))
        for v in gates.values():
            tag = "SKIP" if v.get("ok") is None else ("✓" if v["ok"] else "✗")
            print("  %-16s %s" % (v["label"], tag))
    return 0


def replay_rolling(day):
    p = os.path.join(HERE, "data", "desk_timeline.jsonl")
    if not os.path.exists(p):
        print("无 desk_timeline.jsonl（等待盘中5分钟演算产出）")
        return 0
    rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
    rows = [r for r in rows if r.get("day") == day]
    if not rows:
        print("%s 无滚动演算记录" % day)
        return 0
    # 按 5 分钟槽去重取最后一条
    by_slot = {}
    for r in rows:
        by_slot[r.get("slot") or r["hm"]] = r
    seq = [by_slot[k] for k in sorted(by_slot)]
    print("逐5分钟开关回放 %s · %d 个时点" % (day, len(seq)))
    prev = None
    for r in seq:
        mark = "" if r["verdict"] == prev else "  <== 切换"
        print("  %-5s %-8s 上涨=%-5s ETF=%-6s %s%s" % (
            r["hm"], r["verdict"], r.get("up_ratio_pct"), r.get("etf_net_yi"),
            "闸门:" + ",".join("%s=%s" % (k, v) for k, v in r["gates"].items()), mark))
        prev = r["verdict"]
    switches = [(seq[i - 1]["hm"], seq[i]["hm"], seq[i]["verdict"])
                for i in range(1, len(seq)) if seq[i]["verdict"] != seq[i - 1]["verdict"]]
    print("切换点:", switches or "无")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--intraday", action="store_true", help="盘中决策模式（读 q.json + etf.json）")
    ap.add_argument("--rolling", action="store_true", help="逐5分钟滚动演算（读 timeline.jsonl）")
    ap.add_argument("--replay", metavar="DATE", help="当日开关切换回放 YYYY-MM-DD")
    ap.add_argument("--date", help="目标交易日 YYYYMMDD，默认 mood.json 最新日")
    ap.add_argument("--print", dest="do_print", action="store_true")
    args = ap.parse_args()
    if args.replay:
        return replay_rolling(args.replay)
    if args.rolling:
        return run_rolling(args.do_print)
    if args.intraday:
        return run_intraday(args.do_print)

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
