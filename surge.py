#!/usr/bin/env python3
"""量价异动 · 持续放量上涨（5 分钟 K 口径）

这是「资金异动」的一个类别，和 flow（主力净流入）平级，互不替代。
判定只用 5 分钟 K 线的量价，不依赖任何平台的资金流算法。

口径（三条同时成立）：
  ① 末根成交量 > 当日首根(09:35)成交量 × VOL_MULT
  ② 连续量增 >= MIN_RUN 根（下午 >= MIN_RUN_PM 根，更严）
  ③ 连续低点抬高 >= MIN_RUN 根（下午 >= MIN_RUN_PM 根）
另加一道闸门（可关）：
  ④ 末根收盘相对当日开盘涨幅 >= MIN_PCT

分时段：命中根落在上午（<12:00）用 MIN_RUN 根、下午（>=12:00）用
MIN_RUN_PM 根。依据 2026-11-11 回测，下午命中→收盘 +1.63% 明显高于
上午 +0.83%，故下午宁缺毋滥、更严格；上午保早盘时效。

为什么条件①用"当日首根"而不是"前 5 根均量"：21 个交易日、290 只股票的回测
显示，换成相对放量后日均命中从 18.8 爆到 103.6，命中→收盘从 +0.85% 掉到
+0.37%，等于把唯一有效的过滤器拆掉。条件①必须锚在当日首根上。

代价：首根量通常全天偏大，所以信号最早 09:45 出现（3 根 K 收口），
中位数在 10:52。不要指望 9:40 就有信号。

用法：
    python3 surge.py --scan                    # 扫 dynamic.json 全池
    python3 surge.py --scan --upto 10:05       # 回放到某个时点（复盘用）
    python3 surge.py --scan --symbols 600519,300750
    python3 surge.py --scan --dry-run          # 不读不写全天上限计数
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
CACHE_FILE = os.path.join(DATA, "surge_cache.json")  # 同一根 K 的判定结果复用

UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/1.0)"}
K5 = ("https://quotes.sina.cn/cn/api/json_v2.php/"
      "CN_MarketDataService.getKLineData?symbol={sym}&scale=5&ma=no&datalen=60")
ULIST = ("https://push2.eastmoney.com/api/qt/ulist.np/get"
         "?fltt=2&invt=2&fields=f12,f14,f3,f2,f5,f6,f10&secids={secids}")

MIN_RUN = 3          # 上午（<12:00）连续量增 / 连续低点抬高的最少根数
MIN_RUN_PM = 4       # 下午（>=12:00）连续根数，更严：下午信号质量天然更高
VOL_MULT = 1.3       # 末根量 / 当日首根量 的下限（2026-11-11 由 1.2 收紧；
                      #   27交易日×290只回测：1.3 日均 6.5、→收盘 +1.25%、胜率 54%、
                      #   超额 +0.44%、t=1.4，各档最优；1.5 起劣化，不再继续上调）
MIN_PCT = 2.0        # 末根收盘相对当日开盘的最小涨幅（%）
WORKERS = 6          # 新浪 6 路最快；8 路 10.7s、10 路 15.6s（实测）

# ---- 量比放大（volratio）----
# 阈值不用固定倍数：量比在开盘天然就高，09:35 的全池中位是 5.04，
# 09:40 3.87、09:45 3.34、09:50 2.99、10:00 2.53。统一写死"5 倍"，
# 开盘半小时几乎全池命中、收盘前一个都不中。所以按"同时刻全池中位的倍数"自适应：
# 换算成绝对倍数约 09:32 18 倍、09:35 15 倍、09:45 10 倍、10:00 7.6 倍。
VR_MULT = 3.0        # 相对同时刻全池量比中位的倍数
VR_MIN_ABS = 5.0     # 绝对量比下限，清淡日兜底（否则中位 1.2 时 3.6 倍也算异动）
# 涨幅带是回测出来的，不是拍的：量比高但涨幅 0~2% 之后超额 -0.40%（阴跌换手），
# >5% 超额 -0.39%（情绪高潮要回落），只有 2~5% 是 +0.48%。涨太多的放量反而危险。
VR_PCT_LO = 2.0
VR_PCT_HI = 5.0
# 09:32 起每 5 分钟一次，到 10:00 共 6 次（09:32 只有 2 分钟数据，量比噪声大，
# 但正是"开盘就爆量"最该提示的时候，所以保留）。
VR_SLOTS = ["09:32", "09:35", "09:40", "09:45", "09:50", "10:00"]
VR_PER_SLOT = 3      # 每个时点最多推几只（按量比降序）

# volup 统一判定时点：每 15 分钟一次。
# 自选逐只（alert.py 的 gate_ok）与动态池扫描（本文件 scan）共用这一张表 ——
# VOLUP_SLOTS_MIN 是唯一真相，VOL_SLOTS 由它派生，alert.py 直接读前者。
# 上午从 09:45 起（3 根 5 分钟 K 最早凑齐），下午到 15:00 收盘。
# 非时点轮次直接返回空；push.py 的 sym|rule 去重保证同一只一天只推一条。
VOLUP_SLOTS_MIN = [
    9*60+45, 10*60, 10*60+15, 10*60+30, 10*60+45, 11*60, 11*60+15, 11*60+30,
    13*60, 13*60+15, 13*60+30, 13*60+45, 14*60, 14*60+15, 14*60+30, 14*60+45, 15*60,
]
VOL_SLOTS = ["%02d:%02d" % (m // 60, m % 60) for m in VOLUP_SLOTS_MIN]
SLOT_WINDOW = 3      # 时点后 3 分钟内仍算命中窗口（数据有 1~2 分钟延迟）
DYN_URL = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw/dynamic.json?ref=master"
# 2026-12-12：Gitee 两个号先后被封（raw 与 API 同时 403），改走 GitCode。
# 三级：本地缓存 → raw（api 域名，纯文本）→ 带令牌 API；令牌只从本机读。
DYN_API = ("https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/"
           "dynamic.json?ref=master&access_token=")
DYN_FILE = os.path.join(HERE, "dynamic.json")


# ---------------------------------------------------------------- 基础

def http_get(url, enc="utf-8", referer=None, timeout=12):
    hdr = dict(UA)
    if referer:
        hdr["Referer"] = referer
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, "ignore")


def to_sina(code):
    """600519 -> sh600519；000001 -> sz000001；430047 -> bj430047"""
    c = code.strip().lower()
    if c.startswith(("sh", "sz", "bj")):
        return c
    if c.startswith(("6", "9")):
        return "sh" + c
    if c.startswith(("4", "8")):
        return "bj" + c
    return "sz" + c


def to_secid(code):
    c = code.strip().lower()
    c = c[2:] if c.startswith(("sh", "sz", "bj")) else c
    return ("1." if c.startswith(("6", "9")) else "0.") + c


def bare(code):
    c = code.strip().lower()
    return c[2:] if c.startswith(("sh", "sz", "bj")) else c


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def floor5(hm):
    """09:47 -> 09:45；13:03 -> 13:00"""
    h, m = int(hm[:2]), int(hm[3:5])
    return "%02d:%02d" % (h, (m // 5) * 5)


def _mins(hm):
    return int(hm[:2]) * 60 + int(hm[3:5])


def in_slot(hm):
    """当前时刻是否落在某个判定时点的窗口内。"""
    t = _mins(hm)
    return any(0 <= t - _mins(s) <= SLOT_WINDOW for s in VOL_SLOTS)


# ---------------------------------------------------------------- 取数

def fetch_names(codes):
    """东财 ulist 批量拿 名称/涨幅/现价，返回 {裸代码: {...}}。

    290 只实测一次请求 0.22s（secid 上限约 150），分 2 批串行。
    不要并发：同时打 3 批会被 push2 静默丢一批，返回空数组而不是报错，
    结果就是部分股票只能显示代码、没有名称。串行 2 批总成本 0.3s，不值当冒险。
    失败时返回空，调用方退化为"名称=代码"。
    """
    out = {}
    chunks = [codes[i:i + 145] for i in range(0, len(codes), 145)]
    for ch in chunks:
        url = ULIST.format(secids=",".join(to_secid(c) for c in ch))
        diff = []
        for _ in range(3):
            try:
                j = json.loads(http_get(url, referer="https://quote.eastmoney.com/"))
                diff = (j.get("data") or {}).get("diff") or []
                if diff:
                    break
            except Exception:
                pass
            time.sleep(0.35)
        for d in diff:
            out[bare(str(d.get("f12", "")))] = {
                "name": d.get("f14") or "",
                "pct": _f(d.get("f3")),
                "price": _f(d.get("f2")),
                "amount": _f(d.get("f6")),
                "vr": _f(d.get("f10")),          # 量比（东财标准口径）
            }
    return out


def fetch_bars(code):
    """拉最近 60 根 5 分钟 K（含当日 48 根）。失败返回 []。"""
    url = K5.format(sym=to_sina(code))
    for _ in range(3):
        try:
            t = http_get(url, referer="https://finance.sina.com.cn").strip()
            if not t or t in ("null", "[]"):
                time.sleep(0.2)
                continue
            return json.loads(t)
        except Exception:
            time.sleep(0.3)
    return []


def day_bars(raw, day, upto=None):
    """截出当日 bar，upto='10:05' 时只保留 <=10:05 的（回放用）。"""
    out = []
    for b in raw or []:
        d = b.get("day", "")
        if not d.startswith(day):
            continue
        hm = d[11:16]
        if upto and hm > upto:
            continue
        o, lo, c, v = _f(b.get("open")), _f(b.get("low")), _f(b.get("close")), _f(b.get("volume"))
        if o <= 0 or v <= 0:
            continue
        out.append({"hm": hm, "o": o, "l": lo, "c": c, "v": v})
    out.sort(key=lambda x: x["hm"])
    return out


# ---------------------------------------------------------------- 判定

def surge_hit(bars, min_run=MIN_RUN, min_run_pm=MIN_RUN_PM,
              vol_mult=VOL_MULT, min_pct=MIN_PCT):
    """以最新一根结尾，找最长的"量增 + 低点抬高"连续段。

    返回 dict 或 None。i 是段尾下标，L 是段长。
    从后往前找：先试最新根，不满足再看前一根（补报漏跑的场景）。

    分时段：命中根落在上午（<12:00）要求连续 min_run 根，下午（>=12:00）
    要求 min_run_pm 根。依据 2026-11-11 回测：下午信号质量天然高于上午
    （上午命中→收盘 +0.83% vs 下午 +1.63%），故下午更严、宁缺毋滥；
    上午保留较低门槛、抓早盘时效。
    """
    n = len(bars)
    if n < min(min_run, min_run_pm):
        return None
    first_vol = bars[0]["v"]
    base_open = bars[0]["o"]
    if first_vol <= 0 or base_open <= 0:
        return None

    for i in range(n - 1, -1, -1):
        mr = min_run_pm if bars[i]["hm"] >= "12:00" else min_run
        if i < mr - 1:
            continue
        L = 1
        while (i - L >= 0
               and bars[i - L + 1]["v"] > bars[i - L]["v"]
               and bars[i - L + 1]["l"] > bars[i - L]["l"]):
            L += 1
        if L < mr:
            continue
        # ① 放量：末根量要压过当日首根
        if bars[i]["v"] <= first_vol * vol_mult:
            continue
        pct = (bars[i]["c"] / base_open - 1) * 100
        # ④ 闸门：必须是真的在涨
        if pct < min_pct:
            continue
        return {"i": i, "run": L, "volx": bars[i]["v"] / first_vol, "pct": pct}
    return None


# ---------------------------------------------------------------- 状态

def _load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 主流程

def _gitee_token():
    """令牌只从本机读（环境变量 → ~/.aistocks/token → 部署目录副本）。

    绝不写进脚本：仓库公开，硬编码令牌等于公开泄露。SYSTEM 身份运行时 `~` 指向
    systemprofile，所以部署目录的 gitee_token.txt 是必需项。
    """
    t = (os.environ.get("GITEE_TOKEN") or "").strip()
    if t:
        return t
    for p in (os.path.join(os.path.expanduser("~"), ".aistocks", "token"),
              os.path.join(HERE, "gitee_token.txt")):
        try:
            if p and os.path.exists(p):
                t = open(p, encoding="utf-8").read().strip()
                if t:
                    return t
        except Exception:
            continue
    return ""


def _dyn_usable(j):
    """本地缓存的池子能否用：day 合法、不在未来、非空。"""
    try:
        day = (j or {}).get("day") or ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return False
        if day > datetime.now(CST).strftime("%Y-%m-%d"):
            return False
        return bool(j.get("symbols"))
    except Exception:
        return False


def load_dynamic():
    """读 dynamic.json，返回 (day, [codes])。顺序：本地缓存 → raw → 带令牌 API。"""
    try:
        with open(DYN_FILE, "rb") as f:
            j = json.loads(f.read().decode("utf-8"))
        if _dyn_usable(j):
            codes = [bare(str(s)) for s in (j.get("symbols") or [])]
            codes = [c for c in codes if c]
            if codes:
                return j.get("day", ""), codes
    except Exception:
        pass

    tok = _gitee_token()
    cands = [(DYN_URL + "&t=%d" % int(time.time()), "")]
    if tok:
        cands.append((DYN_API + tok, "api"))
    for u, kind in cands:
        try:
            t = http_get(u, referer="https://gitee.com/", timeout=8)
            if not t:
                continue
            if kind == "api":
                import base64 as _b64
                t = _b64.b64decode(json.loads(t)["content"]).decode("utf-8")
            j = json.loads(t)
            codes = [bare(str(s)) for s in (j.get("symbols") or [])]
            codes = [c for c in codes if c]
            if not codes:            # 空池不覆盖本地好缓存
                continue
            try:                     # 落本地缓存，供下一轮/限流时兜底
                tmp = DYN_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(j, f, ensure_ascii=False)
                os.replace(tmp, DYN_FILE)
            except Exception:
                pass
            return j.get("day", ""), codes
        except Exception:
            time.sleep(0.3)
    return "", []


def scan(codes, day=None, upto=None, now_hm=None, use_cache=True, force=False,
         verbose=False):
    """扫一遍，返回 (signals, stats)。

    signals 是该时点"截至此刻的全部命中"，按涨幅降序，不截断 ——
    截断会让"上一轮已推的那几只"永久占住名额，后面的再也推不出来。
    真正的一天一次由 push.py 的 sym|rule 去重负责。

    force=True 时忽略判定时点表（手动跑 / 回放用）。
    """
    now = datetime.now(CST)
    day = day or now.strftime("%Y-%m-%d")
    now_hm = now_hm or now.strftime("%H:%M")
    t0 = time.time()

    if not force and not upto and not in_slot(now_hm):
        return [], {"day": day, "asof": now_hm, "skip": "off_slot",
                    "cost_ms": int((time.time() - t0) * 1000)}

    # 同一根 K 的判定结果必然相同 —— 直接复用，省掉一轮 8s
    if use_cache and not upto:
        c = _load(CACHE_FILE, {})
        if c.get("day") == day and c.get("latest") and c.get("latest") == floor5(now_hm):
            return c.get("signals") or [], dict(c.get("stats") or {}, cached=True)

    meta = fetch_names(codes)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        raws = list(ex.map(fetch_bars, codes))

    hits = []
    ok = 0
    latest = ""
    for code, raw in zip(codes, raws):
        bars = day_bars(raw, day, upto)
        if not bars:
            continue
        ok += 1
        if bars[-1]["hm"] > latest:
            latest = bars[-1]["hm"]
        h = surge_hit(bars)
        if not h:
            continue
        b = bars[h["i"]]
        m = meta.get(code) or {}
        name = m.get("name") or code
        hits.append({
            "sym": to_sina(code), "name": name, "rule": "volup", "bar": b["hm"],
            "pct": round(h["pct"], 2), "run": h["run"], "volx": round(h["volx"], 2),
            "price": round(b["c"], 2),
            "text": ("%s %s 持续放量上涨：连续 %d 根量增且低点抬高，"
                     "末根量为 09:35 的 %.2f 倍，较开盘 %+.2f%%（现 %.2f）"
                     % (name, b["hm"], h["run"], h["volx"], h["pct"], b["c"])),
        })

    hits.sort(key=lambda x: -x["pct"])
    total_hit = len(hits)

    stats = {
        "day": day, "asof": latest, "total": len(codes), "ok": ok,
        "hits": total_hit, "shown": len(hits),
        "cost_ms": int((time.time() - t0) * 1000),
    }

    if use_cache and not upto and latest and latest >= floor5(now_hm):
        _save(CACHE_FILE, {"day": day, "latest": latest,
                           "signals": hits, "stats": stats})

    if verbose:
        sys.stderr.write("[surge] %s ok=%d/%d hits=%d %dms\n"
                         % (day, ok, len(codes), total_hit, stats["cost_ms"]))
    return hits, stats


def scan_volratio(codes, day=None, now_hm=None, force=False, verbose=False,
                   priority=None):
    """量比放大扫描。一次 ulist 拿全池量比，阈值按"同时刻全池中位 × VR_MULT"自适应。

    只花一次 0.22s 的批量快照，不拉任何 K 线 —— 量比本身就是东财算好的。
    返回 (signals, stats)。rule='volratio' 不带时点，同一只股票当天只推一次，
    所以 6 个时点是"检查机会"而不是"必须推 6 条"：没满足就不发。

    priority：重点关注（focus）代码集合。这些票即使量比排不进前 VR_PER_SLOT，
    也单独保底放行、且不挤占动态池的名额（用户 2026-11-11 17:24 拍板）。
    口径限制：阈值仍按动态池（热门股）同时刻中位 ×3 算，focus 是非热门票，
    这里只让它有资格被检视，命中率天然偏低 —— 已知限制，见台账。
    """
    now = datetime.now(CST)
    day = day or now.strftime("%Y-%m-%d")
    now_hm = now_hm or now.strftime("%H:%M")
    t0 = time.time()

    if not force and now_hm not in VR_SLOTS:
        return [], {"day": day, "asof": now_hm, "skip": "off_slot",
                    "cost_ms": int((time.time() - t0) * 1000)}

    meta = fetch_names(codes)
    rows = [(c, v) for c, v in meta.items() if v["vr"] > 0]
    cost = lambda: int((time.time() - t0) * 1000)
    if len(rows) < 10:
        # 09:32 那会儿东财可能还没算出量比，全池拿不到值就跳过，等 09:35
        return [], {"day": day, "asof": now_hm, "error": "no_data",
                    "got": len(rows), "cost_ms": cost()}

    vrs = sorted(v["vr"] for _, v in rows)
    med = vrs[len(vrs) // 2]
    th = max(med * VR_MULT, VR_MIN_ABS)

    hits = []
    for code, v in rows:
        if v["vr"] < th:
            continue
        if not (VR_PCT_LO <= v["pct"] <= VR_PCT_HI):
            continue
        hits.append({
            "sym": to_sina(code), "name": v["name"] or code, "rule": "volratio",
            "bar": now_hm, "vr": round(v["vr"], 1), "pct": round(v["pct"], 2),
            "price": v["price"], "med": round(med, 2), "th": round(th, 1),
            "text": ("%s %s 量比放大到 %.1f 倍（同时刻全池中位 %.1f 倍），"
                     "涨 %.2f%%，现 %.2f"
                     % (v["name"] or code, now_hm, v["vr"], med, v["pct"], v["price"])),
        })
    hits.sort(key=lambda x: -x["vr"])
    total = len(hits)
    # focus 单独保底：动态池仍取前 VR_PER_SLOT 只，focus 命中全量追加且不占名额。
    pri = set(bare(str(c)) for c in (priority or ()))
    pool_hits = [h for h in hits if bare(h["sym"]) not in pri]
    focus_hits = [h for h in hits if bare(h["sym"]) in pri]
    hits = pool_hits[:VR_PER_SLOT] + focus_hits

    stats = {"day": day, "asof": now_hm, "total": len(codes), "got": len(rows),
             "median_vr": round(med, 2), "threshold": round(th, 1),
             "hits": total, "shown": len(hits), "cost_ms": cost()}
    if verbose:
        sys.stderr.write("[volratio] %s got=%d med=%.2f th=%.1f hits=%d %dms\n"
                         % (now_hm, len(rows), med, th, total, stats["cost_ms"]))
    return hits, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="扫描并输出 JSON")
    ap.add_argument("--vr", action="store_true", help="改为量比放大扫描（volratio）")
    ap.add_argument("--at", default="", help="模拟某个时点，如 09:32（配 --force）")
    ap.add_argument("--symbols", default="", help="逗号分隔代码，缺省读 dynamic.json")
    ap.add_argument("--upto", default="", help="只看到某个时点，如 10:05（回放）")
    ap.add_argument("--dry-run", action="store_true", help="不写缓存")
    ap.add_argument("--force", action="store_true", help="忽略判定时点表")
    ap.add_argument("--pretty", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    if not args.scan:
        ap.print_help()
        return

    if args.symbols:
        codes = [bare(s) for s in args.symbols.split(",") if s.strip()]
        dyn_day = ""
    else:
        dyn_day, codes = load_dynamic()
        if not codes:
            print(json.dumps({"error": "dynamic.json 拉取失败或为空"}, ensure_ascii=False))
            return

    if args.vr:
        sigs, stats = scan_volratio(codes, now_hm=args.at or None,
                                    force=args.force, verbose=args.verbose)
    else:
        sigs, stats = scan(codes, upto=args.upto or None, force=args.force,
                           use_cache=not args.dry_run, verbose=args.verbose)
    stats["dyn_day"] = dyn_day

    print(json.dumps({"stats": stats, "signals": sigs},
                     ensure_ascii=False, indent=2 if args.pretty else None))


if __name__ == "__main__":
    main()
