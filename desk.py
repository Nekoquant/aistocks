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
输出: data/desk.json（含「8+1 交易台」board8 面板）+ data/desk-data.json（看板专用）
      rolling 模式另写 data/desk_timeline.jsonl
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
    "opening": (0, 0, False),   # 9:25-9:45 成交集中，不做全天折算，不放行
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


def _n(v, digits=1, suffix=""):
    if v is None or isinstance(v, bool):
        return "缺"
    try:
        return ("%.*f" % (digits, float(v))) + suffix
    except (TypeError, ValueError):
        return str(v)


def attach_board8(out, live=False, rec=None, q=None, etf=None):
    """给 desk.json 挂上「8+1 交易台」面板数据，并另写看板专用 desk-data.json。

    8 = 一路向北公开的 8 个现成项目；+1 = 第 9 个简单机器决策引擎
    （市场开关 → 方向判断 → 因子筛选 → 涨跌确认 → 可以做/不能做）。
    盘中模式：宽度/指数/涨停/ETF 用实时时点，日级项目沿用前一日并标 STALE_BY_DESIGN，
    与他的「日级项目 + 盘中时点演算」同构；绝不把日级方向当成盘中买点。
    """
    mood = load("data/mood.json")
    sent = load("data/sentiment.json")
    sector = load("data/sector.json")
    theme_state = load("data/theme_state.json")
    news = load("data/news.json")
    hot = load("data/hot.json")
    regime = load("data/regime.json")
    cand = load("data/candidates.json")
    struct = load("data/stock_struct.json")

    mdays = mood.get("days") or {}
    ds = norm_date(out.get("date")) or (sorted(mdays.keys())[-1] if mdays else "")
    day = mdays.get(ds, {})
    day_str = "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:8]) if len(ds) == 8 else ds

    gates = out.get("gates") or {}
    reg = out.get("regime") or {}
    limits = out.get("limits") or {}
    risk_on = out.get("verdict") == "RISK_ON"
    stale = "STALE_BY_DESIGN" if live else "OK"

    b_live = (rec or {}).get("breadth") or (q or {}).get("breadth") or {}
    lim_live = (rec or {}).get("limit") or {}
    etf_live = (rec or {}).get("etf") or (etf or {}).get("summary") or {}
    mp = (rec or {}).get("market_proxy") or out.get("market_proxy") or {}

    # T/R：盘中优先用实时值（sentiment.json 的 live 字段，当日有效），否则回退昨日收盘值
    lv = sent.get("live") or {}
    tr_live = (norm_date(lv.get("date")) == norm_date(ds)
               and (lv.get("temp") or {}).get("T") is not None)
    if tr_live:
        temp = lv["temp"]["T"]
        word = lv["temp"].get("word") or ""
        rep = (lv.get("repair") or {}).get("R")
        tr_asof = lv.get("as_of") or ""
    else:
        temp = (sent.get("temp") or {}).get("T")
        word = (sent.get("temp") or {}).get("word") or ""
        rep = (sent.get("repair") or {}).get("R")
        tr_asof = ""
    net_yi = etf_live.get("net_yi") if (etf_live.get("status") in (None, "ok")) else None
    if net_yi is None:
        net_yi = (sent.get("force") or {}).get("net_yi")
    up, down = day.get("up"), day.get("down")
    up_ratio = b_live.get("up_ratio_pct")
    if up_ratio is None and up is not None and down:
        up_ratio = round(up / (up + down) * 100, 1)
    zbr = lim_live.get("zb_rate_pct") if lim_live.get("zb_rate_pct") is not None else day.get("zb_rate")
    zt_cnt = lim_live.get("zt") if lim_live.get("zt") is not None else (lim_live.get("count") or day.get("zt_count"))

    secs = sector.get("sectors") or []
    sec_top = "、".join("%s%s%%" % (s.get("name"), _n(s.get("pct"), 2))
                       for s in secs[:3]) or "缺"
    tdays = theme_state.get("days") or {}
    tlast = tdays.get(sorted(tdays.keys())[-1], {}) if tdays else {}
    th_top = "、".join(list(tlast.keys())[:3]) or "缺"
    mainlines = cand.get("theme_mainlines") or []
    th_dir = "、".join(t.get("theme", "") for t in mainlines[:3]) or "缺"

    news_themes = news.get("themes") or []
    news_top = "、".join("%s%d" % (t.get("name"), t.get("count") or 0) for t in news_themes[:3]) or "缺"
    st = struct.get("stats") or {}
    hot_rows = hot.get("rows") or []
    hot_stat = hot.get("stat") or {}
    hot_hit = (hot_stat.get("关注") or 0) + (hot_stat.get("热榜活跃") or 0)
    up_cnt = b_live.get("up") if b_live.get("up") is not None else up
    dn_cnt = b_live.get("down") if b_live.get("down") is not None else down
    amt = reg.get("amount_yi") if reg.get("amount_yi") is not None else (
        b_live.get("amt_yi") or (q or {}).get("breadth", {}).get("amt_yi"))

    modules = [
        {
            "idx": 1, "name": "神秘力量 T/R",
            "ours": "sentiment.json + etf.json",
            "metric": "T=%s%s / R=%s%s · ETF超额%s亿" % (
                _n(temp, 1), ("(" + word + ")") if word else "", _n(rep, 0),
                ("（实时 " + tr_asof + "）") if (tr_live and tr_asof) else "", _n(net_yi, 2)),
            "status": "OK" if (temp is not None or net_yi is not None) else "MISSING",
            "caliber": "我方 force=宽基ETF+指数5分钟窗成交额相对20日同窗中位数超额，与他的市场情绪T/R代理口径不同，数值不可直接比，仅结论可互证",
        },
        {
            "idx": 2, "name": "热轮机动·板块强度历史",
            "ours": "sector.json + theme_state.json",
            "metric": "板块 %s ｜ 题材榜 %s" % (sec_top, th_top),
            "status": stale if (secs and th_top != "缺") else "MISSING",
            "caliber": "板块为合成口径，题材榜为288题材日级快照" + ("（盘中沿用前一日，仅观察）" if live else ""),
        },
        {
            "idx": 3, "name": "点三三·负的量化因子",
            "ours": "sentiment.json + mood.json + q.json",
            "metric": "炸板率%s%% · 上涨占比%s%% · 量能档:%s" % (_n(zbr, 1), _n(up_ratio, 1), reg.get("label") or "未知"),
            "status": "OK" if (zbr is not None or up_ratio is not None) else "MISSING",
            "caliber": "我方负因子=炸板率/宽度/量能档硬否决，非他的点三三原始因子",
        },
        {
            "idx": 4, "name": "连板梯队·领涨结构",
            "ours": "mood.json + stock_struct.json",
            "metric": "最高%s板 · 涨停%s · 封单%s亿 · 反包%s只" % (
                _n(st.get("max_board") or day.get("max_lbc"), 0),
                _n(zt_cnt, 0), _n((st.get("top_fund") or 0) / 1e8, 2),
                _n(st.get("rebound_strict"), 0)),
            "status": stale if st else "MISSING",
        },
        {
            "idx": 5, "name": "事件驱动·一字定方向",
            "ours": "news.json + theme_scan.py",
            "metric": "新闻题材 %s ｜ 主线 %s" % (news_top, th_dir),
            "status": "WEAK" if news_themes else "MISSING",
            "caliber": "仅做到新闻→题材词匹配；缺事件强度量化与一字定方向判定",
        },
        {
            "idx": 6, "name": "科技情报·全球新闻/X/研报",
            "ours": "美股简报08:45 + overseas_watch.py",
            "metric": "美股简报/海外异动已接；X讨论与付费研报未接入",
            "status": "MISSING",
            "caliber": "缺华尔街研报→A股映射产业链条库，不进决策闸门",
        },
        {
            "idx": 7, "name": "平台热度·讨论热度",
            "ours": "hot.json + 雪球评论简报 + 淘股吧题材榜",
            "metric": "热门%s只 · 关注/热榜活跃%s只 · KOL已抓" % (len(hot_rows), hot_hit),
            "status": "WEAK" if hot_rows else "MISSING",
            "caliber": "数据源比他全，但未合成单只票热度分",
        },
        {
            "idx": 8, "name": "行情数据·价量流动性",
            "ours": "q.json + etf.json + mood.json",
            "metric": "涨%s / 跌%s · 成交%s · %s" % (
                _n(up_cnt, 0), _n(dn_cnt, 0),
                (str(int(amt)) + "亿") if amt is not None else "缺",
                reg.get("label") or "量能未知"),
            "status": "OK" if (up_cnt is not None or amt is not None) else "MISSING",
        },
    ]

    # 第 9 项：简单机器决策引擎四步链路
    gates_txt = "、".join(v.get("label", k) + ("✓" if v.get("ok") else "✗")
                         for k, v in gates.items() if v.get("ok") is not None)
    if out.get("blocked_reasons"):
        gates_txt += "（" + "；".join(out["blocked_reasons"][:3]) + "）"
    step1 = {"name": "市场开关", "ok": risk_on,
             "text": ("三闸门全通过 → RISK_ON" if risk_on else "RISK_OFF：" + gates_txt)}
    if out.get("direction"):
        dir_txt = "、".join(d.get("theme", "") for d in out["direction"][:3])
        dir_ok = True
    elif live:
        dir_txt = "日级观察：" + th_dir + "（盘中沿用，仅情报层不构成买点）"
        dir_ok = None
    else:
        dir_txt = th_dir
        dir_ok = bool(mainlines)
    step2 = {"name": "方向判断", "ok": dir_ok, "text": dir_txt}
    step3 = {"name": "因子筛选", "ok": risk_on,
             "text": "量能档 %s → 上限 %d题材 / %d标的%s" % (
                 reg.get("label") or "未知", limits.get("max_themes", 0),
                 limits.get("max_targets", 0),
                 "；RISK_OFF 一律 0 标的" if not risk_on else "")}
    targets = out.get("targets") or []
    if risk_on and targets:
        conf_txt = "、".join("%s %s" % (t.get("name"), t.get("confirm", "待确认"))
                            for t in targets[:limits.get("max_targets", 3)])
        step4_ok = True
    elif risk_on:
        conf_txt = "开关已开，待盘中涨跌确认"
        step4_ok = None
    else:
        conf_txt = "禁止新买，不进入涨跌确认"
        step4_ok = False
    step4 = {"name": "涨跌确认", "ok": step4_ok, "text": conf_txt}

    out["board8"] = {
        "framework": "一路向北「8 个项目 + 第 9 个简单机器思维交易台」",
        "modules": modules,
        "engine": {
            "steps": [step1, step2, step3, step4],
            "verdict": out.get("verdict"),
            "action": out.get("action"),
            "target_count": len(targets) if risk_on else 0,
            "market_proxy": mp,
        },
    }
    # 看板专用精简数据：同源/远端双通道加载，数据刷新不必重发 App
    slim = {
        "schema": 1,
        "date": out.get("date", ""),
        "as_of": out.get("as_of", ""),
        "mode": out.get("mode", ""),
        "generated_at": out.get("generated_at", ""),
        "verdict": out.get("verdict"),
        "action": out.get("action"),
        "gates": gates,
        "regime": reg,
        "limits": limits,
        "blocked_reasons": out.get("blocked_reasons", []),
        "direction": out.get("direction", []),
        "targets": out.get("targets", []),
        "gaps": out.get("gaps", []),
        "board8": out["board8"],
        "disclaimer": out.get("disclaimer", ""),
    }
    with open(os.path.join(HERE, "data", "desk-data.json"), "w", encoding="utf-8") as f:
        json.dump(slim, f, ensure_ascii=False, separators=(",", ":"))
    return out


def push_desk_data(quiet=True):
    """盘中把 desk-data.json 增量推到 GitCode 看板数据通道（不重发 App）。

    与 push_dashboard_data.py 同源同路径；只推这一份 4KB 文件，5 分钟一次，
    失败静默不影响 alert.py 主判定，前端会自动退回同源静态快照。
    """
    import base64
    import urllib.request
    tok_cands = [
        os.path.join(HERE, "gitee_token.txt"),
        os.path.expanduser(os.path.join("~", ".aistocks", "gitcode_token")),
    ]
    tok = ""
    for p in tok_cands:
        if os.path.exists(p):
            tok = open(p, encoding="utf-8").read().strip()
            break
    if not tok:
        return False
    api = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/desk-data.json"
    local = os.path.join(HERE, "data", "desk-data.json")
    if not os.path.exists(local):
        return False
    raw = open(local, "rb").read()
    try:
        req = urllib.request.Request(api + "?access_token=" + tok,
                                     headers={"User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            meta = json.loads(r.read().decode("utf-8"))
        sha = meta.get("sha") if isinstance(meta, dict) else None
    except Exception:
        sha = None
    payload = {"content": base64.b64encode(raw).decode("ascii"),
               "message": "desk-data 8+1 board", "branch": "master"}
    if sha:
        payload["sha"] = sha
    else:
        payload["message"] = "create dashboards/desk-data.json"
    method = "PUT" if sha else "POST"
    try:
        req = urllib.request.Request(
            api + "?access_token=" + tok, data=json.dumps(payload).encode(),
            method=method,
            headers={"Content-Type": "application/json", "User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            ok = r.status == 200
        if not quiet:
            print("push_desk_data:", "OK" if ok else "FAIL")
        return ok
    except Exception as e:
        if not quiet:
            print("push_desk_data ERR:", type(e).__name__, str(e)[:120])
        return False


def norm_date(s):
    return str(s or "").replace("-", "")


def day_of(d, key="date"):
    """取 dict 里的最新日期字段，兼容 20261222 / 2026-12-22。"""
    return norm_date(d.get(key)) if isinstance(d, dict) else ""


def trading_minutes(hhmm):
    """当日已计入交易分钟数（9:25 集合竞价起算，共 245 分钟）。"""
    try:
        h, m = [int(x) for x in hhmm.split(":")[:2]]
    except Exception:
        return None
    t = h * 60 + m
    if t < 565 or t > 900:
        return None
    if t <= 570:
        return 5
    if t <= 690:
        return 5 + (t - 570)
    if t < 780:
        return 125
    return 125 + min(t - 780, 120)


# 场外宏观线索 → 板块名关键词（2026-12-30 因子化方向判断用）
MACRO_SECTOR = {
    "央企稳市/中特估": ("超大盘", "含H股", "中字头", "央企", "国资", "船舶", "军工", "银行", "石油", "电力", "建筑", "钢铁", "煤炭", "航运"),
    "产业与科技": ("半导体", "算力", "机器人", "人工智能", "信息安全", "消费电子", "华为", "储能", "锂电"),
    "资本市场政策": ("证券", "券商", "多元金融", "保险"),
    "货币与流动性": ("银行", "地产", "证券", "基建"),
}


def _dir_core_word(name):
    """剥行业/概念泛词后缀，取核心词用于新闻包含匹配。"""
    s = str(name or "").strip()
    for suf in ("概念", "板块", "指数", "行业", "产业链", "主题", "题材", "方向", "领域"):
        if s.endswith(suf) and len(s) - len(suf) >= 2:
            return s[: -len(suf)]
    return s


def board_factor(c, macro_active, news_themes, zt_n=0, use_concept=True, ind=None):
    """统一板块因子打分（盯盘看板与复盘看板共用）。

    c: {kind,name,pct,up,down,rank_delta,vol_ratio,lead,lead_pct}
    返回带 score / breadth / leader_pull / catalyst / pattern / reason 的条目。
    """
    name, pct = c.get("name") or "", c.get("pct") or 0
    up, down = c.get("up") or 0, c.get("down") or 0
    tot = up + down
    breadth = (up / tot) if tot else 0.5
    leader_pull = bool(pct > 1.0 and breadth < 0.5)
    rank_delta = c.get("rank_delta") or 0
    vol_ratio = c.get("vol_ratio") or 0
    cats = [m for m in macro_active if any(k in name for k in MACRO_SECTOR.get(m, ()))]
    core = _dir_core_word(name)
    theme_hit = bool(len(core) >= 2 and any(core in t for t in news_themes))
    score = (pct * 2.0 + breadth * 6.0 + min(max(rank_delta, 0), 100) * 0.04
             + min(max(vol_ratio, 0), 2) * 1.5 + zt_n * 2.5
             + len(cats) * 2.0 + (1.5 if theme_hit else 0.0)
             - (6.0 if leader_pull else 0.0))
    pattern = ("整体红" if breadth >= 0.65 else
               "龙头拉动/分化" if leader_pull else
               "多数红但分化" if pct > 0 else "走弱")
    reason = "%s %+.2f%%（%s，上涨占比 %.0f%%" % (name, pct, c.get("kind", "概念"), breadth * 100)
    if c.get("lead"):
        reason += "，%s %+.2f%%" % (c["lead"], c.get("lead_pct") or 0)
    if zt_n:
        reason += "，涨停%d只" % zt_n
    if cats:
        reason += "，场外催化：" + "/".join(cats)
    elif theme_hit:
        reason += "，新闻题材命中"
    if use_concept and c.get("kind") == "概念" and ind:
        reason += "，行业印证 %+.2f%%" % (ind.get("pct") or 0)
    if leader_pull:
        reason += "，龙头拉动、非板块效应"
    reason += "）"
    return {"theme": name, "kind": c.get("kind", "概念"), "score": round(score, 1),
            "reason": reason, "sector_pct": round(pct, 2), "zt_in_sector": zt_n,
            "breadth": round(breadth, 3), "leader_pull": leader_pull,
            "catalyst": cats or (["新闻题材"] if theme_hit else []),
            "pattern": pattern, "pct": round(pct, 2), "pct5": c.get("pct5") or 0,
            "up": up, "down": down}


def build_intraday_direction_targets(q, max_themes, max_targets):
    """盘中实时方向判断 + 候选池（2026-12-30 因子化改造）。

    统一按因子给板块打分：广度(up_ratio) + 动量(pct) + 排名跃升(rank_delta)
    + 量能(vol_ratio) + 涨停数 + 场外新闻催化；对「涨幅高但上涨占比<50%」的
    龙头拉动型板块扣分并显式标注「非板块效应」，避免把陶瓷行业这类单票拉动
    误报成主线。概念口径优先，行业口径用于交叉印证；盘中当日概念尚未合成时
    才以行业口径兜底，同样过因子过滤。
    """
    sectors = (q.get("sectors_up") or []) if q else []
    zt = (q.get("zt") or {}) if q else {}
    zt_hy = dict(zt.get("top_hy") or [])
    signals = (q.get("signals") or []) if q else []
    sec_doc = load("data/sector.json") or {}
    news_doc = load("data/news.json") or {}
    today = datetime.date.today().isoformat()
    use_concept = (sec_doc.get("date") == today and not sec_doc.get("degraded"))
    concept_list = (sec_doc.get("sectors") or []) if use_concept else []

    on = news_doc.get("overnight") or {}
    macro_active = [m.get("name") for m in (on.get("macro") or []) if (m.get("count") or 0) >= 5]
    news_blob = " ".join(x.get("title", "") + " " + x.get("text", "")
                         for x in (on.get("items") or [])[:60])
    news_blob += " " + " ".join(x.get("title", "") + " " + x.get("text", "")
                                for x in (news_doc.get("items") or [])[:40])
    news_themes = [t.get("name", "") for t in (news_doc.get("themes") or [])[:12]]

    cands = []
    if use_concept:
        for s in concept_list:
            cands.append({
                "kind": "概念", "name": s.get("name") or "", "pct": s.get("pct") or 0,
                "up": s.get("up") or 0, "down": s.get("down") or 0,
                "rank_delta": s.get("rank_delta") or 0, "vol_ratio": s.get("vol_ratio") or 0,
                "lead": (s.get("top3") or [{}])[0].get("name", ""),
                "lead_pct": (s.get("top3") or [{}])[0].get("pct", 0),
            })
    for s in sectors[:8]:
        name = s.get("name") or ""
        up = int(s.get("up") or 0)
        down = int(s.get("n") or 0) - up
        cands.append({
            "kind": "行业", "name": name, "pct": s.get("pct") or 0,
            "up": up, "down": max(0, down), "rank_delta": 0, "vol_ratio": 0,
            "lead": s.get("lead") or "", "lead_pct": s.get("lead_pct") or 0,
        })

    ind_by_name = {s.get("name"): s for s in sectors}
    dirs = [board_factor(c, macro_active, news_themes, zt_hy.get(c["name"], 0),
                         use_concept, ind_by_name.get(c["name"]))
            for c in cands if c.get("name")]
    # 概念优先，同分概念在前；扣分后的龙头拉动型自然靠后
    dirs.sort(key=lambda x: (-x["score"], 0 if x["kind"] == "概念" else 1))
    direction = dirs[:max(3, max_themes)]

    pool = []
    for s in signals:
        sym = s.get("sym") or ""
        code = sym[2:] if sym[:2] in ("sh", "sz", "bj") else sym
        types = s.get("types") or []
        why = []
        if "vwap_hold" in types:
            why.append("放量站稳均价线%d个时点" % (s.get("hold") or 0))
        if "momentum" in types:
            why.append("短时拉升%s%%、量能放大%s倍" % (s.get("ret5"), s.get("vol_ratio")))
        pool.append({
            "code": code, "name": s.get("name"), "pct": s.get("pct"),
            "price": s.get("price"), "reason": "；".join(why) or "盘中异动",
            "score": round((s.get("vol_ratio") or 0) + (s.get("ret5") or 0), 1),
        })
    pool.sort(key=lambda x: -x["score"])
    targets = pool[:max(1, max_targets)]
    return direction, targets


def run_intraday(do_print=False, do_push=True):
    """盘中决策模式：只认「今天」的实时数据，隔夜文件一律不参与决策。

    2026-12-23 修正：q.json 在 15:15 被 review.py 覆写成龙虎榜 schema（无 breadth），
    且凌晨生成的 desk.json 会带着昨日结论进今日看板。现在：
      1) q.json / etf.json 日期非今日 → 对应字段全部清空，不沿用昨日值；
      2) 量能与指数改用 live_amt.py 的腾讯行情固定源（qt.gtimg.cn 实时成交额），
         不再因 q.json 缺 breadth 而恒显示「量能未知」。
    """
    q = load("q.json")
    etf = load("etf.json")
    live = load("data/live_amt.json")
    today = datetime.datetime.now().strftime("%Y%m%d")
    q_fresh = norm_date(q.get("day")) == today
    etf_fresh = norm_date(etf.get("day")) == today
    live_fresh = bool(live.get("is_today"))

    b = (q.get("breadth") or {}) if q_fresh else {}
    lb = (live.get("breadth") or {}) if live_fresh and live.get("breadth") else {}
    idxs = (live.get("indices") or []) if live_fresh else ((q.get("indices") or []) if q_fresh else [])
    zt = (q.get("zt") or {}) if q_fresh else {}
    summary = (etf.get("summary") or {}) if etf_fresh else {}
    at = (live.get("as_of") if live_fresh else None) or (q.get("scanned_at") if q_fresh else None) or (etf.get("as_of") if etf_fresh else "")
    hhmm = (at.split()[-1] if " " in at else at)[:5]
    mins = live.get("elapsed_min") if live_fresh else trading_minutes(hhmm)
    amt = (live.get("amount_yi") if live_fresh and (live.get("amount_yi") or 0) > 0 else None) or b.get("amt_yi")
    amt_proj = (live.get("projected_yi") if live_fresh else None) or (round(amt * 245.0 / mins, 0) if (amt and mins and mins >= 15) else None)
    if amt_proj and not (5000 <= amt_proj <= 50000):
        amt_proj = None

    # 宽度以更新的实时快照为准（q.json 可能是 10:11 的旧快照，live_amt 每 5 分钟刷新）
    bb = lb if lb else b
    up, down = bb.get("up"), bb.get("down")
    med = bb.get("median_pct")
    up_ratio = round(up / (up + down) * 100, 1) if (up is not None and down and (up + down) > 0) else None
    idx_pcts = [x.get("pct") for x in idxs if isinstance(x.get("pct"), (int, float))]
    idx_avg = round(sum(idx_pcts) / len(idx_pcts), 2) if idx_pcts else None
    net_yi = summary.get("net_yi")
    zt_cnt = lb.get("zt") or zt.get("count") or b.get("zt")
    lim_live = (live.get("limit") or {}) if live_fresh else {}
    # 盘前竞价（9:25-9:40，mins<15）：还没开盘，涨停数天然很少，
    # 绝不能用盘中「涨停数>=15 / ETF净额>=-10亿」去判通过与不通过；
    # 反而竞价一字/高开过多是「情绪亢奋→高开低走」的风险信号。
    pre_open = bool(live_fresh and mins is not None and mins < 15)
    auction_zt = lb.get("zt") if lb else lim_live.get("zt")
    overheat = bool(
        (auction_zt is not None and auction_zt >= 15)
        or (up_ratio is not None and up_ratio >= 75.0)
        or (idx_avg is not None and idx_avg >= 1.0)
    )

    # 实时 T/R（sentiment.json 的 live 字段，当日有效）；缺失时市场方向只按指数/中位判
    sent_live = load("data/sentiment.json")
    lv = sent_live.get("live") or {}
    tr_live = (norm_date(lv.get("date")) == today
               and (lv.get("temp") or {}).get("T") is not None)
    T_live = (lv.get("temp") or {}).get("T") if tr_live else None
    R_live = (lv.get("repair") or {}).get("R") if tr_live else None
    tr_ok = (T_live is None or R_live is None) or (T_live >= GATE_T_MIN and R_live >= GATE_R_MIN)
    g_dir = (idx_avg is not None and med is not None and idx_avg >= -0.3 and med >= -0.5 and tr_ok)
    g_bread = (up_ratio is not None and med is not None
               and up_ratio >= GATE_INTRADAY_UP_RATIO_MIN and med >= -1.0)
    g_press = (net_yi is not None and zt_cnt is not None and net_yi >= -10.0 and zt_cnt >= 15)
    gates = {
        "market_direction": {
            "ok": bool(g_dir), "label": "市场方向",
            "indices_avg_pct": idx_avg, "median_pct": med,
            "T": T_live, "R": R_live, "T_live": bool(tr_live),
            "T_as_of": (lv.get("as_of") or "") if tr_live else None,
            "threshold": "指数均值>=-0.3%% 且 涨跌中位数>=-0.5%% 且 T>=%s 且 R>=%s" % (GATE_T_MIN, GATE_R_MIN),
        },
        "breadth_participation": {
            "ok": bool(g_bread), "label": "参与度/宽度",
            "up_ratio_pct": up_ratio, "up": up, "down": down, "median_pct": med,
            "caliber": "全A沪深涨跌家数（剔除平盘）",
            "threshold": "全A上涨占比>=40% 且 涨跌中位数>=-1.0%",
        },
        "pressure": ({
            "ok": None, "status": "not_applicable_pre_open", "label": "压力（盘前不适用）",
            "auction_zt": auction_zt, "auction_amount_yi": amt,
            "overheat_risk": overheat, "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "盘前不套盘中涨停>=15/ETF净额门槛；竞价一字/高开过多按高开低走风险提示",
        } if pre_open else {
            "ok": bool(g_press), "label": "压力（True=压力可控）",
            "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "ETF协同偏卖超额净额>=-10亿 且 涨停数>=15",
        }),
    }

    cap_amt = amt_proj if amt_proj is not None else amt
    if pre_open:
        reg = {"code": "opening", "label": "盘前竞价", "desc": "竞价不判涨停门槛，09:30 后按三闸门确认，禁止立即买入"}
    elif cap_amt is None:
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
                "source": "腾讯行情实时两市成交额（按交易进度折算全天）" if live_fresh and (live.get("amount_yi") or 0) > 0
                          else "q.json.breadth.amt_yi（按交易进度折算全天）"})
    max_themes, max_targets, trend_ok = REGIME_CAP.get(reg["code"], (1, 0, False))
    risk_on = all(v["ok"] is True for v in gates.values()) and max_targets > 0
    verdict = "RISK_ON" if risk_on else "RISK_OFF"
    if pre_open:
        action = ("盘前观察：待 09:30-09:35 首笔可成交报价确认，涨停价不追；"
                  + ("竞价一字/高开偏热，警惕高开低走；" if overheat else "")
                  + "RISK OFF 触发时优先退出持仓、禁新买")
    else:
        action = ("可以做（最多 %d 个题材 / %d 只标的）" % (max_themes, max_targets)
                  if risk_on else "不能做：禁止新买 / 优先处理退出 / 空仓等待")
    blocked = [v["label"] + "未通过" for v in gates.values() if v["ok"] is False]
    if pre_open:
        blocked.append("盘前竞价不判盘中涨停/ETF门槛，09:30 后按三闸门确认")
    if max_targets == 0 and not pre_open:
        blocked.append("量能档位为「%s」，禁止新买" % reg["label"])

    gaps = []
    if pre_open:
        gaps.append("盘前不套涨停>=15/ETF净额门槛；竞价一字/高开过多仅作高开低走风险提示")
    if not q_fresh:
        gaps.append("盘中简报未更新，宽度/涨停沿用实时快照，未使用昨日值")
    if not etf_fresh and not pre_open:
        gaps.append("ETF 协同数据未更新，压力闸门不通过")
    if amt_proj is None:
        gaps.append("成交额折算失败，量能按最严档处理")
    direction, targets = build_intraday_direction_targets(q if q_fresh else None,
                                                          max_themes, max_targets)
    # RISK_OFF 一律 0 标的：与大V R2「RISK OFF → 正式标的 0 只」一致，方向仅作观察
    if not risk_on:
        targets = []

    out = {
        "schema": 1, "mode": "intraday", "as_of": at,
        "date": today[:4] + "-" + today[4:6] + "-" + today[6:],
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "framework": "盘中决策模式（只认当日实时数据，隔夜文件不参与决策）",
        "verdict": verdict, "action": action,
        "trend_allowed": bool(trend_ok and risk_on),
        "gates": gates, "regime": reg,
        "limits": {"max_themes": max_themes, "max_targets": max_targets},
        "blocked_reasons": blocked,
        "direction": direction, "targets": targets,
        "pre_open": ({
            "active": True,
            "auction_amount_yi": amt, "auction_zt": auction_zt,
            "up_ratio_pct": up_ratio, "indices_avg_pct": idx_avg,
            "overheat_risk": overheat,
            "risk_note": ("竞价一字/高开偏热，提示盘前情绪亢奋、高开低走风险" if overheat
                          else "竞价情绪未过热，仍需 09:30 后按盘中三闸门确认"),
            "r2_rule": "09:30-09:35 首笔可成交报价入场（涨停价不追）；跌停价可成交且竞价退出；RISK OFF 触发时所有可卖持仓优先退出、禁新买；跌停无买/停牌记录未退出并顺延",
        } if pre_open else {"active": False}),
        "inputs": [
            {"project": "实时成交额/指数", "source": "live_amt.json", "date": live.get("date"), "status": "FRESH" if live_fresh else "MISSING"},
            {"project": "盘中简报宽度/涨停", "source": "q.json", "date": q.get("day"), "status": "FRESH" if q_fresh else "STALE"},
            {"project": "ETF协同放量超额", "source": "etf.json", "date": etf.get("day"), "status": "FRESH" if etf_fresh else "STALE"},
            {"project": "题材/板块/新闻（日级参考）", "source": "candidates.json / sector.json / news.json", "status": "STALE_BY_DESIGN"},
        ],
        "gaps": gaps,
        "disclaimer": "本模块仅对公开行情数据做规则化汇总，不预测涨跌、不给买卖建议、不识别资金身份；「神秘力量」为成交额相对20日中位数的测算，非实际净买入，且与一路向北的同名项目口径不同。",
    }
    out = attach_board8(out, live=True, q=q, etf=etf)
    path = os.path.join(HERE, "data", "desk.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    if do_push:
        push_desk_data()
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

    sent_live = load("data/sentiment.json")
    lv = sent_live.get("live") or {}
    tr_live = (norm_date(lv.get("date")) == norm_date(rec.get("day"))
               and (lv.get("temp") or {}).get("T") is not None)
    T_live = (lv.get("temp") or {}).get("T") if tr_live else None
    R_live = (lv.get("repair") or {}).get("R") if tr_live else None
    tr_ok = (T_live is None or R_live is None) or (T_live >= GATE_T_MIN and R_live >= GATE_R_MIN)
    g_dir = (idx_avg is not None and med is not None and idx_avg >= -0.3 and med >= -0.5 and tr_ok)
    g_bread = (up_ratio is not None and med is not None
               and up_ratio >= GATE_INTRADAY_UP_RATIO_MIN and med >= -1.0)
    g_press = (net_yi is not None and zt_cnt is not None and net_yi >= -10.0 and zt_cnt >= 15)
    is_auction = (rec.get("session") == "auction")
    overheat = bool(is_auction and (
        (zt_cnt is not None and zt_cnt >= 15)
        or (up_ratio is not None and up_ratio >= 75.0)
        or (idx_avg is not None and idx_avg >= 1.0)
    ))
    gates = {
        "market_direction": {
            "ok": bool(g_dir), "label": "市场方向",
            "indices_avg_pct": idx_avg, "median_pct": med,
            "T": T_live, "R": R_live, "T_live": bool(tr_live),
            "T_as_of": (lv.get("as_of") or "") if tr_live else None,
            "threshold": "指数均值>=-0.3%% 且 涨跌中位数>=-0.5%% 且 T>=%s 且 R>=%s" % (GATE_T_MIN, GATE_R_MIN),
        },
        "breadth_participation": {
            "ok": bool(g_bread), "label": "参与度/宽度",
            "up_ratio_pct": up_ratio, "up": b.get("up"), "down": b.get("down"),
            "median_pct": med, "caliber": "全A沪深涨跌家数（剔除平盘）",
            "threshold": "全A上涨占比>=40% 且 涨跌中位数>=-1.0%",
        },
        "pressure": ({
            "ok": None, "status": "not_applicable_pre_open", "label": "压力（盘前不适用）",
            "auction_zt": zt_cnt, "overheat_risk": overheat,
            "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "竞价不套盘中涨停>=15/ETF净额门槛；一字/高开过多按高开低走风险提示",
        } if is_auction else {
            "ok": bool(g_press), "label": "压力（True=压力可控）",
            "etf_net_yi": net_yi, "zt_count": zt_cnt,
            "threshold": "ETF 5分钟窗口超额净额>=-10亿 且 涨停数>=15",
        }),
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


def run_rolling(do_print=False, do_push=True):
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
    amt_proj = None
    if amt and mins and mins >= 5:
        try:
            import live_amt as _la
            amt_proj, _ = _la.project_amount(amt, mins)
        except Exception:
            amt_proj = round(amt * 245.0 / mins, 0)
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
    is_auction = (rec.get("session") == "auction")
    if is_auction:
        overheat = bool(gates["pressure"].get("overheat_risk"))
        action = ("盘前观察：待 09:30-09:35 首笔可成交报价确认，涨停价不追；"
                  + ("竞价一字/高开偏热，警惕高开低走；" if overheat else "")
                  + "RISK OFF 触发时优先退出持仓、禁新买")
    else:
        action = ("可以做（最多 %d 个题材 / %d 只标的）" % (max_themes, max_targets)
                  if risk_on else "不能做：禁止新买 / 优先处理退出 / 空仓等待")
    gaps = []
    if is_auction:
        gaps.append("盘前竞价不套涨停>=15/ETF净额门槛；一字/高开过多仅作高开低走风险提示")
    if skipped:
        gaps.append("同口径样本不足，已跳过闸门：%s（不参与判定，不臆造阈值）" % "、".join(skipped))
    if mp.get("status") != "ok":
        gaps.append("market_proxy fixed_top300_prev_amount_weighted 冷启动：%s" % mp.get("reason"))
    if not is_auction and (rec.get("etf") or {}).get("status") != "ok":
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
        "blocked_reasons": ([v["label"] + "未通过" for v in active if not v["ok"]]
                            + (["盘前竞价不判盘中涨停/ETF门槛，09:30 后按三闸门确认"] if is_auction else [])),
        "pre_open": ({
            "active": True, "auction_zt": gates["pressure"].get("auction_zt"),
            "up_ratio_pct": up_ratio, "indices_avg_pct": idx_avg,
            "overheat_risk": bool(gates["pressure"].get("overheat_risk")),
            "risk_note": ("竞价一字/高开偏热，提示盘前情绪亢奋、高开低走风险"
                          if gates["pressure"].get("overheat_risk")
                          else "竞价情绪未过热，仍需 09:30 后按盘中三闸门确认"),
            "r2_rule": "09:30-09:35 首笔可成交报价入场（涨停价不追）；跌停价可成交且竞价退出；RISK OFF 触发时所有可卖持仓优先退出、禁新买；跌停无买/停牌记录未退出并顺延",
        } if is_auction else {"active": False}),
        "direction": [], "targets": [],
        "gaps": gaps,
        "disclaimer": "本模块仅对公开行情数据做规则化汇总，不预测涨跌、不给买卖建议、不识别资金身份。",
    }
    # 滚动模式同样产出方向/候选池，且 RISK_OFF 下标的一律清零；避免每 5 分钟把盘中模式字段冲成空
    q_r = load("q.json")
    q_r_fresh = norm_date(q_r.get("day")) == norm_date(rec.get("day"))
    _dir, _tgt = build_intraday_direction_targets(q_r if q_r_fresh else None,
                                                  max_themes, max_targets)
    out["direction"] = _dir
    out["targets"] = _tgt if risk_on else []
    out = attach_board8(out, live=True, rec=rec)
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
    if do_push:
        push_desk_data()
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
    ap.add_argument("--no-push", action="store_true", help="本地测试用，不推看板数据到远端")
    args = ap.parse_args()
    if args.replay:
        return replay_rolling(args.replay)
    if args.rolling:
        return run_rolling(args.do_print, do_push=not args.no_push)
    if args.intraday:
        return run_intraday(args.do_print, do_push=not args.no_push)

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
    out = attach_board8(out, live=False)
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
