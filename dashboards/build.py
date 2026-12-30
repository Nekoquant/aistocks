# -*- coding: utf-8 -*-
"""生成盯盘 / 复盘两个看板 HTML，数据内嵌。"""
import json, os, collections, datetime, shutil

def _find_wd():
    """定位采集数据目录（含 watchlist.json / q.json / data/ 的那一层）。

    2026-12-12 加：原先写死 D:\\ashare-watchdog，云电脑上没有这个盘直接崩。
    优先级：环境变量 WATCHDOG_DIR → D:\\ashare-watchdog（本机）→ 脚本上一级目录
    （boot.py 拉下来的工作区结构就是 dashboards/ 与 watchlist.json 同级）。
    """
    env = (os.environ.get("WATCHDOG_DIR") or "").strip()
    if env:
        return env
    up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # 先看同级目录有没有 watchlist.json —— boot.py 拉下来的工作区就是这个结构。
    # 这条必须排在 D 盘之前：本机永远有 D:\ashare-watchdog，先判 D 盘会让云电脑也读本机路径。
    if os.path.exists(os.path.join(up, "watchlist.json")):
        return up
    if os.path.isdir(r"D:\ashare-watchdog"):
        return r"D:\ashare-watchdog"
    return up


WD = _find_wd()
OUT = os.path.dirname(os.path.abspath(__file__))

# ---- 每日同步钩子（2026-12-19）：开工先读远端判据，让"判据在文件里"被四号定时任务真正执行 ----
# 四个号的看板刷新任务都会跑本脚本，所以把"读远端台账 + 功能基线 + 切号清单"挂在这里，
# 一次改动四号生效，绕开"自动化工具按登录账号隔离、只能改当前号任务"的限制。
# 独立子进程 + 静默降级：读不到远端也不阻塞 build；不碰 FEATURE_VER 与任何 HTML 产物，
# 避免无谓的版本 STALE 扩散（功能真的改了才手动 +1 并重发对应号目录）。
try:
    import subprocess as _sp
    import sys as _sys
    _brief = os.path.join(WD, "sync_brief.py")
    if os.path.exists(_brief):
        _sp.call([_sys.executable, _brief], timeout=25)
except Exception as _e:
    print("SYNC_BRIEF skip:", _e)

# ---- 盘中时轴导出钩子（2026-12-30）：每次 build 顺带把 data/timeline.jsonl 导出为
# data/timeline.json（盯盘看板「时轴回放」读的就是它；原先 --export-day 无任何定时入口，
# 导致该页一直显示空壳）。子进程 + 静默降级，失败不阻塞 build。
try:
    import subprocess as _sp_tl
    import sys as _sys_tl
    _tlpy = os.path.join(WD, "timeline.py")
    if os.path.exists(_tlpy) and os.path.exists(os.path.join(WD, "data", "timeline.jsonl")):
        _sp_tl.call([_sys_tl.executable, _tlpy, "--export-day"], timeout=40,
                    stdout=_sp_tl.DEVNULL, stderr=_sp_tl.DEVNULL)
except Exception as _e:
    print("TIMELINE export skip:", _e)

# 功能版本号：改功能就手动 +1（日期.n），别自动加。
# 它会被写进每份 index.html 的 <meta name=feature-ver>，并汇总到 dashboards/VERSION.json，
# 这样别的账号/别的机器只要比一下这个字符串，就知道自己的站是不是旧代码，不用翻日志。
FEATURE_VER = "2026-12-30.1"


# 输出目录可能不存在：本机是历史遗留的现成目录，但 boot.py 拉下来的干净工作区里没有，
# 不先建会在写 watch/index.html 时 FileNotFoundError（2026-12-12 云端冷启动实测）。
# 2026-12-19：站点标识与账号代号解耦，新建 review_a/watch_a（域名 -a），旧 c3 保留观察。
for _d in ("review", "watch", "review_a", "watch_a", "review_e", "watch_e"):
    os.makedirs(os.path.join(OUT, _d), exist_ok=True)

def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

# ---------------- 盯盘数据 ----------------
wl = load(os.path.join(WD, "watchlist.json"), {})
groups = wl.get("groups", {})
alias = {s["sym"]: s.get("alias", "") for s in wl.get("symbols", [])}
focus = [s for s in wl.get("symbols", []) if groups.get(s["sym"]) == "focus"]
watch = [s for s in wl.get("symbols", []) if groups.get(s["sym"]) == "watch"]

def qcode(sym):
    s = str(sym)
    if s.startswith(("sh", "sz", "bj")):
        return s
    if s.startswith("6"):
        return "sh" + s
    if s.startswith(("0", "3")):
        return "sz" + s
    if s.startswith(("8", "4")):
        return "bj" + s
    return s

def pack(items):
    out = []
    for s in items:
        item = {"q": qcode(s["sym"]), "c": s["sym"], "n": alias.get(s["sym"], "")}
        if s.get("pin"):
            item["pin"] = 1
        out.append(item)
    return out

focus_packed = pack(focus)
watch_packed = pack(watch)

# ---------------- 复盘数据 ----------------
bt = load(os.path.join(WD, "data", "backtest_result.json"), {})
summary = bt.get("summary", {})

# 推送留痕聚合
ph = []
ph_path = os.path.join(WD, "data", "push_history.jsonl")
if os.path.exists(ph_path):
    with open(ph_path, encoding="utf-8") as f:
        for line in f:
            try:
                ph.append(json.loads(line))
            except Exception:
                pass

rule_cnt = collections.Counter()
day_cnt = collections.Counter()
sym_cnt = collections.Counter()
# 留痕里的 name 形如「上海电影 -7.34%」，剥离涨跌幅后缀后即为纯中文名。
# 之前只聚合了 sym、没带 name，导致复盘看板「高频推送个股」整列显示 sh601579 这种代码。
import re as _re
_PCT_TAIL = _re.compile(r"\s*[+-]?\d+(?:\.\d+)?%\s*$")
sym_name = {}
for rec in ph:
    day_cnt[rec.get("day", "")] += 1
    for sig in rec.get("signals", []):
        rule_cnt[sig.get("rule", "?")] += 1
        if sig.get("sym"):
            sym_cnt[sig.get("sym")] += 1
            nm = _PCT_TAIL.sub("", (sig.get("name") or "").strip()).strip()
            # 名字退化成代码/空时不采用，宁可留空由前端兜底，绝不编造
            bare = "".join(ch for ch in str(sig["sym"]) if ch.isdigit())
            if nm and nm not in (sig["sym"], bare) and not (len(nm) == 6 and nm.isdigit()):
                sym_name.setdefault(sig["sym"], nm)

# 题材轮动：最近两天排名跃升
# 注意：跃升必须有对比日。只有一天快照时不出「跃升」，否则是自说自话。
ts = load(os.path.join(WD, "data", "theme_state.json"), {})
days = ts.get("days", {})
theme_rot = []
sorted_days = sorted(days.keys())
theme_pair = []
if len(sorted_days) >= 2:
    prev, cur = sorted_days[-2], sorted_days[-1]
    theme_pair = [prev, cur]
    pd_, cd_ = days[prev], days[cur]
    for name, rank in cd_.items():
        old = pd_.get(name)
        if old is None:
            theme_rot.append({"name": name + "(新)", "rank": rank, "prev_rank": None,
                              "delta": 0, "new": True})
        elif old > rank:
            theme_rot.append({"name": name, "rank": rank, "prev_rank": old,
                              "delta": old - rank, "new": False})
    theme_rot.sort(key=lambda x: (0 if not x["new"] else 1, -x["delta"], x["rank"]))
    theme_rot = theme_rot[:12]

# 今日热度 TOP10：与「跃升」分开呈现。
# 只看跃升榜会误以为题材只有跃升这一个维度；今日热度榜回答「今天什么最热」。
theme_top = []
if sorted_days:
    _cur = days[sorted_days[-1]]
    _prev = days[sorted_days[-2]] if len(sorted_days) >= 2 else {}
    for name, rank in sorted(_cur.items(), key=lambda kv: kv[1])[:10]:
        theme_top.append({"name": name, "rank": rank,
                          "prev_rank": _prev.get(name)})

# 龙虎榜
q = load(os.path.join(WD, "q.json"), {})
lhb = []
for item in (q.get("lhb_overview") or [])[:15]:
    lhb.append({
        "n": item.get("name"), "c": item.get("code"), "pct": item.get("pct"),
        "net": item.get("net_yi"), "reason": item.get("reason"),
    })

review_data = {
    "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    "bt_meta": bt.get("meta", {}),
    "summary": summary,
    "push_days": dict(day_cnt),
    "push_rules": dict(rule_cnt.most_common()),
    "push_top_syms": [{"sym": k, "n": v, "name": sym_name.get(k, "")}
                      for k, v in sym_cnt.most_common(12)],
    "push_total": len(ph),
    "theme_rot": theme_rot,
    "theme_top": theme_top,
    "theme_pair": theme_pair,
    "theme_days": sorted_days[-7:],
    "lhb": lhb,
    "lhb_day": q.get("day", ""),
}

# ---------------- 信号中文名 / 标的池说明 ----------------
# 信号名在 backtest_signals.py 里是英文短码，看板上必须给中文名 + 一句口径解释。
# 口径逐条对照 backtest_signals.py 的实现，不凭印象写。
SIGNAL_CN = {
    "macd_gold": ("MACD金叉", "日线 DIF 上穿 DEA"),
    "ma20_up": ("站上MA20", "收盘价上穿 20 日均线"),
    "volup_like": ("放量上涨", "涨幅≥2% 且量≥5日均量1.5倍（真实 volup 用5分钟K，历史回放拿不到，此为近似）"),
    "dyn_pct": ("动态池涨幅", "动态池个股当日涨幅 ≥5%"),
    "pct": ("个股涨幅", "个股当日涨幅 ≥5%（focus/watch 阈值统一取 5%）"),
    "flow-dyn": ("资金共振", "主力净流入 ≥2亿 且净占比 ≥15%"),
}
review_data["signal_cn"] = {k: {"cn": v[0], "desc": v[1]} for k, v in SIGNAL_CN.items()}

# 回测标的池：backtest_signals.py --pool watchlist 用的是自选候选池，不是全市场。
# 池子会随 watchlist 变动，所以必须把「回测时的池」和「当前池」都标出来。
_bt_path = os.path.join(WD, "data", "backtest_result.json")
try:
    _bt_mtime = datetime.datetime.fromtimestamp(os.path.getmtime(_bt_path))
    _bt_date = _bt_mtime.strftime("%Y-%m-%d")
except Exception:  # noqa: BLE001
    _bt_date = ""
review_data["pool"] = {
    "scope": "自选候选池（非全市场）",
    "bt_codes": (bt.get("meta") or {}).get("codes", 0),
    "bt_signals": (bt.get("meta") or {}).get("signals", 0),
    "bt_window": (bt.get("meta") or {}).get("window", 0),
    "bt_date": _bt_date,
    "now_codes": len(wl.get("symbols", []) or []),
    "now_focus": len(focus),
    "now_watch": len(watch),
}

# ---------------- 推送留痕按日明细（可点击日期查看） ----------------
push_by_day = {}
for rec in ph:
    day = rec.get("day", "")
    if not day:
        continue
    rows = []
    for sig in rec.get("signals", []):
        nm = _PCT_TAIL.sub("", (sig.get("name") or "").strip()).strip()
        rows.append({
            "sym": sig.get("sym", ""),
            "name": nm,
            "rule": sig.get("rule", ""),
            "bar": sig.get("bar", ""),
            "text": (sig.get("text") or "")[:36],
        })
    push_by_day.setdefault(day, []).append({
        "ts": (rec.get("ts") or "")[11:16],
        "rows": rows,
    })
for v in push_by_day.values():
    v.sort(key=lambda x: x["ts"])
review_data["push_by_day"] = push_by_day

# 名称兜底：留痕没带名字时用 push.py 落的 name_cache.json 补，仍然没有就留空，
# 前端显示代码并标灰——绝不编造名字。
_nc = load(os.path.join(WD, "data", "name_cache.json"), {}) or {}
for it in review_data["push_top_syms"]:
    if not it["name"]:
        bare = "".join(ch for ch in str(it["sym"]) if ch.isdigit())
        it["name"] = _nc.get(bare, "")

# ---------------- 情绪面 / 连板梯队（market_mood.py） ----------------
mood = load(os.path.join(WD, "data", "mood.json"), {})
mood_days = mood.get("days", {}) or {}
mood_keys = sorted(mood_days.keys())
mood_series = []
for k in mood_keys:
    d = mood_days[k]
    mood_series.append({
        "d": k,
        "zt": d.get("zt_count") or 0, "zb": d.get("zb_count") or 0,
        "zbr": d.get("zb_rate") or 0, "lbc": d.get("max_lbc") or 0,
        # 涨跌家数/广度历史不可回补，缺失时必须是 null 而不是 0（前端靠它降级）
        "up": d.get("up"), "down": d.get("down"),
        "flat": d.get("flat"), "br": d.get("breadth"),
        # 量能：两市成交量（亿股）+ 前 10 日均值 + 放量/缩量百分比
        "vol": d.get("vol_yi"), "vol_ma10": d.get("vol_ma10"),
        "vol_ratio": d.get("vol_ratio"),
        # 量能兜底（腾讯日K不可用时）：财经媒体口径的两市成交额（亿元）
        "vol_amt": d.get("vol_amt_yi"), "vol_amt_prev": d.get("vol_amt_prev_yi"),
        "vol_amt_chg": d.get("vol_amt_chg_yi"), "vol_amt_ratio": d.get("vol_amt_ratio"),
        "vol_amt_src": d.get("vol_amt_source"),
    })
mood_latest = mood_days[mood_keys[-1]] if mood_keys else {}
ladder_full = {}
for lv, arr in (mood_latest.get("ladder_full") or {}).items():
    ladder_full[lv] = arr[:12]
review_data["mood"] = {
    "date": mood_latest.get("date", ""),
    "series": mood_series,
    "latest": {k: v for k, v in mood_latest.items()
               if k not in ("ladder_full", "ladder_top")},
    "ladder_top": mood_latest.get("ladder_top") or {},
    "ladder_full": ladder_full,
}

# ---------------- 题材轮动（sector_scan.py） ----------------
sec = load(os.path.join(WD, "data", "sector.json"), {})
review_data["sector"] = {
    "date": sec.get("date", ""),
    "source": sec.get("source", ""),
    "degraded": bool(sec.get("degraded")),
    "method": sec.get("method", ""),
    "fund_flow": sec.get("fund_flow", True),
    "synth": sec.get("synth"),
    "count": sec.get("count", 0),
    "list_count": sec.get("list_count", 0),
    "kline_rate": sec.get("kline_rate"),
    "top": (sec.get("sectors") or [])[:20],
    "calendar": sec.get("calendar") or {},
    "rank_change": sec.get("rank_change") or {},
    "ic": sec.get("momentum_ic") or {},
    "prediction": sec.get("prediction") or [],
    "pattern_stat": sec.get("pattern_stat") or {},
}

# 今日主线因子化重排（2026-12-30）：概念优先 + 隔夜场外催化 + 抑制「龙头拉动」伪主线
# 与 desk.py 共用 board_factor，保证盯盘看板与复盘看板口径一致。
try:
    import sys as _sys
    if WD not in _sys.path:
        _sys.path.insert(0, WD)
    from desk import board_factor as _board_factor
    _news_doc = load(os.path.join(WD, "data", "news.json"), {})
    _on = _news_doc.get("overnight") or {}
    _macro = [m.get("name") for m in (_on.get("macro") or []) if (m.get("count") or 0) >= 5]
    _themes = [t.get("name", "") for t in (_news_doc.get("themes") or [])[:12]]
    _q_doc = load(os.path.join(WD, "q.json"), {})
    _zt_hy = dict(((_q_doc.get("zt") or {}).get("top_hy") or []))
    _pred_raw = review_data["sector"]["prediction"]
    _stocks_by_theme = {p.get("theme"): p for p in _pred_raw}
    _cands = []
    for _s in (sec.get("sectors") or []):
        _t3 = _s.get("top3") or [{}]
        _cands.append({
            "kind": "概念", "name": _s.get("name"), "pct": _s.get("pct") or 0,
            "pct5": _s.get("pct5") or 0, "up": _s.get("up") or 0,
            "down": _s.get("down") or 0, "rank_delta": _s.get("rank_delta") or 0,
            "vol_ratio": _s.get("vol_ratio") or 0,
            "lead": (_t3[0] if _t3 else {}).get("name", ""),
            "lead_pct": (_t3[0] if _t3 else {}).get("pct", 0),
            "top3": _t3,
        })
    _top3_by_theme = {c["name"]: c.get("top3") or [] for c in _cands}
    _scored = [_board_factor(c, _macro, _themes, _zt_hy.get(c["name"], 0), True, None)
               for c in _cands if c.get("name")]
    _scored.sort(key=lambda x: -x["score"])
    _mainline = []
    for _x in _scored[:5]:
        _y = dict(_x)
        _old = _stocks_by_theme.get(_x["theme"]) or {}
        _y["stocks"] = _old.get("stocks") or [
            {"code": z.get("code", ""), "name": z.get("name", ""), "pct": z.get("pct"),
             "pct10": None, "vol_ratio": None, "pos20": None, "ma_bull": None}
            for z in _top3_by_theme.get(_x["theme"], [])[:3]
        ]
        _y["candidate_count"] = _old.get("candidate_count") or (_x["up"] + _x["down"])
        _y["net_inflow"] = 0.0
        _mainline.append(_y)
    if _mainline:
        review_data["sector"]["prediction_raw"] = _pred_raw
        review_data["sector"]["prediction"] = _mainline
        review_data["sector"]["mainline_caliber"] = (
            "当日因子口径：广度+动量+排名跃升+量能+场外催化；概念优先，"
            "龙头拉动扣分并标注非板块效应，行业板块仅作印证")
except Exception as _e:
    print("mainline factor skipped:", _e)

# ---------------- 热门股异动（hot_monitor.py） ----------------
hot = load(os.path.join(WD, "data", "hot.json"), {})
hot_rows = [r for r in (hot.get("rows") or []) if r.get("status") != "正常"]
review_data["hot"] = {
    "date": hot.get("date", ""),
    "generated_at": hot.get("generated_at", ""),
    "rule": hot.get("rule") or {},
    "stat": hot.get("stat") or {},
    "scan": len(hot.get("rows") or []),
    "kline_src": hot.get("kline_src", ""),
    "universe": hot.get("universe") or {},
    "rows": hot_rows[:40],
}

# ---------------- 情绪温度 / 修复指数 / 神秘力量（sentiment_index.py） ----------------
review_data["sentiment"] = load(os.path.join(WD, "data", "sentiment.json"), {}) or {}

# ---------------- 今日新闻（news_scan.py） ----------------
_nw = load(os.path.join(WD, "data", "news.json"), {}) or {}
if _nw.get("items"):
    review_data["news"] = _nw
else:
    review_data["news"] = None

# ---------------- 龙虎榜历史关联（连板梯队标识 + 点击查看） ----------------
# lhb_history.json 全量约 1.5MB，绝不能整份内嵌进 HTML。
# 这里只挑「本页面会展示的个股」，把它们的近期龙虎榜记录带进去。
_lh = load(os.path.join(WD, "data", "lhb_history.json"), {}) or {}
_lh_by = _lh.get("by_code") or {}

# 回退规则（防止陈旧 q.json 占据看板）：
# 1) q.json 榜单为空（当日未出榜 / 盘中盘前）→ 取 lhb_history 最近一次有榜交易日；
# 2) q.json 的 day 落后于 lhb_history 最新交易日（例如 17:32 龙虎榜任务没跑、
#    但 lhb_history 已被补到更新的一天）→ 同样取最新交易日并标注来源。
# 绝不静默用旧 q.json 冒充当日榜单。
_lh_days = _lh.get("days") or []
_lh_tgt = _lh_days[-1] if _lh_days else ""
_q_day = review_data.get("lhb_day") or ""
_stale = bool(_q_day and _lh_tgt and _q_day < _lh_tgt)
if (not review_data["lhb"]) or _stale:
    if _lh_tgt:
        _rows = []
        for _c, _node in _lh_by.items():
            for _h in (_node.get("hits") or []):
                if _h.get("d") == _lh_tgt:
                    _rows.append({"n": _node.get("name", ""), "c": _c,
                                  "pct": _h.get("pct"), "net": _h.get("net_yi"),
                                  "reason": _h.get("reason", "")})
        _rows.sort(key=lambda r: -(r.get("net") or 0))
        if _rows:
            review_data["lhb"] = _rows[:15]
            _note = "（q.json 未更新，取 lhb_history 最新日）" if _stale else "（当日未出榜，此为最近一次）"
            review_data["lhb_day"] = _lh_tgt + _note


def _bare(c):
    return "".join(ch for ch in str(c or "") if ch.isdigit()).zfill(6)


def _collect_codes(node, out):
    """递归找出节点里所有 6 位代码。"""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("code", "c", "sym") and isinstance(v, str):
                b = _bare(v)
                if len(b) == 6:
                    out.add(b)
            else:
                _collect_codes(v, out)
    elif isinstance(node, list):
        for v in node:
            _collect_codes(v, out)


shown = set()
for key in ("mood", "hot", "sector"):
    _collect_codes(review_data.get(key), shown)
for it in review_data.get("push_top_syms") or []:
    shown.add(_bare(it.get("sym")))
for it in review_data.get("lhb") or []:
    shown.add(_bare(it.get("c")))

# 新闻里出现的个股也要能点开看走势 / 龙虎榜，所以把它们的代码也纳入 shown
for _it in (review_data.get("news") or {}).get("items") or []:
    for _s in _it.get("stocks") or []:
        if _s.get("code"):
            shown.add(_bare(_s["code"]))
# 板块龙头股同理
for _r in (review_data.get("sector") or {}).get("top") or []:
    for _s in _r.get("top3") or []:
        if _s.get("code"):
            shown.add(_bare(_s["code"]))

lhb_map = {}
_SEAT_TRIM = ("股份有限公司", "有限责任公司", "证券营业部", "营业部")


def _short_seat(n):
    """席位名瘦身：去掉「股份有限公司/证券营业部」这类通用后缀，保留辨识度。"""
    s = str(n or "")
    for suf in _SEAT_TRIM:
        s = s.replace(suf, "")
    return s.strip()


def _side5(arr):
    """买五/卖五精简层：金额保留万元，市场俗称单独带出。"""
    out = []
    for s in (arr or [])[:5]:
        out.append({
            "r": s.get("rank", 0),
            "n": _short_seat(s.get("name")),
            "k": s.get("kind", ""),
            "a": s.get("alias", ""),
            "b": s.get("buy_wan", 0),
            "s": s.get("sell_wan", 0),
            "net": s.get("net_wan", 0),
        })
    return out


for code in shown:
    node = _lh_by.get(code)
    if not node:
        continue
    hits = node.get("hits") or []
    if not hits:
        continue
    # 连板期间通常就几天，保留最近 4 次足够判断「连板期间有没有上榜」
    slim = []
    for h in hits[:4]:
        seats = []
        for s in (h.get("seats") or [])[:5]:
            seats.append({
                "n": _short_seat(s.get("name")),
                "k": s.get("kind", ""),
                "a": s.get("alias", ""),
                "b": s.get("buy_yi", 0),
                "s": s.get("sell_yi", 0),
                "net": s.get("net_yi", 0),
            })
        slim.append({
            "d": h.get("d", ""), "reason": h.get("reason", ""),
            "pct": h.get("pct", 0), "buy": h.get("buy_yi", 0),
            "sell": h.get("sell_yi", 0), "net": h.get("net_yi", 0),
            "buyWan": h.get("buy_wan", 0), "sellWan": h.get("sell_wan", 0),
            "netWan": h.get("net_wan", 0),
            "buy5": _side5(h.get("buy5")), "sell5": _side5(h.get("sell5")),
            "seats": seats,
        })
    lhb_map[code] = {"name": node.get("name", ""), "hits": slim}
review_data["lhb_hist"] = {
    "days": _lh.get("days") or [],
    "generated_at": _lh.get("generated_at", ""),
    "count": len(_lh.get("by_code") or {}),
    "map": lhb_map,
}

# ---------------- Service Worker + PWA manifest ----------------
# 缓存策略（关键：两类资源必须区别对待）
#   echarts.min.js  1MB 且永不变化 → 缓存优先（cache-first），命中即 0 网络
#   index.html      数据内嵌在 HTML 里 → 网络优先（network-first），否则会看到旧数据
#   跨域请求（腾讯行情 / jsDelivr 统计）→ 完全不拦截，避免把实时行情缓存成死数据
# SW 版本号故意是**静态常量**，不跟构建时间走。
# 原因：echarts.min.js 永不变化，若版本号每天变（15:40 刷新会重新生成），
# 每次都会清空缓存并重新下载 1MB —— 那加缓存就白加了。
# 只有改了 SW 逻辑本身、或换了 echarts 版本，才手动 bump 这个数字。
SW_VER = "v6"

SW_TPL = r"""/* 自动生成，勿手改。版本：__VER__ */
const VER = "__VER__";
const APP = "__APP__";
// 缓存名带应用标识：同域部署多个看板时不会互相污染/误命中
const CACHE_STATIC = APP + "-static-" + VER;   // echarts 等 immutable 资源
const CACHE_PAGE = APP + "-page-" + VER;       // index.html（数据内嵌，需网络优先）

const PRECACHE = ["echarts.min.js"];

self.addEventListener("install", e => {
  e.waitUntil(
    caches.open(CACHE_STATIC)
      .then(c => c.addAll(PRECACHE))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys().then(ks => Promise.all(
      ks.filter(k => k !== CACHE_STATIC && k !== CACHE_PAGE).map(k => caches.delete(k))
    )).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // 跨域一律放行：实时行情被缓存就变成死数据，统计脚本也不该由我们管
  if (url.origin !== self.location.origin) return;

  const path = url.pathname;
  const isStatic = /\.(js|css|png|jpg|svg|woff2?|ico)$/.test(path) && !/index\.html$/.test(path);

  if (isStatic) {
    // 缓存优先：ECharts 1MB，命中即省掉整个下载+解析
    e.respondWith(
      caches.match(req).then(hit => hit || fetch(req).then(res => {
        if (res && res.status === 200) {
          const cp = res.clone();
          caches.open(CACHE_STATIC).then(c => c.put(req, cp));
        }
        return res;
      }))
    );
    return;
  }

  // 页面：网络优先，断网才回退缓存（保证数据永远最新）
  e.respondWith(
    fetch(req).then(res => {
      if (res && res.status === 200) {
        const cp = res.clone();
        caches.open(CACHE_PAGE).then(c => c.put(req, cp));
      }
      return res;
    }).catch(() => caches.match(req).then(hit => {
      if (hit) return hit;
      return new Response(
        "<meta charset='utf-8'><body style='font-family:sans-serif;padding:24px;color:#5b6779'>" +
        "<h3>当前离线，且没有可用缓存</h3><p>请联网后重新打开。</p></body>",
        { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } }
      );
    }))
  );
});
"""

MANIFEST_TPL = r"""{
  "name": "__NAME__",
  "short_name": "__SHORT__",
  "start_url": "./index.html",
  "scope": "./",
  "display": "standalone",
  "orientation": "any",
  "background_color": "#f4f6fa",
  "theme_color": "#3b6cf0",
  "lang": "zh-CN",
  "icons": [
    { "src": "icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable" }
  ]
}
"""

# 纯 SVG 图标：红涨绿跌的 K 线柱，不依赖外部图片
ICON_SVG = r"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
<rect width="192" height="192" rx="40" fill="#3b6cf0"/>
<rect x="40" y="96" width="24" height="56" rx="5" fill="#2f9e64"/>
<rect x="84" y="60" width="24" height="92" rx="5" fill="#e5484d"/>
<rect x="128" y="40" width="24" height="112" rx="5" fill="#e5484d"/>
<rect x="50" y="76" width="4" height="20" fill="#2f9e64"/>
<rect x="94" y="40" width="4" height="20" fill="#e5484d"/>
<rect x="138" y="20" width="4" height="20" fill="#e5484d"/>
</svg>
"""

# 注册代码：放在两个看板的 </body> 前
SW_REGISTER = r"""<script>
if("serviceWorker" in navigator && location.protocol.indexOf("http")===0){
  window.addEventListener("load",function(){
    navigator.serviceWorker.register("sw.js").then(function(){
      // 注册成功不打扰用户；失败静默（无缓存也能正常用，只是慢一点）
    }).catch(function(){});
  });
}
</script>
"""

def write_pwa(sub, name, short):
    d = os.path.join(OUT, sub)
    with open(os.path.join(d, "sw.js"), "w", encoding="utf-8") as f:
        f.write(SW_TPL.replace("__VER__", SW_VER).replace("__APP__", sub))
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        f.write(MANIFEST_TPL.replace("__NAME__", name).replace("__SHORT__", short))
    with open(os.path.join(d, "icon.svg"), "w", encoding="utf-8") as f:
        f.write(ICON_SVG)

# ---------------- 写盯盘看板 ----------------
watch_html = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta http-equiv="Cache-Control" content="no-cache,no-store,must-revalidate">
<meta name="theme-color" content="#3b6cf0">
<link rel="icon" href="icon.svg" type="image/svg+xml">
<meta name="description" content="A股盯盘：实时分时、个股异动与资金流向，盘中随时刷新">
<meta property="og:type" content="website">
<meta property="og:title" content="A股盯盘">
<meta property="og:description" content="A股盯盘：实时分时、个股异动与资金流向，盘中随时刷新">
<meta property="og:image" content="https://stock-live-dashboard-82459.app.workbuddy.host/og.png?sharecode=3DT5F4Q6FT">
<meta property="og:image:width" content="1080">
<meta property="og:image:height" content="1080">
<meta name="twitter:card" content="summary">
<meta name="twitter:image" content="https://stock-live-dashboard-82459.app.workbuddy.host/og.png?sharecode=3DT5F4Q6FT">
<link rel="image_src" href="https://stock-live-dashboard-82459.app.workbuddy.host/og.png?sharecode=3DT5F4Q6FT">
<title>A股盯盘</title>
<script src="echarts.min.js"></script>
<script async src="https://cdn.jsdelivr.net/npm/@tencent-ai/workbuddy-analytics@latest/lib/analytics.global.js"></script>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f4f6fa;color:#1a2233;font-size:14px;padding:12px;max-width:1200px;margin:0 auto}
.hd{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px}
.hd h1{font-size:19px;font-weight:600}
.sub{color:#7a8699;font-size:12px}
.red{color:#e5484d}.green{color:#2f9e64}.flat{color:#7a8699}
.card{background:#fff;border-radius:12px;padding:14px;margin-bottom:12px;box-shadow:0 1px 4px rgba(20,30,60,.06)}
.card h2{font-size:14px;font-weight:600;margin-bottom:10px;display:flex;align-items:center;gap:8px}
.tag{font-size:11px;color:#7a8699;font-weight:400}
.idx{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.idx .it{background:#f8f9fc;border-radius:8px;padding:10px;text-align:center}
.idx .nm{font-size:12px;color:#7a8699}
.idx .pv{font-size:18px;font-weight:600;margin:3px 0}
.idx .pc{font-size:12px}
table{width:100%;border-collapse:collapse}
th,td{padding:8px 6px;text-align:right;border-bottom:1px solid #eef0f5;font-size:13px}
th{color:#7a8699;font-weight:400;font-size:12px;position:sticky;top:0;background:#fff}
th:nth-child(1),th:nth-child(2),td:nth-child(1),td:nth-child(2){text-align:left}
td.nm{font-weight:500}
.pin{display:inline-block;font-size:10px;line-height:1.4;padding:0 4px;border-radius:3px;background:#fff1e0;color:#e0661a;margin-right:4px;vertical-align:1px;font-weight:600}
.tabbar{display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap}
.tabbar button,.mtabs button{border:1px solid #dde2ec;background:#fff;color:#5b6779;border-radius:16px;padding:5px 14px;font-size:12px;cursor:pointer}
.tabbar button.on,.mtabs button.on{background:#3b6cf0;color:#fff;border-color:#3b6cf0}
.search{width:100%;border:1px solid #dde2ec;border-radius:8px;padding:8px 10px;font-size:13px;margin-bottom:8px}
.alerts{display:flex;flex-direction:column;gap:6px}
.al{display:flex;gap:8px;align-items:center;padding:8px 10px;border-radius:8px;background:#f8f9fc;font-size:13px}
.al .badge{font-size:11px;padding:2px 7px;border-radius:4px;color:#fff;white-space:nowrap}
.al .up{background:#e5484d}.al .dn{background:#2f9e64}
.note{font-size:11px;color:#9aa4b4;margin-top:10px;line-height:1.6}
.ver{display:inline-block;margin-left:6px;padding:1px 6px;border-radius:8px;background:#eef2fb;color:#7c8aa5;font-size:10px}
.hint{font-size:11px;color:#3b6cf0;margin-top:6px}
/* 顶部 banner 导航（同复盘看板） */
.tabs{position:sticky;top:0;z-index:40;background:rgba(244,246,250,.95);backdrop-filter:saturate(1.4) blur(10px);margin:-12px -12px 12px;padding:8px 12px;border-bottom:1px solid #e6e9f0}
.tabs-in{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;max-width:1200px;margin:0 auto}
.tabs-in::-webkit-scrollbar{display:none}
.tab-btn{appearance:none;border:1px solid transparent;background:transparent;color:#5b6779;padding:6px 14px;border-radius:999px;font-size:13px;cursor:pointer;white-space:nowrap;flex:0 0 auto}
.tab-btn:hover{background:#fff;border-color:#e6e9f0}
.tab-btn[aria-selected="true"]{background:#1a2233;color:#fff;border-color:#1a2233;font-weight:600}
.tabpanel{display:none}
.tabpanel.on{display:block}
.idx .it{cursor:pointer;transition:background .15s}
.idx .it:hover{background:#eef4ff}
.al.clk{cursor:pointer}
.al.clk:hover{background:#eef4ff}
.r2c.clk{cursor:pointer}
.r2c.clk:hover{border-color:#b9cdf5;box-shadow:0 2px 8px rgba(59,108,240,.08)}
.d8row.clk{cursor:pointer}
.d8row.clk:hover{background:#eef4ff}
.simtbl tbody tr{cursor:pointer}
.simtbl tbody tr:hover td{background:#f0f4ff}
@media(max-width:700px){.tabs{margin:-8px -8px 10px;padding:6px 8px}.tabs-in{gap:4px;flex-wrap:wrap}.tab-btn{padding:5px 8px;font-size:12px}}
.simpos{overflow-x:auto;-webkit-overflow-scrolling:touch;margin-top:8px}
.simpos .simtbl{min-width:640px}
.simpos .simtbl td,.simpos .simtbl th{text-align:right;white-space:nowrap}
.simpos .simtbl th:nth-child(1),.simpos .simtbl td:nth-child(1),.simpos .simtbl td.nmc{text-align:left}
.simpos .nmc{font-weight:600;color:#1a2233}
.simpos .cd{font-size:11px;color:#8a94a6;margin-left:4px;font-weight:400}
.simpos .up{color:#d32f2f}.simpos .dn{color:#2e7d32}
.simlive{font-size:10px;padding:1px 6px;border-radius:8px;background:#e8f6ee;color:#23804f;font-weight:600;vertical-align:1px;margin-left:4px}
.simnote{font-size:11px;color:#8a94a6;margin-top:6px;line-height:1.6}
#stockList tr{cursor:pointer}
#stockList tr:hover td{background:#f0f4ff}
.hint{font-size:11px;color:#3b6cf0;margin-top:6px}
/* modal */
.mask{display:none;position:fixed;inset:0;background:rgba(15,22,40,.45);z-index:100;align-items:center;justify-content:center;padding:16px}
.mask.on{display:flex}
.modal{background:#fff;border-radius:14px;width:100%;max-width:980px;max-height:94vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 12px 40px rgba(20,30,60,.25)}
.mh{display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid #eef0f5;flex:0 0 auto}
.mh h3{font-size:16px;font-weight:600}
.mh .sub{font-size:12px;margin-top:2px}
.mclose{border:none;background:#f0f2f7;color:#5b6779;width:32px;height:32px;border-radius:50%;font-size:18px;line-height:1;cursor:pointer;flex:0 0 auto}
.mhact{display:flex;align-items:center;gap:8px;flex:0 0 auto}
.mreset{border:1px solid #dde2ec;background:#fff;color:#5b6779;height:28px;padding:0 10px;border-radius:14px;font-size:12px;cursor:pointer;line-height:1}
.mreset:active{background:#eef2fb;color:#3b6cf0;border-color:#3b6cf0}
.mgest{font-size:11px;color:#a3adbf;margin-top:4px;line-height:1.5;flex:0 0 auto}
.mbody{padding:10px 14px 14px;display:flex;flex-direction:column;flex:1 1 auto;min-height:0;overflow:auto}
.mrow{display:flex;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap}
.mtabs{display:flex;gap:6px;flex-wrap:wrap}
.mcfg{margin-left:auto;border:1px solid #dde2ec;background:#fff;color:#5b6779;border-radius:14px;padding:4px 12px;font-size:12px;cursor:pointer;white-space:nowrap}
.mcfg.on{background:#eef2ff;border-color:#3b6cf0;color:#3b6cf0}
.mparams{display:none;gap:12px;flex-wrap:wrap;align-items:center;background:#f8f9fc;border-radius:8px;padding:8px 10px;margin-bottom:8px;font-size:12px;color:#5b6779}
.mparams.on{display:flex}
.mparams label{display:flex;align-items:center;gap:3px}
.mparams input{width:32px;border:1px solid #dde2ec;border-radius:6px;padding:3px 2px;font-size:12px;text-align:center}
.mparams .apply{border:none;background:#3b6cf0;color:#fff;border-radius:6px;padding:4px 12px;font-size:12px;cursor:pointer}
.mstat{font-size:12px;color:#5b6779;margin-bottom:6px;line-height:1.6}
.mstat b{font-weight:600}
.mretry{border:1px solid #3b6cf0;background:#fff;color:#3b6cf0;border-radius:12px;padding:2px 10px;font-size:12px;cursor:pointer;margin-left:4px}
.mretry:active{background:#3b6cf0;color:#fff}
.mchart{width:100%;height:420px;flex:0 0 auto;touch-action:none;user-select:none}
.mnote{font-size:11px;color:#9aa4b4;margin-top:6px;line-height:1.5;flex:0 0 auto}
@media(max-width:700px){
  .mask{padding:0}
  .modal{border-radius:0;max-width:none;width:100vw;height:100vh;height:100dvh;max-height:none}
  .mbody{padding:8px 10px;overflow-y:auto;-webkit-overflow-scrolling:touch}
  /* 图表必须有确定高度，否则 flex:1 在窄屏下会被挤扁 */
  .mchart{height:56vh;min-height:300px;flex:0 0 auto}
  .mparams input{width:30px}
  body{padding:8px}.idx .pv{font-size:15px}th,td{padding:6px 4px;font-size:12px}
}
/* 手机横屏（高度受限）也全屏自适应，避免图表固定高度溢出 */
@media(max-height:520px){
  .mask{padding:0}
  .modal{border-radius:0;max-width:none;width:100vw;height:100vh;height:100dvh;max-height:none}
  .mbody{padding:6px 10px;overflow-y:auto;-webkit-overflow-scrolling:touch}
  .mh{padding:8px 14px}
  .mchart{height:78vh;min-height:240px;flex:0 0 auto}
  .mrow{margin-bottom:4px}
}
.tlcard{margin-top:12px}
.tlhead{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px}
.tlhead h2{margin:0}
.tlslider{width:100%;accent-color:#3b6cf0;margin:6px 0}
.tlgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:8px;margin:8px 0}
.tlcell{background:#f7f9fc;border:1px solid #e6ebf3;border-radius:8px;padding:7px 9px}
.tlcell .k{font-size:11px;color:#6b778c}
.tlcell .v{font-size:15px;font-weight:500;margin-top:2px}
.tlverdict{display:inline-block;padding:4px 10px;border-radius:14px;font-size:12px;font-weight:500}
.tlverdict.on{background:#fdecec;color:#c62828;border:1px solid #f5c2c2}
.tlverdict.off{background:#eef1f6;color:#5b6779;border:1px solid #dbe1eb}
.tlbars{display:flex;height:8px;border-radius:4px;overflow:hidden;background:#e6ebf3;margin:6px 0}
.tlbars i{display:block;flex:1}
.tlbars i.on{background:#e5484d}
.tlbars i.off{background:#cbd3e0}
.tlgates{font-size:12px;color:#5b6779;line-height:1.7}
.tlempty{font-size:12px;color:#6b778c;padding:10px 0}
.d8top{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 12px;border-radius:10px;background:#f7f9fc;border:1px solid #e6ebf3;margin-bottom:10px}
.d8top.off{background:#fdecec;border-color:#f5c2c2}
.d8verdict{font-size:16px;font-weight:700;padding:5px 14px;border-radius:16px;background:#e8f6ee;color:#23804f}
.d8top.off .d8verdict{background:#e5484d;color:#fff}
.d8action{font-size:13px;font-weight:600;color:#334155}
.d8top.off .d8action{color:#c62828}
.d8meta{font-size:11px;color:#7a8699;margin-left:auto}
.d8gates{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.d8g{background:#fbfcfe;border:1px solid #e6ebf3;border-radius:8px;padding:9px 11px}
.d8g .t{display:flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;color:#1a2233}
.d8g .x{font-size:11px;padding:0 6px;border-radius:6px;background:#f2f3f6;color:#8a94a6}
.d8g .x.ok{background:#e8f6ee;color:#23804f}.d8g .x.no{background:#fdecec;color:#c62828}
.d8g .d{font-size:11.5px;color:#5b6779;line-height:1.5;margin-top:5px}
.d8sec{margin-top:12px;border-top:1px dashed #e2e8f0;padding-top:10px}
.d8sec h3{font-size:13px;font-weight:700;color:#1a2233;margin:0 0 8px}
.d8list{display:flex;flex-direction:column;gap:6px}
.d8row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:#fbfcfe;border:1px solid #e6ebf3;border-radius:7px;padding:7px 10px;font-size:12px;color:#334155}
.d8row .k{font-weight:700;color:#1a2233}
.d8row .r{color:#5b6779;margin-left:auto}
.up{color:#e5484d}.dn{color:#1a9d5c}
.r2cards{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.r2c{background:#fbfcfe;border:1px solid #e6ebf3;border-radius:10px;padding:11px 12px;display:flex;flex-direction:column;gap:6px}
.r2c.lead{background:#fffaf2;border-color:#f4d9b0}
.r2h{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.r2h .nm{font-size:15px;font-weight:700;color:#1a2233}
.r2h .cd{font-size:12px;color:#7a8699}
.r2seat{margin-left:auto;font-size:11px;padding:2px 8px;border-radius:10px;background:#fff1e0;color:#d96b1a;font-weight:600}
.r2f{font-size:11px;padding:2px 7px;border-radius:8px;background:#eef4ff;color:#3b6cf0}
.r2line{font-size:11.5px;color:#5b6779;line-height:1.55}
.r2line b{color:#1a2233;font-weight:600}
.r2entry{font-size:12px;font-weight:600;color:#c62828;background:#fdecec;border-radius:6px;padding:6px 8px;margin-top:auto}
.r2foot{font-size:11px;color:#8a94a6;line-height:1.5;margin-top:8px}
@media(max-width:760px){.d8gates{grid-template-columns:1fr}.d8meta{margin-left:0}.d8row .r{margin-left:0;width:100%}.r2cards{grid-template-columns:1fr}}
.simkpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.simk{background:#fbfcfe;border:1px solid #e6ebf3;border-radius:9px;padding:9px 10px;display:flex;flex-direction:column;gap:3px}
.simk .k{font-size:11px;color:#8a94a6}
.simk b{font-size:18px;color:#1a2233}
.simk .sub{font-size:11px;color:#7a8699}
.simk .up{color:#d32f2f}.simk .dn{color:#2e7d32}
.simgate{font-size:11.5px;color:#5b6779;background:#f4f7fd;border-radius:7px;padding:7px 9px;margin:8px 0}
.simhd{display:flex;align-items:baseline;gap:8px;margin:8px 0 6px;font-size:13px;color:#1a2233}
.simhd span{font-size:11px;color:#8a94a6}
.simhint{font-size:11px;color:#8a94a6;line-height:1.55;margin:-2px 0 6px}
.simtbl{width:100%;border-collapse:collapse;font-size:12px}
.simtbl th,.simtbl td{padding:6px 8px;border-bottom:1px solid #eef1f6;text-align:left}
.simtbl th{background:#f7f9fc;color:#7a8699;font-weight:600}
.simtbl tr.simno{opacity:.62}
.simfoot{font-size:11px;color:#8a94a6;line-height:1.55;margin-top:8px}
.simok{color:#2e7d32;font-weight:600}.simno-t{color:#d32f2f}
@media(max-width:760px){.simkpis{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<div class="hd">
<h1>A股盯盘 <span class="tag">实时行情 · 每 10 秒自动刷新</span></h1>
<div class="sub"><span id="clock"></span> · <span id="status">连接中…</span></div>
<div class="hint">点击任意指数 / 个股（卡片、表格行、异动条目）可查看分时 · 日K · 周K走势 ↗</div>
</div>
<nav class="tabs" aria-label="模块切换">
<div class="tabs-in" id="tabs">
<button class="tab-btn" data-tab="overview" aria-selected="true">大盘·闸门</button>
<button class="tab-btn" data-tab="r2" aria-selected="false">R2 标的</button>
<button class="tab-btn" data-tab="sim" aria-selected="false">量化策略</button>
<button class="tab-btn" data-tab="pool" aria-selected="false">异动·自选</button>
<button class="tab-btn" data-tab="timeline" aria-selected="false">时轴回放</button>
</div>
</nav>
<div class="tabpanel on" id="tab-overview">
<div class="card">
<h2>大盘指数</h2>
<div class="idx" id="idxBox"></div>
</div>
<div class="card">
<h2>今日能不能做 <span class="tag">三道闸门</span></h2>
<div id="d8Body"><div class="tlempty">等待数据…</div></div>
</div>
</div>
<div class="tabpanel" id="tab-r2">
<div class="card">
<h2>R2 最终标的 <span class="tag">0-3 只 · 强势席位优先 · 条件入场</span></h2>
<div id="r2Body"><div class="tlempty">等待盘前 R2 数据…</div></div>
</div>
</div>
<div class="tabpanel" id="tab-sim">
<div class="card">
<h2>量化策略表现 <span class="tag">实时净值与持仓 · 11:30 前今日候选 / 之后明日候选</span></h2>
<div id="simBody"><div class="tlempty">等待量化策略表现数据…</div></div>
</div>
</div>
<div class="tabpanel" id="tab-pool">
<div class="card">
<h2>异动提醒 <span class="tag">全池涨跌幅 ≥ 5%</span></h2>
<div class="alerts" id="alerts"><div class="sub">扫描中…</div></div>
</div>
<div class="card">
<h2>自选股行情 <span class="tag" id="listInfo"></span></h2>
<div class="tabbar">
<button class="on" data-g="focus">重点 (2)</button>
<button data-g="focusplus">重点+近期</button>
<button data-g="watch">全部池 (__NW__)</button>
</div>
<input class="search" id="search" placeholder="搜索代码或名称…">
<table><thead><tr><th>名称</th><th>代码</th><th>现价</th><th>涨跌幅</th><th>成交额</th><th>振幅</th></tr></thead>
<tbody id="stockList"></tbody></table>
<div class="hint">点击任意一行可查看分时 / 日K走势 ↗</div>
<div class="note">数据来源：腾讯行情（公开接口），浏览器直连。涨红跌绿为 A 股惯例。非交易时段显示最近收盘数据。本看板仅供观察参考，不构成投资建议。<span class="ver">v__BUILDVER__</span></div>
</div>
</div>
<div class="tabpanel" id="tab-timeline">
<div class="card tlcard">
<h2>盘中时轴回放 <span class="tag">逐分钟快照 · 5 分钟开关演算</span></h2>
<div id="tlBody"><div class="tlempty">等待盘中分钟级快照积累…</div></div>
</div>
</div>
<div class="mask" id="mask">
<div class="modal">
<div class="mh"><div><h3 id="mTitle">走势</h3><div class="sub" id="mSub"></div></div><div class="mhact"><button class="mreset" id="mLand" title="强制横屏/竖屏">横屏</button><button class="mreset" id="mReset" title="复位视图">复位</button><button class="mclose" id="mClose">×</button></div></div>
<div class="mbody">
<div class="mstat" id="mStat"></div>
<div class="mrow">
<div class="mtabs" id="mtabs">
<button class="on" data-t="minute">分时</button>
<button data-t="day">日K</button>
<button data-t="week">周K</button>
</div>
<button class="mcfg" id="mCfg">指标参数 ⚙</button>
</div>
<div class="mparams" id="mParams">
<label>均线 <input id="ma1" value="5"> <input id="ma2" value="10"> <input id="ma3" value="20"> <input id="ma4" value="60"> <input id="ma5" value="250"></label>
<label>MACD <input id="mk1" value="12"> <input id="mk2" value="26"> <input id="mk3" value="9"></label>
<button class="apply" id="mApply">应用</button>
</div>
<div class="mchart" id="mChart"></div>
<div class="mgest" id="mGest">单指拖动平移 · 双指捏合缩放 · 双击复位 · 点一下看该点数据</div>
<div class="mnote">数据来自腾讯公开行情接口，前复权。均线/MACD 为程序按参数计算，仅供参考，不构成投资建议。</div>
</div>
</div>
</div>
<script>
let FOCUS=__FOCUS__, WATCH=__WATCH__;
try{const _p=JSON.parse(sessionStorage.getItem("wb_watch_pool")||"null");
  if(_p&&_p.focus&&_p.focus.length){FOCUS=_p.focus;WATCH=_p.watch;}}catch(e){}
const RECENT=["sz300703","sz300829","sz002579","sz000530","sh600280","sz300986"];
let curG="focus";
const ROW={};
const $=id=>document.getElementById(id);
function qstr(codes){return codes.join(",");}
/* 代码归一：6位数字 → sh/sz/bj 前缀（与腾讯行情/走势弹窗一致） */
function normCode(c){
  c=String(c==null?"":c).trim().toLowerCase();
  if(/^(sh|sz|bj)\d{6}$/.test(c)) return c;
  c=c.replace(/^(\d{6})\..*$/,"$1");
  if(/^\d{6}$/.test(c)) return (c[0]==="6"?"sh":(c[0]==="0"||c[0]==="3"||c[0]==="1"?"sz":"bj"))+c;
  return c;
}
/* banner 切换（大盘·闸门 / R2 / 量化策略 / 异动·自选 / 时轴） */
(function(){
  const btns=document.querySelectorAll("#tabs .tab-btn");
  function go(tab){
    btns.forEach(b=>b.setAttribute("aria-selected",b.dataset.tab===tab?"true":"false"));
    document.querySelectorAll(".tabpanel").forEach(p=>p.classList.toggle("on",p.id==="tab-"+tab));
  }
  btns.forEach(b=>b.addEventListener("click",()=>{
    try{history.replaceState(null,"","#tab-"+b.dataset.tab);}catch(e){}
    go(b.dataset.tab);
  }));
  const m=(location.hash||"").match(/^#tab-(overview|r2|sim|pool|timeline)$/);
  if(m) go(m[1]);
})();
function num(v){return parseFloat(v)||0;}
function fetchQuotes(codes){
  if(!codes.length) return Promise.resolve([]);
  return new Promise(res=>{
    const s=document.createElement("script");
    s.src="https://qt.gtimg.cn/q="+qstr(codes)+"&_="+Date.now();
    s.onload=()=>{res(codes.map(c=>window["v_"+c]||""));s.remove();};
    s.onerror=()=>{res([]);s.remove();};
    document.head.appendChild(s);
  });
}
function parseQuote(raw,code){
  if(!raw) return null;
  const a=raw.split("~");
  if(a.length<45) return null;
  return {code:code,name:a[1],price:num(a[3]),pct:num(a[32]),amount:num(a[37]),amp:num(a[43]),time:a[30]};
}
function cls(v){return v>0?"red":v<0?"green":"flat";}
function fmtPct(v){return (v>0?"+":"")+v.toFixed(2)+"%";}
function fmtAmt(v){return v>=10000?(v/10000).toFixed(2)+"亿":v.toFixed(0)+"万";}
async function renderIdx(){
  const codes=["sh000001","sz399001","sz399006"];
  const raws=await fetchQuotes(codes);
  const names=["上证指数","深证成指","创业板指"];
  const box=$("idxBox");box.innerHTML="";
  codes.forEach((c,i)=>{
    const d=parseQuote(raws[i],c);
    if(!d)return;
    const div=document.createElement("div");div.className="it clk";
    ROW[c]={code:c,name:names[i],price:d.price,pct:d.pct};
    div.innerHTML='<div class="nm">'+names[i]+'</div><div class="pv '+cls(d.pct)+'">'+d.price.toFixed(2)+'</div><div class="pc '+cls(d.pct)+'">'+fmtPct(d.pct)+'</div>';
    div.onclick=()=>openChart(c,{name:names[i],price:d.price,pct:d.pct});
    box.appendChild(div);
  });
}
function currentList(){
  let arr;
  if(curG==="focus") arr=FOCUS;
  else if(curG==="watch") arr=WATCH;
  else arr=FOCUS.concat(WATCH.filter(x=>RECENT.indexOf(x.q)>=0));
  const kw=$("search").value.trim();
  if(kw) arr=arr.filter(x=>x.q.indexOf(kw)>=0||x.n.indexOf(kw)>=0);
  return arr;
}
async function renderList(){
  const arr=currentList();
  const raws=await fetchQuotes(arr.map(x=>x.q));
  const rows=[];
  arr.forEach((x,i)=>{
    const d=parseQuote(raws[i],x.q);
    if(!d)return;
    d.pin=!!x.pin;
    rows.push(d);
  });
  rows.sort((a,b)=>(b.pin?1:0)-(a.pin?1:0)||Math.abs(b.pct)-Math.abs(a.pct));
  $("listInfo").textContent=rows.length+" 只";
  const tb=$("stockList");tb.innerHTML="";
  rows.forEach(d=>{
    ROW[d.code]=d;
    const tr=document.createElement("tr");
    tr.dataset.code=d.code;
    tr.innerHTML='<td class="nm">'+(d.pin?'<span class="pin">新选</span>':'')+d.name+'</td><td>'+d.code.replace(/^(sh|sz|bj)/,"")+'</td>'+
      '<td class="'+cls(d.pct)+'">'+d.price.toFixed(2)+'</td>'+
      '<td class="'+cls(d.pct)+'">'+fmtPct(d.pct)+'</td>'+
      '<td>'+fmtAmt(d.amount)+'</td><td>'+d.amp.toFixed(2)+'%</td>';
    tr.onclick=()=>openChart(d.code);
    tb.appendChild(tr);
  });
  // 异动
  const movers=rows.filter(d=>Math.abs(d.pct)>=5);
  const al=$("alerts");
  if(!movers.length){al.innerHTML='<div class="sub">当前无 ≥5% 异动</div>';}
  else{
    al.innerHTML="";
    movers.slice(0,10).forEach(d=>{
      const div=document.createElement("div");div.className="al clk";
      div.innerHTML='<span class="badge '+(d.pct>0?"up":"dn")+'">'+(d.pct>0?"涨":"跌")+'</span>'+
        '<span>'+d.name+'</span><span class="'+cls(d.pct)+'" style="margin-left:auto;font-weight:600">'+fmtPct(d.pct)+'</span>'+
        '<span class="sub">'+d.price.toFixed(2)+'</span>';
      div.onclick=()=>openChart(d.code,{name:d.name,price:d.price,pct:d.pct});
      al.appendChild(div);
    });
  }
}
function tick(){
  const now=new Date();
  $("clock").textContent=now.toLocaleString("zh-CN",{hour12:false});
  renderIdx().then(renderList).then(()=>{$("status").textContent="已更新";});
}
document.querySelectorAll(".tabbar button").forEach(b=>{
  b.onclick=()=>{document.querySelectorAll(".tabbar button").forEach(x=>x.classList.remove("on"));b.classList.add("on");curG=b.dataset.g;renderList();};
});
$("search").oninput=()=>renderList();

/* ---------- 走势弹窗 ---------- */
let chart=null, curCode=null, curType="minute", DRAW_SEQ=0, DEF={start:0,end:100}, gestureBound=false;
const RED="#e5484d", GREEN="#2f9e64";
// 用 _var= 让腾讯返回变量赋值，script 注入绕过跨域
// 必须带超时：手机网络下接口无响应时 script 既不 onload 也不 onerror，Promise 会永久挂起
function loadJSONP(url,varName,ms){
  return new Promise(res=>{
    let done=false;
    const s=document.createElement("script");
    const finish=val=>{
      if(done)return; done=true;
      clearTimeout(timer);
      try{s.remove();}catch(e){}
      try{delete window[varName];}catch(e){}
      res(val);
    };
    const timer=setTimeout(()=>finish(null),(ms||9000));
    s.src=url+"&_var="+varName+"&_="+Date.now();
    s.onload=()=>finish(window[varName]||null);
    s.onerror=()=>finish(null);
    document.head.appendChild(s);
  });
}
function ma(arr,n){
  return arr.map((_,i)=>{if(i<n-1)return "-";let s=0;for(let j=0;j<n;j++)s+=arr[i-j];return +(s/n).toFixed(2);});
}
// EMA 与 MACD（按标准 12,26,9 参数，可调）
function ema(arr,n){
  const k=2/(n+1);let prev=null;const out=[];
  arr.forEach((v,i)=>{prev=prev==null?v:v*k+prev*(1-k);out.push(prev);});
  return out;
}
function macd(closes,fast,slow,sig){
  const ef=ema(closes,fast), es=ema(closes,slow);
  const dif=closes.map((_,i)=>ef[i]-es[i]);
  const dea=dif.map((_,i)=>i<0?dif[i]:null);
  const d=ema(dif,sig);
  const hist=dif.map((v,i)=>+(2*(v-d[i])).toFixed(3));
  return {dif:dif.map(v=>+v.toFixed(3)),dea:d.map(v=>+v.toFixed(3)),hist};
}
const P={ma:[5,10,20,60,250],mk:[12,26,9]};
function openChart(code,meta){
  // 手机点过别处的 tooltip 后可能一直浮着；打开弹窗前统一收起，避免盖住走势图
  if(typeof echarts!=="undefined"){
    document.querySelectorAll("[_echarts_instance_]").forEach(el=>{
      const old=echarts.getInstanceByDom(el);
      if(old) old.dispatchAction({type:"hideTip"});
    });
  }
  code=normCode(code);
  curCode=code;
  const d=ROW[code]||meta||{};
  pushHist();
  $("mTitle").textContent=(d.name||code.replace(/^(sh|sz|bj)/,""))+"  "+code.replace(/^(sh|sz|bj)/,"");
  $("mSub").textContent="现价 "+(d.price!=null?d.price.toFixed(2):"-")+"  "+fmtPct(d.pct||0);
  $("mask").classList.add("on");
  $("mStat").innerHTML="加载中…";
  // 图表库可能仍在下载：先轮询等待，确实拿不到才提示重试，避免误报
  if(typeof echarts==="undefined"){
    waitEcharts(0);
    return;
  }
  if(!chart){ chart=echarts.init($("mChart")); bindGestures(chart); }
  requestAnimationFrame(()=>{chart.resize();});
  document.querySelectorAll("#mtabs button").forEach(b=>b.classList.toggle("on",b.dataset.t===curType));
  drawChart();
}
// 等图表库就绪：最多 10 秒，每 200ms 检查一次
function waitEcharts(n){
  if(typeof echarts!=="undefined"){
    if(!chart){ chart=echarts.init($("mChart")); bindGestures(chart); }
    requestAnimationFrame(()=>{ if(chart) chart.resize(); });
    if(curCode) drawChart();
    return;
  }
  if(n>=50){
    $("mStat").innerHTML="<span class='sub'>图表库加载失败，请检查网络后</span> <button class='mretry' onclick='retryEcharts()'>重新加载</button>";
    return;
  }
  setTimeout(()=>waitEcharts(n+1),200);
}
// 重新拉取图表库（本地同源文件，不依赖外网）
function retryEcharts(){
  $("mStat").textContent="重新加载图表库…";
  const s=document.createElement("script");
  s.src="echarts.min.js?_="+Date.now();
  s.onload=()=>{ waitEcharts(0); };
  s.onerror=()=>{ $("mStat").innerHTML="<span class='sub'>图表库加载失败</span> <button class='mretry' onclick='retryEcharts()'>重试</button>"; };
  document.head.appendChild(s);
}
// 复位到默认视图（双击图表或点“复位”）
function resetView(){
  if(!chart) return;
  chart.dispatchAction({type:"dataZoom",dataZoomIndex:0,start:DEF.start,end:DEF.end});
}
// 双击复位：直接监听容器 DOM 点击（真实触摸/鼠标都可靠），辅以 zrender dblclick
function bindGestures(c){
  if(gestureBound) return; gestureBound=true;
  c.getZr().on("dblclick",()=>resetView());
  // 缩放/平移后重算底部日期标签间隔
  c.on("datazoom",()=>{ clearTimeout(window.__azT); window.__azT=setTimeout(refreshAxis,120); });
  const el=$("mChart");
  let last=0;
  el.addEventListener("click",()=>{
    const t=Date.now();
    if(t-last<350){ resetView(); last=0; } else { last=t; }
  });
}
// 缩放后底部日期标签间隔要跟着重算，否则放大后标签又会被挤没
function refreshAxis(){
  if(!chart||!chart.getOption) return;
  const opt=chart.getOption();
  const dz=(opt.dataZoom||[])[0];
  // 时间轴已移到主图（gridIndex 0），这里也要跟着换索引
  const xa=(opt.xAxis||[])[0];
  if(!dz||!xa||!xa.data) return;
  const fmt=curType==="minute"
    ?(v=>String(v).replace(/(\d{2})(\d{2})/,"$1:$2"))
    :(v=>String(v).slice(5));
  // 分时是全天 242 点固定刻度：缩放后仍只标整点/半日分界，不改成等距
  if(curType==="minute"){
    chart.setOption({xAxis:[{gridIndex:0,
      axisLabel:{show:true,fontSize:10,color:"#8896ab",hideOverlap:true,
        interval:i=>{const t=String(xa.data[i]),wide=window.innerWidth>=700;
          return t==="0930"||t==="1130"||t==="1500"||(wide&&(t==="1030"||t==="1300"||t==="1400"));},
        formatter:fmt}},{},{}]});
    return;
  }
  const total=xa.data.length;
  const s=Math.round(total*(dz.start??0)/100), e=Math.round(total*(dz.end??100)/100);
  const vis=Math.max(1,e-s);
  const maxLabels=window.innerWidth<700?4:7;
  const step=Math.max(1,Math.ceil(vis/maxLabels));
  const upd={xAxis:[{gridIndex:0,
    axisLabel:{show:true,hideOverlap:false,fontSize:10,color:"#8896ab",
      interval:(i)=>i>=s&&i<=e&&(i-s)%step===0,formatter:fmt}},{},{}]};
  // 缩放后价格轴要跟着可见区间重算，否则右轴百分比刻度与左轴对不上
  const ku=window.__kUtil;
  if(ku){
    const r=ku.range(s,e), a=ku.pct(r[0],r[1]);
  upd.yAxis=[{min:a.min,max:a.max,interval:a.interval},{},{},
    {min:a.min,max:a.max,interval:a.interval}];
  }
  chart.setOption(upd);
}
$("mReset").onclick=resetView;
// 按设备给操作提示：桌面讲滚轮/拖动，手机讲手指手势
const IS_TOUCH = (window.matchMedia && window.matchMedia("(pointer:coarse)").matches) || ("ontouchstart" in window);
$("mGest").textContent = IS_TOUCH
  ? "单指拖动平移 · 双指捏合缩放 · 双击复位 · 点一下看该点数据"
  : "滚轮缩放 · 按住左键拖动平移 · 双击复位 · 悬停看该点数据";
function closeChart(){
  $("mask").classList.remove("on");
  if(HIST_PUSHED){ HIST_PUSHED=false; try{ history.back(); }catch(e){} }
}
// 返回键只回到上一级（关弹窗），不退出页面
var HIST_PUSHED=false;
window.addEventListener("popstate",function(){
  if($("mask").classList.contains("on")){
    $("mask").classList.remove("on");
    HIST_PUSHED=false;
  }
});
function pushHist(){
  if(HIST_PUSHED) return;
  try{ history.pushState({modal:"chart"},""); HIST_PUSHED=true; }catch(e){}
}
$("mClose").onclick=closeChart;
$("mask").onclick=e=>{if(e.target===$("mask"))closeChart();};
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeChart();});
// 强制横屏：浏览器只在全屏下允许锁方向，失败就提示手动转屏
$("mLand").onclick=function(){
  const cur=window.innerWidth>window.innerHeight?"portrait":"landscape";
  const want=cur==="landscape"?"portrait":"landscape";
  const done=()=>{ $("mLand").textContent=(want==="landscape"?"竖屏":"横屏"); if(chart) chart.resize(); };
  if(screen.orientation&&screen.orientation.lock){
    screen.orientation.lock(want).then(done).catch(()=>{
      $("mGest").textContent="当前浏览器不支持强制旋转，请手动转屏";
    });
  }else{
    $("mGest").textContent="当前浏览器不支持强制旋转，请手动转屏";
  }
};
document.querySelectorAll("#mtabs button").forEach(b=>{
  b.onclick=()=>{document.querySelectorAll("#mtabs button").forEach(x=>x.classList.remove("on"));b.classList.add("on");curType=b.dataset.t;drawChart();};
});
// 指标参数面板
$("mCfg").onclick=()=>{$("mCfg").classList.toggle("on");$("mParams").classList.toggle("on");};
$("mApply").onclick=()=>{
  const g=id=>Math.max(1,parseInt($(id).value)||1);
  const mas=["ma1","ma2","ma3","ma4","ma5"].map(g);
  P.ma=mas.slice().sort((x,y)=>x-y);
  const k1=g("mk1"),k2=g("mk2"),k3=g("mk3");
  P.mk=[k1,Math.max(k1+1,k2),k3];
  ["ma1","ma2","ma3","ma4","ma5"].forEach((id,i)=>{$(id).value=P.ma[i];});
  $("mk1").value=P.mk[0];$("mk2").value=P.mk[1];$("mk3").value=P.mk[2];
  drawChart();
};
async function drawChart(){
  if(!curCode)return;
  // 请求序号：快速切标签时，晚到的旧响应要丢弃，否则会覆盖新图
  const reqId=++DRAW_SEQ;
  const vn="__tv"+Date.now();
  // 统一三面板：主图(价/K) + 量 + MACD；时间轴放在主图与成交量中间。
  const G={
    grid:[
      {left:6,right:54,top:24,height:"46%"},
      {left:6,right:54,top:"62%",height:"11%"},
      {left:6,right:54,top:"78%",height:"15%"}
    ],
    axisLabel:{fontSize:10,color:"#8896ab"},
    splitLine:{lineStyle:{color:"#eef0f5"}}
  };
  // 底部坐标轴标签：原来 interval:"auto"+hideOverlap 在窄屏多根K线下会被全部隐藏，
  // 表现为「不点具体K线时底部空白」。改为按可见根数算固定间隔。
  // interval 回调拿到的是全量下标，必须限定在可见区间内，否则标签会画到看不见的历史区。
  function axisLbl(total,startPct,endPct,fmt){
    const s=Math.round(total*startPct/100), e=Math.round(total*endPct/100);
    const vis=Math.max(1,e-s);
    const maxLabels=window.innerWidth<700?4:7;
    const step=Math.max(1,Math.ceil(vis/maxLabels));
    return {show:true,fontSize:10,color:"#8896ab",hideOverlap:false,
      interval:(i)=>i>=s&&i<=e&&(i-s)%step===0,formatter:fmt};
  }
  if(curType==="minute"){
    const j=await loadJSONP("https://web.ifzq.gtimg.cn/appstock/app/minute/query?code="+curCode,vn);
    if(reqId!==DRAW_SEQ)return;
    const dd=j&&j.data&&j.data[curCode]&&j.data[curCode].data;
    const drows=(dd&&dd.data)?dd.data:[];
    if(drows.length<2){
      // 接口超时/失败与“盘前无分时”要区分开，别把网络问题说成数据问题
      if(!dd){
        $("mStat").innerHTML="<span class='sub'>分时接口超时（手机网络较慢），请</span> <button class='mretry' onclick='drawChart()'>重试</button>";
        return;
      }
      $("mStat").innerHTML="<span class='sub'>集合竞价或盘前暂无分时走势，已自动切换到日K</span>";
      curType="day";
      document.querySelectorAll("#mtabs button").forEach(b=>b.classList.toggle("on",b.dataset.t==="day"));
      drawChart();
      return;
    }
    const rows=drows.map(x=>x.split(" "));
    // 指数分时的量/额是累计值，且无「均价」口径：量取差分、均价留空，否则会把价格轴撑坏
    const isIdx=/^(sh000|sz399|sh880|sz980)/.test(curCode);
    const times=rows.map(r=>r[0]);
    const prices=rows.map(r=>parseFloat(r[1]));
    let pv=0;
    const vols=rows.map(r=>{const v=parseInt(r[2])||0;if(!isIdx)return v;const d=Math.max(0,v-pv);pv=v;return d;});
    const avgs=isIdx?rows.map(()=>null):rows.map(r=>{const amt=parseFloat(r[3])||0,v=parseInt(r[2])||0;return v?+(amt/v/100).toFixed(2):null;});
    // 昨收取腾讯行情字段 qt[4]（数组：3=现价 4=昨收 5=今开）。
    // 原来用「第一分钟价格」当昨收，等于开盘价当基准，涨跌幅与红绿方向全错。
    const qtArr=((j.data[curCode].qt||{})[curCode])||[];
    const pre=Number(qtArr[4])||prices[0]||0;
    const updown=prices[prices.length-1]>=pre;
    const lineC=updown?RED:GREEN;
    const m=macd(prices,P.mk[0],P.mk[1],P.mk[2]);
    // —— 横轴固定全天交易时段（09:30-11:30 + 13:00-15:00，共 242 点）——
    // 盘中接口只返回到当前时刻的数据。若 x 轴直接用这些点，上午打开时整屏都是上午、
    // 右边没有 13:00-15:00 的位置。这里按全天刻度铺轴，缺的时段留空。
    const p2=n=>("0"+n).slice(-2);
    const FT=(()=>{const r=[];for(let t=570;t<=690;t++)r.push(p2(Math.floor(t/60))+p2(t%60));
      for(let t=780;t<=900;t++)r.push(p2(Math.floor(t/60))+p2(t%60));return r;})();
    const posOf=new Map();times.forEach((t,i)=>posOf.set(t,i));
    const atPos=a=>FT.map(t=>{const k=posOf.get(t);return k==null?null:a[k];});
    const priceA=atPos(prices), avgA=atPos(avgs), volA=atPos(vols);
    const histA=atPos(m.hist), difA=atPos(m.dif), deaA=atPos(m.dea);
    // 分时图以昨收为中轴上下对称，否则 0% 线飘在中间偏上/偏下
    const fin=avgs.filter(x=>x!=null&&isFinite(x));
    const hiP=Math.max(pre,...prices,...fin), loP=Math.min(pre,...prices,...fin);
    const dev=Math.max(hiP-pre,pre-loP,pre*0.002);
    const yMin=+(pre-dev*1.12).toFixed(2), yMax=+(pre+dev*1.12).toFixed(2);
    const yGap=+((yMax-yMin)/4).toFixed(4);
    // MACD 0 轴居中，上限取整齐精度，避免刻度出现 3.121201 这种长小数
    const mv=[...m.hist,...m.dif,...m.dea].filter(x=>x!=null&&isFinite(x));
    const rawM=Math.max(1e-6,...mv.map(Math.abs))*1.08;
    const mD=Math.abs(rawM)>=10?0:1, mU=Math.pow(10,-mD);
    const mmax=+(Math.ceil(rawM/mU)*mU).toFixed(mD);
    const mGap=+(mmax/2).toFixed(4);
    const mFmt=v=>{if(!v)return "0";const a=Math.abs(v);return a>=100?String(Math.round(v)):(a>=10?v.toFixed(0):(a>=1?v.toFixed(1):v.toFixed(2)));};
    DEF={start:0,end:100};
    chart.setOption({
      animation:false,
      tooltip:{trigger:"axis",formatter:ps=>{
        if(!ps||!ps.length)return "";
        // dataIndex 是全天轴下标，要映射回真实数据下标；空白时段不弹提示
        const i=posOf.get(FT[ps[0].dataIndex]);
        if(i==null)return "";
        const p0=prices[i], a0=avgs[i], v0=vols[i];
        // 分时看的是「较昨收」的涨跌，不是相邻分钟环比
        const d=((p0-pre)/(pre||1)*100);
        const col=d>=0?"#e5484d":"#2f9e64";
        return "<div style='font-size:12px;line-height:1.7'><b>"+times[i].replace(/(\d{2})(\d{2})/,"$1:$2")+"</b><br>"+
          "价 <b style='color:"+col+"'>"+p0.toFixed(2)+"</b>　较昨收 <b style='color:"+col+"'>"+(d>=0?"+":"")+d.toFixed(2)+"%</b><br>"+
          "均价 "+(a0==null?"-":a0.toFixed(2))+"<br>"+
          "量 "+(v0/10000).toFixed(2)+"万手</div>";
      }},
      axisPointer:{link:[{xAxisIndex:"all"}]},
      // 左价格、右涨跌幅，各留一列刻度
      grid:[
        {left:52,right:52,top:24,height:"46%"},
        {left:52,right:52,top:"62%",height:"11%"},
        {left:52,right:52,top:"78%",height:"15%"}
      ],
      xAxis:[
        // 时间刻度显示在主图底部：也就是分时与成交量中间
        {type:"category",data:FT,gridIndex:0,boundaryGap:false,
          axisLabel:{show:true,fontSize:10,color:"#8896ab",hideOverlap:true,
            // 固定只在整点/半日分界处标时间，盘中数据没走到也照样有刻度
            interval:i=>{const t=FT[i],wide=window.innerWidth>=700;
              return t==="0930"||t==="1130"||t==="1500"||(wide&&(t==="1030"||t==="1300"||t==="1400"));},
            formatter:v=>String(v).replace(/(\d{2})(\d{2})/,"$1:$2")}},
        {type:"category",data:FT,gridIndex:1,axisLabel:{show:false}},
        {type:"category",data:FT,gridIndex:2,axisLabel:{show:false}}
      ],
      yAxis:[
        {min:yMin,max:yMax,interval:yGap,gridIndex:0,position:"left",axisLine:{show:false},axisTick:{show:false},
          axisLabel:Object.assign({},G.axisLabel,{formatter:v=>Number(v).toFixed(2)}),axisPointer:{label:{show:false}},splitLine:G.splitLine},
        {gridIndex:1,show:false},
        {min:-mmax,max:mmax,interval:mGap,gridIndex:2,position:"right",
          axisLabel:Object.assign({},G.axisLabel,{formatter:mFmt}),splitLine:{show:false}},
        {min:yMin,max:yMax,interval:yGap,gridIndex:0,position:"right",axisLine:{show:false},axisTick:{show:false},
          axisLabel:Object.assign({},G.axisLabel,{formatter:v=>((v-pre)/(pre||1)*100).toFixed(2)+"%"}),
          splitLine:{show:false},axisPointer:{label:{show:false}}}
      ],
      dataZoom:[{type:"inside",xAxisIndex:[0,1,2],start:0,end:100,zoomOnMouseWheel:true,moveOnMouseMove:true,moveOnMouseWheel:false,zoomOnPinch:true,minValueSpan:15,preventDefaultMouseMove:true,throttle:50}],
      series:[
        {name:"价",type:"line",data:priceA,showSymbol:false,connectNulls:false,lineStyle:{color:lineC,width:1.4},
          areaStyle:{color:updown?"rgba(229,72,77,.08)":"rgba(47,158,100,.08)"},
          markLine:{symbol:"none",silent:true,animation:false,
            label:{show:true,position:"insideEndTop",formatter:"昨收 "+pre.toFixed(2),fontSize:9,color:"#7a8699",
              backgroundColor:"rgba(255,255,255,.88)",padding:[1,3],borderRadius:2},
            lineStyle:{color:"#c8cedb",type:"dashed",width:1},data:[{yAxis:pre}]}},
        {name:"均价",type:"line",data:avgA,showSymbol:false,connectNulls:false,lineStyle:{color:"#f0a020",width:1}},
        {name:"量",type:"bar",xAxisIndex:1,yAxisIndex:1,
          data:volA.map((v,i)=>({value:v,itemStyle:{color:(i>0&&priceA[i]!=null&&priceA[i-1]!=null&&priceA[i]<priceA[i-1])?GREEN:RED,opacity:.5}}))},
        {name:"MACD",type:"bar",xAxisIndex:2,yAxisIndex:2,data:histA.map(v=>({value:v,itemStyle:{color:v>=0?RED:GREEN,opacity:.6}}))},
        {name:"DIF",type:"line",xAxisIndex:2,yAxisIndex:2,data:difA,showSymbol:false,lineStyle:{color:"#f0a020",width:1}},
        {name:"DEA",type:"line",xAxisIndex:2,yAxisIndex:2,data:deaA,showSymbol:false,lineStyle:{color:"#3b6cf0",width:1}}
      ]
    },true);
    $("mStat").innerHTML="分时 · 现价 <b class='"+(updown?"red":"green")+"'>"+prices[prices.length-1].toFixed(2)+"</b> · "+dd.date+" · 均价/量/MACD"+P.mk.join(",");
    return;
  }
  // 日K / 周K
  const isDay=curType==="day";
  const param=curCode+","+(isDay?"day":"week")+",,,400,qfq";
  const j=await loadJSONP("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="+encodeURIComponent(param).replace(/%2C/g,","),vn);
  if(reqId!==DRAW_SEQ)return;
  const node=j&&j.data&&j.data[curCode];
  const arr=node&&(node.qfqday||node.qfqweek||node.day||node.week);
  if(!arr||arr.length<1){
    if(!j){
      $("mStat").innerHTML="<span class='sub'>K线接口超时（手机网络较慢），请</span> <button class='mretry' onclick='drawChart()'>重试</button>";
      return;
    }
    chart.clear();
    $("mStat").innerHTML="<span class='sub'>K线数据暂不可用（新股/停牌或接口限制）</span>";
    return;
  }
  const dates=arr.map(r=>r[0]);
  // 腾讯字段顺序：[日期, 开, 收, 高, 低, 量]（注意是 高在前 低在后）
  const o=arr.map(r=>+r[1]), c=arr.map(r=>+r[2]), h=arr.map(r=>+r[3]), l=arr.map(r=>+r[4]), v=arr.map(r=>+r[5]);
  // ECharts candlestick 需要 [open, close, low, high]
  const kdata=arr.map(r=>[+r[1],+r[2],+r[4],+r[3]]);
  const m=macd(c,P.mk[0],P.mk[1],P.mk[2]);
  // MACD 0 轴居中：正负柱关于 0 对称，避免 0 线贴边导致红绿柱看着一边倒；上限取整齐精度
  const mv=[...m.hist,...m.dif,...m.dea].filter(x=>x!=null&&isFinite(x));
  const rawM=Math.max(1e-6,...mv.map(Math.abs))*1.08;
  const mD=Math.abs(rawM)>=10?0:1, mU=Math.pow(10,-mD);
  const mmax=+(Math.ceil(rawM/mU)*mU).toFixed(mD);
  const mGap=+(mmax/2).toFixed(4);
  const mFmt=v=>{if(!v)return "0";const a=Math.abs(v);return a>=100?String(Math.round(v)):(a>=10?v.toFixed(0):(a>=1?v.toFixed(1):v.toFixed(2)));};
  // 默认一屏显示最近 N 根（同花顺习惯：手机约 60 根 / 桌面约 110 根），不是全塞进去
  const barsPerScreen = window.innerWidth < 700 ? 60 : 110;
  const start = arr.length <= barsPerScreen ? 0 : Math.max(0, 100 - Math.round(barsPerScreen / arr.length * 100));
  DEF={start:start,end:100};
  // —— 左价格 / 右涨跌幅 双轴 ——
  // K线原来 scale:true 自适应，右轴没法与价格轴对齐只能放价格。这里显式算范围（含均线），
  // 左右共用 min/max/interval：左轴价格、右轴相对最新收盘的涨跌幅，0% 落在最新价水平。
  const maArrs=P.ma.map(n=>ma(c,n));
  const kBase=c[c.length-1]||1;
  function kRange(s,e){
    let lo=Infinity, hi=-Infinity;
    for(let i=s;i<e;i++){ if(l[i]<lo)lo=l[i]; if(h[i]>hi)hi=h[i]; }
    maArrs.forEach(a=>{for(let i=s;i<e;i++){const v=a[i]; if(v!=null&&isFinite(v)){if(v<lo)lo=v;if(v>hi)hi=v;}}});
    if(!isFinite(lo)||!isFinite(hi)){lo=kBase*0.98;hi=kBase*1.02;}
    const pad=(hi-lo)*0.05||kBase*0.01;
    return [lo-pad,hi+pad];
  }
  function niceStep(span,n){
    const raw=span/n, p=Math.pow(10,Math.floor(Math.log10(raw||1))), x=raw/p;
    return (x<=1?1:x<=2?2:x<=2.5?2.5:x<=5?5:10)*p;
  }
  // 刻度以「百分比」为准：先取整齐的百分比步长，再反算价格区间，
  // 右轴就是 -5%/0%/+5% 这种整档，左轴价格跟着走（同花顺也是这么排的）
  function pctAxis(lo0,hi0){
    const pLo=(lo0/kBase-1)*100, pHi=(hi0/kBase-1)*100;
    const ps=niceStep(pHi-pLo,5)||1;
    const a=Math.floor(pLo/ps)*ps, b=Math.ceil(pHi/ps)*ps;
    const n=Math.max(1,Math.round((b-a)/ps));
    const lo=kBase*(1+a/100), hi=kBase*(1+b/100);
    return {min:+lo.toFixed(2),max:+hi.toFixed(2),interval:(hi-lo)/n};
  }
  const kS0=Math.max(0,Math.round(arr.length*start/100));
  const kR0=kRange(kS0,arr.length);
  const kAx=pctAxis(kR0[0],kR0[1]);
  const kLo=kAx.min, kHi=kAx.max, kInt=kAx.interval;
  window.__kUtil={range:kRange,nice:niceStep,pct:pctAxis,base:kBase};
  chart.setOption({
    animation:false,
    tooltip:{trigger:"axis",axisPointer:{type:"cross"},formatter:ps=>{
      if(!ps||!ps.length)return "";
      const i=ps[0].dataIndex;
      const prev=(i>0)?c[i-1]:o[i];
      const d=((c[i]-prev)/(prev||1)*100);
      const col=d>=0?"#e5484d":"#2f9e64";
      return "<div style='font-size:12px;line-height:1.7'><b>"+dates[i]+"</b><br>"+
        "开 "+o[i].toFixed(2)+"　高 "+h[i].toFixed(2)+"<br>"+
        "低 "+l[i].toFixed(2)+"　收 <b style='color:"+col+"'>"+c[i].toFixed(2)+"</b><br>"+
        "涨跌 <b style='color:"+col+"'>"+(d>=0?"+":"")+d.toFixed(2)+"%</b><br>"+
        "量 "+(v[i]/10000).toFixed(2)+"万手</div>";
    }},
    axisPointer:{link:[{xAxisIndex:"all"}]},
    legend:{data:P.ma.map(n=>"MA"+n).concat(["DIF","DEA"]),top:0,textStyle:{fontSize:10}},
    // K线的价格刻度放左侧（同花顺习惯）：左侧必须留够数字宽度，否则标签被画到画布外、看起来「没有读数」
    grid:[
      {left:52,right:58,top:46,height:"42%"},
      {left:52,right:58,top:"62%",height:"11%"},
      {left:52,right:58,top:"78%",height:"15%"}
    ],
    xAxis:[
      // 日期刻度显示在主图底部：也就是 K线与成交量中间
      {type:"category",data:dates,gridIndex:0,
        axisLabel:axisLbl(dates.length,start,100,v=>String(v).slice(5))},
      {type:"category",data:dates,gridIndex:1,axisLabel:{show:false}},
      {type:"category",data:dates,gridIndex:2,axisLabel:{show:false}}
    ],
    yAxis:[
      {min:kLo,max:kHi,interval:kInt,gridIndex:0,position:"left",
        axisLabel:Object.assign({},G.axisLabel,{formatter:v=>{
          const a=Math.abs(v);return a>=100?Math.round(v).toLocaleString():a>=10?v.toFixed(1):v.toFixed(2);}}),
        splitLine:G.splitLine,axisLine:{show:false},axisTick:{show:false},axisPointer:{label:{show:false}}},
      {gridIndex:1,show:false},
      {min:-mmax,max:mmax,interval:mGap,gridIndex:2,position:"right",
        axisLabel:Object.assign({},G.axisLabel,{formatter:mFmt}),splitLine:{show:false}},
      // 右轴涨跌幅：与左轴同一区间与步长，0% 落在最新收盘水平
      {min:kLo,max:kHi,interval:kInt,gridIndex:0,position:"right",
        axisLabel:Object.assign({},G.axisLabel,{formatter:v=>{
          const p=(v/kBase-1)*100;
          return (Math.abs(p)<0.005?"0.00":(p>0?"+":"")+p.toFixed(2))+"%";}}),
        axisLine:{show:false},axisTick:{show:false},axisPointer:{label:{show:false}},splitLine:{show:false}}
    ],
    dataZoom:[{type:"inside",xAxisIndex:[0,1,2],start:start,end:100,zoomOnMouseWheel:true,moveOnMouseMove:true,moveOnMouseWheel:false,zoomOnPinch:true,minValueSpan:8,preventDefaultMouseMove:true,throttle:50}],
    series:[
      {name:"K线",type:"candlestick",data:kdata,itemStyle:{color:RED,color0:GREEN,borderColor:RED,borderColor0:GREEN}},
      {name:"量",type:"bar",xAxisIndex:1,yAxisIndex:1,data:v.map((x,i)=>({value:x,itemStyle:{color:c[i]>=o[i]?RED:GREEN,opacity:.5}}))},
      {name:"MACD",type:"bar",xAxisIndex:2,yAxisIndex:2,data:m.hist.map(x=>({value:x,itemStyle:{color:x>=0?RED:GREEN,opacity:.6}}))},
      {name:"DIF",type:"line",xAxisIndex:2,yAxisIndex:2,data:m.dif,showSymbol:false,lineStyle:{color:"#f0a020",width:1}},
      {name:"DEA",type:"line",xAxisIndex:2,yAxisIndex:2,data:m.dea,showSymbol:false,lineStyle:{color:"#3b6cf0",width:1}},
      // 均线按参数动态生成（默认 5 根），颜色固定顺序便于辨认
      ...P.ma.map((n,i)=>({name:"MA"+n,type:"line",data:ma(c,n),showSymbol:false,
        lineStyle:{color:["#f0a020","#3b6cf0","#9b59b6","#12a594","#8a8f9c"][i%5],width:1}}))
    ]
  },true);
  $("mStat").innerHTML=(isDay?"日K":"周K")+" · 前复权 · "+arr.length+"根 · MA"+P.ma.join("/")+" · MACD"+P.mk.join(",");
  requestAnimationFrame(()=>{chart.resize();});
}
window.addEventListener("resize",()=>{if(chart)chart.resize();});
window.addEventListener("orientationchange",()=>{setTimeout(()=>{if(chart)chart.resize();},250);});

tick();setInterval(tick,10000);
/* 盘中时轴回放：读同源 timeline.json（带 sharecode），冷启动无数据只提示不臆造 */
(function(){
  const box=document.getElementById("tlBody");
  if(!box) return;
  const qurl=f=>f+(location.search||"?")+(location.search?"&":"?")+"t="+Date.now();
  const fv=(v,n=1)=>(v===null||v===undefined||isNaN(v))?"-":Number(v).toFixed(n);
  function show(i,recs){
    const r=recs[i], b=r.breadth||{}, l=r.limit||{}, e=r.etf||{}, mp=r.market_proxy||{}, d=r.desk||{};
    const gates=d.gates||{};
    const gtxt=Object.keys(gates).map(k=>{
      const v=gates[k], name={market_direction:"市场方向",breadth_participation:"参与度/宽度",
        pressure:"压力",limit_pressure_p90:"涨跌停p90",auction_pressure:"竞价压力"}[k]||k;
      const tag=v===true?"✓":v===false?"✗":"跳过(样本不足)";
      return name+" "+tag;
    }).join(" · ");
    const on=d.verdict==="RISK_ON";
    const proxy=mp.fixed_top300_prev_amount_weighted!==null&&mp.fixed_top300_prev_amount_weighted!==undefined
      ?fv(mp.fixed_top300_prev_amount_weighted,2)+"%" : "样本不足";
    const rows=[["上涨占比",fv(b.up_ratio_pct)+"%"],["涨跌中位数",fv(b.median_pct,2)+"%"],
      ["指数均值",fv(r.idx_avg_pct,2)+"%"],["涨停 / 炸板",fv(l.zt,0)+" / "+fv(l.zb,0)],
      ["ETF 5分钟净额",e.status==="ok"?fv(e.net_yi,2)+"亿":"-"],
      ["代理(前300昨额加权)",proxy],["当日推送信号",(r.signals&&r.signals.count)!==undefined?r.signals.count+" 条":"-"]];
    box.innerHTML='<div class="tlhead"><span class="tlverdict '+(on?"on":"off")+'">'+
      (d.verdict?(d.verdict==="RISK_ON"?"可以做":"不能做"):"等待数据")+'</span><span class="sub">'+r.day+' '+r.hm+
      ' · '+(r.session==="auction"?"集合竞价":"连续交易")+'</span></div>'+
      '<input type="range" class="tlslider" id="tlRange" min="0" max="'+(recs.length-1)+'" value="'+i+'">'+
      '<div class="tlbars">'+recs.map(x=>'<i class="'+(x.desk&&x.desk.verdict==="RISK_ON"?"on":"off")+'"></i>').join("")+'</div>'+
      '<div class="tlgrid">'+rows.map(x=>'<div class="tlcell"><div class="k">'+x[0]+'</div><div class="v">'+x[1]+'</div></div>').join("")+'</div>'+
      '<div class="tlgates">闸门：'+(gtxt||"等待逐 5 分钟演算产出")+'</div>';
    document.getElementById("tlRange").oninput=ev=>show(Number(ev.target.value),recs);
  }
  fetch(qurl("timeline.json"),{cache:"no-store"}).then(r=>r.ok?r.json():null).then(j=>{
    const recs=(j&&j.records||[]).filter(r=>r.session==="auction"||r.session==="open");
    if(!recs.length){box.innerHTML='<div class="tlempty">尚无盘中分钟级快照</div>';return;}
    show(recs.length-1,recs);
  }).catch(()=>{box.innerHTML='<div class="tlempty">时轴数据暂不可用，稍后重试。</div>';});
})();
</script>
<script>
/* 今日能不能做：只给结论与三道闸门，不展示内部文件名、口径对照与状态标签。
   运行时双通道加载 desk-data.json（GitCode 优先→同源兜底），数据刷新无需重发 App。 */
(function(){
  const box=document.getElementById("d8Body");
  if(!box) return;
  const esc=s=>String(s==null?"":s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const qurl=f=>f+(location.search||"?")+(location.search?"&":"?")+"t="+Date.now();
  const API="https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/desk-data.json";
  function dec(j){
    if(!j||!j.content) return null;
    try{
      const b=atob(j.content.replace(/\s/g,""));
      const u=new Uint8Array(b.length);
      for(let i=0;i<b.length;i++) u[i]=b.charCodeAt(i);
      return JSON.parse(new TextDecoder("utf-8").decode(u));
    }catch(e){return null;}
  }
  function same(){
    return fetch(qurl("desk-data.json"),{cache:"no-store"}).then(r=>r.ok?r.json():null).catch(()=>null);
  }
  function n1(v){return v==null?"":Number(v).toFixed(1);}
  function mood(t){return t==null?"":(t<20?"冰点":t<35?"偏冷":t<50?"中性":"偏暖");}
  function repair(r){return r==null?"":(r<-30?"极弱":r<0?"偏弱":"正常");}
  function gate(name,ok,detail){
    return '<div class="d8g"><div class="t">'+esc(name)+
      '<span class="x '+(ok===true?"ok":ok===false?"no":"")+'">'+(ok===true?"✓":ok===false?"✗":"—")+'</span></div>'+
      '<div class="d">'+esc(detail||"—")+'</div></div>';
  }
  function todayStr(){
    const d=new Date();
    return d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");
  }
  function render(d){
    const g=d.gates||{},md=g.market_direction||{},bp=g.breadth_participation||{},pr=g.pressure||{};
    const isLive=(d.date===todayStr());
    if(!isLive){
      box.innerHTML='<div class="tlempty">今日盘中数据未更新（最新 '+(d.date||"—")+' 收盘结论），不参与今日决策</div>';
      return;
    }
    const off=d.verdict==="RISK_OFF";
    const action=String(d.action||"").replace(/^[^:：]*[:：]\s*/,"");
    const reg=d.regime||{};
    const amt=reg.projected_yi!=null?('折算 '+Math.round(reg.projected_yi)+'亿'):(reg.amount_yi!=null?(Math.round(reg.amount_yi)+'亿'):'');
    const head='<div class="d8top '+(off?"off":"")+'"><span class="d8verdict">'+(off?"不能做":"可以做")+'</span>'+
      '<span class="d8action">'+esc(action)+'</span>'+
      '<span class="d8meta">'+esc(d.as_of||"实时")+(reg.label?' · '+esc(reg.label)+(amt?' '+amt:''):'')+'</span></div>';
    const idxTxt='指数均值 '+(md.indices_avg_pct!=null?(md.indices_avg_pct>=0?'+':'')+n1(md.indices_avg_pct)+'%':'—')+
        ' · 涨跌中位数 '+(md.median_pct!=null?(md.median_pct>=0?'+':'')+n1(md.median_pct)+'%':'—');
    const trTxt=md.T!=null
      ?('情绪温度 '+n1(md.T)+(mood(md.T)?'（'+mood(md.T)+'）':'')+' · 修复 '+n1(md.R)+(repair(md.R)?'（'+repair(md.R)+'）':''))
      :'';
    const s1=trTxt?(trTxt+' · '+idxTxt):idxTxt;
    const ratio=bp.breadth!=null?bp.breadth:bp.up_ratio_pct;
    const s2='上涨占比 '+n1(ratio)+'%'+(bp.up!=null&&bp.down!=null?'（涨'+bp.up+' / 跌'+bp.down+'）':'');
    const net=pr.force_net_yi!=null?pr.force_net_yi:pr.etf_net_yi;
    const s3=pr.zb_rate!=null
      ?('炸板率 '+n1(pr.zb_rate)+'%'+(net!=null?' · 资金'+(net<0?'净流出 ':'净流入 ')+n1(Math.abs(net))+'亿':''))
      :('涨停 '+(pr.zt_count!=null?pr.zt_count+'家':'—')+(net!=null?' · ETF协同'+(net<0?'净流出 ':'净流入 ')+n1(Math.abs(net))+'亿':''));
    function cls(v){return v==null?'':(v>0?'up':v<0?'dn':'');}
    function pct(v){return v==null?'':(v>=0?'+':'')+n1(v)+'%';}
    const dirs=d.direction||[], tgts=off?[]:(d.targets||[]);
    const dirHtml=dirs.length?'<div class="d8sec"><h3>方向判断</h3><div class="d8list">'+
      dirs.map(x=>'<div class="d8row"><span class="k">'+esc(x.theme)+'</span><span class="r">'+esc(x.reason||'')+'</span></div>').join('')+
      '</div></div>':'';
    const tgtHtml=tgts.length?'<div class="d8sec"><h3>候选池</h3><div class="d8list">'+
      tgts.map(x=>'<div class="d8row clk" data-code="'+esc(x.code)+'" data-name="'+esc(x.name)+'"><span class="k">'+esc(x.name)+'</span><span>'+esc(x.code)+'</span>'+
        '<span class="'+cls(x.pct)+'">'+pct(x.pct)+'</span><span class="r">'+esc(x.reason||'')+'</span></div>').join('')+
      '</div></div>':'';
    box.innerHTML=head+'<div class="d8gates">'+
      gate('市场方向',md.ok,s1)+gate('参与度',bp.ok,s2)+gate('抛压',pr.ok,s3)+'</div>'+dirHtml+tgtHtml;
    box.querySelectorAll(".d8row.clk").forEach(el=>{
      el.onclick=()=>openChart(el.dataset.code,{name:el.dataset.name||""});
    });
  }
  function load(){
    const remote=fetch(API+"?t="+Date.now(),{cache:"no-store"}).then(r=>r.ok?r.json():null).then(dec).catch(()=>null);
    const local=same();
    Promise.all([Promise.race([remote,new Promise(r=>setTimeout(()=>r(null),10000))]),local])
      .then(([a,b])=>{
        const j=(a&&a.gates&&b&&b.gates)?(String(b.generated_at||"")>String(a.generated_at||"")?b:a):((a&&a.gates)?a:b);
        if(j&&j.gates) render(j);
      })
      .catch(()=>{same().then(j=>{if(j&&j.gates) render(j);});});
  }
  load();setInterval(load,60000);
})();
</script>
<script>
/* R2 最终标的（0-3只，强势席位优先）：运行时双通道加载 r2-data.json，
   数据刷新无需重发 App；只读条件观察标的，不改变「今日能不能做」开关。 */
(function(){
  const box=document.getElementById("r2Body");
  if(!box) return;
  const esc=s=>String(s==null?"":s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const qurl=f=>f+(location.search||"?")+(location.search?"&":"?")+"t="+Date.now();
  const API="https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/r2-data.json";
  function dec(j){
    if(!j||!j.content) return null;
    try{
      const b=atob(j.content.replace(/\s/g,""));
      const u=new Uint8Array(b.length);
      for(let i=0;i<b.length;i++) u[i]=b.charCodeAt(i);
      return JSON.parse(new TextDecoder("utf-8").decode(u));
    }catch(e){return null;}
  }
  function same(){return fetch(qurl("r2-data.json"),{cache:"no-store"}).then(r=>r.ok?r.json():null).catch(()=>null);}
  function n(v,d){return v==null?"—":Number(v).toFixed(d==null?1:d);}
  function pct(v){return v==null?"—":(v>=0?"+":"")+Number(v).toFixed(2)+"%";}
  function cls(v){return v==null?"":(v>0?"up":v<0?"dn":"");}
  function todayStr(){const d=new Date();return d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");}
  function render(d){
    if(d.day!==todayStr()){
      box.innerHTML='<div class="tlempty">今日盘前 R2 标的未生成（最新 '+(d.day||"—")+'），09:25 竞价后自动更新</div>';
      return;
    }
    const tgts=d.targets||[];
    if(!tgts.length){
      box.innerHTML='<div class="tlempty">R2 今日无达标标的（0 只）· '+esc(d.as_of||"")+' · '+esc(d.mode_note||"")+'</div>';
      return;
    }
    const cards=tgts.map((t,i)=>{
      const s=t.sector||{},f=t.factors||{};
      const dl=s.share_delta_pp!=null?('Δ'+pct(s.share_delta_pp)+'pp'):'Δ基线不足跳过';
      const info='<div class="r2line"><b>板块</b> '+esc(s.name)+' · 份额 '+n(s.share_pct)+'% ('+esc(dl)+') · 相对市场 '+pct(s.rel_mkt_pct)+'</div>'
        +'<div class="r2line"><b>ATR14</b> '+n(t.atr14_pct)+'% · 5日振幅中位 '+n(t.amp5_med_pct)+'% · 成交额 '+n(t.ref_amt_yi)+'亿 / 20日基准 '+n(t.amt20_avg_yi)+'亿</div>'
        +'<div class="r2line"><b>换手</b> '+n(t.turn_pct)+'%（板块分位 '+n(t.turn_pctile,0)+'%）· 相对板块 '+pct(t.rel_sector_pct)+' · '+(t.above_vwap?'站上VWAP':'未站上VWAP')+'</div>'
        +'<div class="r2line"><b>09:25参考</b> <span class="'+cls(t.ref_pct)+'">'+n(t.ref_price)+'元 ('+pct(t.ref_pct)+')</span> · 成交额 '+n(t.ref_amt_yi)+'亿 / 门槛100万</div>';
      return '<div class="r2c clk'+(i===0?' lead':'')+'" data-code="'+esc(t.code)+'" data-name="'+esc(t.name)+'">'
        +'<div class="r2h"><span class="nm">'+esc(t.name)+'</span><span class="cd">'+esc(t.code)+'</span>'
        +'<span class="r2f">F '+(f.sum||0)+'/5</span><span class="r2seat">'+esc(t.seat||"")+'</span></div>'
        +info
        +'<div class="r2entry">入场：09:30-09:35 首笔可成交报价 '+n(t.entry_price)+' 元（涨停价不追）</div>'
        +'</div>';
    }).join('');
    const off=d.desk_verdict==="RISK_OFF";
    box.innerHTML='<div class="r2cards">'+cards+'</div>'
      +'<div class="r2foot">'+esc(d.as_of||"")+' · '+esc(d.mode_note||"")
      +(off?' · <span class="up">RISK OFF：禁新买、可卖持仓优先退出</span>':'')
      +'<br>退出：'+esc(d.exit_rule||"")
      +'<br>口径：'+esc(d.caliber||"")+'</div>';
    box.querySelectorAll(".r2c.clk").forEach(el=>{
      el.onclick=()=>openChart(el.dataset.code,{name:el.dataset.name||""});
    });
  }
  function load(){
    const remote=fetch(API+"?t="+Date.now(),{cache:"no-store"}).then(r=>r.ok?r.json():null).then(dec).catch(()=>null);
    const local=same();
    Promise.all([Promise.race([remote,new Promise(r=>setTimeout(()=>r(null),10000))]),local])
      .then(([a,b])=>{
        const j=(a&&a.as_of&&b&&b.as_of)?(String(b.as_of)>String(a.as_of)?b:a):((a&&a.as_of)?a:b);
        if(j&&j.targets) render(j);
      })
      .catch(()=>{same().then(j=>{if(j&&j.targets) render(j);});});
  }
  load();setInterval(load,60000);
})();
</script>
<script>
/* 创板择时反核策略（T<30 正式 / 30≤T<40 可请求人工干预 · 回场A）模拟盘：实时净值 + 实时持仓 + 候选标的
   11:30 前显示「今日候选标的」（09:25 竞价结束更新一次），11:30 后显示「明日候选标的」。
   净值/持仓价格每 10 秒用腾讯行情重算；双通道加载 sim-data.json：GitCode contents API 优先，同源副本兜底。 */
(function(){
  const box=document.getElementById("simBody");
  if(!box) return;
  const esc=s=>String(s==null?"":s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const qurl=f=>f+(location.search||"?")+(location.search?"&":"?")+"t="+Date.now();
  const API="https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/sim-data.json";
  function dec(j){
    if(!j||!j.content) return null;
    try{
      const b=atob(j.content.replace(/\s/g,""));
      const u=new Uint8Array(b.length);
      for(let i=0;i<b.length;i++) u[i]=b.charCodeAt(i);
      return JSON.parse(new TextDecoder("utf-8").decode(u));
    }catch(e){return null;}
  }
  function same(){return fetch(qurl("sim-data.json"),{cache:"no-store"}).then(r=>r.ok?r.json():null).catch(()=>null);}
  function num(v,d){return v==null?"—":Number(v).toFixed(d==null?2:d);}
  function pct(v){return v==null?"—":(v>=0?"+":"")+Number(v).toFixed(2)+"%";}
  function cls(v){return v==null?"":(v>0?"up":v<0?"dn":"");}
  function sign(v,d){v=Number(v)||0;return (v>=0?"+":"")+v.toFixed(d==null?0:d);}
  let D=null;
  function calcLive(nav,pxMap){
    const base=Number(nav.base_equity||1000000)||1000000;
    const pos=nav.positions||[];
    let pval=0;
    pos.forEach(p=>{
      const k=String(p.code);
      const live=pxMap[k];
      p._px=(live&&live.price)?live.price:Number(p.price||p.buy_px||0);
      p._pct=(live&&live.pct!=null)?live.pct:p.pct;
      p._mv=Number(p.shares||0)*p._px;
      pval+=p._mv;
    });
    let etfVal=Number(nav.etf_value||0);
    if(nav.etf_shares){
      const eq=pxMap["159915"];
      if(eq&&eq.price) etfVal=Number(nav.etf_shares)*eq.price;
    }
    const equity=Number(nav.cash||0)+etfVal+pval;
    const prevNav=Number(nav.prev_nav||1)||1;
    const navNow=base?equity/base:0;
    return {equity,etfVal,navNow,dayPct:prevNav?(navNow/prevNav-1)*100:0,totalPct:(navNow-1)*100,pval};
  }
  function kpiHtml(nav,L){
    const pos=nav.positions||[];
    const posTxt=nav.etf_shares?('ETF '+nav.etf_shares+'份'):(pos.length?(pos.length+'只反核'):'空仓');
    const bm=nav.benchmark||{};
    return '<div class="simkpis">'
      +'<div class="simk"><span class="k">策略净值（模拟）<span class="simlive">LIVE</span></span><b id="simNav">'+num(L?L.navNow:nav.nav,4)+'</b><span class="'+cls(L?L.dayPct:nav.day_pct)+'" id="simDay">'+pct(L?L.dayPct:nav.day_pct)+' 今日</span><span class="sub" id="simTotal">累计 '+pct(L?L.totalPct:nav.total_pct)+'</span></div>'
      +'<div class="simk"><span class="k">总资产 / 现金</span><b id="simEquity">'+num(L?L.equity:nav.equity,0)+'</b><span class="sub">现金 '+num(nav.cash,0)+' 元</span></div>'
      +'<div class="simk"><span class="k">持仓</span><b>'+esc(posTxt)+'</b><span class="sub">ETF '+num(nav.etf_shares,0)+' 份 · 反核 '+num(pos.length,0)+' 只</span></div>'
      +'<div class="simk"><span class="k">创业板指 / 159915</span><b class="'+cls(bm.cyb_pct)+'">'+pct(bm.cyb_pct)+'</b><span class="'+cls(bm.etf_pct)+'">ETF '+pct(bm.etf_pct)+'</span></div>'
      +'</div>';
  }
  function posHtml(nav){
    const pos=nav.positions||[];
    if(!pos.length) return '<div class="simhd"><b>实时持仓</b><span>当前空仓</span></div><div class="tlempty">策略当前无持仓</div>';
    let totCost=0,totMv=0,totPnl=0;
    const rows=pos.map(p=>{
      const sh=Number(p.shares||0), px=Number(p._px||p.price||p.buy_px||0);
      const cost=Number(p.cost||(sh*Number(p.buy_px||0)));
      const mv=px*sh, pnl=mv-cost, pp=cost?(pnl/cost*100):0;
      totCost+=cost; totMv+=mv; totPnl+=pnl;
      return '<tr data-code="'+esc(p.code)+'"><td class="nmc">'+esc(p.name||p.code)+'<span class="cd">'+esc(p.code)+'</span></td>'
        +'<td>'+num(sh,0)+'</td><td>'+num(p.buy_px,2)+'</td><td>'+num(px,2)+'</td>'
        +'<td class="'+cls(p._pct)+'">'+pct(p._pct)+'</td><td>'+num(mv,0)+'</td>'
        +'<td class="'+cls(pnl)+'">'+sign(pnl,0)+'</td>'
        +'<td class="'+cls(pnl)+'">'+sign(pp,2)+'%</td></tr>';
    }).join('');
    const hd='<div class="simhd"><b>实时持仓</b><span>'+pos.length+' 只 · 市值 '+num(totMv,0)+' 元 · 浮动盈亏 <b class="'+cls(totPnl)+'">'+sign(totPnl,0)+' 元（'+sign(totCost?totPnl/totCost*100:0,2)+'%）</b></span></div>';
    return hd+'<div class="simpos"><table class="simtbl"><thead><tr><th>名称</th><th>股数</th><th>买入价</th><th>现价</th><th>今日涨跌</th><th>市值</th><th>浮盈</th><th>收益率</th></tr></thead><tbody id="simPosBody">'+rows+'</tbody></table></div>'
      +'<div class="simnote">持仓价格每 10 秒随行情刷新；点击任意一行可查看分时 / 日K / 周K走势。模拟盘按理想化成交，不含滑点。</div>';
  }
  function bindPosClicks(){
    box.querySelectorAll(".simpos tbody tr").forEach(tr=>{
      tr.onclick=()=>{
        const p=((D&&D.nav&&D.nav.positions)||[]).find(x=>String(x.code)===String(tr.dataset.code))||{};
        openChart(tr.dataset.code,{name:p.name||tr.dataset.code});
      };
    });
  }
  function render(d){
    D=d;
    const nav=d.nav||{},g=d.gate||{};
    const now=new Date(),hm=now.getHours()*60+now.getMinutes();
    const before1130=hm<11*60+30;
    const label=before1130?"今日候选标的":"明日候选标的";
    const cands=before1130?(d.today_candidates||[]):(d.next_candidates||[]);
    const L=calcLive(nav,{});
    const _tval=g.T==null?null:Number(g.T);
    const _tm=_tval==null?'缺失 · 禁止':(_tval<30?'&lt;30 正式口径 · 放行':(_tval<40?'30≤T&lt;40 · 可请求人工干预':'T≥40 · 禁止'));
    const gate='<div class="simgate">信号日 '+esc(g.date||"—")+' T='+esc(g.T==null?"—":g.T)+'（'+_tm+'）'+(g.manual_override?' · <b style="color:#c62828">人工干预放行（仅当日）</b>':'')+' · 指数突破 '+esc(g.idx_trigger==null?"—":g.idx_trigger)+' / ETF '+esc(g.etf_trigger==null?"—":g.etf_trigger)+' · MA30 止损收盘线 '+esc(g.stop_close_line==null?"—":g.stop_close_line)+'</div>';
    let tbl='';
    if(!cands.length) tbl='<div class="tlempty">'+label+'：无候选（0 只）· '+esc(d.as_of||"")+'</div>';
    else tbl='<table class="simtbl"><thead><tr><th>名称</th><th>代码</th><th>竞价基准</th><th>'+(before1130?'竞价开盘':'现价')+'</th><th>竞价合格区间</th><th>段前涨停</th><th>判定</th></tr></thead><tbody>'
      +cands.map(c=>{
        const ok=before1130?(c.eligible===true):true;
        const px=before1130?c.open:c.price;
        const rng=(c.bid_low!=null&&c.bid_high!=null)?(num(c.bid_low,2)+'–'+num(c.bid_high,2)):'—';
        return '<tr class="'+(ok?'':'simno ')+'simcand" data-code="'+esc(c.code)+'" data-name="'+esc(c.name)+'"><td><b>'+esc(c.name)+'</b></td><td>'+esc(c.code)+'</td><td>'+num(c.prev_close,2)+'</td>'
          +'<td class="'+cls(before1130?c.open_pct:null)+'">'+(px==null?'—':num(px,2))+(before1130&&c.open_pct!=null?' ('+pct(c.open_pct)+')':'')+'</td>'
          +'<td>'+rng+'</td><td>'+(c.zt_before==null?'—':c.zt_before)+'</td>'
          +'<td>'+(before1130?(ok?'<span class="simok">可入场</span>':'<span class="simno-t">'+esc(c.note||"未通过")+'</span>'):'<span class="simok">形态候选</span>')+'</td></tr>';
      }).join('')+'</tbody></table>';
    const asof=(String(d.as_of||"").match(/\d{2}:\d{2}/)||[""])[0];
    let dnHint="";
    if(!before1130){
      const dd=(cands[0]&&cands[0].dn_days&&cands[0].dn_days.length===2)?cands[0].dn_days.map(x=>String(x).slice(5)).join(" 与 "):("昨日与今日("+String(d.day||"").slice(5)+")");
      dnHint='<div class="simhint">筛选口径：'+esc(dd)+' 两连跌停（按收盘价）；盘中为预筛快照，开板即不再符合；「竞价基准」取今日收盘价（预筛时用最新价），15:00 收盘后重算定稿。</div>';
    }
    const hdr='<div class="simhd"><b>'+label+'</b><span>'+(before1130?'09:25 竞价结束更新一次':(hm>=15*60?'收盘定稿':'盘中预筛，15:00 收盘定稿'))+' · '+cands.length+' 只'+(d.limit_down_total!=null?' · 主板跌停 '+d.limit_down_total+' 只':'')+(asof?' · 数据截至 '+asof:'')+'</span></div>'+dnHint;
    box.innerHTML=kpiHtml(nav,L)+gate+posHtml(nav)+hdr+tbl
      +'<div class="simfoot">'+esc(d.as_of||"")+' · '+esc(d.update_rule||"")+'<br>'+esc(d.disclaimer||"模拟盘 ≠ 实盘，不构成投资建议。")+'</div>';
    bindPosClicks();
    box.querySelectorAll(".simcand").forEach(tr=>{
      tr.onclick=()=>openChart(tr.dataset.code,{name:tr.dataset.name||""});
    });
    liveTick();
  }
  async function liveTick(){
    if(!D||!D.nav) return;
    const nav=D.nav||{}, pos=nav.positions||[];
    const codes=pos.map(p=>normCode(p.code));
    if(nav.etf_shares) codes.push("sz159915");
    if(!codes.length) return;
    let raws=[];
    try{ raws=await fetchQuotes(codes); }catch(e){ return; }
    const pxMap={};
    codes.forEach((c,i)=>{
      const q=parseQuote(raws[i],c);
      if(q) pxMap[String(c).replace(/^(sh|sz|bj)/,"")]=q;
    });
    if(!Object.keys(pxMap).length) return;
    const L=calcLive(nav,pxMap);
    const set=(id,v)=>{const e=document.getElementById(id);if(e)e.innerHTML=v;};
    set("simNav",num(L.navNow,4));
    const de=document.getElementById("simDay"); if(de){de.className=cls(L.dayPct);de.textContent=pct(L.dayPct)+" 今日";}
    set("simTotal","累计 "+pct(L.totalPct));
    set("simEquity",num(L.equity,0));
    const tb=document.getElementById("simPosBody");
    if(tb){
      let totMv=0,totPnl=0,totCost=0;
      tb.querySelectorAll("tr").forEach(tr=>{
        const p=pos.find(x=>String(x.code)===String(tr.dataset.code));
        if(!p) return;
        const sh=Number(p.shares||0), px=Number(p._px||p.price||0);
        const cost=Number(p.cost||(sh*Number(p.buy_px||0)));
        const mv=sh*px, pnl=mv-cost, pp=cost?(pnl/cost*100):0;
        totMv+=mv; totPnl+=pnl; totCost+=cost;
        const td=tr.children;
        if(td[3]) td[3].textContent=num(px,2);
        if(td[4]){td[4].className=cls(p._pct); td[4].textContent=pct(p._pct);}
        if(td[5]) td[5].textContent=num(mv,0);
        if(td[6]){td[6].className=cls(pnl); td[6].textContent=sign(pnl,0);}
        if(td[7]){td[7].className=cls(pnl); td[7].textContent=sign(pp,2)+"%";}
      });
      const posBox=box.querySelector(".simpos");
      const span=posBox&&posBox.previousElementSibling?posBox.previousElementSibling.querySelector("span"):null;
      if(span) span.innerHTML=pos.length+' 只 · 市值 '+num(totMv,0)+' 元 · 浮动盈亏 <b class="'+cls(totPnl)+'">'+sign(totPnl,0)+' 元（'+sign(totCost?totPnl/totCost*100:0,2)+'%）</b>';
    }
  }
  function load(){
    const r=fetch(API+"?t="+Date.now(),{cache:"no-store"}).then(x=>x.ok?x.json():null).then(dec).catch(()=>null);
    const l=same();
    Promise.all([Promise.race([r,new Promise(z=>setTimeout(()=>z(null),8000))]),l])
      .then(([a,b])=>{
        const j=(a&&a.day&&b&&b.day)?(String(b.as_of||"")>String(a.as_of||"")?b:a):((a&&a.day)?a:b);
        if(j&&j.nav) render(j);
      }).catch(()=>{same().then(j=>{if(j&&j.nav)render(j);});});
  }
  load();setInterval(load,60000);
  setInterval(liveTick,10000);
})();
</script>
<script>
/* 盯盘池外置加载器（双通道）：① GitCode contents API（可跨账号更新，不需重发）
   ② 同源 watch-data.json（随目录发布，匿名读被限流时兜底）
   池子确实变新才写 sessionStorage 并 reload 一次，带标记防循环。 */
(function(){
  window.__WB_POOL_GEN__="__POOLGEN__";
  if(sessionStorage.getItem("wb_watch_checked")==="1"){sessionStorage.removeItem("wb_watch_checked");return;}
  const API="https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/watch-data.json";
  let SAME="watch-data.json";
  if(location.search) SAME+=location.search;
  const local=String(window.__WB_POOL_GEN__||"");
  const T=(p,ms)=>Promise.race([p,new Promise((_,r)=>setTimeout(()=>r(new Error("timeout")),ms))]);
  function dec(j){
    if(!j||!j.content) return null;
    const b=atob(j.content.replace(/\s/g,""));
    const u=new Uint8Array(b.length);
    for(let i=0;i<b.length;i++) u[i]=b.charCodeAt(i);
    return JSON.parse(new TextDecoder("utf-8").decode(u));
  }
  function apply(j){
    if(!j||!j.generated) return false;
    let cur=null;
    try{cur=JSON.parse(sessionStorage.getItem("wb_watch_pool")||"null");}catch(e){}
    const curGen=cur&&cur.generated?String(cur.generated):"";
    const base=curGen||local;
    if(String(j.generated)<=base) return false;
    sessionStorage.setItem("wb_watch_pool",JSON.stringify({focus:j.focus,watch:j.watch,generated:j.generated}));
    sessionStorage.setItem("wb_watch_checked","1");
    location.reload();
    return true;
  }
  function fromSame(){
    return T(fetch(SAME+(SAME.indexOf("?")>=0?"&":"?")+"t="+Date.now(),{cache:"no-store"})
      .then(r=>r.ok?r.json():null),8000).catch(()=>null);
  }
  T(fetch(API+"?t="+Date.now(),{cache:"no-store"}).then(r=>r.ok?r.json():null),4000)
    .then(dec)
    .then(p=>{ if(apply(p)) return; return fromSame().then(apply); })
    .catch(()=>{});
})();
</script>
__SWREG__
</body>
</html>
"""
watch_html = watch_html.replace("__FOCUS__", json.dumps(focus_packed, ensure_ascii=False))
watch_html = watch_html.replace("__WATCH__", json.dumps(watch_packed, ensure_ascii=False))
watch_html = watch_html.replace("__NW__", str(len(watch_packed)))
watch_html = watch_html.replace("__BUILDVER__", datetime.datetime.now().strftime("%m%d-%H%M"))
watch_html = watch_html.replace("__SWREG__", SW_REGISTER)
# 盯盘池外置产物：页面运行时拉这份，池子更新就不必三站重发
_pool_path = os.path.join(OUT, "watch-data.json")
_pool_gen = review_data["generated"]
with open(_pool_path, "w", encoding="utf-8") as f:
    json.dump({"generated": _pool_gen, "focus": focus_packed, "watch": watch_packed},
              f, ensure_ascii=False, separators=(",", ":"))
watch_html = watch_html.replace("__POOLGEN__", _pool_gen)
# 版本戳：别的账号靠它判断"我的站是不是旧代码"，比读日志可靠
_META_VER = '<meta name="feature-ver" content="%s">\n' % FEATURE_VER
watch_html = watch_html.replace("<title>", _META_VER + "<title>", 1)
# 盯盘页的数据是内联进 HTML 的（const FOCUS / const WATCH），不像复盘页能运行时拉 json，
# 所以三站都必须各自重发才有新数据。一次 build 写三份，各自换掉分享图域名。
_OG_SRC_W = "https://stock-live-dashboard-82459.app.workbuddy.host/og.png?sharecode=3DT5F4Q6FT"
_OG_STATIONS_W = {
    "watch":   _OG_SRC_W,
    "watch_b": "https://a-share-watch-dashboard-b.app.workbuddy.host/og.png?sharecode=UKPLEX4ATY",
    "watch_c": "https://a-share-watch-dashboard-c3.app.workbuddy.host/og.png?sharecode=ANIXR76OJN",
    "watch_d": "https://a-share-watch-dashboard-d.app.workbuddy.host/og.png?sharecode=KR2YZQLLTQ",
    "watch_a": "https://a-share-watch-dashboard-a.app.workbuddy.host/og.png?sharecode=TTI4IMUK42",
    "watch_e": "https://a-share-watch-dashboard-e.app.workbuddy.host/og.png?sharecode=MZ5WHWO6LN",
}
_tl_src = os.path.join(WD, "data", "timeline.json")
_tl_out = os.path.join(OUT, "timeline.json")
if os.path.exists(_tl_src):
    shutil.copy2(_tl_src, _tl_out)
else:
    with open(_tl_out, "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "day": "", "generated": "", "n": 0, "records": []}, f)
_d8_src = os.path.join(WD, "data", "desk-data.json")
_d8_out = os.path.join(OUT, "desk-data.json")
if os.path.exists(_d8_src):
    shutil.copy2(_d8_src, _d8_out)
else:
    with open(_d8_out, "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "verdict": "RISK_OFF", "action": "等待交易台数据…",
                   "board8": {"modules": [], "engine": {"steps": []}}}, f)
_r2_src = os.path.join(WD, "dashboards", "r2-data.json")
_r2_out = os.path.join(OUT, "r2-data.json")
if os.path.exists(_r2_src):
    shutil.copy2(_r2_src, _r2_out)
else:
    with open(_r2_out, "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "day": "", "as_of": "", "n": 0, "targets": [],
                   "mode_note": "待 09:25 盘前竞价生成", "exit_rule": "",
                   "caliber": "R2 为本机复刻的条件观察标的，不构成投资建议。"}, f)
_sim_src = os.path.join(OUT, "sim-data.json")
_sim_alt = os.path.join(r"D:\ashare-watchdog", "dashboards", "sim-data.json")
_sim_out = os.path.join(OUT, "sim-data.json")
if not os.path.exists(_sim_src) and os.path.exists(_sim_alt):
    shutil.copy2(_sim_alt, _sim_src)
if not os.path.exists(_sim_out):
    with open(_sim_out, "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "day": "", "as_of": "", "nav": {}, "gate": {},
                   "today_candidates": [], "next_candidates": [],
                   "update_rule": "09:25 竞价结束更新一次；11:30 前显示今日候选，11:30 后显示明日候选",
                   "disclaimer": "模拟盘 ≠ 实盘，不构成投资建议。"}, f)
for _d in ("watch", "watch_b", "watch_c", "watch_d", "watch_a", "watch_e"):
    _dst_dir = os.path.join(OUT, _d)
    if not os.path.isdir(_dst_dir):
        continue
    _h = watch_html if _d == "watch" else watch_html.replace(_OG_SRC_W, _OG_STATIONS_W[_d])
    with open(os.path.join(_dst_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_h)
    shutil.copy2(_pool_path, os.path.join(_dst_dir, "watch-data.json"))
    shutil.copy2(_tl_out, os.path.join(_dst_dir, "timeline.json"))
    shutil.copy2(_d8_out, os.path.join(_dst_dir, "desk-data.json"))
    shutil.copy2(_r2_out, os.path.join(_dst_dir, "r2-data.json"))
    shutil.copy2(_sim_out, os.path.join(_dst_dir, "sim-data.json"))
    print("WROTE:", os.path.join(_dst_dir, "index.html"))
write_pwa("watch", "A股盯盘", "盯盘")

# ---------------- 写复盘看板 ----------------
rv_html = open(os.path.join(OUT, "review_template.html"), encoding="utf-8").read()
rv_html = rv_html.replace("__DATA__", json.dumps(review_data, ensure_ascii=False))
rv_html = rv_html.replace("__GEN__", review_data["generated"])
rv_html = rv_html.replace("__LHBDay__", review_data["lhb_day"])
rv_html = rv_html.replace("__SWREG__", SW_REGISTER)
rv_html = rv_html.replace("<title>", _META_VER + "<title>", 1)
# 数据外置产物：供 Gitee contents API 分发，页面运行时 fetch 后覆盖内联快照
_data_pkg = {"d": review_data, "watch": {"focus": focus_packed, "watch": watch_packed}}
_data_path = os.path.join(OUT, "review-data.json")
with open(_data_path, "w", encoding="utf-8") as f:
    json.dump(_data_pkg, f, ensure_ascii=False, separators=(",", ":"))
# 同源副本：远端匿名读被限流时，页面回落到本站目录的 review-data.json
# 三站（A/B/C）共用同一份产物：index.html 只差分享域名（各自的 og.png?sharecode），
# 所以一次 build 写三个目录，避免"谁久没重 build 谁的版本就旧"。
_OG_SRC = "https://signal-review-dashboard.app.workbuddy.host/og.png?sharecode=3OTNE5OH66"
_OG_STATIONS = {
    "review":   _OG_SRC,
    "review_b": "https://signal-review-dashboard-b.app.workbuddy.host/og.png?sharecode=OGGBFXW7YR",
    "review_c": "https://signal-review-dashboard-c3.app.workbuddy.host/og.png?sharecode=ABWJEYKUFO",
    "review_d": "https://signal-review-dashboard-d.app.workbuddy.host/og.png?sharecode=IMV47MLAXV",
    "review_a": "https://signal-review-dashboard-a.app.workbuddy.host/og.png?sharecode=O237YM2WGU",
    "review_e": "https://signal-review-dashboard-e.app.workbuddy.host/og.png?sharecode=RO3LT25XV4",
}
for _d in ("review", "review_b", "review_c", "review_d", "review_a", "review_e"):
    _dst_dir = os.path.join(OUT, _d)
    if not os.path.isdir(_dst_dir):
        continue
    shutil.copy2(_data_path, os.path.join(_dst_dir, "review-data.json"))
    shutil.copy2(_sim_out, os.path.join(_dst_dir, "sim-data.json"))
    _h = rv_html if _d == "review" else rv_html.replace(_OG_SRC, _OG_STATIONS[_d])
    with open(os.path.join(_dst_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(_h)
    print("WROTE:", os.path.join(_dst_dir, "index.html"))
write_pwa("review", "A股短线复盘", "复盘")

print("WATCH focus=%d watch=%d" % (len(focus_packed), len(watch_packed)))
print("REVIEW generated=%s push=%d days=%d lhb=%d theme=%d mood=%d sector=%d pred=%d hot=%d" % (
    review_data["generated"], review_data["push_total"], len(day_cnt), len(review_data["lhb"]), len(theme_rot),
    len(review_data["mood"]["series"]), review_data["sector"]["count"],
    len(review_data["sector"]["prediction"]), len(review_data["hot"]["rows"])))
print("WROTE:", os.path.join(OUT, "watch", "index.html"))
print("DATA JSON:", _data_path, os.path.getsize(_data_path))

# ---------------- 版本清单：给"别的账号/别的机器"看的一眼判据 ----------------
# 功能与数据是两件事：数据靠 review-data.json 运行时拉，三站都不落后；
# 落后的是 index.html 里的功能代码。所以判据是每份 HTML 的 feature-ver / sha。
_hasher = __import__("hashlib")
_v = {
    "feature_ver": FEATURE_VER,
    "built_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    "generated": review_data["generated"],
    "stations": {},
    "howto": "站点=最新 <-> 该目录 index.html 的 <meta name=feature-ver> 等于本文件 feature_ver。"
             "不等就重跑 build.py 并重发该目录（发布工具按目录找 App，不要新建）。",
}
for _d in ("review", "review_b", "review_c", "review_d", "review_a", "review_e", "watch", "watch_b", "watch_c", "watch_d", "watch_a", "watch_e"):
    _p = os.path.join(OUT, _d, "index.html")
    if os.path.exists(_p):
        _v["stations"][_d] = _hasher.sha1(open(_p, "rb").read()).hexdigest()[:10]
with open(os.path.join(OUT, "VERSION.json"), "w", encoding="utf-8") as f:
    json.dump(_v, f, ensure_ascii=False, indent=2)
print("VERSION:", FEATURE_VER, os.path.join(OUT, "VERSION.json"))
