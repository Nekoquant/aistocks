"""trade_loop.py — A股量化交易闭环：筛选 → 买入决策 → 持仓跟踪 → 卖出/做T信号

四环：
  1 筛选  screen(): 盘中信号/候选池 + 因子过滤（低位 pos_60、不透支 zt_20）
  2 决策  decide(): 立即买入 / 条件等待（触发价+时间窗）/ 不买；必须带 T+1 预案
  3 跟踪  track():  持仓逐只判断 卖出（止损/止盈/破位/退潮）或 高抛低吸（做T，需底仓）
  4 T+1 约束：当日买入不可卖（available_qty=0）；做T 只能用 available_qty>0 的底仓

输入：
  data/positions.json   持仓（手工维护；position_sync.py 可从券商对账单生成）
  data/desk-data.json   闸门/方向/候选池
  q.json                盘中信号
  qt.gtimg.cn           持仓实时行情
输出：
  data/trade_signals.json
用法：
  python trade_loop.py --run
  python trade_loop.py --run --print
"""
import argparse
import base64
import datetime
import json
import os
import shutil
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
POS = os.path.join(DATA, "positions.json")
DESK = os.path.join(DATA, "desk-data.json")
OUT = os.path.join(DATA, "trade_signals.json")
WATCHLIST = os.path.join(HERE, "watchlist.json")
DASH_DIR = (os.environ.get("DASH_DIR")
            or r"C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards")
DASH_STATIONS = ("watch", "watch_a", "watch_b", "watch_c", "watch_d")

STOP_PCT = 0.92      # 默认止损：成本 -8%
TP_PCT = 1.15        # 默认止盈：成本 +15%
HIGH_DROP = 0.03     # 冲高回落 3%
T_DEVIATE = 0.02     # 做T 偏离分时均价 2%


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def sym_of(code):
    code = str(code).strip()
    if code.startswith(("6",)):
        return "sh" + code
    if code.startswith(("0", "3")):
        return "sz" + code
    if code.startswith(("8", "4", "9")):
        return "bj" + code
    return code


def fetch_quotes(codes):
    """腾讯行情实时快照：现价/昨收/今开/最高/最低/成交量/成交额/涨跌幅/量比。"""
    if not codes:
        return {}
    url = "https://qt.gtimg.cn/q=" + ",".join(sym_of(c) for c in codes)
    try:
        raw = urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}),
            timeout=12).read().decode("gbk", "ignore")
    except Exception:
        return {}
    out = {}
    for line in raw.strip().split("\n"):
        f = line.split("~")
        if len(f) < 50:
            continue
        code = f[2]
        try:
            price = float(f[3])
            prev = float(f[4])
            high = float(f[33])
            low = float(f[34])
            vol = float(f[36])          # 手（部分高价/科创板返回股数，按均价是否落在当日区间校正）
            amt = float(f[37])          # 万元
            pct = float(f[32])
            vr = float(f[49]) if len(f) > 49 and f[49] else None
            avg = None
            parts = (f[35] or "").split("/")
            if len(parts) == 3:
                try:
                    amt_yuan = float(parts[2])   # 成交额（元）
                    if vol > 0 and amt_yuan > 0:
                        a1 = amt_yuan / vol          # 视 vol 为股
                        a2 = amt_yuan / (vol * 100.0)  # 视 vol 为手
                        if low <= a1 <= high:
                            avg = a1
                        elif low <= a2 <= high:
                            avg = a2
                except Exception:
                    avg = None
            if avg is None and vol > 0:
                avg = (amt * 10000.0 / (vol * 100.0))
            out[code] = {"price": price, "prev": prev, "open": float(f[5]),
                         "high": high, "low": low, "pct": pct, "vol": vol,
                         "amt_wan": amt, "vr": vr, "avg": avg}
        except Exception:
            continue
    return out


def t1_available(pos, today):
    """可用数量：当日买入不可卖；手工指定 available_qty 优先。"""
    qty = pos.get("qty") or 0
    if pos.get("available_qty") is not None:
        return max(0, min(int(pos["available_qty"]), int(qty)))
    bd = str(pos.get("buy_date") or "")[:10]
    if not bd:
        return qty
    return qty if bd < today else 0


def screen(desk, q):
    """第一环：实时筛选。闸门未过也照常筛（候选池/盘中信号），只标 gate_open=False；
    闸门只卡“立即买入”，不卡筛选。"""
    verdict = desk.get("verdict")
    gate_open = verdict == "RISK_ON"
    items = []
    for t in (desk.get("targets") or []):
        items.append({"code": str(t.get("code") or ""), "name": t.get("name"),
                      "src": "候选池", "why": t.get("reason") or ""})
    seen = {x["code"] for x in items}
    for s in ((q or {}).get("signals") or []):
        code = str(s.get("code") or s.get("sym") or "")
        code = code[2:] if code[:2] in ("sh", "sz", "bj") else code
        if code and code not in seen:
            seen.add(code)
            items.append({"code": code, "name": s.get("name"), "src": "盘中信号",
                          "why": "；".join(s.get("types") or [])})
    reason = "" if gate_open else "闸门未过（%s）：候选照常筛出，仅观察，禁止立即买入" % verdict
    return {"ok": gate_open, "gate_open": gate_open, "reason": reason,
            "items": items[:10]}


def stock_ready(q):
    """个股指标：现价站上分时均价且量比≥1.2。返回 (ready, 说明, 触发价)。"""
    price = q.get("price")
    avg = q.get("avg")
    vr = q.get("vr")
    if not price:
        return None, "无实时价", None
    trig = round(avg, 2) if avg else round(price, 2)
    if avg and price >= avg and (vr is None or vr >= 1.2):
        return True, "现价%.2f≥均价%.2f 且量比%s" % (price, avg, vr), trig
    return False, "现价%.2f 未站稳均价%s（量比%s）" % (
        price, ("%.2f" % avg) if avg else "—", vr if vr is not None else "—"), trig


def decide(desk, items, quotes, today):
    """第二环：买入决策。立即买入 / 条件等待 / 不买，且每条必须带 T+1 预案。
    闸门未过：禁止任何“立即买入”；候选一律转为“条件等待”，
    等待条件 = 闸门开门（verdict 转为 RISK_ON）且个股指标达标（站上均价+量比≥1.2）。"""
    verdict = desk.get("verdict")
    gate_open = verdict == "RISK_ON"
    if not items:
        return [{"action": "不买", "reason": ("闸门通过但无候选" if gate_open
                                             else "闸门未过（%s）且无候选" % verdict)}]
    out = []
    for it in items:
        code = it["code"]
        q = quotes.get(code) or {}
        price = q.get("price")
        ready, why_stock, trig = stock_ready(q)
        if ready is None:
            out.append({"code": code, "name": it.get("name"), "action": "条件等待",
                        "gate_required": True, "stock_ok": None,
                        "cond": ["闸门开门（当前 %s）" % verdict, "个股实时价站上均价且量比≥1.2"],
                        "reason": "无实时价，等盘中数据",
                        "plan": "T+1：次日止损=成本-8%"})
            continue
        if not gate_open:
            out.append({"code": code, "name": it.get("name"), "action": "条件等待",
                        "gate_required": True, "stock_ok": ready, "trigger": trig,
                        "cond": ["闸门开门（当前 %s）" % verdict,
                                 "现价≥均价%s 且量比≥1.2" % (("%.2f" % q.get("avg")) if q.get("avg") else "—")],
                        "reason": ("个股指标已达标（%s），但闸门未过（%s），只等开门" % (why_stock, verdict)
                                   if ready else
                                   "闸门未过（%s）；个股也未达标（%s）" % (verdict, why_stock)),
                        "plan": "T+1：当日买入不可卖；次日止损=成本×0.92"})
        elif ready:
            out.append({"code": code, "name": it.get("name"), "action": "立即买入",
                        "gate_required": False, "stock_ok": True, "price": price,
                        "reason": "闸门已开；" + why_stock,
                        "plan": "T+1：当日买入不可卖；次日止损=成本×0.92（%.2f）" % (price * STOP_PCT)})
        else:
            out.append({"code": code, "name": it.get("name"), "action": "条件等待",
                        "gate_required": False, "stock_ok": False, "trigger": trig,
                        "cond": ["闸门保持开门（当前 RISK_ON）", "回踩站稳%.2f 且量比≥1.2" % trig],
                        "reason": "闸门已开；" + why_stock + "，等回踩站稳%.2f再买" % trig,
                        "plan": "T+1：当日买入不可卖；次日止损=成本×0.92"})
    return out


def track(positions, quotes, desk, today):
    """第三环：持仓跟踪。卖出（止损/止盈/破位/退潮）与高抛低吸（需底仓）。"""
    out = []
    verdict = desk.get("verdict")
    for p in positions:
        code = str(p.get("code") or "")
        q = quotes.get(code) or {}
        price = q.get("price")
        cost = p.get("cost")
        qty = p.get("qty") or 0
        avail = t1_available(p, today)
        avg = q.get("avg")
        high = q.get("high")
        pnl = ((price / cost - 1) * 100) if (price and cost) else None
        sig, why, qty_hint = "持有", [], ""
        if not price:
            out.append({"code": code, "name": p.get("name"), "qty": qty,
                        "available_qty": avail, "cost": cost, "price": None,
                        "pnl_pct": None, "signal": "无行情", "reason": "实时行情缺失"})
            continue
        if avail <= 0:
            sig = "T+1锁定"
            why.append("今日买入，当日不可卖；明日才可操作")
        else:
            stop = p.get("stop") or (round(cost * STOP_PCT, 2) if cost else None)
            tp = p.get("take_profit") or (round(cost * TP_PCT, 2) if cost else None)
            if stop and price <= stop:
                sig = "止损"; qty_hint = "全部"
                why.append("现价%.2f跌破止损位%.2f" % (price, stop))
            elif tp and price >= tp:
                sig = "止盈"; qty_hint = "全部或1/2"
                why.append("现价%.2f达止盈位%.2f" % (price, tp))
            elif high and high > 0 and (high - price) / high >= HIGH_DROP and avg and price < avg:
                sig = "减仓"; qty_hint = "1/2"
                why.append("冲高回落%.1f%%且跌破均价%.2f" % ((high - price) / high * 100, avg))
            elif verdict == "RISK_OFF" and pnl is not None and pnl < -2:
                sig = "减仓"; qty_hint = "1/2"
                why.append("市场RISK_OFF且浮亏%.1f%%，优先退出" % pnl)
            elif avg and price >= avg * (1 + T_DEVIATE) and (q.get("pct") or 0) >= 3:
                sig = "高抛(做T)"; qty_hint = "1/3底仓"
                why.append("现价高于均价%.1f%%且涨%.1f%%，可高抛1/3，回落后低吸" % (
                    (price / avg - 1) * 100, q.get("pct") or 0))
            elif avg and price <= avg * (1 - T_DEVIATE) and (q.get("pct") or 0) <= -2:
                sig = "低吸(做T)"; qty_hint = "1/3底仓"
                why.append("现价低于均价%.1f%%且跌%.1f%%，可低吸1/3，冲高后卖出" % (
                    (1 - price / avg) * 100, abs(q.get("pct") or 0)))
            else:
                why.append("未触发信号，持有观察")
        out.append({
            "code": code, "name": p.get("name"), "qty": qty,
            "available_qty": avail, "cost": cost, "price": price,
            "pnl_pct": round(pnl, 2) if pnl is not None else None,
            "signal": sig, "qty_hint": qty_hint, "reason": "；".join(why),
            "t1_locked": avail <= 0,
        })
    return out


def _qcode(sym):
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


def sync_watchlist(items, today):
    """筛选出的候选直接写入 watchlist.json 的 watch 组（盯盘看板自选）。
    只加 watch 组，绝不动 focus 组和手工自选；自动加入的条目标 src=trade_loop，
    次日不再入选的自动条目会被清理（手工条目永不清理）。"""
    cfg = load(WATCHLIST, None)
    if not isinstance(cfg, dict):
        return {"added": [], "removed": [], "changed": False}
    groups = cfg.setdefault("groups", {})
    syms = cfg.setdefault("symbols", [])
    want = [(str(it.get("code") or ""), it.get("name") or "") for it in items if it.get("code")]
    want_codes = {c for c, _ in want}
    removed, added, pin_changed = [], [], False
    keep = []
    for s in syms:
        c = str(s.get("sym"))
        if s.get("src") == "trade_loop" and s.get("added") != today and c not in want_codes:
            if groups.get(c) == "watch":
                groups.pop(c, None)
            removed.append(c)
            continue
        # 非本轮候选的 watch 条目取消置顶
        if c not in want_codes and s.get("pin") and groups.get(c) == "watch":
            s.pop("pin", None)
            pin_changed = True
        keep.append(s)
    syms[:] = keep
    by_sym = {str(s.get("sym")): s for s in syms}
    for c, name in want:
        cur = groups.get(c)
        if cur in ("focus", "watch", "theme", "downgraded"):
            # 本轮筛出的候选一律置顶（包括原本就在自选池里的手工条目），focus 组不动
            if cur == "watch" and c in by_sym and by_sym[c].get("pin") != today:
                by_sym[c]["pin"] = today
                pin_changed = True
            if by_sym.get(c, {}).get("src") == "trade_loop":
                by_sym[c]["added"] = today
            continue
        if c not in by_sym:
            entry = {"sym": c, "alias": name or c,
                     "rules": [{"type": "pct", "value": 5}],
                     "src": "trade_loop", "added": today, "pin": today}
            syms.append(entry)
            by_sym[c] = entry
        else:
            by_sym[c].setdefault("src", "trade_loop")
            by_sym[c]["added"] = today
            by_sym[c]["pin"] = today
        groups[c] = "watch"
        added.append(c)
    changed = bool(added or removed or pin_changed)
    if changed:
        try:
            shutil.copy2(WATCHLIST, WATCHLIST + ".bak-trade")
        except Exception:
            pass
        tmp = WATCHLIST + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, WATCHLIST)
        # run.bat 每轮告警都会从远端拉 watchlist.json 覆盖本地，本地改完必须同步备份，
        # 否则 13:00 开盘第一轮告警就把自动加入的自选冲掉。
        try:
            import remote as _remote
            _remote.write("watchlist.json", open(WATCHLIST, "rb").read(),
                          "watchlist: trade_loop auto pool %s" % today)
        except Exception:
            pass
    return {"added": added, "removed": removed, "changed": changed}


def _push_gitcode(raw, repo_path):
    """把看板数据推到 GitCode contents API（与 desk.push_desk_data 同款）。"""
    tok = ""
    for p in (os.path.join(HERE, "gitee_token.txt"),
              os.path.expanduser(os.path.join("~", ".aistocks", "gitcode_token"))):
        if os.path.exists(p):
            tok = open(p, encoding="utf-8").read().strip()
            break
    if not tok:
        return False
    api = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/" + repo_path
    try:
        req = urllib.request.Request(api + "?access_token=" + tok,
                                     headers={"User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            meta = json.loads(r.read().decode("utf-8"))
        sha = meta.get("sha") if isinstance(meta, dict) else None
    except Exception:
        sha = None
    payload = {"content": base64.b64encode(raw).decode("ascii"),
               "message": "watch-data auto pool", "branch": "master"}
    if sha:
        payload["sha"] = sha
    try:
        req = urllib.request.Request(
            api + "?access_token=" + tok, data=json.dumps(payload).encode(),
            method="PUT" if sha else "POST",
            headers={"Content-Type": "application/json", "User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except Exception:
        return False


def refresh_watch_data():
    """按 watchlist.json 重算 watch-data.json（与 build.py 同格式），写本地看板目录并推 GitCode。
    看板运行时加载器发现 generated 变新会自动重载，无需重发 App。"""
    cfg = load(WATCHLIST, {}) or {}
    groups = cfg.get("groups", {})
    syms = cfg.get("symbols", [])
    def pack(grp):
        out = []
        for s in syms:
            if groups.get(s.get("sym")) != grp:
                continue
            item = {"q": _qcode(s.get("sym")), "c": str(s.get("sym")), "n": s.get("alias", "")}
            if s.get("pin"):
                item["pin"] = 1
            out.append(item)
        return out
    data = {"generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "focus": pack("focus"), "watch": pack("watch")}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    local_ok = False
    try:
        if os.path.isdir(DASH_DIR):
            paths = [os.path.join(DASH_DIR, "watch-data.json")]
            paths += [os.path.join(DASH_DIR, d, "watch-data.json") for d in DASH_STATIONS]
            for p in paths:
                if os.path.isdir(os.path.dirname(p)):
                    with open(p, "wb") as f:
                        f.write(raw)
            local_ok = True
    except Exception:
        pass
    pushed = _push_gitcode(raw, "dashboards/watch-data.json")
    return {"local": local_ok, "pushed": pushed, "focus": len(data["focus"]), "watch": len(data["watch"])}


def run(do_print=False):
    today = datetime.date.today().isoformat()
    pos_doc = load(POS, {}) or {}
    positions = pos_doc.get("positions") or []
    desk = load(DESK, {}) or {}
    q = load(os.path.join(HERE, "q.json"), {}) or {}
    codes = [str(p.get("code")) for p in positions if p.get("code")]
    scr = screen(desk, q)
    codes += [c for c in (it["code"] for it in (scr.get("items") or [])) if c and c not in codes]
    quotes = fetch_quotes(codes)
    prev = (load(OUT, {}) or {}).get("verdict")
    verdict = desk.get("verdict")
    decisions = decide(desk, scr.get("items") or [], quotes, today)
    tracked = track(positions, quotes, desk, today)
    wl = sync_watchlist(scr.get("items") or [], today)
    wd = refresh_watch_data() if wl.get("changed") else None
    out = {
        "date": today,
        "as_of": datetime.datetime.now().strftime("%H:%M"),
        "verdict": verdict,
        "gate": {"open": verdict == "RISK_ON", "verdict": verdict,
                 "prev_verdict": prev,
                 "just_opened": verdict == "RISK_ON" and prev is not None and prev != "RISK_ON"},
        "screen": scr,
        "watchlist_sync": wl,
        "watch_data_refresh": wd,
        "buy_decisions": decisions,
        "positions": tracked,
        "t1_rule": "A股T+1：当日买入不可卖；高抛低吸只能对可用底仓（buy_date<今日）做，买回部分当日不可卖",
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    if do_print:
        print("date", out["date"], "verdict", out["verdict"],
              "gate", "OPEN" if out["gate"]["open"] else "CLOSED",
              ("(just_opened)" if out["gate"]["just_opened"] else ""))
        print("screen:", scr.get("reason") or ("%d 候选" % len(scr.get("items") or [])),
              "items", len(scr.get("items") or []))
        print("watchlist: +%s -%s %s" % (wl.get("added"), wl.get("removed"),
                                        ("refresh=%s" % wd) if wd else ""))
        for d in decisions:
            print("  buy:", d.get("code"), d.get("name"), d.get("action"), d.get("reason"))
        print("positions:", len(tracked))
        for t in tracked:
            print("  pos:", t.get("code"), t.get("name"), "avail", t.get("available_qty"),
                  t.get("signal"), t.get("reason"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--print", dest="do_print", action="store_true")
    args = ap.parse_args()
    if args.run or args.do_print:
        run(do_print=args.do_print)


if __name__ == "__main__":
    main()
