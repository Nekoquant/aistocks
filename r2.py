"""R2 最终标的（0-3 只，强势席位优先）—— 一路向北 R2 界面的本机复刻（v2 口径修正版）。

口径来源：2026-12-24 一路向北upupup「R2 最终标的」界面截图（11:37 发布）。
忠实复刻的部分：
  - 最多 3 只，第 1 只「盘中强势席位」，其余「盘中竞争席位」；
  - 字段：板块/成交额份额/Δ/相对市场、ATR14、5日振幅中位、成交额/20日基准、
    换手率(板块分位)/相对板块、参考价与成交额(门槛100万)、实时价/VWAP/
    站上VWAP/相对板块、五项 0/1 因子与合计；
  - 入场：09:30-09:35 首笔可成交报价 = 参考价 x 1.005，涨停价不追；
  - 退出：下一交易日 09:30 起竞价退出或报价退出；RISK OFF 触发时所有可卖持仓
    优先退出、禁新买；跌停无买/停牌记录未退出并顺延。

v2 相对 v1 的四处口径修正（2026-12-24 复盘，v1 导致「他推的票本机全部过不了」）：
  1. 板块源：新浪 157 概念板块 → 同花顺个股 F10「所属概念」（常规+新兴）。
     他卡片上的「新能源汽车 / 新型工业化 / 比亚迪概念」都不在新浪 157 名单里，
     v1 因 `if not ss: continue` 把他的三只全部判成「无板块归属」剔除。
  2. 门槛 100 万：v1 拿「竞价成交额」去过门槛（峰岹 48 万、嵘泰 82 万被剔），
     他卡片上的「成交额 44169 万 / 门槛 100 万」是**当日累计成交额**。
     v2 盘前用昨日成交额、盘中用当日累计成交额过门槛，竞价额降级为 F3 因子。
  3. 候选预排序：v1 按竞价成交额排序（选出粤宏远A/太极股份/思源电气这类
     高换手大额游资票），v2 改为「板块强度 + 相对板块」排序，不看竞价额大小。
  4. rel_sector_pct：v1 少减 100（输出 +106.5 这类废数），v2 修正为
     个股涨幅 - 板块涨幅。

我方口径声明（不冒充其源码）：
  - F1~F5 为本机可实时取数重构的五项布尔因子，定义见输出 factor_defs；
    其卡片三只均为 F1=1 F2=1 F3=0 F4=0 F5=1（合计 3/5），本机以「合计>=3」为闸门；
  - 板块份额 Δ 对 20 日基线需逐日积累，不足 20 日显式 insufficient 跳过，
    F1 降级为「板块份额排名 + 相对市场强度」；
  - 盘前模式(09:20-09:40)参考价=集合竞价开盘价；盘中模式参考价=实时价；
  - 其卡片「09:25 竞价」一栏实为发布时实时价（11:37 的 231.40=+8.72%，而真实
    竞价为 215.22=+1.11%），并注明「盘中参考价=发布时实时价，无竞价」——
    即他的 R2 是**盘中滚动**口径，不是 09:25 盘前口径；
  - R2 只输出「条件入场观察标的」，不改变 desk.py 的 RISK ON/OFF。

用法：
  python r2.py --capture [--print] [--no-push]   # 抓当前快照生成 R2（live_amt.py 盘前自动调用）
  python r2.py --print                            # 打印当前 data/r2.json 摘要
输出：data/r2.json、dashboards/r2-data.json（并增量推看板数据通道）
"""
import argparse
import concurrent.futures
import datetime
import json
import math
import os
import statistics
import sys
import time

import timeline as T

HERE = os.path.dirname(os.path.abspath(__file__))
CST = T.CST
R2_PATH = os.path.join(HERE, "data", "r2.json")
DASH_DIR = os.path.join(HERE, "dashboards")
DASH_PATH = os.path.join(DASH_DIR, "r2-data.json")
SHARE_BASE = os.path.join(HERE, "data", "sector_share_baseline.json")
CONCEPT_CACHE = os.path.join(HERE, "data", "em_boards.json")
CONCEPT_CACHE_THS = os.path.join(HERE, "data", "ths_concepts.json")

H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/",
     "Accept-Encoding": "identity"}
QT = "https://qt.gtimg.cn/q="
QDK = ("https://quotes.sina.cn/cn/api/json_v2.php/"
       "CN_MarketDataService.getKLineData?symbol=%s&scale=240&ma=no&datalen=25")
EMDK = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
        "?secid=%d.%s&fields1=f1,f2&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=1&end=20500101&lmt=25")

MIN_AMT = 1e6             # 100 万成交额门槛（与卡片一致；盘前用昨日成交额）
LAST_RESULTS = []         # 最近一次 select 的全部通过标的（重放/调试用）
MIN_FACTORS = 3           # 合计 <3/5 不出标的
MAX_TARGETS = 3
TOP_CAND = 1200           # 深度计算（日K/实时）候选上限
MIN_SHARE_DAYS = 20       # 板块份额 Δ 基线最少交易日
MIN_CONCEPT_MEMBERS = 5   # 概念成分少于此数不建板块
Q_HOT = 2.5               # F4：量能过热线（成交额/20日基准，按盘中进度折算）

FACTOR_DEFS = {
    "F1": "板块资金强度：份额Δ>0(基线足20日) 或 份额排名<=30且板块相对市场>0",
    "F2": "趋势强势：实时价>VWAP(盘前用竞价价>昨收) 且 相对板块涨幅>0",
    "F3": "量能活跃：盘中成交额/20日基准(进度折算)>=1.5；盘前竞价额/昨日成交额>=1%",
    "F4": "量能不过热：盘中成交额/20日基准(进度折算)<=2.5；盘前换手率1%~15%且板块分位<=95%",
    "F5": "波动与流动性：成交额>=100万 且 ATR14 在 3%~12% 且 5日振幅中位<=12%",
}
ENTRY_RULE = "09:30-09:35 首笔可成交报价（参考价x1.005）；涨停价可成交量超报价不追"
EXIT_RULE = ("下一交易日 09:30 起竞价退出或报价退出；RISK OFF 触发时所有可卖持仓优先退出、禁新买；"
             "跌停无买/停牌记录未退出并顺延")
THEME_CFG = os.path.join(HERE, "data", "r2_theme.json")   # 每日大V主线覆盖；仅当日生效


def load_theme_cfg(day):
    """读当日大V主线/规避题材配置（data/r2_theme.json）；非当日返回空配置，不跨日沿用。"""
    try:
        d = json.load(open(THEME_CFG, encoding="utf-8"))
        if d.get("day") == day:
            return {"day": day, "main": list(d.get("main") or []),
                    "avoid": list(d.get("avoid") or []), "note": d.get("note") or ""}
    except Exception:
        pass
    return {"day": day, "main": [], "avoid": [], "note": ""}


def _f(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _r(x, n=2):
    try:
        return round(float(x), n)
    except Exception:
        return None


def _http(url, enc="utf-8", timeout=12):
    import urllib.request
    req = urllib.request.Request(url, headers=H)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, "replace")


def session_of(now=None):
    now = now or datetime.datetime.now(CST)
    hm = now.strftime("%H:%M")
    if "09:20" <= hm <= "09:40":
        return "preopen"
    if "09:40" < hm <= "11:30" or "13:00" <= hm <= "15:05":
        return "open"
    return "off"


def progress_of(now=None):
    """当日交易进度 0~1（09:30-11:30 + 13:00-15:00 共 240 分钟）。"""
    now = now or datetime.datetime.now(CST)
    hm = now.hour * 60 + now.minute
    am = max(0, min(120, hm - (9 * 60 + 30)))
    pm = max(0, min(120, hm - 13 * 60))
    return max((am + pm) / 240.0, 0.02)


def limit_price(prev, code):
    """涨停价（四舍五入到分）：科创/创业 20%，其余 10%。"""
    if prev <= 0:
        return 0.0
    rate = 0.20 if code.startswith(("300", "301", "688")) else 0.10
    return round(prev * (1 + rate), 2)


# ---------------------------------------------------------------- 板块（同花顺概念）
def load_concept_tags(refresh=False):
    """个股 -> 概念板块名列表。

    主源：东财 datacenter RPT_F10_CORETHEME_BOARDTYPE（IS_PRECISE=1 的概念板块），
          缓存 data/em_boards.json，由 em_boards.py 抓取（5223 只约 110s）。
    备源：同花顺 F10 所属概念 data/ths_concepts.json（basic.10jqka.com.cn 会被 403 限流）。
    """
    tags = {}
    for path in (CONCEPT_CACHE, CONCEPT_CACHE_THS):
        try:
            tags = (json.load(open(path, encoding="utf-8")) or {}).get("tags") or {}
        except Exception:
            tags = {}
        if tags:
            break
    if not tags or refresh:
        try:
            import em_boards
            em_boards.main()
            tags = (json.load(open(CONCEPT_CACHE, encoding="utf-8")) or {}).get("tags") or {}
        except Exception as e:
            sys.stderr.write("[r2] concept tags 抓取失败：%s\n" % str(e)[:120])
    return tags


def fetch_sectors(rows=None, tags=None):
    """由全A快照 + 同花顺概念标签聚合概念板块统计，返回 (板块列表, code->板块列表)。"""
    rows = rows if rows is not None else T.fetch_allmarket()
    tags = tags if tags is not None else load_concept_tags()
    tot_amt = sum(_f(r.get("amount")) for r in rows)
    pcts = sorted(_f(r.get("changepercent")) for r in rows if _f(r.get("volume")) > 0)
    med = statistics.median(pcts) if pcts else 0.0
    agg = {}
    for r in rows:
        code = r.get("code") or ""
        ns = tags.get(code)
        if not ns:
            continue
        amt = _f(r.get("amount"))
        pct = _f(r.get("changepercent"))
        turn = _f(r.get("turnoverratio"))
        for n in ns:
            a = agg.get(n)
            if a is None:
                a = agg[n] = {"code": n, "name": n, "count": 0, "amount": 0.0,
                              "_wa": 0.0, "_w": 0.0, "up_n": 0,
                              "turn_by_code": {}, "amt_by_code": {}}
            a["count"] += 1
            a["amount"] += amt
            a["_wa"] += pct * amt
            a["_w"] += amt
            if pct > 0:
                a["up_n"] += 1
            a["turn_by_code"][code] = turn
            a["amt_by_code"][code] = amt
    secs = []
    for a in agg.values():
        if a["count"] < MIN_CONCEPT_MEMBERS:
            continue
        a["pct"] = _r(a["_wa"] / a["_w"], 2) if a["_w"] else 0.0
        a["share_pct"] = _r(a["amount"] / tot_amt * 100, 2) if tot_amt else 0.0
        a["rel_mkt_pct"] = _r(a["pct"] - med, 2)
        a["diffusion_pct"] = _r(a["up_n"] / a["count"] * 100, 1)
        a.pop("_wa", None)
        a.pop("_w", None)
        secs.append(a)
    secs.sort(key=lambda s: -s["share_pct"])
    for i, s in enumerate(secs):
        s["share_rank"] = i + 1
    code2sec = {}
    for s in secs:
        for c in s["turn_by_code"]:
            code2sec.setdefault(c, []).append(s)
    return secs, code2sec


# ---------------------------------------------------------------- 行情
def fetch_qt(syms):
    """腾讯实时快照：现价/昨收/今开/成交额/换手率/均价(VWAP)。"""
    out = {}
    for i in range(0, len(syms), 50):
        batch = syms[i:i + 50]
        try:
            raw = _http(QT + ",".join(batch), enc="gbk", timeout=10)
        except Exception:
            continue
        for ln in raw.strip().split("\n"):
            if '="' not in ln:
                continue
            p = ln.split('="', 1)[1].split('"')[0].split("~")
            if len(p) < 52:
                continue
            code = p[2]
            out[code] = {
                "price": _f(p[3]), "prev": _f(p[4]), "open": _f(p[5]),
                "amt_wan": _f(p[37]), "turn": _f(p[38]),
                "vwap": _f(p[51]), "high": _f(p[33]), "low": _f(p[34]),
            }
    return out


def fetch_klines(syms):
    """25 根日K（新浪 scale=240 主源 / 东财 push2his 备源）
    -> ATR14 / 5日振幅中位 / 20日均额 / 昨日成交额 / 昨日成交量。"""
    def one(sym):
        for _ in range(2):
            try:
                t = _http(QDK % sym, timeout=10).strip()
                if t.startswith("["):
                    arr = json.loads(t)
                    if len(arr) >= 16:
                        return sym, [(_f(x["open"]), _f(x["close"]), _f(x["high"]),
                                      _f(x["low"]), _f(x["volume"])) for x in arr[-25:]]
            except Exception:
                pass
        return sym, None

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        res = dict(ex.map(one, syms))
    missing = [s for s, v in res.items() if not v]
    if missing:
        def one_em(sym):
            try:
                t = _http(EMDK % (1 if sym.startswith("sh") else 0, sym[2:]), timeout=10)
                kl = (json.loads(t).get("data") or {}).get("klines") or []
                if len(kl) >= 16:
                    rows = []
                    for line in kl[-25:]:
                        p = line.split(",")
                        rows.append((_f(p[1]), _f(p[2]), _f(p[3]), _f(p[4]), _f(p[5]) * 100))
                    return sym, rows
            except Exception:
                pass
            return sym, None
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            for sym, rows in ex.map(one_em, missing):
                if rows:
                    res[sym] = rows
    out = {}
    for sym, rows in res.items():
        if not rows:
            continue
        rows = [r for r in rows if r[1] > 0]
        if len(rows) < 16:
            continue
        trs = []
        for i in range(1, len(rows)):
            _, c, hi, lo, _ = rows[i]
            pc = rows[i - 1][1]
            trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
        atr14 = statistics.mean(trs[-14:])
        last_c = rows[-1][1]
        atr14_pct = atr14 / last_c * 100 if last_c else 0
        amps = [(r[2] - r[3]) / r[1] * 100 if r[1] else 0 for r in rows[-5:]]
        amts = [r[4] * (r[2] + r[3] + r[1]) / 3 for r in rows[-21:-1]]
        last = rows[-1]
        out[sym[2:]] = {
            "atr14_pct": _r(atr14_pct, 2),
            "amp5_med_pct": _r(statistics.median(amps), 2),
            "amt20_avg": _r(statistics.mean(amts), 0) if len(amts) >= 15 else None,
            "amt_prev": _r(last[4] * (last[2] + last[3] + last[1]) / 3, 0),
            "vol_prev": _r(last[4], 0),
            "close": last_c,
        }
    return out


def load_share_baseline():
    try:
        return json.load(open(SHARE_BASE, encoding="utf-8"))
    except Exception:
        return {"schema": 2, "days": {}}


def save_share_baseline(day, secs, final=False):
    """每日固定记录一次板块成交额占比（盘中首次写入，15:00 后可覆盖为收盘口径）。"""
    tot = sum(_f(s.get("amount")) for s in secs)
    if tot <= 0:
        return
    b = load_share_baseline()
    if day in b["days"] and not final:
        return
    b["days"][day] = {s["name"]: _r(_f(s.get("amount")) / tot * 100, 3) for s in secs}
    if len(b["days"]) > 90:
        for k in sorted(b["days"])[:-90]:
            b["days"].pop(k, None)
    os.makedirs(os.path.dirname(SHARE_BASE), exist_ok=True)
    with open(SHARE_BASE, "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False, separators=(",", ":"))


def share_delta(secs, baseline, day):
    """板块份额 Δ（pp 对 20 日中位基线）；不足 20 日返回 insufficient。"""
    days = baseline.get("days") or {}
    hist = {k: v for k, v in days.items() if k < day}
    if len(hist) < MIN_SHARE_DAYS:
        return "insufficient", len(hist), {}
    tot = sum(_f(s.get("amount")) for s in secs)
    out = {}
    for s in secs:
        nm = s["name"]
        cur = _f(s.get("amount")) / tot * 100 if tot else 0
        vals = [v[nm] for v in hist.values() if nm in v]
        if len(vals) >= MIN_SHARE_DAYS:
            out[nm] = _r(cur - statistics.median(vals), 2)
    return "ok" if out else "insufficient", len(hist), out


def push_r2_data(verbose=False):
    """增量推 r2-data.json 到 GitCode 看板数据通道（不重发 App、不触发双仓 429）。"""
    import base64
    import urllib.request
    tok = ""
    for p in (os.path.join(HERE, "gitee_token.txt"),
              os.path.expanduser(os.path.join("~", ".aistocks", "gitcode_token"))):
        if os.path.exists(p):
            tok = open(p, encoding="utf-8").read().strip()
            break
    if not tok or not os.path.exists(DASH_PATH):
        return False
    api = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/r2-data.json"
    raw = open(DASH_PATH, "rb").read()
    try:
        req = urllib.request.Request(api + "?access_token=" + tok,
                                     headers={"User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            sha = (json.loads(r.read().decode("utf-8")) or {}).get("sha")
    except Exception:
        sha = None
    payload = {"content": base64.b64encode(raw).decode("ascii"),
               "message": "r2-data: R2最终标的(0-3只/强势席位优先/同花顺概念板块口径v2)",
               "branch": "master"}
    if sha:
        payload["sha"] = sha
    else:
        payload["message"] = "create dashboards/r2-data.json"
    try:
        req = urllib.request.Request(
            api + "?access_token=" + tok, data=json.dumps(payload).encode(),
            method="PUT" if sha else "POST",
            headers={"Content-Type": "application/json", "User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            ok = r.status == 200
        if verbose:
            print("[r2] push", "OK" if ok else "FAIL")
        return ok
    except Exception as e:
        sys.stderr.write("[r2] push skipped: %s\n" % str(e)[:120])
        return False


# ---------------------------------------------------------------- 选股
def select(day=None, now=None, do_push=False, verbose=False):
    now = now or datetime.datetime.now(CST)
    day = day or now.strftime("%Y-%m-%d")
    mode = session_of(now)
    is_preopen = (mode == "preopen")
    prog = progress_of(now)
    t0 = time.time()
    try:
        rows = T.fetch_allmarket()
    except Exception as e:
        raise RuntimeError("全A快照失败：%s" % e)

    tags = load_concept_tags()
    theme_cfg = load_theme_cfg(day)
    secs, code2sec = fetch_sectors(rows, tags)
    if not secs:
        raise RuntimeError("概念板块为空：先运行 python ths_concepts.py")

    tot_amt = sum(_f(r.get("amount")) for r in rows)
    pcts = sorted(_f(r.get("changepercent")) for r in rows if _f(r.get("volume")) > 0)
    mkt_med = statistics.median(pcts) if pcts else 0.0
    baseline = load_share_baseline()
    if is_preopen:
        # 盘前板块份额由竞价额构成，与 20 日全日份额基线不可比，显式不参与
        delta_status, hist_n, deltas = "preopen_not_comparable", 0, {}
    else:
        delta_status, hist_n, deltas = share_delta(secs, baseline, day)
    for s in secs:
        s["share_delta_pp"] = deltas.get(s["name"])

    cand = []
    for r in rows:
        sym = r.get("symbol", "")
        code = r.get("code", "")
        name = r.get("name", "")
        if not sym.startswith(("sh60", "sz00", "sz30", "sh688")):
            continue
        if "ST" in name.upper() or "退" in name:
            continue
        prev, op, tr = _f(r.get("settlement")), _f(r.get("open")), _f(r.get("trade"))
        if prev <= 0 or op <= 0 or tr <= 0:
            continue
        ref = op if is_preopen else tr
        ref_pct = (ref / prev - 1) * 100
        if ref_pct < -3.0 or ref_pct > 9.8:
            continue
        if ref >= limit_price(prev, code) - 0.001:
            continue
        ss = code2sec.get(code) or []
        if not ss:
            continue
        # 主归属板块：板块强度最高（份额 + 相对市场）；不取「个股相对最强」的小众概念，避免刷分
        main = max(ss, key=lambda s: (s["share_pct"] + max(0, s["rel_mkt_pct"]) * 2))
        cand.append({
            "sym": sym, "code": code, "name": name, "prev": prev, "open": op,
            "ref_price": ref, "ref_pct": _r(ref_pct, 2),
            "auction_pct": _r(op / prev * 100 - 100, 2),
            "cur_amt": _f(r.get("amount")), "turn": _f(r.get("turnoverratio")),
            "nmc": _f(r.get("nmc")), "sector": main,
            "rel_sec_pre": ref_pct - _f(main.get("pct")),
        })
    # 预排序：板块强度 + 相对板块（**不再看竞价/成交额大小**）
    cand.sort(key=lambda x: -(max(0.0, x["sector"]["rel_mkt_pct"]) * 2
                              + (31 - min(x["sector"]["share_rank"], 31)) * 0.3
                              + x["rel_sec_pre"] * 2))
    n_cand_all = len(cand)
    cand = cand[:TOP_CAND]

    qt = fetch_qt([x["sym"] for x in cand])
    kl = fetch_klines([x["sym"] for x in cand])
    results = []
    for x in cand:
        q = qt.get(x["code"]) or {}
        k = kl.get(x["code"]) or {}
        sec = x["sector"]
        price = q.get("price") or x["ref_price"]
        vwap = q.get("vwap") or 0
        prev = q.get("prev") or x["prev"]
        amt_prev = k.get("amt_prev") or 0.0
        amt20 = k.get("amt20_avg")
        gate_amt = amt_prev if is_preopen else (x["cur_amt"] or amt_prev)
        if gate_amt < MIN_AMT:
            continue
        turn = q.get("turn") or x["turn"]
        if is_preopen and k.get("vol_prev") and x["nmc"] > 0 and prev > 0:
            float_sh = x["nmc"] * 1e4 / prev      # 新浪 nmc 单位为万元
            turn = k["vol_prev"] / float_sh * 100 if float_sh > 0 else turn
        turns = sorted(sec.get("turn_by_code", {}).values())
        turn_pos = _r(sum(1 for v in turns if v <= turn) / len(turns) * 100, 0) if turns and turn > 0 else None
        rel_sec = _r((price / prev - 1) * 100 - _f(sec.get("pct")), 2)
        above_vwap = (price > vwap) if vwap > 0 else (x["ref_price"] > prev)
        atr14 = k.get("atr14_pct")
        amp5 = k.get("amp5_med_pct")
        lp = limit_price(prev, x["code"])
        if is_preopen:
            q_time = _r(x["cur_amt"] / amt20, 3) if amt20 else None
            q_raw = _r(x["cur_amt"] / amt_prev, 4) if amt_prev else None
        else:
            q_time = _r(x["cur_amt"] / (amt20 * prog), 2) if amt20 else None
            q_raw = _r(x["cur_amt"] / amt20, 2) if amt20 else None

        f1 = (sec["share_delta_pp"] is not None and sec["share_delta_pp"] > 0) or \
             (sec["share_delta_pp"] is None and sec["share_rank"] <= 30 and sec["rel_mkt_pct"] > 0)
        f2 = bool(above_vwap and rel_sec > 0)
        if is_preopen:
            f3 = bool(q_raw is not None and q_raw >= 0.01)
            f4 = bool(turn is not None and 1.0 <= turn <= 15.0 and (turn_pos is None or turn_pos <= 95))
        else:
            f3 = bool(q_time is not None and q_time >= 1.5)
            f4 = bool(q_time is not None and q_time <= Q_HOT)
        f5 = bool(gate_amt >= MIN_AMT and atr14 is not None
                  and 3.0 <= atr14 <= 12.0 and (amp5 is None or amp5 <= 12.0))
        fs = [int(bool(f)) for f in (f1, f2, f3, f4, f5)]
        fsum = sum(fs)
        if fsum < MIN_FACTORS:
            continue
        score = (fsum * 20 + min(sec["rel_mkt_pct"], 5) * 2
                 + min(sec["share_pct"], 30) * 0.2 + rel_sec * 2
                 + (turn_pos or 0) * 0.05
                 - max(0, x["ref_pct"] - 7.0) * 4)
        ctags = tags.get(x["code"]) or []
        theme_hit = [t for t in ctags if t in theme_cfg["main"]]
        theme_avoid = [t for t in ctags if t in theme_cfg["avoid"]]
        results.append({
            "code": x["code"], "name": x["name"], "sym": x["sym"],
            "theme_hit": theme_hit, "theme_avoid": theme_avoid,
            "factors": {"F1": fs[0], "F2": fs[1], "F3": fs[2], "F4": fs[3], "F5": fs[4],
                        "sum": fsum},
            "score": _r(score, 1),
            "sector": {"name": sec["name"], "share_pct": sec["share_pct"],
                       "share_rank": sec["share_rank"],
                       "share_delta_pp": sec["share_delta_pp"],
                       "rel_mkt_pct": sec["rel_mkt_pct"],
                       "pct": sec.get("pct"), "diffusion_pct": sec.get("diffusion_pct")},
            "atr14_pct": atr14, "amp5_med_pct": amp5,
            "ref_amt_yi": _r((x["cur_amt"] if not is_preopen else amt_prev) / 1e8, 2),
            "auction_amt_wan": _r(x["cur_amt"] / 1e4, 1) if is_preopen else None,
            "amt20_avg_yi": _r(amt20 / 1e8, 2) if amt20 else None,
            "amt_vs_20d": q_raw,
            "q_time": q_time,
            "turn_pct": _r(turn, 2), "turn_pctile": turn_pos,
            "rel_sector_pct": rel_sec,
            "ref_price": _r(x["ref_price"], 2), "ref_pct": x["ref_pct"],
            "auction_pct": x["auction_pct"],
            "price": _r(price, 2), "vwap": _r(vwap, 2), "above_vwap": bool(above_vwap),
            "limit_up": lp, "nmc_yi": _r(x["nmc"] / 1e4, 1),
            "entry_price": _r(x["ref_price"] * 1.005, 2),
            "entry_rule": ENTRY_RULE, "exit_rule": EXIT_RULE,
        })
    results.sort(key=lambda r: (-r["factors"]["sum"], -r["score"]))
    global LAST_RESULTS
    LAST_RESULTS = results
    # v3：当日大V主线优先（题材先于因子），规避题材降权；无主线配置时退回纯因子排序
    pool = results
    if theme_cfg["main"]:
        pool = [r for r in results if r["theme_hit"] and not r["theme_avoid"]]
        if not pool:
            pool = [r for r in results if r["theme_hit"]] or results
    picked = pool[:MAX_TARGETS]
    for i, r in enumerate(picked):
        r["seat"] = "盘中强势席位" if i == 0 else "盘中竞争席位"
        r["fact_status"] = "趋势强势" if r["factors"]["F2"] else "事实强势：趋势未确认"

    desk = {}
    try:
        desk = json.load(open(os.path.join(HERE, "data", "desk.json"), encoding="utf-8"))
    except Exception:
        pass
    desk_verdict = desk.get("verdict") or "UNKNOWN"
    up_ratio = ((desk.get("gates") or {}).get("breadth_participation") or {}).get("up_ratio_pct")
    regime_code = (desk.get("regime") or {}).get("code")
    can_buy = bool(desk_verdict == "RISK_ON" and regime_code != "tight"
                   and (up_ratio is None or up_ratio >= 40.0))
    gate_reason = ("允许条件开仓：RISK_ON 且非 <1.3万亿 且全A上涨占比>=40%"
                   if can_buy else
                   "禁止开仓：desk=%s / 量能档=%s / 全A上涨占比=%s%%（一路向北 10:30 同口径禁止开仓）"
                   % (desk_verdict, regime_code, up_ratio))
    # 输出标签明示「观察名单」，避免把闸门关闭时的候选误读成买入建议
    for r in picked:
        r["can_buy"] = can_buy
    overheat = bool((pcts and (sum(1 for p in pcts if p > 0) / len(pcts) >= 0.75))
                    or (is_preopen and len([x for x in cand if x["auction_pct"] >= 9.8]) >= 15))

    out = {
        "schema": 2, "day": day, "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "preopen" if is_preopen else "intraday_reference",
        "mode_note": ("盘前竞价：参考价=集合竞价开盘价，门槛按昨日成交额，板块按竞价口径"
                      if is_preopen else
                      "盘中滚动：参考价=发布时实时价，门槛按当日累计成交额（对齐其卡片口径）"),
        "title": "R2 最终标的（0-3 只，强势席位优先）",
        "n": len(picked), "targets": picked,
        "passed_top": [{k: r[k] for k in ("code", "name", "score", "factors", "sector",
                                          "rel_sector_pct", "turn_pct", "turn_pctile",
                                          "q_time", "ref_price", "ref_pct", "atr14_pct")}
                       for r in results[:20]],
        "share_delta_status": delta_status, "share_baseline_days": hist_n,
        "factor_defs": FACTOR_DEFS,
        "entry_rule": ENTRY_RULE, "exit_rule": EXIT_RULE,
        "desk_verdict": desk_verdict, "can_buy": can_buy, "gate_reason": gate_reason,
        "theme": {"main": theme_cfg["main"], "avoid": theme_cfg["avoid"], "note": theme_cfg["note"]},
        "risk_note": ("RISK OFF 触发时所有可卖持仓优先退出、禁新买；R2 仅为条件观察标的，不改变开关"
                      if desk_verdict == "RISK_OFF" else
                      "RISK ON 时按 09:30-09:35 条件报价入场；涨停价不追"),
        "overheat_risk": overheat,
        "caliber": ("板块源=东财 F10 精确概念 tags(v2)；门槛100万按成交额而非竞价额；"
                    "v3 叠加当日大V主线(data/r2_theme.json)与 desk 开仓闸门；"
                    "F1~F5 为本机重构口径非其源码；板块份额Δ不足20日显式跳过；"
                    "R2 不独立拍板，不预测涨跌，不构成投资建议。"),
        "stats": {"universe": len(rows), "concepts": len(secs), "tagged": len(tags),
                  "candidates": n_cand_all, "deep": len(cand), "passed": len(results),
                  "elapsed_s": _r(time.time() - t0, 2)},
    }
    os.makedirs(os.path.dirname(R2_PATH), exist_ok=True)
    with open(R2_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.makedirs(DASH_DIR, exist_ok=True)
    with open(DASH_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    if is_preopen or day == datetime.datetime.now(CST).strftime("%Y-%m-%d"):
        save_share_baseline(day, secs, final=(now.strftime("%H:%M") >= "15:00"))
    if do_push:
        push_r2_data(verbose)
    if verbose:
        print("[r2] %s %s %s mode=%s 概念%d 候选%d 深算%d 通过%d 输出%d (%.1fs)" % (
            day, now.strftime("%H:%M"), desk_verdict, out["mode"], len(secs),
            n_cand_all, len(cand), len(results), len(picked), out["stats"]["elapsed_s"]))
        for r in picked:
            print("  %-8s %s F=%d/5 score=%s 板块=%s(份额%.1f%% 相对市场%+.2f) 相对板块=%+.2f "
                  "换手=%s%%(分位%s) 入场=%s 参考=%s" % (
                      r["name"], r["code"], r["factors"]["sum"], r["score"],
                      r["sector"]["name"], r["sector"]["share_pct"], r["sector"]["rel_mkt_pct"],
                      r["rel_sector_pct"], r["turn_pct"], r["turn_pctile"],
                      r["entry_price"], r["ref_price"]))
    return out


def capture(do_print=False, do_push=True, force=False):
    now = datetime.datetime.now(CST)
    if not force and session_of(now) == "off":
        return {"schema": 2, "day": now.strftime("%Y-%m-%d"),
                "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "off_hours", "n": 0, "targets": [],
                "note": "非交易时段不生成 R2 清单，待 09:20-09:40 盘前竞价采集"}
    return select(now=now, do_push=do_push, verbose=do_print)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capture", action="store_true", help="抓当前快照生成 R2")
    ap.add_argument("--print", dest="do_print", action="store_true")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--force", action="store_true", help="非交易时段也用最近快照试算（盘中参考）")
    args = ap.parse_args()
    if args.capture:
        capture(args.do_print, not args.no_push, args.force)
    else:
        try:
            d = json.load(open(R2_PATH, encoding="utf-8"))
        except Exception:
            print("[r2] 尚无 data/r2.json，先运行 python r2.py --capture --print")
            return 1
        print("[r2] %s %s mode=%s n=%d desk=%s" % (
            d["day"], d["as_of"], d["mode"], d["n"], d.get("desk_verdict")))
        for r in d["targets"]:
            print("  %-8s %s %s F=%d/5 入场=%s" % (
                r["name"], r["code"], r["seat"], r["factors"]["sum"], r["entry_price"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
