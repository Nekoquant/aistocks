"""R2 最终标的（0-3 只，强势席位优先）—— 一路向北 R2 界面的本机复刻。

口径来源：2026-12-24 09:25 一路向北upupup「R2 最终标的」界面截图。
忠实复刻的部分：
  - 最多 3 只，第 1 只「盘中强势席位」，其余「盘中竞争席位」；
  - 字段：板块/成交额份额/Δ/相对市场、ATR14、5日振幅中位、成交额/20日基准、
    换手率(板块分位)/相对板块、09:25参考价与成交额(门槛100万)、实时价/VWAP/
    站上VWAP/相对板块、五项 0/1 因子与合计；
  - 入场：09:30-09:35 首笔可成交报价 = 参考价 x 1.005，涨停价不追；
  - 退出：下一交易日 09:30 起竞价退出或报价退出；RISK OFF 触发时所有可卖持仓
    优先退出、禁新买；跌停无买/停牌记录未退出并顺延。

我方口径声明（不冒充其源码）：
  - F1~F5 为本机可实时取数重构的五项布尔因子，定义见输出 factor_defs；
  - 板块份额 Δ 对 20 日基线需逐日积累，不足 20 日显式 insufficient 跳过，
    F1 降级为「板块份额排名 + 相对市场强度」；
  - 盘前模式(09:20-09:40)参考价=集合竞价开盘价、参考额=竞价额；
    盘中模式参考价=实时价、参考额=截至当前累计成交额，明确标注非 09:25 实盘；
  - R2 只输出「条件入场观察标的」，不改变 desk.py 的 RISK ON/OFF，
    RISK OFF 时附「禁新买、优先退出」提示。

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

H = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/",
     "Accept-Encoding": "identity"}
QT = "https://qt.gtimg.cn/q="
QDK = ("https://quotes.sina.cn/cn/api/json_v2.php/"
       "CN_MarketDataService.getKLineData?symbol=%s&scale=240&ma=no&datalen=25")
EMDK = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
        "?secid=%d.%s&fields1=f1,f2&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=1&end=20500101&lmt=25")
CONS_URL = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "Market_Center.getHQNodeData?page=1&num=120&sort=amount&asc=0&node=%s&symbol=&_s_r_a=page")

MIN_AUCTION_AMT = 1e6       # 100 万，与图中门槛一致
MIN_FACTORS = 3             # 合计 <3/5 不出标的
MAX_TARGETS = 3
TOP_CAND = 140              # 深度计算的候选上限
MIN_SHARE_DAYS = 20         # 板块份额 Δ 基线最少交易日

FACTOR_DEFS = {
    "F1": "板块资金强度：份额Δ>0(基线足20日) 或 份额排名<=30且板块相对市场>0",
    "F2": "趋势强势：实时价> VWAP(盘前用竞价价>昨收) 且 相对板块涨幅>0",
    "F3": "非一字过热：参考涨幅<=9.8% 且 参考价<涨停价",
    "F4": "换手活跃适度：换手率>=1.0% 且 板块内换手分位<=98%",
    "F5": "量能与波动：参考额>=100万 且 ATR14在3%~12% 且 5日振幅中位<=12%",
}
ENTRY_RULE = "09:30-09:35 首笔可成交报价（参考价x1.005）；涨停价可成交量超报价不追"
EXIT_RULE = ("下一交易日 09:30 起竞价退出或报价退出；RISK OFF 触发时所有可卖持仓优先退出、禁新买；"
             "跌停无买/停牌记录未退出并顺延")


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


def limit_price(prev, code):
    """涨停价（四舍五入到分）：科创/创业 20%，其余 10%，ST 5%。"""
    if prev <= 0:
        return 0.0
    rate = 0.20 if code.startswith(("300", "301", "688")) else 0.10
    return round(prev * (1 + rate), 2)


def fetch_sectors():
    """新浪板块列表 + 成分（成交额降序），返回板块列表与 code->板块映射。"""
    # 直接复用 sector_scan 的板块列表（0.5s / 157 板块）
    import sector_scan as S
    try:
        secs = S.fetch_sector_list_sina()
    except Exception as e:
        sys.stderr.write("[r2] sector list err: %s\n" % e)
        return [], {}
    nodes = [s["code"] for s in secs if s.get("code")]

    def cons(node):
        try:
            t = _http(CONS_URL % node, timeout=12).strip()
            if t and t != "null":
                return node, json.loads(t)
        except Exception:
            pass
        return node, []

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        cm = dict(ex.map(cons, nodes))
    code2sec = {}
    for s in secs:
        rows = cm.get(s["code"]) or []
        s["cons_n"] = len(rows)
        s["up_n"] = sum(1 for x in rows if _f(x.get("pct")) > 0)
        s["diffusion_pct"] = _r(s["up_n"] / len(rows) * 100, 1) if rows else None
        s["turn_by_code"] = {x["code"]: _f(x.get("turnoverratio")) for x in rows}
        s["amt_by_code"] = {x["code"]: _f(x.get("amount")) for x in rows}
        for x in rows:
            code2sec.setdefault(x["code"], []).append(s)
    return secs, code2sec


def fetch_qt(syms):
    """腾讯实时快照：现价/昨收/今开/成交额/换手率/均价(VWAP)/涨停价。"""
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
    """25 根日K（新浪 scale=240 主源 / 东财 push2his 备源）-> ATR14 / 5日振幅中位 / 20日均额。

    腾讯 web.ifzq.gtimg.cn 2026-12-24 起触发 501 反爬，故改用新浪日K；
    新浪 volume 单位为股，东财 klines f[5] 单位为手，这里统一归一为股。
    """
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
        # 20 日均额（元）：不含当日，成交量(股) x 当日均价
        amts = [r[4] * (r[2] + r[3] + r[1]) / 3 for r in rows[-21:-1]]
        out[sym[2:]] = {
            "atr14_pct": _r(atr14_pct, 2),
            "amp5_med_pct": _r(statistics.median(amps), 2),
            "amt20_avg": _r(statistics.mean(amts), 0) if len(amts) >= 15 else None,
            "close": last_c,
        }
    return out


def load_share_baseline():
    try:
        return json.load(open(SHARE_BASE, encoding="utf-8"))
    except Exception:
        return {"schema": 1, "days": {}}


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
               "message": "r2-data: 盘前R2最终标的(0-3只/强势席位优先/条件入场退出)",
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


def select(day=None, now=None, do_push=False, verbose=False):
    now = now or datetime.datetime.now(CST)
    day = day or now.strftime("%Y-%m-%d")
    mode = session_of(now)
    is_preopen = (mode == "preopen")
    t0 = time.time()
    try:
        rows = T.fetch_allmarket()
    except Exception as e:
        raise RuntimeError("全A快照失败：%s" % e)
    valid = []
    for r in rows:
        sym = r.get("symbol", "")
        code = r.get("code", "")
        name = r.get("name", "")
        if not sym.startswith(("sh60", "sz00", "sz30", "sh688")):
            continue
        if "ST" in name.upper() or "退" in name:
            continue
        prev, op, tr = _f(r.get("settlement")), _f(r.get("open")), _f(r.get("trade"))
        amt = _f(r.get("amount"))
        if prev <= 0 or op <= 0 or tr <= 0 or amt < MIN_AUCTION_AMT:
            continue
        valid.append({
            "sym": sym, "code": code, "name": name, "prev": prev, "open": op,
            "ref_price": op if is_preopen else tr,
            "ref_pct": _r((op if is_preopen else tr) / prev * 100 - 100, 2),
            "auction_pct": _r(op / prev * 100 - 100, 2),
            "ref_amt": amt, "turn": _f(r.get("turnoverratio")),
            "pct": _f(r.get("changepercent")), "nmc_yi": _r(_f(r.get("nmc")) / 1e4, 1),
        })
    tot_amt = sum(_f(r.get("amount")) for r in rows)
    pcts = sorted(_f(r.get("changepercent")) for r in rows if _f(r.get("volume")) > 0)
    mkt_med = statistics.median(pcts) if pcts else 0.0

    secs, code2sec = fetch_sectors()
    # 板块份额 + 相对市场 + 扩散
    for s in secs:
        s["share_pct"] = _r(_f(s.get("amount")) / tot_amt * 100, 2) if tot_amt else 0.0
        s["rel_mkt_pct"] = _r(_f(s.get("pct")) - mkt_med, 2)
    by_share = sorted(secs, key=lambda s: -s["share_pct"])
    for i, s in enumerate(by_share):
        s["share_rank"] = i + 1
    baseline = load_share_baseline()
    delta_status, hist_n, deltas = share_delta(secs, baseline, day)
    for s in secs:
        s["share_delta_pp"] = deltas.get(s["name"])

    # 硬门槛：不过热、非一字、有板块归属、参考涨幅区间
    cand = []
    for x in valid:
        if x["ref_pct"] < -3.0 or x["ref_pct"] > 9.8:
            continue
        if x["ref_price"] >= limit_price(x["prev"], x["code"]) - 0.001:
            continue
        ss = code2sec.get(x["code"]) or []
        if not ss:
            continue
        # 取份额最高/相对最强的板块作为主归属
        main = max(ss, key=lambda s: (s["share_pct"] + max(0, s["rel_mkt_pct"]) * 2))
        x["sector"] = {"name": main["name"], "share_pct": main["share_pct"],
                       "share_rank": main["share_rank"],
                       "share_delta_pp": main["share_delta_pp"],
                       "rel_mkt_pct": main["rel_mkt_pct"],
                       "pct": main.get("pct"), "diffusion_pct": main.get("diffusion_pct")}
        cand.append(x)
    cand.sort(key=lambda x: -(math.log10(max(x["ref_amt"], 1e5)) * 3
                              + (31 - x["sector"]["share_rank"]) * 0.3
                              + x["sector"]["rel_mkt_pct"] * 0.2))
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
        turn = q.get("turn") or x["turn"]
        # 板块内换手分位（用板块成分换手率序列）
        main_sec = next((s for s in (code2sec.get(x["code"]) or [])
                         if s["name"] == sec["name"]), None)
        turns = sorted((main_sec or {}).get("turn_by_code", {}).values())
        turn_pos = None
        if turns and turn > 0:
            turn_pos = _r(sum(1 for v in turns if v <= turn) / len(turns) * 100, 0)
        rel_sec = _r(price / (q.get("prev") or x["prev"]) * 100 - (sec.get("pct") or 0), 2)
        above_vwap = (price > vwap) if vwap > 0 else (x["ref_price"] > x["prev"])
        atr14 = k.get("atr14_pct")
        amp5 = k.get("amp5_med_pct")
        amt20 = k.get("amt20_avg")
        qty_ratio = _r(x["ref_amt"] / amt20, 2) if amt20 else None
        lp = limit_price(x["prev"], x["code"])

        f1 = (sec["share_delta_pp"] is not None and sec["share_delta_pp"] > 0) or \
             (sec["share_delta_pp"] is None and sec["share_rank"] <= 30 and sec["rel_mkt_pct"] > 0)
        f2 = bool(above_vwap and rel_sec > 0)
        f3 = bool(x["ref_pct"] <= 9.8 and x["ref_price"] < lp - 0.001)
        f4 = bool(turn >= 1.0 and (turn_pos is None or turn_pos <= 98))
        f5 = bool(x["ref_amt"] >= MIN_AUCTION_AMT and atr14 is not None
                  and 3.0 <= atr14 <= 12.0 and (amp5 is None or amp5 <= 12.0))
        fs = [int(bool(f)) for f in (f1, f2, f3, f4, f5)]
        fsum = sum(fs)
        if fsum < MIN_FACTORS:
            continue
        score = (fsum * 20 + min(sec["share_pct"], 30) * 0.4
                 + min(sec["rel_mkt_pct"], 5) * 2 + rel_sec * 2
                 + min(x["ref_amt"] / 1e8, 5) * 3
                 - max(0, x["ref_pct"] - 7.0) * 4)
        results.append({
            "code": x["code"], "name": x["name"], "sym": x["sym"],
            "factors": {"F1": fs[0], "F2": fs[1], "F3": fs[2], "F4": fs[3], "F5": fs[4],
                        "sum": fsum},
            "score": _r(score, 1),
            "sector": sec,
            "atr14_pct": atr14, "amp5_med_pct": amp5,
            "ref_amt_yi": _r(x["ref_amt"] / 1e8, 2),
            "amt20_avg_yi": _r(amt20 / 1e8, 2) if amt20 else None,
            "amt_vs_20d": qty_ratio,
            "turn_pct": _r(turn, 2), "turn_pctile": turn_pos,
            "rel_sector_pct": rel_sec,
            "ref_price": _r(x["ref_price"], 2), "ref_pct": x["ref_pct"],
            "auction_pct": x["auction_pct"],
            "price": _r(price, 2), "vwap": _r(vwap, 2), "above_vwap": bool(above_vwap),
            "limit_up": lp, "nmc_yi": x["nmc_yi"],
            "entry_price": _r(x["ref_price"] * 1.005, 2),
            "entry_rule": ENTRY_RULE, "exit_rule": EXIT_RULE,
        })
    results.sort(key=lambda r: (-r["factors"]["sum"], -r["score"]))
    picked = results[:MAX_TARGETS]
    for i, r in enumerate(picked):
        r["seat"] = "盘中强势席位" if i == 0 else "盘中竞争席位"
        r["fact_status"] = "趋势强势" if r["factors"]["F2"] else "事实强势：趋势未确认"

    # 后续校验：当前 desk RISK ON/OFF（不改变判定，只附加提示）
    desk = {}
    try:
        desk = json.load(open(os.path.join(HERE, "data", "desk.json"), encoding="utf-8"))
    except Exception:
        pass
    desk_verdict = desk.get("verdict") or "UNKNOWN"
    overheat = bool((pcts and (sum(1 for p in pcts if p > 0) / len(pcts) >= 0.75))
                    or (is_preopen and len([x for x in valid if x["auction_pct"] >= 9.8]) >= 15))

    out = {
        "schema": 1, "day": day, "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "preopen" if is_preopen else "intraday_reference",
        "mode_note": ("盘前竞价实盘：参考价=竞价开盘价，参考额=竞价额"
                      if is_preopen else
                      "盘中参考模式：参考价=实时价，参考额=截至当前累计成交额（非09:25盘前实盘）"),
        "title": "R2 最终标的（0-3 只，强势席位优先）",
        "n": len(picked), "targets": picked,
        "share_delta_status": delta_status, "share_baseline_days": hist_n,
        "factor_defs": FACTOR_DEFS,
        "entry_rule": ENTRY_RULE, "exit_rule": EXIT_RULE,
        "desk_verdict": desk_verdict,
        "risk_note": ("RISK OFF 触发时所有可卖持仓优先退出、禁新买；R2 仅为条件观察标的，不改变开关"
                      if desk_verdict == "RISK_OFF" else
                      "RISK ON 时按 09:30-09:35 条件报价入场；涨停价不追"),
        "overheat_risk": overheat,
        "caliber": ("本机复刻一路向北 R2 界面字段与入场退出规则；F1~F5 为本机可实时取数重构口径，"
                    "非其源码；板块份额Δ不足20日显式跳过；R2 不独立拍板，不预测涨跌，不构成投资建议。"),
        "stats": {"universe": len(rows), "valid": len(valid), "candidates": len(cand),
                  "passed": len(results), "sectors": len(secs), "elapsed_s": _r(time.time() - t0, 2)},
    }
    os.makedirs(os.path.dirname(R2_PATH), exist_ok=True)
    with open(R2_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    slim = {k: v for k, v in out.items() if k != "factor_defs"}
    slim["factor_defs"] = FACTOR_DEFS
    os.makedirs(DASH_DIR, exist_ok=True)
    with open(DASH_PATH, "w", encoding="utf-8") as f:
        json.dump(slim, f, ensure_ascii=False, separators=(",", ":"))
    if is_preopen or day == datetime.datetime.now(CST).strftime("%Y-%m-%d"):
        save_share_baseline(day, secs, final=(now.strftime("%H:%M") >= "15:00"))
    if do_push:
        push_r2_data(verbose)
    if verbose:
        print("[r2] %s %s %s mode=%s 候选%d 通过%d 输出%d (%.1fs)" % (
            day, now.strftime("%H:%M"), desk_verdict, out["mode"],
            len(cand), len(results), len(picked), out["stats"]["elapsed_s"]))
        for r in picked:
            print("  %-8s %s F=%d/5 score=%s 板块=%s(份额%.1f%%) 入场价=%s 参考=%s" % (
                r["name"], r["code"], r["factors"]["sum"], r["score"],
                r["sector"]["name"], r["sector"]["share_pct"],
                r["entry_price"], r["ref_price"]))
    return out


def capture(do_print=False, do_push=True, force=False):
    now = datetime.datetime.now(CST)
    if not force and session_of(now) == "off":
        return {"schema": 1, "day": now.strftime("%Y-%m-%d"),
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
