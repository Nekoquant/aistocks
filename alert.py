#!/usr/bin/env python3
"""盘中特别关注告警 —— 无状态版。

设计前提（已实测）：定时任务每次触发跑在一次性沙箱副本里，写入不回流、
任务之间不共享任何文件。因此本脚本**不读也不写任何状态文件**。

去重靠数据本身：每次回看当日全部 5 分钟线，只有"这一天第一次满足条件"的
那一根才报。因此同一事件不会在后续轮次重复播报，也不需要冷却计时器。

已知代价（无状态设计的必然）：脚本无法区分"上次已经报过"和"上次任务没在跑"。
如果某一轮任务失败，而那一轮恰好是当日首次触发，这次触发就会永久丢失。
5 分钟粒度下概率很低；要彻底消除只能依赖跨轮持久状态，而定时任务沙箱
之间不共享存储（已实测），所以这个代价无法避免。

用法:
  python3 alert.py                     # 盘中运行，非交易时段静默
  python3 alert.py --force             # 盘后调试 / 补跑
  python3 alert.py --only focus        # 只跑 focus 组（默认）
  python3 alert.py --only all          # 跑全部自选
  python3 alert.py --pretty --out a.json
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

_HERE = os.path.dirname(os.path.abspath(__file__))
SURGE_PATH = os.path.join(_HERE, "surge.py")
PULL_TIMEOUT = 8             # 单个自举文件的 HTTP 超时（秒），并行拉取，最坏只拖这么久

# 需要从仓库下发到本机的文件：run.bat 只拉 alert.py / surge.py / watchlist.json /
# sync.py 四个，这里补齐运维侧（pool.py）与告警侧（etf_watch.py / etf_list.json），
# 让 15:05 的 AShareSync-Daily 和 ETF 槽判定始终跑到新版，做到 PC 端零手动操作。
# surge.py / sync.py 虽然 run.bat 每轮已拉，仍列进来：万一 PC 端 run.bat 还是旧版
# （不会每轮拉），这里是唯一兜底。
#
# 2026-11-28 改：原先是「本地 mtime 超过 20 小时才去拉」，而内容比对写在
# _pull_repo_file 内部 —— 于是「刚写过但内容是旧版」的文件（例：18:08 手补过
# pool.py，内容仍是旧版）会被 mtime 判成新鲜，最多滞留 20 小时，次日 15:05 的
# 同步任务仍然跑旧代码，且日志上看不出任何异常。现在改为每轮都拉、由内容比对
# 决定要不要落盘：一致只 os.utime 刷 mtime，不一致才覆盖（覆盖前留 .bak）。
# 代价：每轮多 5 个 HTTP GET（合计约 60KB），与 run.bat 已有的每轮 4 拉同量级。
BOOTSTRAP_FILES = (
    ("surge.py", b"def surge_hit"),
    ("sync.py", b"def cmd_snapshot"),
    ("pool.py", b"def fetch_pool"),
    # 宽基 ETF 15 分钟告警引擎 + 观察池清单（2026-11-13 接入 PC 端告警链路）。
    ("etf_watch.py", b"def scan_windows"),
    ("etf_list.json", b'"groups"'),
    # 分钟级面板快照 / 当日回放 / 同口径分位基线（2026-12-23 L1+L2）
    ("timeline.py", b"def collect"),
)


def _looks_valid(name, data):
    """.py 先编译、.json 先解析 —— 别把错页/半截/语法错的坏文件写死在本机。"""
    try:
        if name.endswith(".py"):
            compile(data, name, "exec")
        elif name.endswith(".json"):
            json.loads(data.decode("utf-8"))
        return True
    except Exception:
        return False


def _pull_repo_file(name, marker, dst):
    """从仓库取一个文件落盘（内容校验 + 覆盖前留 .bak）。成功返回 True。"""
    import base64 as _b64
    # 2026-12-12：Gitee 两个号（neko9e / neko-quant）先后被封，raw 与 API 同时 403。
    # 改走 GitCode（v5 完全同构）。注意 GitCode 网页侧 /raw/ 返回的是 HTML 壳，
    # 纯文本直链在 api 域名下，且公开仓匿名可读 —— 所以不需要令牌也能自举。
    for _u in ("https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw/"
               + name + "?ref=master",
               "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/"
               + name + "?ref=master"):
        try:
            _r = urllib.request.urlopen(urllib.request.Request(
                _u, headers={"User-Agent": "ashare/1.0"}), timeout=PULL_TIMEOUT)
            _body = _r.read()
            if "/contents/" in _u:
                _body = _b64.b64decode(json.loads(_body)["content"])
            if marker not in _body:                # 防止把错误页写成代码
                continue
            if not _looks_valid(name, _body):      # 防止把坏文件写死在本机
                continue
            if os.path.exists(dst):
                try:
                    with open(dst, "rb") as _o:
                        if _o.read() == _body:
                            os.utime(dst, None)   # 内容一致：只刷新 mtime，不必重写
                            return True
                    os.replace(dst, dst + ".bak")  # 覆盖前留底，防本地未推送的改动被静默覆盖
                except Exception:
                    pass
            _tmp = dst + ".tmp"
            with open(_tmp, "wb") as _f:
                _f.write(_body)
            os.replace(_tmp, dst)      # 原子替换：别让 15:05 的同步任务读到半截文件
            return True
        except Exception:
            continue
    return False


_BOOT_STATE = {"fail": 0, "until": 0.0}


def _refresh_bootstrap():
    """每轮把 BOOTSTRAP_FILES 与仓库对一次（并行，最坏只等一个 PULL_TIMEOUT）。

    全部 try 包住：自举失败绝不影响行情判定（最坏只是动态池这轮不更新）。

    2026-12-12：Gitee 账号被平台封禁后，raw 与 API 双通道恒失败。若不加熔断，
    每轮（3 分钟一次）都要空等 PULL_TIMEOUT×2，把盘中告警拖慢十几秒。这里做
    「连续 3 轮全失败 → 冷却 30 分钟再试」，恢复后自动重新生效，不永久关闭。
    """
    if time.time() < _BOOT_STATE["until"]:
        return
    _jobs = [(n, m, os.path.join(_HERE, n)) for n, m in BOOTSTRAP_FILES]
    _ok = 0
    try:
        with ThreadPoolExecutor(max_workers=len(_jobs)) as _ex:
            _futs = [_ex.submit(_pull_repo_file, n, m, d) for n, m, d in _jobs]
            for _f in _futs:
                try:
                    if _f.result():
                        _ok += 1
                except Exception:
                    pass
    except Exception:                     # 线程池本身异常时退化为串行
        for n, m, d in _jobs:
            try:
                if _pull_repo_file(n, m, d):
                    _ok += 1
            except Exception:
                pass
    if _ok:
        _BOOT_STATE["fail"] = 0
        return
    _BOOT_STATE["fail"] += 1
    if _BOOT_STATE["fail"] >= 3:          # 连续 3 轮全军覆没：仓库不可用，歇 30 分钟
        _BOOT_STATE["until"] = time.time() + 1800
        _BOOT_STATE["fail"] = 0


# 先下发、再 import：这样「推了新版 surge.py」当轮就生效，不必等下一轮。
try:
    _refresh_bootstrap()
except Exception:
    pass

try:
    import surge                      # 量价异动（volup / volratio），与资金流平级
except Exception:                     # 缺文件/坏文件时只关掉这两类信号，不影响其余规则
    surge = None

CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/1.0)"}

QT = "https://qt.gtimg.cn/q="
KLINE = ("https://quotes.sina.cn/cn/api/json_v2.php/"
         "CN_MarketDataService.getKLineData?symbol={sym}&scale={scale}&ma=no&datalen={n}")
QFQ = "https://finance.sina.com.cn/realstock/company/{sym}/qfq.js"
# 东财个股资金流（1 分钟线）。klt=1 返回当日逐分钟，最后一根 f52 是当日累计主力净流入。
FFLOW = ("https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
         "?lmt=0&klt=1&secid={secid}&fields1=f1,f2,f3,f7"
         "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65")

DEFAULT_PCT = 5.0
DEFAULT_MA = [20, 60]
# 资金流异动阈值：主力净流入额（元）与净流入占成交额的比例。
# 二者是业内通用口径给的初值，需按个股市值分档回测，不是验证过的策略。
# 占比取 5% 而非 10%：放量（尤其接近涨停）日成交额大，占比自然被摊薄——
# 实测震裕科技放量日主力净流入 5600 万、占比仅 5.2%，10% 会漏掉。
DEFAULT_FLOW_MIN = 30_000_000   # 3000 万
DEFAULT_FLOW_RATIO = 0.05       # 5%
# 早盘黄金半小时的资金流采样时点：到点必推快照（rule 带时点，去重按"时点"各一次）。
# 规则里可用 "slots" 覆盖；不带则用这个默认表。
FLOW_SLOTS = ["09:31", "09:32", "09:35", "09:40", "09:45", "10:00"]
# 动态池（每日自动更新的活跃股池）：只做资金异动榜单扫描，不做价格检测。
# 2026-12-12：本机出口 IP 的 Gitee 匿名读被风控（raw 恒 403，换 UA/Referer 无效），
# 而原先只读 raw —— 于是动态池静默变空，scan_dynamic 与 dyn_pct 全哑（不报错、只是没信号）。
# 现在改为三级：本地缓存 → 公开 raw → 带令牌 contents API；远端取到就落本地缓存。
DYN_URL = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw/dynamic.json?ref=master"
DYN_API = ("https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/"
           "dynamic.json?ref=master&access_token=")
DYN_FILE = os.path.join(_HERE, "dynamic.json")
DYN_MIN = 200_000_000   # 主力净流入 >= 2 亿（2026-11-11 由 1 亿收紧）
DYN_RATIO = 0.15        # 净占比 >= 15%（2026-11-11 由 10% 收紧）
# 动态池涨跌异动（2026-11-18 用户拍板）：|涨跌幅| >= 5% 报一条，附一句话客观归因。
# 归因只用可观测数据（量比/资金/涨跌停/振幅），不编造新闻因果——守数据真实性红线。
DYN_PCT = 5.0
DYN_PCT_SLOTS = [10 * 60 + 30, 14 * 60]   # 10:30 / 14:00 各扫一次（用户拍板双时点）
CLIST_FLOW = ("https://push2.eastmoney.com/api/qt/clist/get?pn={pn}&pz=100&po=1&np=1"
              "&fltt=2&invt=2&fid=f62&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
              "&fields=f12,f14,f62,f184")
# 判定回溯窗口（5 分钟线根数）。12 根 = 1 小时。
# 任务漏跑时，窗口内的信号仍能被补报；真正的"一天只推一次"由 push.py 去重。
LOOKBACK = 12
# 自选逐只判定的并发路数（2026-11-11 17:48 用户拍板）。只改 alert.py 内部调度：
# 请求总数、信号结构、去重键、时点闸门、投递链路一律不变，仅把串行 K 线拉取并行化。
# 6 路与 surge.scan 同源实测一致；10:00 半小时时点串行 104.6s，并发后 40.1s
# （2026-11-11 实测，290 只动态池，仅判定阶段；不含 scan_dynamic 与 scan_etf）。
# 早期注释写的"约 20s"与实测差一倍，2026-11-13 复盘时按注释判会误判，已改回实测值。
ALERT_WORKERS = 6

# MACD 时点闸门（2026-11-11 起）：60 分钟 MACD + 日线金叉半小时一次，
# 日线 MACD 只在 14:30 一次；watch/focus 两组都套（MACD 是慢指标，实时判无新增信息）。
# watch 组 pct 也走半小时闸门；focus 组 pct/ma/high 仍实时。
# 闸门用"分钟窗口"而非精确匹配：本机每 1 分钟一轮，数据有 1~2 分钟延迟。
HALF_HOUR_SLOTS = [10 * 60, 10 * 60 + 30, 11 * 60, 11 * 60 + 30,
                   13 * 60, 13 * 60 + 30, 14 * 60, 14 * 60 + 30]
MACD_DAY_SLOT = 14 * 60 + 30
SLOT_WINDOW = 3          # 时点后 3 分钟内仍算命中窗口
DIVG_WINDOW = 3          # 背离确认后 3 根内可报（配合 push.py 去重）

# ---------------------------------------------------------------- 规则总开关
# 主力净流入拆两个口径，独立开关：
#   ENABLE_FLOW      手动自选的逐只快照/异动（fflow f52）—— 2026-11-11 起下线。
#        依据：当日回放 42 条快照占早间推送 74%，平均 -0.87%、胜率 24%，
#        「报净流入」与「报净流出」后续几乎无差别（-0.89% vs -0.85%）→ 无区分度。
#   ENABLE_FLOW_DYN  资金流入榜（clist f62）—— 保留，阈值 >=2亿 且 >=15%，
#        候选 = 动态池 ∪ 全部手动自选（2026-11-11 放宽，自选不再被 exclude 剔除）。
# 注意：alert.py 由两侧并发改动，整文件 PUT 若基于旧副本会吞掉对方改动。
#       11-11 15:03 盯盘助手提交 MACD 改造（用户授意、改动有效且已完整保留）时，
#       曾顺带把本开关与 2亿/15% 覆盖回旧值，导致榜单当天未上线。
#       改 alert.py 请带 sha 读-改-写，勿用旧副本整文件覆盖。
ENABLE_FLOW = False
ENABLE_FLOW_DYN = True


# ---------------------------------------------------------------- 基础

def http_get(url, enc="utf-8", referer="https://finance.sina.com.cn", timeout=12):
    req = urllib.request.Request(url, headers={**UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, "ignore")


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def normalize(raw):
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if re.fullmatch(r"(sh|sz|bj)\d{6}", s):
        return s
    if not re.fullmatch(r"\d{6}", s):
        return ""
    if s.startswith(("6", "9")):
        return "sh" + s
    if s.startswith(("0", "2", "3")):
        return "sz" + s
    if s.startswith(("4", "8", "920")):
        return "bj" + s
    return ""


def session_of(now):
    if now.weekday() >= 5:
        return "closed"
    t = now.hour * 60 + now.minute
    if t < 9 * 60 + 30:
        return "pre"
    if t <= 11 * 60 + 30:
        return "open"
    if t < 13 * 60:
        return "lunch"
    if t <= 15 * 60:
        return "open"
    return "closed"


# ---------------------------------------------------------------- 取数

def fetch_quotes(symbols):
    out = {}
    for i in range(0, len(symbols), 60):
        chunk = symbols[i:i + 60]
        try:
            text = http_get(QT + ",".join(chunk), enc="gbk", referer="https://gu.qq.com/")
        except Exception:
            continue
        for line in text.splitlines():
            m = re.match(r'v_([a-z]{2}\d{6})="(.*)";?\s*$', line.strip())
            if not m:
                continue
            f = m.group(2).split("~")
            if len(f) < 40:
                continue
            out[m.group(1)] = {
                "name": f[1].strip(), "price": _f(f[3]), "pc": _f(f[4]),
                "pct": _f(f[32]), "high": _f(f[33]), "low": _f(f[34]),
                "amount": _f(f[37]) * 10000,  # f[37] 是成交额（万元）→ 元
            }
    return out


def to_secid(sym):
    """腾讯/新浪风格符号 → 东财 secid：sh601579 → 1.601579，sz300750 → 0.300750。"""
    if sym.startswith("sh"):
        return "1." + sym[2:]
    return "0." + sym[2:]


def fetch_flow(sym):
    """当日累计主力净流入额（元）。失败返回 0.0（调用方据此降级为不判定）。"""
    if not ENABLE_FLOW:
        return 0.0
    u = FFLOW.format(secid=to_secid(sym))
    for _ in range(2):
        try:
            t = http_get(u, referer="https://quote.eastmoney.com/")
            if not t:
                continue
            j = json.loads(t)
            kl = (j.get("data") or {}).get("klines") or []
            if not kl:
                return 0.0
            # 最后一根：时间, 主力净流入, 小单, 中单, 大单, 超大单
            parts = kl[-1].split(",")
            if len(parts) < 2:
                return 0.0
            return _f(parts[1])
        except Exception:
            continue
    return 0.0


def fetch_clist_flow(pn):
    """拉主力净流入排行榜一页（f62 降序）。返回 [{sym,name,net,ratio}]，失败返回 []。"""
    if not ENABLE_FLOW_DYN:
        return []
    u = CLIST_FLOW.format(pn=pn)
    for _ in range(2):
        try:
            t = http_get(u, referer="https://quote.eastmoney.com/")
            if not t:
                continue
            j = json.loads(t)
            diff = (j.get("data") or {}).get("diff") or []
            out = []
            for r in diff:
                net = _f(r.get("f62"))
                if net <= 0:
                    continue
                out.append({
                    "sym": normalize(r.get("f12", "")),
                    "name": r.get("f14", ""),
                    "net": net,
                    "ratio": _f(r.get("f184")) / 100.0,   # f184 是百分比数值，转成小数
                })
            return out
        except Exception:
            continue
    return []


def _gitee_token():
    """令牌只从本机读：环境变量 → ~/.aistocks/token → 部署目录副本。

    绝不硬编码进脚本 —— 仓库是公开的，任何写死的令牌都等于公开泄露。
    计划任务以 SYSTEM 身份运行时 `~` 指向 systemprofile，所以必须有部署目录
    下的 gitee_token.txt 副本，这也是 sync.py / pool.py 同一套查找顺序。
    """
    _t = (os.environ.get("GITEE_TOKEN") or "").strip()
    if _t:
        return _t
    for _p in (os.path.join(os.path.expanduser("~"), ".aistocks", "token"),
               os.path.join(_HERE, "gitee_token.txt")):
        try:
            if _p and os.path.exists(_p):
                _t = open(_p, encoding="utf-8").read().strip()
                if _t:
                    return _t
        except Exception:
            continue
    return ""


def _dyn_norm(_j):
    """统一成 (day, set(规范化代码))。"""
    _syms = {normalize(s) for s in (_j.get("symbols") or [])}
    _syms.discard("")
    return _j.get("day", ""), _syms


def _dyn_local():
    """本地缓存是否可用：day 合法、不在未来、池子非空。不可用返回 None。"""
    try:
        with open(DYN_FILE, "rb") as _f:
            _j = json.loads(_f.read().decode("utf-8"))
        _day = _j.get("day") or ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", _day):
            return None
        if _day > datetime.now(CST).strftime("%Y-%m-%d"):
            return None
        if not (_j.get("symbols") or []):
            return None
        return _j
    except Exception:
        return None


def _dyn_save(_j):
    """远端取得的池子落本地（原子替换），供下一轮及断网/限流时兜底。"""
    try:
        _tmp = DYN_FILE + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as _f:
            json.dump(_j, _f, ensure_ascii=False)
        os.replace(_tmp, DYN_FILE)
    except Exception:
        pass


def fetch_dynamic():
    """拉动态池 dynamic.json。返回 (day, set(规范化代码))。失败返回 ("", set())。

    顺序：本地缓存 → 公开 raw → 带令牌 contents API。
    本地有可用缓存就直接用（同一天内不必反复打 Gitee，省令牌配额）；
    远端取到新池子会落本地，所以第二天 raw 仍被封也能靠缓存顶上。
    """
    _j = _dyn_local()
    if _j is not None:
        return _dyn_norm(_j)

    _tok = _gitee_token()
    _cands = [(DYN_URL + "&t=%d" % int(time.time()), "")]
    if _tok:
        _cands.append((DYN_API + _tok, "api"))
    for _u, _kind in _cands:
        try:
            _t = http_get(_u, referer="https://gitee.com/", timeout=8)
            if not _t:
                continue
            if _kind == "api":
                import base64 as _b64
                _t = _b64.b64decode(json.loads(_t)["content"]).decode("utf-8")
            _j = json.loads(_t)
            if not (_j.get("symbols") or []):     # 空池不覆盖本地好缓存
                continue
            _dyn_save(_j)
            return _dyn_norm(_j)
        except Exception:
            continue
    return "", set()


def fetch_kline(sym, scale=5, n=60):
    u = KLINE.format(sym=sym, scale=scale, n=n)
    for _ in range(2):
        try:
            t = http_get(u).strip()
            if not t or t in ("null", "[]"):
                continue
            arr = json.loads(t)
            return [{"day": b["day"], "open": _f(b["open"]), "high": _f(b["high"]),
                     "low": _f(b["low"]), "close": _f(b["close"]),
                     "volume": _f(b["volume"])} for b in arr]
        except Exception:
            continue
    return []


def fetch_qfq(sym):
    try:
        t = http_get(QFQ.format(sym=sym), enc="gbk")
        body = t[t.index("{"):t.rindex("}") + 1]
        j = json.loads(body)
        return sorted([(x["d"], _f(x["f"])) for x in (j or {}).get("data", [])],
                      key=lambda z: z[0])
    except Exception:
        return []


def adjust_close(bars, fac):
    """前复权收盘序列：历史价 = close ÷ f。最新交易日 f=1，故今日价可直接与均线比。"""
    out = []
    for b in bars:
        d = b["day"][:10]
        f = 1.0
        for dd, ff in fac:
            if dd <= d:
                f = ff
            else:
                break
        out.append(b["close"] / f if f > 0 else b["close"])
    return out


def ma_value(adj_closes, period, today_price=None, today_in=False):
    """最近 period 根复权收盘的均值；若最后一根是今日且给了实时价，用实时价替换。"""
    arr = list(adj_closes)
    if today_in and today_price and arr:
        arr[-1] = today_price
    if len(arr) < period:
        return None
    return sum(arr[-period:]) / period


def _ema(arr, n):
    if not arr:
        return []
    k = 2 / (n + 1)
    e = arr[0]
    out = [e]
    for v in arr[1:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def calc_macd(closes):
    """MACD(12,26,9)。输入收盘序列（>=35 根）。返回 (dif, dea, hist) 或 None。"""
    if len(closes) < 35:
        return None
    e12 = _ema(closes, 12)
    e26 = _ema(closes, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = _ema(dif, 9)
    hist = [2 * (a - b) for a, b in zip(dif, dea)]
    return dif, dea, hist


def _extrema(seq, kind, w=2):
    out = []
    for i in range(w, len(seq) - w):
        seg = seq[i - w:i + w + 1]
        if kind == "bottom" and seq[i] == min(seg) and seq[i] < seq[i - 1] and seq[i] < seq[i + 1]:
            out.append(i)
        if kind == "top" and seq[i] == max(seg) and seq[i] > seq[i - 1] and seq[i] > seq[i + 1]:
            out.append(i)
    return out


def latest_divergence(closes, dif, kind, lookback=30):
    """最近 lookback 根内的最新一次背离。返回 (索引, 价格, DIF值) 或 None。
    kind='bottom'：价格创新低但 DIF 谷抬高（底背离）；
    kind='top'：价格创新高但 DIF 峰降低（顶背离）。"""
    n = len(closes)
    lo = max(0, n - lookback)
    c = closes[lo:]
    d = dif[lo:]
    piv = _extrema(d, kind)
    for a, b in zip(piv, piv[1:]):
        if kind == "bottom" and c[b] < c[a] and d[b] > d[a]:
            return lo + b, c[b], d[b]
        if kind == "top" and c[b] > c[a] and d[b] < d[a]:
            return lo + b, c[b], d[b]
    return None


def in_slot(now, slots):
    """当前时刻是否落在某个时点窗口内。"""
    t = now.hour * 60 + now.minute
    return any(0 <= t - s <= SLOT_WINDOW for s in slots)


def gate_ok(kind, group, now):
    """按规则类型 + 分组决定本轮是否判定。

    volup（持续放量上涨）watch/focus/动态组统一每 15 分钟一次 —— 时点表由
    surge.VOLUP_SLOTS_MIN 单点定义，alert.py 与 surge.scan 共用，不会走偏。
    MACD 三件套 2026-11-18 起仅 focus 组判定（方案B：319 只 watch 不再收 MACD，
    回放实测省 26 条/日）；macd60/macross 半小时一次、macd_day 14:30 一次。
    watch 组 pct 2026-11-18 起改为 10:30 / 14:00 两个时点统一报 5%（原半小时一次）。
    focus 组 pct/ma/high 实时。
    """
    if kind == "volup":
        return surge is not None and in_slot(now, surge.VOLUP_SLOTS_MIN)
    # 方案B：MACD 三件套只给 focus（特别关注 2 只）；watch 一律不判。
    if kind in ("macd60", "macross", "macd_day") and group != "focus":
        return False
    if kind in ("macd60", "macross"):
        return in_slot(now, HALF_HOUR_SLOTS)
    if kind == "macd_day":
        return in_slot(now, [MACD_DAY_SLOT])
    if group == "watch" and kind == "pct":
        return in_slot(now, DYN_PCT_SLOTS)   # 10:30 / 14:00 双时点
    return True


# ---------------------------------------------------------------- 判定

def judge_one(sym, alias, quote, rules, day, group="focus"):
    """返回该票本次命中的信号列表。

    判定语义是"当日首次发生"：拿当日全部 5 分钟线回看，只有这一天第一次
    达到条件的那一根才报。这样既不依赖上一轮是否跑过（漏一轮也不会丢），
    同一个事件也不会在后续轮次里重复播报。
    """
    now = datetime.now(CST)
    sigs = []
    pc = quote.get("pc") or 0
    if pc <= 0:
        return sigs

    # 时点闸门：volup 两组统一每 15 分钟一次；MACD 三件套两组都走
    # 半小时/14:30；watch 组 pct 半小时一次，focus 组 pct/ma/high 实时。
    # 先筛出本轮要判定的规则，非时点轮次直接返回，零网络请求。
    active = [r for r in rules if gate_ok(r.get("type"), group, now)]
    if not active:
        return sigs
    kinds = {r.get("type") for r in active}

    bars, daily, bars60 = [], [], []
    if kinds & {"pct", "ma", "high", "volup"}:
        bars = [b for b in fetch_kline(sym, scale=5, n=60) if b["day"][:10] == day]
    if kinds & {"ma", "high", "macross", "macd_day"}:
        daily = fetch_kline(sym, scale=240, n=240)
    if "macd60" in kinds:
        bars60 = fetch_kline(sym, scale=60, n=1023)

    # 回溯窗口：最近 LOOKBACK 根 5 分钟线（1 小时）。
    #
    # 旧写法用 "当日此前只要有一根已经越过就跳过" 来判断首次，等于把 K 线
    # 历史当成 "已经推送过" 的状态。代价是致命的：某一轮任务没跑成（超时、
    # 断网、电脑睡眠），那根 bar 依然留在历史里，当天这条规则就永久静默，
    # 之后价格再冲上去也不报 —— 用户看到的是 "明明到过 5%，一条都没收到"。
    #
    # 现在改为只在窗口内回溯 "最近一次发生"，真正的一天一次交给 push.py 的
    # (sym, rule) 去重（它发送成功才落盘，是可靠的状态）。
    # 代价：信号最多迟到 LOOKBACK × 5 分钟，但不会再丢。
    win_start = max(0, len(bars) - LOOKBACK)
    win = bars[win_start:]
    name = alias or quote["name"]

    # 今日日 K 是否已包含今日 —— 有则用实时价替换，让均线/MACD 是当下的
    has_today = bool(daily) and daily[-1]["day"][:10] == day
    adj = adjust_close(daily, fetch_qfq(sym)) if daily else []
    now_hm = now.strftime("%H:%M")

    def pct_of(close):
        return (close / pc - 1) * 100

    for r in active:
        kind = r.get("type")

        if kind == "pct":
            val = abs(_f(r.get("value"), DEFAULT_PCT))
            if val <= 0:
                continue
            hit = None
            for b in win:
                p_cl = pct_of(b["close"])
                # high/low 缺失时接口给的是 0，直接用会算出 -100% 的假跌停
                hi = b["high"] if b["high"] else b["close"]
                lo = b["low"] if b["low"] else b["close"]
                # 冲高看 high、杀跌看 low：只盯收盘价会漏掉 "冲一下就回落"
                # 的尖峰，而盘中用户看到的就是那个尖峰。
                p_ex = max((pct_of(hi), pct_of(lo), p_cl), key=abs)
                if abs(p_ex) >= val:
                    hit = (b, p_cl, p_ex)
                    break
            if not hit:
                continue
            b, p_cl, p_ex = hit
            t = b["day"][11:16]
            if abs(p_cl) >= val:
                detail = f"{p_cl:+.2f}%"
            else:
                detail = f"触及 {p_ex:+.2f}%（现 {p_cl:+.2f}%）"
            side = "涨超" if p_ex > 0 else "跌超"
            sigs.append({
                "sym": sym, "name": name, "rule": "pct",
                "bar": t, "pct": round(p_cl, 2), "ext": round(p_ex, 2),
                "price": round(b["close"], 2), "level": val,
                "text": f"{name} {t} {detail}，当日首次{side} {val:g}%",
            })

        elif kind == "ma":
            period = int(_f(r.get("period"), 20))
            direction = r.get("dir", "both")
            mv = ma_value(adj, period, today_price=quote["price"], today_in=has_today)
            if not mv:
                continue
            hit = None
            for i, b in enumerate(win):
                gi = win_start + i
                if gi == 0:
                    continue
                prev_close = bars[gi - 1]["close"]
                if prev_close < mv <= b["close"] and direction in ("up", "both"):
                    hit = (b, "up")
                    break
                if prev_close > mv >= b["close"] and direction in ("down", "both"):
                    hit = (b, "down")
                    break
            if hit:
                b, side = hit
                verb = "上穿" if side == "up" else "跌破"
                t = b["day"][11:16]
                sigs.append({
                    "sym": sym, "name": name,
                    "rule": f"ma{period}_{side}",
                    "bar": t, "price": round(b["close"], 2),
                    "ma": round(mv, 2), "period": period,
                    "text": f"{name} {t} {verb} MA{period}（{mv:.2f}）",
                })

        elif kind == "high":
            # 语义：上破「昨日最高价」。
            # 不能用"创当日新高"——上涨行情里每根 5 分钟线都会刷新当日高点，
            # 一天能命中几十次。改用昨日高点作基准，天然一天只发生一次。
            prev_day_high = 0.0
            if daily:
                prior = [b for b in daily if b["day"][:10] < day]
                if prior:
                    prev_day_high = float(prior[-1].get("high") or 0)
            if prev_day_high <= 0:
                continue
            hit = None
            for i, b in enumerate(win):
                if b["high"] <= prev_day_high:
                    continue
                gi = win_start + i
                # 窗口左端之前就已经在昨高之上 → 突破发生在窗口外，不补报
                hit = None if (gi > 0 and bars[gi - 1]["high"] > prev_day_high) else b
                break
            if hit:
                t = hit["day"][11:16]
                sigs.append({
                    "sym": sym, "name": name, "rule": "new_high",
                    "bar": t, "price": round(hit["close"], 2),
                    "high": round(hit["high"], 2),
                    "prev_high": round(prev_day_high, 2),
                    "text": (f"{name} {t} 上破昨日高点 "
                             f"{prev_day_high:.2f}（触及 {hit['high']:.2f}）"),
                })

        elif kind == "flow":
            if not ENABLE_FLOW:            # 双保险：配置被外部改写也绝不报资金净流入
                continue
            # 资金流，两个模式：
            # ① 早盘采样时点（FLOW_SLOTS，规则可用 slots 覆盖）——到点必推快照，
            #    看开盘半小时资金轨迹；rule 带时点，push.py 的 sym|rule 去重即按"时点"各放行一次。
            # ② 其余时间——异动才推（净流入额 + 占比双阈值），一天一次，漏跑不永久静默。
            min_amt = abs(_f(r.get("min"), DEFAULT_FLOW_MIN))
            ratio = abs(_f(r.get("ratio"), DEFAULT_FLOW_RATIO))
            if min_amt <= 0:
                continue
            slots = r.get("slots") or FLOW_SLOTS
            now_hm = datetime.now(CST).strftime("%H:%M")

            net = fetch_flow(sym)
            amt = quote.get("amount") or 0
            if amt <= 0:
                continue

            if now_hm in slots:
                # 采样模式：数据有效即推。net==0 多为该分钟资金流 1 分钟线尚未生成，跳过。
                if net == 0:
                    continue
                r_now = net / amt
                verb = "净流入" if net > 0 else "净流出"
                hit = net >= min_amt and abs(r_now) >= ratio
                sigs.append({
                    "sym": sym, "name": name, "rule": "flow:%s" % now_hm,
                    "bar": now_hm, "net": round(net), "ratio": round(r_now * 100, 1),
                    "text": (f"{name} {now_hm} 主力{verb} {abs(net)/1e8:.2f} 亿"
                             f"（占比 {abs(r_now)*100:.1f}%）"
                             f"{'，资金异动' if hit else ''}"),
                })
            elif net > 0:
                # 异动模式（保持原语义：只报净流入，一天一次）
                r_now = net / amt
                if net >= min_amt and r_now >= ratio:
                    sigs.append({
                        "sym": sym, "name": name, "rule": "flow",
                        "bar": now_hm, "net": round(net), "ratio": round(r_now * 100, 1),
                        "text": (f"{name} {now_hm} 主力净流入 {net/1e8:.2f} 亿"
                                 f"（占比 {r_now*100:.1f}%），资金异动"),
                    })

        elif kind == "volup":
            # 持续放量上涨（5 分钟 K 量价口径，判定在 surge.surge_hit）。
            # 复用本函数已经拉好的当日 5 分钟线，零额外请求。
            # 自选与动态组统一每 15 分钟一次：闸门在 gate_ok 里（共用
            # surge.VOLUP_SLOTS_MIN），能走到这里说明本轮正是时点。
            if surge is None:
                continue
            sbar = [{"hm": b["day"][11:16], "o": b["open"],
                     "l": b["low"] or b["close"], "c": b["close"],
                     "v": b["volume"]} for b in bars]
            h = surge.surge_hit(sbar)
            if not h:
                continue
            cb = sbar[h["i"]]
            sigs.append({
                "sym": sym, "name": name, "rule": "volup",
                "bar": cb["hm"], "pct": round(h["pct"], 2),
                "run": h["run"], "volx": round(h["volx"], 2),
                "price": round(cb["c"], 2),
                "text": ("%s %s 持续放量上涨：连续 %d 根量增且低点抬高，"
                         "末根量为 09:35 的 %.2f 倍，较开盘 %+.2f%%（现 %.2f）"
                         % (name, cb["hm"], h["run"], h["volx"], h["pct"], cb["c"])),
            })

        elif kind == "macd60":
            # 60 分钟 MACD：只用已收口的 K（剔除最后一根"进行中"的），
            # 避免未收口 K 的现价波动造成假转正。半小时判定一次，天然去重。
            if len(bars60) < 35:
                continue
            now_s = now.strftime("%Y-%m-%d %H:%M")
            closed = [b for b in bars60 if b["day"][:16] <= now_s]
            if len(closed) < 35:
                continue
            closes60 = [b["close"] for b in closed]
            m = calc_macd(closes60)
            if not m:
                continue
            dif, _, hist = m
            if len(hist) >= 2 and hist[-2] < 0 <= hist[-1]:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd60_gold",
                    "bar": closed[-1]["day"][11:16],
                    "price": round(quote["price"], 2),
                    "text": f"{name} 60分钟 MACD 转正（柱翻红，DIF {dif[-1]:.3f}）",
                })
            db = latest_divergence(closes60, dif, "bottom")
            dt = latest_divergence(closes60, dif, "top")
            if db and len(closed) - 1 - db[0] <= DIVG_WINDOW:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd60_bdiv",
                    "bar": closed[db[0]]["day"][11:16],
                    "price": round(db[1], 2),
                    "text": (f"{name} 60分钟 MACD 底背离（价 {db[1]:.2f} 新低，"
                             f"DIF {db[2]:.3f} 抬高）"),
                })
            if dt and len(closed) - 1 - dt[0] <= DIVG_WINDOW:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd60_tdiv",
                    "bar": closed[dt[0]]["day"][11:16],
                    "price": round(dt[1], 2),
                    "text": (f"{name} 60分钟 MACD 顶背离（价 {dt[1]:.2f} 新高，"
                             f"DIF {dt[2]:.3f} 降低）"),
                })

        elif kind == "macross":
            # 日线金叉：MA5 上穿 MA20。跨日事件，需前一日与今日的均线关系。
            # 无状态设计下每轮重算日线序列；"当日首次"由交叉条件自身保证
            # （昨日 MA5<=MA20 且 今日 MA5>MA20 只在交叉当天为真）。
            if len(adj) < 21:
                continue
            closes = list(adj)
            if has_today:
                closes[-1] = quote["price"]
            m5 = sum(closes[-5:]) / 5
            m20 = sum(closes[-20:]) / 20
            prev = closes[:-1]
            if len(prev) < 20:
                continue
            pm5 = sum(prev[-5:]) / 5
            pm20 = sum(prev[-20:]) / 20
            if pm5 <= pm20 < m5:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macross_gold",
                    "bar": now_hm, "price": round(quote["price"], 2),
                    "ma5": round(m5, 2), "ma20": round(m20, 2),
                    "text": f"{name} 日线金叉：MA5（{m5:.2f}）上穿 MA20（{m20:.2f}）",
                })

        elif kind == "macd_day":
            # 日线 MACD：14:30 一次性判定。用当日现价替换未收盘的日线 close，
            # 属于"预判定"，尾盘约 1.3% 概率与收盘定格相反（已实测告知）。
            if len(adj) < 35:
                continue
            closes = list(adj)
            if has_today:
                closes[-1] = quote["price"]
            m = calc_macd(closes)
            if not m:
                continue
            dif, _, hist = m
            if len(hist) >= 2 and hist[-2] < 0 <= hist[-1]:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd_day_gold",
                    "bar": now_hm, "price": round(quote["price"], 2),
                    "text": f"{name} 日线 MACD 转正（柱翻红，DIF {dif[-1]:.3f}）",
                })
            db = latest_divergence(closes, dif, "bottom")
            dt = latest_divergence(closes, dif, "top")
            if db and len(closes) - 1 - db[0] <= DIVG_WINDOW:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd_day_bdiv",
                    "bar": now_hm, "price": round(db[1], 2),
                    "text": (f"{name} 日线 MACD 底背离（价 {db[1]:.2f} 新低，"
                             f"DIF {db[2]:.3f} 抬高）"),
                })
            if dt and len(closes) - 1 - dt[0] <= DIVG_WINDOW:
                sigs.append({
                    "sym": sym, "name": name, "rule": "macd_day_tdiv",
                    "bar": now_hm, "price": round(dt[1], 2),
                    "text": (f"{name} 日线 MACD 顶背离（价 {dt[1]:.2f} 新高，"
                             f"DIF {dt[2]:.3f} 降低）"),
                })

    return sigs


# ---------------------------------------------------------------- 配置

def load_focus(path, only):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    groups = cfg.get("groups") or {}
    defaults = cfg.get("defaults") or {}
    pct_default = _f(defaults.get("pct"), DEFAULT_PCT)

    picked = []
    for s in cfg.get("symbols", []):
        sym = normalize(s.get("sym", ""))
        if not sym:
            continue
        g = groups.get(sym) or groups.get(s.get("sym", "")) or "focus"
        rules = s.get("rules") or [{"type": "pct", "value": pct_default}]

        # 能力注入分两层（方案 A，2026-11-11 17:48 用户拍板，严格等价重构）：
        #   基础能力 BASE_RULES —— 所有手动自选统一具备，focus 优先级最高、天然继承；
        #     今后给自选加新规则只改这一处，不会再出现「watch 有、focus 没有」。
        #   focus 增强 —— watchlist.json 里 focus 票显式写的 ma20/ma60/high 等保留在
        #     rules 里，**不下沉给 watch**：下沉会让 319 只每只多拉日K+前复权，
        #     10:00 时点耗时与推送量都会变，那就不是等价重构了。
        #   节奏由 gate_ok 按 group 控制：focus pct/ma/high 实时，watch pct 半小时，
        #     volup 与 MACD 两组都走时点闸门。dynamic 走 scan_dynamic，不经过这里。
        #   按 type 去重，watchlist.json 若已显式写了同名规则不会重复注入。
        BASE_RULES = [{"type": "macd60"}, {"type": "macross"},
                      {"type": "macd_day"}, {"type": "volup"}]
        if g == "watch":
            rules = [r for r in rules if r.get("type") == "pct"] or \
                    [{"type": "pct", "value": pct_default}]
        for extra in BASE_RULES:
            if not any(r.get("type") == extra["type"] for r in rules):
                rules = rules + [extra]

        has_flow = any(r.get("type") == "flow" for r in rules)
        # watch 组现在有实质规则（pct/macd/volup），默认纳入，不再靠 has_flow 后门。
        if only == "all" or g == only or g == "watch" or has_flow:
            if not ENABLE_FLOW:
                rules = [r for r in rules if r.get("type") != "flow"]
            picked.append((sym, s.get("alias", ""), rules, g))
    return picked, pct_default


def dyn_move_reason(pct, vr=0.0, amount=0.0, hi_pct=0.0, lo_pct=0.0):
    """一句话客观归因：只用可观测数据，不编造新闻因果。

    输入均为快照可拿到的量：pct 现涨跌幅%，vr 量比，amount 成交额(元)，
    hi_pct/lo_pct 当日最高/最低相对昨收%。取不到的维度自动省略，绝不臆测。
    新闻搜索实测相关性太差（搜个股返回 ETF 营销稿），故不用新闻做归因。
    """
    parts = []
    side = "拉升" if pct > 0 else "杀跌"
    # 量能（量比是"放量/缩量"的客观口径）
    if vr >= 2.0:
        parts.append("量比%.1f放量" % vr)
    elif 0 < vr < 0.7:
        parts.append("缩量")
    # 振幅（当日最高/最低相对昨收，客观）
    swing = hi_pct - lo_pct
    if swing >= 3.0:
        parts.append("振幅%.1f%%" % swing)
    # 成交额（活跃度，客观；>=2亿才提，避免噪音）
    if amount >= 2e8:
        parts.append("成交%.1f亿" % (amount / 1e8))
    # 涨跌停：只在贴近 10% 或 20% 两个涨停板档位时才标，中间地带（如除权
    # 造成的 -15%）不硬套，避免误导。留 0.3pct 容差，用区间而非阈值。
    ap = abs(pct)
    if 19.7 <= ap <= 20.1 or 9.7 <= ap <= 10.1:
        parts.append("近%s停" % ("涨" if pct > 0 else "跌"))
    if not parts:
        parts.append("异动放大")
    return side + "（" + "，".join(parts[:3]) + "）"


def scan_dyn_pct(dyn_syms, now):
    """动态池涨跌超阈值（默认 ±5%）扫描，附一句话客观归因。

    两步取数，只在 DYN_PCT_SLOTS（10:30/14:00）时点跑：
      1) 东财 ulist 一次批量拿全池 pct+量比（复用 surge.fetch_names），筛 |pct|>=5 的少数 hits；
      2) 仅对 hits 用腾讯快照补当日高/低价，算振幅（数量少，1 批即可）。
    任一源失败都只降级对应维度，不编造、不影响自选股告警主链路。
    rule=dyn_pct 靠 push.py 的 sym|rule 日频去重。
    """
    if not in_slot(now, DYN_PCT_SLOTS) or not dyn_syms:
        return []
    if surge is None:
        return []
    codes = sorted(surge.bare(c) for c in dyn_syms)
    try:
        quotes = surge.fetch_names(codes)   # {裸码: {name,pct,price,amount,vr}}
    except Exception as e:
        sys.stderr.write("[alert] scan_dyn_pct skipped: %s: %s\n" % (type(e).__name__, e))
        return []
    hits = [(bc, q) for bc, q in quotes.items() if abs(_f(q.get("pct"))) >= DYN_PCT]
    if not hits:
        return []

    # 第二源：仅对 hits 用腾讯快照补当日高/低/昨收，算振幅。失败则振幅维度省略。
    ext = {}
    try:
        ext = fetch_quotes([normalize(bc) for bc, _ in hits])
    except Exception:
        ext = {}

    sigs = []
    for bare_code, q in hits:
        pct = _f(q.get("pct"))
        sym = normalize(bare_code)
        name = q.get("name") or bare_code
        e = ext.get(sym) or {}
        pc = _f(e.get("pc"))
        hi_pct = (e["high"] / pc - 1) * 100 if pc > 0 and e.get("high") else 0.0
        lo_pct = (e["low"] / pc - 1) * 100 if pc > 0 and e.get("low") else 0.0
        reason = dyn_move_reason(pct, vr=_f(q.get("vr")),
                                 amount=_f(q.get("amount")),
                                 hi_pct=hi_pct, lo_pct=lo_pct)
        sigs.append({
            "sym": sym, "name": name, "rule": "dyn_pct",
            "bar": now.strftime("%H:%M"),
            "pct": round(pct, 2),
            "price": round(_f(q.get("price")), 2),
            # 涨幅由 enrich_signals 统一补到 name 后（与自选股告警同款），
            # 这里只写时点 + 客观归因，避免涨幅出现两次。
            "text": "%s %s %s（动态池异动）" % (
                name, now.strftime("%H:%M"), reason),
        })
    return sigs


def scan_dynamic(manual, now_hm, focus=None):
    """资金榜异动（flow-dyn）+ 动态池量价异动（volup / volratio）。

    2026-11-11 起：flow-dyn 阈值 >=2亿 且 >=15%，候选从「动态池」放宽到
    「动态池 ∪ 全部手动自选」(manual) —— 自选不再被 exclude 剔除。
    逐只快照 flow 仍由 ENABLE_FLOW=False 关着，两者独立开关。
    volup 只扫动态池、剔除 manual 避免与 judge_one 重复。
    volratio 在动态池之外**额外纳入 focus**（用户 17:24 拍板，优先级最高、
    开着的能力都要给 focus 用），由 priority 参数保底放行、不占动态池名额。
    返回 (信号列表, 动态池 day, volratio 的 stats)。
    第三项是 2026-11-13 复盘补的：原先 `scan_volratio(...)[0]` 取完信号就把 stats
    （got / median_vr / threshold / hits）扔掉，导致"focus 量比到底有没有到阈值"
    既证实不了也否证不了。stats 不参与任何判定，只进 alert-out.json 供事后看。
    """
    dyn_day, dyn_syms = fetch_dynamic()
    if not dyn_syms:
        return [], dyn_day, {}
    allowed = set(dyn_syms) | set(manual)      # 资金榜候选：动态池 + 全部自选
    sigs = []
    vr_stats = {}
    for pn in range(1, 10):
        rows = fetch_clist_flow(pn)
        if not rows:
            break
        stop = False
        for r in rows:
            if r["net"] < DYN_MIN:
                stop = True
                break
            if r["sym"] not in allowed:
                continue
            if r["ratio"] >= DYN_RATIO:
                sigs.append({
                    "sym": r["sym"], "name": r["name"], "rule": "flow-dyn",
                    "bar": now_hm, "net": round(r["net"]),
                    "ratio": round(r["ratio"] * 100, 1),
                    "text": (f"{r['name']} {now_hm} 主力净流入 {r['net']/1e8:.2f} 亿"
                             f"（占比 {r['ratio']*100:.1f}%），资金榜异动"),
                })
        if stop:
            break

    # 量价异动（volup）：同一批股票，换一套不依赖资金流算法的口径。
    # 只在 surge.VOL_SLOTS 的时点才算，其余轮次即时返回空，不占时间。
    if surge is not None:
        codes = sorted(surge.bare(c) for c in dyn_syms if c not in manual)
        try:
            sigs.extend(surge.scan(codes, now_hm=now_hm)[0])
        except Exception as e:
            sys.stderr.write("[alert] volup skipped: %s: %s\n" % (type(e).__name__, e))

        # 量比放大（volratio）：只花一次 ulist 快照，09:32~10:00 六个时点各查一次。
        # 阈值按同时刻全池中位自适应，见 surge.VR_MULT 的注释。
        # 候选 = 动态池 + focus（重点关注的票不多，加进同一次 ulist 零额外请求）；
        # watch 不纳入 —— 非热门股看量比容易失真（用户设计原则②）。
        try:
            vr_codes = sorted(set(codes) | set(surge.bare(c) for c in (focus or ())))
            vr_sigs, vr_stats = surge.scan_volratio(vr_codes, now_hm=now_hm,
                                                    priority=focus)
            sigs.extend(vr_sigs)
        except Exception as e:
            sys.stderr.write("[alert] volratio skipped: %s: %s\n" % (type(e).__name__, e))

    return sigs, dyn_day, vr_stats


def enrich_signals(signals, quotes):
    """给每条信号补「相对昨收涨跌幅」：name 带后缀（本机 push.py 的标题直接取
    name）、text 里股票名后带同样的涨幅后缀（正文）。2026-11-12 用户需求：
    通知栏 / 标题不点进去也能看到涨幅，不用切出交易软件；且标题与正文的涨幅
    位置一致（都紧跟股票名之后，2026-11-12 用户二次反馈）。

    口径一律用腾讯快照 f[32]（相对昨收，与交易软件一致），绝不复用 volup 的
    「相对开盘涨幅」或 pct 规则的阈值。优先复用 main() 已取好的自选 quotes，
    缺口合并成一次批量补拉（60 只/批，通常 1 个请求）；取不到就降级不显示，
    绝不编数字。只改 alert.py（每轮自动拉），push.py 零改动、PC 端零操作。
    展示层增强，不改判定 / 去重键 / 时点闸门，异常绝不能拖垮主流程。
    """
    import re as _re
    try:
        syms = sorted({s.get("sym", "") for s in signals if s.get("sym")})
        if not syms:
            return
        merged = dict(quotes or {})
        miss = [c for c in syms if c not in merged]
        if miss:
            merged.update(fetch_quotes(miss))
        for s in signals:
            v = merged.get(s.get("sym", ""))
            if not v or v.get("price", 0) <= 0:
                continue                       # 降级：宁可不显示，也不编
            pct = v.get("pct")
            if pct is None:
                continue
            try:
                pct = float(pct)
            except (TypeError, ValueError):
                continue
            if abs(pct) < 0.005:
                pct = 0.0                      # 避免 -0.00%
            # 标题与正文统一：涨幅一律用带符号百分比（+12.85% / -1.33%），
            # 且都紧跟在股票名「之后」（2026-11-12 用户诉求：两处位置一致）。
            # 涨幅放到名字后，push.py 的列表符「- 」与跌幅负号之间隔着名字，
            # 不会再撞成「- -1.33%」，故不再需要「跌 X%」的中文特判。
            tag = "%+.2f%%" % pct
            nm = s.get("name") or s.get("sym")
            if not nm or _re.search(r"(?:[+-]\d+\.\d+%|跌 \d+\.\d+%)$", nm):
                continue                       # 防重复叠加
            s["name"] = "%s %s" % (nm, tag)    # 标题：… 蓝色光标 +12.85% …
            txt = s.get("text") or ""
            if txt:
                if nm in txt:
                    # 正文原文一律以股票名开头：把涨幅插到名字后，与标题一致
                    s["text"] = txt.replace(nm, "%s %s" % (nm, tag), 1)
                else:
                    # 兜底：极少数不含名字的文案退回前缀，至少不丢涨幅
                    s["text"] = "%s %s" % (tag, txt)
    except Exception as e:
        sys.stderr.write("[alert] enrich_signals skipped: %s: %s\n"
                         % (type(e).__name__, e))


# ---------------------------------------------------------------- 宽基 ETF 15 分钟槽

ETF_SLOT_MINUTES = (5,)        # 每 15 分钟槽闭合后只判一轮（对齐云端原 cron 的 05 分）
                               # 每槽一次取数：主告警每天仅 16 轮各多约 15 秒，
                               # 不把「每 1 分钟一轮」拖到逼近 60 秒边界。
                               # 漏跑则该槽不补，下一个 15 分钟槽照常判定；若确需
                               # 补判可扩为 (4, 5)，代价是取数次数翻倍。
ETF_TIMEOUT = 45               # subprocess 超时（秒），实测单次取数十几秒
ETF_OUT = os.path.join(_HERE, "etf-out.tmp.json")

# 收盘后补判窗口（2026-11-13 复盘第二批，用户拍板）。
# (11:15,11:30] 与 (14:45,15:00] 这两个尾盘槽在 PC 端结构性判不到：
# etf_watch.slot_bounds() 用 (now - 3min) 向下取整，AM 末轮 11:30 只落到 11:15，
# PM 末轮 14:59 只落到 14:45。etf_watch.py 自己的 session_of 已把上午宽限到
# 11:40、下午宽限到 15:10，就是给 11:35 / 15:05 两轮准备的；缺的只是 alert.py
# 肯让这两轮进来 —— 原 main() 在 session != "open" 时一律早退，而 11:35 是 lunch、
# 15:05 是 closed，scan_etf 根本没机会执行。
# 窗口内仍由 scan_etf 的 ETF_SLOT_MINUTES 挑轮次，只有 11:35 / 15:05 真取数；
# 其余分钟立即返回，周末整段否掉，不会白跑取数。
ETF_CLOSE_WINDOWS = ((11 * 60 + 31, 11 * 60 + 40),
                     (15 * 60 + 1, 15 * 60 + 10))


def etf_close_window(now):
    """是否落在收盘后「只补判 ETF 尾盘槽」的窗口。"""
    if now.weekday() >= 5:
        return False
    t = now.hour * 60 + now.minute
    return any(lo <= t <= hi for lo, hi in ETF_CLOSE_WINDOWS)


def etf_signals_from_json(data):
    """把 etf_watch --mode alert 的输出转成 push.py 认识的信号格式（纯函数，便于回归）。

    sym 留空是有意的：enrich_signals() 按 sym 给个股补涨跌幅，空值会被它跳过，
    既避免把 ETF 信号误当个股加涨幅，也省掉一次无谓的行情请求。
    rule 带槽标签，配合 push.py 的 sym|rule 当日去重，实现同一槽最多推一条（幂等）。
    """
    sigs = data.get("signals") or []
    if not sigs or data.get("skip"):
        return []
    slot = data.get("slot") or ""
    out = []
    for x in sigs:
        d = x.get("dir") or "异动"
        lv = x.get("level") or ""
        t = x.get("t") or slot
        name = "宽基ETF %s %s%s" % (t, d, "·" + lv if lv else "")
        detail = ["%d 只放量命中、覆盖 %d 个指数" % (x.get("n_hit", 0), x.get("n_idx", 0))]
        yi = x.get("buy_yi") if d == "偏买" else x.get("sell_yi")
        if yi is not None:
            detail.append("%s超额 %.2f 亿" % (d, float(yi)))
        if x.get("mixed_note"):
            detail.append(x["mixed_note"])
        text = ("%s（槽 %s）：%s；仅行情异动提示，不识别机构身份、不构成投资建议"
                % (name, slot or t, "，".join(detail)))
        out.append({
            "sym": "",
            "rule": "etf:%s" % (slot or t),
            "name": name,
            "text": text,
            "bar": t,
        })
    return out


def scan_etf(now):
    """每 15 分钟槽闭合后判一次宽基 ETF 协同放量，任何失败一律静默降级。

    只改 alert.py（run.bat 每轮自动拉）；push.py / run.bat 零改动 —— 无信号时
    signals 为空，push.py 的 main() 直接 return，天然不推任何消息。
    用 subprocess 调独立引擎而非 import，保证取数异常/超时不拖垮主告警链路。
    """
    if now.minute % 15 not in ETF_SLOT_MINUTES:
        return []
    engine = os.path.join(_HERE, "etf_watch.py")
    lst = os.path.join(_HERE, "etf_list.json")
    if not (os.path.exists(engine) and os.path.exists(lst)):
        # 首次部署：BOOTSTRAP_FILES 的 20h TTL 还没到，这里立即补拉一次
        try:
            _pull_repo_file("etf_watch.py", b"def scan_windows", engine)
            _pull_repo_file("etf_list.json", b'"groups"', lst)
        except Exception:
            return []
        if not (os.path.exists(engine) and os.path.exists(lst)):
            return []
    try:
        import subprocess
        cp = subprocess.run(
            [sys.executable, engine, "--mode", "alert", "--out", ETF_OUT],
            cwd=_HERE, timeout=ETF_TIMEOUT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if cp.returncode != 0:
            return []
        with open(ETF_OUT, encoding="utf-8") as f:
            data = json.load(f)
        return etf_signals_from_json(data)
    except Exception as e:
        sys.stderr.write("[alert] scan_etf skipped: %s: %s\n" % (type(e).__name__, e))
        return []


def emit(obj, args):
    s = json.dumps(obj, ensure_ascii=False, indent=2 if args.pretty else None)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(s)
    else:
        sys.stdout.write(s + "\n")


# ---------------------------------------------------------------- 推送

def push_digest(token, title, content, timeout=12):
    """把播报推到微信。token 以 SCT 开头走 Server 酱，否则走 PushPlus。"""
    if token.startswith("SCT"):
        url = "https://sctapi.ftqq.com/%s.send" % token
        body = {"title": title, "desp": content}
    else:
        url = "https://www.pushplus.plus/send"
        body = {"token": token, "title": title, "content": content, "template": "txt"}
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "ashare-watchdog/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:200]}


def build_digest(signals, day):
    """把命中信号拼成一条人类可读的播报。"""
    names = []
    for s in signals:
        n = s.get("name") or s.get("sym")
        if n not in names:
            names.append(n)
    title = "自选异动 %d 条 · %s" % (len(signals), "、".join(names[:3]) +
                                    ("等" if len(names) > 3 else ""))
    lines = ["%s（%s）" % (day, signals[0]["bar"] if signals else "")]
    lines += ["- " + s["text"] for s in signals]
    lines.append("")
    lines.append("仅供盯盘参考，不构成投资建议。")
    return title, "\n".join(lines)


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "watchlist.json"))
    ap.add_argument("--only", default="focus", help="focus / all / 其它分组名")
    ap.add_argument("--force", action="store_true", help="忽略交易时段闸门")
    ap.add_argument("--out", default="")
    ap.add_argument("--pretty", action="store_true")
    args = ap.parse_args()

    now = datetime.now(CST)
    day = now.strftime("%Y-%m-%d")
    session = session_of(now)

    # 集合竞价 09:15-09:25 逐分钟面板快照（L1）：原有盯盘判定不覆盖此时段，
    # 这里独立采集，取数失败一律静默，绝不阻塞主流程。
    try:
        import timeline as _tl
        if _tl.session_of(now) == "auction":
            _tl.collect(now)
    except Exception as _e:
        sys.stderr.write("[alert] timeline auction skipped: %s\n" % _e)

    if not args.force and session != "open":
        # 收盘后补判轮：不加载 watchlist、不判自选、不扫资金榜，signals 只有 ETF。
        # push.py 靠 rule="etf:HH:MM-HH:MM" 当日去重，同一槽最多一条；无信号时
        # 照旧 emit off_hours，push.py 直接 return，不产生任何推送。
        if etf_close_window(now):
            etf_sigs = scan_etf(now)
            sys.stderr.write("[alert] etf close-window hits=%d ms=0\n" % len(etf_sigs))
            if etf_sigs:
                emit({"schema": 1, "ts": now.isoformat(timespec="seconds"),
                      "day": day, "session": session, "focus": 0,
                      "dyn_day": "", "dyn_hits": 0, "vr_stats": {},
                      "etf_hits": len(etf_sigs), "signals": etf_sigs,
                      "title_fmt": "{names}"}, args)
                return 0
        emit({"schema": 1, "ts": now.isoformat(timespec="seconds"), "day": day,
              "session": session, "skip": "off_hours", "signals": []}, args)
        return 0

    try:
        picked, _ = load_focus(args.config, args.only)
    except (OSError, ValueError) as e:
        emit({"schema": 1, "ts": now.isoformat(timespec="seconds"), "day": day,
              "session": session, "error": f"config: {e}", "signals": []}, args)
        return 2

    quotes = fetch_quotes([s for s, _, _, _ in picked]) if picked else {}

    def _judge(item):
        sym, alias, rules, group = item
        q = quotes.get(sym)
        if not q or q["price"] <= 0:
            return [], {"sym": sym, "code": "no_data"}
        try:
            return judge_one(sym, alias, q, rules, day, group), None
        except Exception as e:                       # 单只失败不影响其它
            return [], {"sym": sym, "code": type(e).__name__}

    signals, errors = [], []
    # 六路并发（2026-11-11 17:48 用户拍板）：只改判定阶段的内部调度，请求总数不变，
    # 不改信号结构 / 去重键 / 时点闸门 / 投递链路。executor.map 按输入顺序返回，
    # signals 顺序与串行版一致，push.py 汇总消息零改动。
    with ThreadPoolExecutor(max_workers=ALERT_WORKERS) as ex:
        for sigs, err in ex.map(_judge, picked):
            signals.extend(sigs)
            if err:
                errors.append(err)

    # 资金榜 + 动态池量价扫描，任何 --only 下都跑。
    # manual = 全部手动自选：flow-dyn 纳入（放宽）、volup 剔除（防重复）。
    # focus = 重点关注集合：volratio 额外纳入（优先级最高，17:24 用户拍板）。
    manual = {sym for sym, _, _, _ in picked}
    focus_set = {sym for sym, _, _, g in picked if g == "focus"}
    now_hm = now.strftime("%H:%M")
    dyn_sigs, dyn_day, vr_stats = scan_dynamic(manual, now_hm, focus_set)
    signals.extend(dyn_sigs)

    # 动态池涨跌异动（2026-11-18）：复用 scan_dynamic 已拉过的动态池代码集合不现实
    # （那个集合在 scan_dynamic 内部），这里单独 fetch_dynamic 一次（带缓存间隔的轻量 GET）。
    # 只在 DYN_PCT_SLOTS 时点真正取数，其余轮次立即返回空，不增加常规开销。
    try:
        _, dyn_pct_syms = fetch_dynamic()
        dyn_pct_sigs = scan_dyn_pct(dyn_pct_syms, now)
        signals.extend(dyn_pct_sigs)
    except Exception as e:
        sys.stderr.write("[alert] dyn_pct scan skipped: %s: %s\n" % (type(e).__name__, e))
        dyn_pct_sigs = []

    # 宽基 ETF 15 分钟槽（2026-11-13 接入 PC 端告警链路）：
    # 只在每槽闭合后的 05 分判一轮，靠 push.py 的 sym|rule 去重实现幂等；
    # 独立于主判定，取数失败/超时一律静默降级，绝不影响自选股告警。
    etf_sigs = scan_etf(now)
    signals.extend(etf_sigs)

    # 展示层增强（2026-11-12）：统一补「相对昨收涨跌幅」到标题 name 与正文 text。
    # 只影响展示，不改判定 / 去重键 / 时点闸门；取不到涨幅自动降级，不编数字。
    enrich_signals(signals, quotes)

    out = {
        "schema": 1,
        "ts": now.isoformat(timespec="seconds"),
        "day": day,
        "session": session,
        "focus": len(picked),
        "dyn_day": dyn_day,
        "dyn_hits": len(dyn_sigs),
        "dyn_pct_hits": len(dyn_pct_sigs),
        "vr_stats": vr_stats,
        "etf_hits": len(etf_sigs),
        "signals": signals,
        # 标题格式下发（2026-11-12 用户需求：去掉「自选异动 N 条」前缀）。
        # {names}=去重后前 3 只的 name（enrich_signals 已带涨跌幅）、{n}=本轮信号条数。
        # 改这里就能调通知栏标题措辞，push.py（本机文件）无需再落地。
        "title_fmt": "{names}",
    }
    if errors:
        out["errors"] = errors

    # 本脚本只负责判定，不做投递。
    # 投递由外部 push.py 完成：token 留本机、带去重，且能覆盖平台任务的重试/重叠。
    #
    # 一轮一行自证（2026-11-13 复盘）：run.bat 把 stderr 并入 alert.log，所以这行
    # 让"耗时 / 命中 / 错误数"不必再翻 alert-out.json，sync.py 也能直接统计。
    # 只写 stderr，不改 out、不改判定、不改去重键。
    sys.stderr.write(
        "[alert] focus=%d dyn_day=%s dyn_hits=%d etf_hits=%d err=%d vr_hits=%s ms=%d\n" % (
            len(picked), dyn_day or "-", len(dyn_sigs), len(etf_sigs), len(errors),
            (vr_stats or {}).get("hits", "-"),
            int((datetime.now(CST) - now).total_seconds() * 1000)))
    # 分钟级面板快照（L1）：挂在主判定之后，带本轮推送信号，异常静默不影响投递。
    try:
        import timeline as _tl
        _tl.collect(now, signals=signals)
    except Exception as _e:
        sys.stderr.write("[alert] timeline skipped: %s\n" % _e)
    emit(out, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
