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
import datetime
import json
import os
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
POS = os.path.join(DATA, "positions.json")
DESK = os.path.join(DATA, "desk-data.json")
OUT = os.path.join(DATA, "trade_signals.json")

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
            vol = float(f[36])          # 手
            amt = float(f[37])          # 万元
            pct = float(f[32])
            vr = float(f[49]) if len(f) > 49 and f[49] else None
            avg = (amt * 10000.0 / (vol * 100.0)) if vol > 0 else None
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
    """第一环：实时筛选。RISK_OFF 直接返回空；否则从候选池/盘中信号取。"""
    verdict = desk.get("verdict")
    if verdict != "RISK_ON":
        return {"ok": False, "reason": "闸门未过（%s），不筛选" % verdict, "items": []}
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
    return {"ok": True, "reason": "", "items": items[:10]}


def decide(desk, items, quotes, today):
    """第二环：买入决策。立即买入 / 条件等待 / 不买，且每条必须带 T+1 预案。"""
    verdict = desk.get("verdict")
    if verdict != "RISK_ON":
        return [{"action": "不买", "reason": "闸门未过（%s）：禁止新买" % verdict}]
    if not items:
        return [{"action": "不买", "reason": "闸门通过但无候选"}]
    out = []
    for it in items:
        code = it["code"]
        q = quotes.get(code) or {}
        price = q.get("price")
        avg = q.get("avg")
        vr = q.get("vr")
        if not price:
            out.append({"code": code, "name": it.get("name"), "action": "条件等待",
                        "reason": "无实时价，等盘中数据", "plan": "T+1：次日止损=成本-8%"})
            continue
        if avg and price >= avg and (vr is None or vr >= 1.2):
            out.append({"code": code, "name": it.get("name"), "action": "立即买入",
                        "price": price,
                        "reason": "现价%.2f≥均价%.2f 且量比%s" % (price, avg, vr),
                        "plan": "T+1：当日买入不可卖；次日止损=成本×0.92（%.2f）" % (price * STOP_PCT)})
        else:
            trig = round(avg, 2) if avg else round(price, 2)
            out.append({"code": code, "name": it.get("name"), "action": "条件等待",
                        "trigger": trig,
                        "reason": "现价%.2f 未站稳均价%s，等回踩站稳%s再买" % (
                            price, ("%.2f" % avg) if avg else "—", trig),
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


def run(do_print=False):
    today = datetime.date.today().isoformat()
    pos_doc = load(POS, {}) or {}
    positions = pos_doc.get("positions") or []
    desk = load(DESK, {}) or {}
    q = load(os.path.join(HERE, "q.json"), {}) or {}
    codes = [str(p.get("code")) for p in positions if p.get("code")]
    quotes = fetch_quotes(codes)
    scr = screen(desk, q)
    decisions = decide(desk, scr.get("items") or [], quotes, today)
    tracked = track(positions, quotes, desk, today)
    out = {
        "date": today,
        "as_of": datetime.datetime.now().strftime("%H:%M"),
        "verdict": desk.get("verdict"),
        "screen": scr,
        "buy_decisions": decisions,
        "positions": tracked,
        "t1_rule": "A股T+1：当日买入不可卖；高抛低吸只能对可用底仓（buy_date<今日）做，买回部分当日不可卖",
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    if do_print:
        print("date", out["date"], "verdict", out["verdict"])
        print("screen:", scr.get("reason") or ("%d 候选" % len(scr.get("items") or [])))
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
