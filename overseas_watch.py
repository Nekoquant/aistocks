# -*- coding: utf-8 -*-
"""
海外市场异动实时监控 (overseas_watch.py)  2026-12-04 上线

监控标的：
  NQ    纳斯达克100指数期货   hf_NQ        新浪外盘期货，近 23h 交易
  ES    标普500指数期货       hf_ES        新浪外盘期货，近 23h 交易
  NKY   日经225               int_nikkei   新浪简版，亚洲时段
  KOSPI 韩国KOSPI             znb_KOSPI    新浪，亚洲时段
  BTC   比特币/美元           btc_btcbtcusd 新浪，7×24；字段 f[8]现价(实时)/f[3]昨收(冻结)
        （2026-12-05 勘误：原读 f[3]当现价/f[8]当24h前价，方向全反——
          f[3]全天冻结实为昨收，f[8]秒级跳动才是现价）
  GC    纽约黄金             hf_GC        新浪外盘期货，近 23h；f[0]现价/f[7]昨结算
  CL    纽约原油             hf_CL        新浪外盘期货，近 23h；f[0]现价/f[7]昨结算

告警规则（阈值 2026-12-04 定，BTC 2026-12-05 定）：
  - 基准 = 昨收/昨结算；涨跌幅 = (现价 - 基准) / 基准
  - 触发阈值：股指/黄金 |pct| >= 1.0%；原油 >= 1.5%（2026-12-16 调整）；BTC >= 3.0%
  - 分档：股指/黄金 [1,1.5,2,3,5]%；原油 [1.5,2,3,5]%；BTC [3,5,8,12]%
    同方向首次跨越某档推一次，同档重复跨越不推
  - 方向反转（跌↔涨）重置档位；|pct| < 0.5% 回归平静则清空（滞回防抖）
  - 静默时段 01:30-07:30 北京时间：只记不推，恢复后首轮汇总补推
  - 冷却：同标的连续推送间隔 >= 10 分钟；跨越 >=3% 重大档位穿透冷却
  - 数据源一次性批量拉取（单 HTTP），失败不编造、只记日志

推送：PushPlus / Server酱（复用 push_token.txt，与 A股/美股同通道）
状态：data/overseas_watch_state.json（原子写）
日志：data/overseas_watch.log

用法：
  python overseas_watch.py check                # 单次检查（计划任务调用，有异动则推送）
  python overseas_watch.py status               # 只看行情+状态，绝不推送
  python overseas_watch.py test NQ=-1.2 ES=-2.5 # 假数据验证触发/去重（不推送、不改状态）
  python overseas_watch.py reset                # 清空状态
  环境变量 OW_NOW=2026-12-04T02:00:00 可覆盖当前时间（测试静默时段用）
"""
import os
import sys
import json
import urllib.request
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
STATE_FILE = os.path.join(DATA_DIR, "overseas_watch_state.json")
LOG_FILE = os.path.join(DATA_DIR, "overseas_watch.log")
TOKEN_FILE = os.path.join(HERE, "push_token.txt")

SINA_URL = "https://hq.sinajs.cn/list="
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
      "Referer": "https://finance.sina.com.cn"}

# ---- 可调参数 ----
# (代码, 显示名, 触发阈值%, 分档列表, 回归平静阈值%, 重大档位%)
CODES = {
    "NQ":    ("hf_NQ",         "纳指期货",   1.0, [1.0, 1.5, 2.0, 3.0, 5.0], 0.5, 3.0),
    "ES":    ("hf_ES",         "标普期货",   1.0, [1.0, 1.5, 2.0, 3.0, 5.0], 0.5, 3.0),
    "NKY":   ("int_nikkei",    "日经225",    1.0, [1.0, 1.5, 2.0, 3.0, 5.0], 0.5, 3.0),
    "KOSPI": ("znb_KOSPI",     "韩国KOSPI",  1.0, [1.0, 1.5, 2.0, 3.0, 5.0], 0.5, 3.0),
    "BTC":   ("btc_btcbtcusd", "比特币",     3.0, [3.0, 5.0, 8.0, 12.0],    1.5, 8.0),
    "GC":    ("hf_GC",         "纽约黄金",   1.0, [1.0, 1.5, 2.0, 3.0, 5.0], 0.5, 3.0),
    "CL":    ("hf_CL",         "纽约原油",   1.5, [1.5, 2.0, 3.0, 5.0],    0.5, 3.0),
}
THRESHOLD = 1.0                 # 默认触发阈值 %（各标的以 CODES 内为准）
TIERS = [1.0, 1.5, 2.0, 3.0, 5.0]
RESET_BELOW = 0.5
COOLDOWN_MIN = 10               # 同标的推送冷却（分钟）
MAJOR_TIER = 3.0
QUIET_START = "01:30"
QUIET_END = "07:30"
STALE_MIN = 20                  # 行情时间戳陈旧阈值（分钟，仅标注不拦截）


def now():
    ov = os.environ.get("OW_NOW")
    if ov:
        try:
            return datetime.fromisoformat(ov)
        except ValueError:
            pass
    return datetime.now()


def log(msg):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("alerts", {})      # sym -> {dir, tier, last_push, peak}
    st.setdefault("quiet", {})       # 静默期积累的异动（恢复后补推）
    st.setdefault("last_check", "")
    return st


def save_state(st):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


def fetch_quotes():
    """一次 HTTP 拉全部标的。失败返回 {}，绝不编造。"""
    url = SINA_URL + ",".join(v[0] for v in CODES.values())
    try:
        req = urllib.request.Request(url, headers=UA)
        raw = urllib.request.urlopen(req, timeout=12).read().decode("gbk", "ignore")
    except Exception as e:
        log("fetch FAIL: %s %s" % (type(e).__name__, str(e)[:80]))
        return {}
    got = {}
    for line in raw.split(";"):
        if "hq_str_" not in line or '"' not in line:
            continue
        key = line.split("hq_str_", 1)[1].split("=", 1)[0].strip()
        body = line.split('"')[1]
        if body:
            got[key] = body.split(",")
    out = {}
    for sym, spec in CODES.items():
        code, name = spec[0], spec[1]
        f = got.get(code)
        if not f:
            log("missing field: %s (%s)" % (sym, code))
            continue
        try:
            if sym in ("NQ", "ES", "GC", "CL"):   # 新浪外盘期货：f0现价/f7昨结算
                px, base = float(f[0]), float(f[7])
                tm, date = (f[6] if len(f) > 6 else ""), (f[12] if len(f) > 12 else "")
            elif sym == "BTC":                     # 新浪BTC：f8现价(实时)/f3昨收(2026-12-05勘误)
                px, base = float(f[8]), float(f[3])
                tm, date = (f[0] if f else ""), (f[11] if len(f) > 11 else "")
            elif sym == "NKY":
                px = float(f[1])
                base = px - float(f[2])          # 现价 - 涨跌额 = 昨收
                tm, date = "", (f[0] if f else "")
            else:  # KOSPI
                px = float(f[1])
                base = float(f[9])               # 昨收
                tm = f[7] if len(f) > 7 else ""
                date = f[6] if len(f) > 6 else ""
            if not base or base <= 0:
                continue
            pct = (px - base) / base * 100.0
            out[sym] = {"name": name, "px": px, "base": round(base, 2),
                        "pct": round(pct, 2), "tm": tm, "date": date}
        except (ValueError, IndexError) as e:
            log("parse FAIL %s: %s %s" % (sym, type(e).__name__, str(e)[:60]))
    return out


def is_quiet(t):
    return QUIET_START <= t.strftime("%H:%M") < QUIET_END


def decide(sym, q, st, t):
    """返回 (True, reason) 表示该推送；(False, reason) 表示跳过。会更新 st。"""
    spec = CODES.get(sym, ("", "", THRESHOLD, TIERS, RESET_BELOW, MAJOR_TIER))
    threshold, tiers, reset_below, major = spec[2], spec[3], spec[4], spec[5]
    pct = q["pct"]
    a = abs(pct)
    rec = st["alerts"].get(sym)
    direction = "up" if pct > 0 else "down"

    if a < reset_below:
        if rec:
            st["alerts"].pop(sym, None)
            return False, "回归平静，清空档位"
        return False, ""

    # 触发阈值下限（2026-12-16 修：原 threshold 解包后未使用，首触实际只看 tiers[0]；
    # 这里显式生效，与 CL 的 1.5% 配置双保险，对其余标的无影响因 threshold==tiers[0]）
    if a < threshold:
        return False, ""

    # 方向反转：重置
    if rec and rec["dir"] != direction:
        st["alerts"].pop(sym, None)
        rec = None

    tier = 0
    for x in tiers:
        if a >= x:
            tier = x
    if tier == 0:
        return False, ""

    if rec:
        if a > abs(rec.get("peak", 0)):
            rec["peak"] = pct
        if tier <= rec["tier"]:
            return False, "同档已推过（当前 %.2f%%，已推档 %g%%）" % (pct, rec["tier"])
        last = datetime.fromisoformat(rec["last_push"])
        if tier < major and (t - last).total_seconds() < COOLDOWN_MIN * 60:
            return False, "升档但冷却期内"

    st["alerts"][sym] = {"dir": direction, "tier": tier,
                         "last_push": t.isoformat(timespec="seconds"), "peak": pct}
    tier_txt = ("%g" % tier) + "%"
    return True, ("首触 ±%s 档" % tier_txt if not rec else "升至 ±%s 档" % tier_txt)


def send(token, title, content, timeout=12):
    if token.startswith("SCT"):
        url = "https://sctapi.ftqq.com/%s.send" % token
        body = json.dumps({"title": title, "desp": content}).encode()
    else:
        url = "https://www.pushplus.plus/send"
        body = json.dumps({"token": token, "title": title,
                           "content": content, "template": "txt"}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "ignore")
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:200]}


def render(events, quiet_mode=False, t=None):
    t = t or now()
    tag = "隔夜汇总" if quiet_mode else "实时"
    title = "海外异动·%s %s" % (tag, t.strftime("%m-%d %H:%M"))
    lines = ["【海外市场异动】%s %s" % (tag, t.strftime("%m-%d %H:%M"))]
    for sym, q, reason in events:
        arrow = "▲" if q["pct"] > 0 else "▼"
        stamp = (q["date"] + " " + q["tm"]).strip()
        lines.append("%s %s %.2f (%+.2f%%)  %s" % (
            arrow, q["name"], q["px"], q["pct"], reason))
        if stamp:
            lines.append("   行情时间 %s" % stamp)
    lines.append("基准昨收/昨结算 · 股指/黄金±1%、原油±1.5%、BTC±3% · 2分钟扫描")
    lines.append("对A股开盘有直接传导，注意相关板块联动风险。")
    return title, "\n".join(lines)


def cmd_check(push=True):
    t = now()
    st = load_state()
    quotes = fetch_quotes()
    st["last_check"] = t.isoformat(timespec="seconds")
    quiet = is_quiet(t)
    events = []

    for sym, q in quotes.items():
        # 静默期也要跑 decide 更新档位，避免 07:30 恢复后重复报同一档
        ok, reason = decide(sym, q, st, t)
        if ok:
            if quiet:
                st["quiet"][sym] = {"pct": q["pct"], "px": q["px"],
                                    "name": q["name"], "at": t.isoformat(timespec="seconds")}
                log("QUIET-HOLD %s %+.2f%%" % (sym, q["pct"]))
            else:
                events.append((sym, q, reason))
                log("ALERT %s %+.2f%% %s" % (sym, q["pct"], reason))

    # 静默期恢复后首轮：补推隔夜汇总
    if not quiet and st["quiet"]:
        for sym, item in st["quiet"].items():
            q = quotes.get(sym)
            if q:
                events.append((sym, q, "静默期曾触阈值"))
        st["quiet"] = {}
        log("QUIET-FLUSH %d 条补推" % len(events))

    save_state(st)

    if events and not quiet:
        title, content = render(events, t=t)
        log("PUSH title=%s" % title)
        if push:
            try:
                with open(TOKEN_FILE, encoding="utf-8") as f:
                    token = f.read().strip()
                resp = send(token, title, content)
                log("PUSH OK %s" % str(resp)[:120])
            except Exception as e:
                log("PUSH FAIL %s %s" % (type(e).__name__, str(e)[:80]))
        print(content)
        return events
    # 无事件：打印一行简报供日志查看
    brief = " ".join("%s %+.2f%%" % (s, q["pct"]) for s, q in quotes.items())
    print("[%s] %s  %s" % (t.strftime("%H:%M"), "QUIET" if quiet else "OK", brief or "NO DATA"))
    return []


def cmd_status():
    t = now()
    st = load_state()
    quotes = fetch_quotes()
    print("=== 海外行情 %s  %s ===" % (
        t.strftime("%Y-%m-%d %H:%M"), "静默期" if is_quiet(t) else "监控中"))
    for sym, spec in CODES.items():
        name = spec[1]
        q = quotes.get(sym)
        if not q:
            print("  %-6s %-10s  数据不可用" % (sym, name))
            continue
        rec = st["alerts"].get(sym, {})
        print("  %-6s %-10s %10.2f  %+6.2f%%  基准%.2f  %s  已推档%s" % (
            sym, q["name"], q["px"], q["pct"], q["base"], q["tm"], rec.get("tier", "-")))
    print("状态文件: %s" % STATE_FILE)
    print("最近检查: %s" % st.get("last_check", "-"))


def cmd_test(args):
    """注入假涨跌幅，验证 decide 触发/去重/反转/静默，不改真实状态、不推送。"""
    t = now()
    st = {"alerts": {}, "quiet": {}, "last_check": ""}
    fake_px = {"NQ": 27000.0, "ES": 7300.0, "NKY": 44000.0, "KOSPI": 5300.0,
               "BTC": 45000.0, "GC": 3800.0, "CL": 83.0}
    seq = []
    for a in args:
        sym, _, v = a.partition("=")
        try:
            pct = float(v)
        except ValueError:
            print("bad arg:", a); return
        fake_px[sym] = fake_px.get(sym, 100.0)
        seq.append((sym, pct))
    print("=== 告警逻辑测试（起始时间 %s）===" % t.strftime("%H:%M"))
    for sym, pct in seq:
        q = {"name": CODES.get(sym, (sym, sym))[1], "px": fake_px[sym],
             "pct": pct, "base": 1, "tm": "", "date": ""}
        ok, reason = decide(sym, q, st, t)
        print("  %-6s %+6.2f%% -> %s  %s  [档位 %s]" % (
            sym, pct, "PUSH" if ok else "skip", reason,
            st["alerts"].get(sym, {}).get("tier", "-")))
        t += timedelta(minutes=15)


def cmd_reset():
    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)
    print("state reset:", STATE_FILE)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "check":
        cmd_check()
    elif cmd == "status":
        cmd_status()
    elif cmd == "test":
        cmd_test(sys.argv[2:])
    elif cmd == "reset":
        cmd_reset()
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
