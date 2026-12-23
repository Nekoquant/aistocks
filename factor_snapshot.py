"""factor_snapshot.py — 每日因子快照落盘（市场/题材/板块/结构/资金 五层）

把每日盘后可得的因子固化一行到 data/factor_snapshots.jsonl，按日期升序、同日覆盖（幂等）。
供 factor_system.py 做前瞻性检验：个股日线因子已检验；方向/市场/结构/资金层因子
需要历史积累，快照就是积累机制。

用法：
  python factor_snapshot.py --update    # 回填历史 + 采集当日（幂等）
  python factor_snapshot.py --print     # 只打印摘要
"""
import argparse
import datetime
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "factor_snapshots.jsonl")


def load(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def norm_date(s):
    s = str(s).strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    if len(s) == 8 and s.isdigit():
        return s[:4] + "-" + s[4:6] + "-" + s[6:]
    if len(s) == 5 and s[2] == "-":
        return "2026-" + s
    return s


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _row(rows, d):
    return rows.setdefault(d, {"date": d})


def _market(rows):
    mood = (load("mood.json").get("days") or {})
    sent = load("sentiment.json")
    tmap = {norm_date(x.get("d")): x.get("T") for x in (sent.get("series") or [])}
    prev_t = prev_b = None
    for k in sorted(mood):
        d = norm_date(k)
        m = mood[k] or {}
        T = tmap.get(d)
        b = m.get("breadth")
        dT = (T - prev_t) if (T is not None and prev_t is not None) else None
        dB = (b - prev_b) if (b is not None and prev_b is not None) else None
        R = None
        if dT is not None and dB is not None:
            R = clamp(0.6 * dT * 2.0 + 0.4 * dB * 2.0, -100, 100)
        elif dT is not None:
            R = clamp(dT * 2.0, -100, 100)
        _row(rows, d)["market"] = {
            "T": T, "R": round(R, 1) if R is not None else None,
            "zt": m.get("zt_count"), "zb": m.get("zb_count"),
            "zb_rate": m.get("zb_rate"), "max_lbc": m.get("max_lbc"),
            "up": m.get("up"), "down": m.get("down"), "breadth": b,
            "median_pct": m.get("median_pct"), "drop5": m.get("drop5_count"),
            "vol_yi": m.get("vol_yi"), "vol_ratio": m.get("vol_ratio"),
        }
        if T is not None:
            prev_t = T
        if b is not None:
            prev_b = b


def _theme(rows):
    days = (load("theme_state.json").get("days") or {})
    prev = None
    for k in sorted(days):
        d = norm_date(k)
        ranks = days[k] or {}
        rise = []
        if prev:
            for name, r in ranks.items():
                if name in prev:
                    delta = prev[name] - r
                    if delta >= 5:
                        rise.append({"name": name, "delta": int(delta), "rank": r})
        rise.sort(key=lambda x: -x["delta"])
        _row(rows, d)["theme"] = {
            "ranks": {kk: int(vv) for kk, vv in ranks.items()},
            "rise": rise[:10],
            "top": sorted(ranks, key=lambda x: ranks[x])[:10],
        }
        prev = ranks


def _sector(rows):
    sec = load("sector.json")
    cal = sec.get("calendar") or {}
    dates = cal.get("dates") or []
    for r in (cal.get("rows") or []):
        ranks = r.get("ranks") or []
        for i, ds in enumerate(dates):
            if i >= len(ranks) or ranks[i] is None:
                continue
            d = norm_date(ds)
            _row(rows, d).setdefault("sector", {}).setdefault("ranks", {})[r.get("name")] = int(ranks[i])
    # 当日板块涨跌幅（只有最新一天有）
    for s in (sec.get("sectors") or []):
        d = norm_date(sec.get("date") or "")
        if not d:
            continue
        _row(rows, d).setdefault("sector", {}).setdefault("pct", {})[s.get("name")] = s.get("pct")
        _row(rows, d)["sector"]["date"] = d


def _struct(rows):
    st = load("stock_struct.json")
    d = norm_date(st.get("date") or "")
    if not d:
        return
    stocks = {}
    for code, v in (st.get("stocks") or {}).items():
        stocks[code] = {
            "name": v.get("name"), "lbc": v.get("board_height"),
            "fund": v.get("limit_up_amount"), "rebound": v.get("rebound_flag"),
            "strict": v.get("rebound_strict"), "hybk": v.get("hybk"),
        }
    _row(rows, d)["struct"] = {"stats": st.get("stats") or {}, "stocks": stocks}


def _lhb(rows):
    lhb = load("lhb_history.json")
    for code, v in (lhb.get("by_code") or {}).items():
        for h in (v.get("hits") or []):
            d = norm_date(h.get("d") or "")
            if not d:
                continue
            _row(rows, d).setdefault("lhb", {})[code] = {
                "name": v.get("name"), "net_yi": h.get("net_yi"),
                "pct": h.get("pct"), "buy_yi": h.get("buy_yi"), "sell_yi": h.get("sell_yi"),
            }


def build():
    rows = {}
    _market(rows)
    _theme(rows)
    _sector(rows)
    _struct(rows)
    _lhb(rows)
    return rows


def write(rows):
    ds = sorted(rows)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(OUT, "w", encoding="utf-8") as f:
        for d in ds:
            r = rows[d]
            r["updated"] = now
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(ds)


def summarize(rows):
    ds = sorted(rows)
    print("snapshot days", len(ds), ds[0] if ds else "", "~", ds[-1] if ds else "")
    if not ds:
        return
    last = rows[ds[-1]]
    layers = {}
    for d in ds:
        for k in ("market", "theme", "sector", "struct", "lhb"):
            if k in rows[d]:
                layers.setdefault(k, []).append(d)
    for k, v in layers.items():
        print("  %-6s %d days (%s ~ %s)" % (k, len(v), v[0], v[-1]))
    m = last.get("market") or {}
    print("  latest", ds[-1], "T=%s R=%s zt=%s zbr=%s lbc=%s vol=%s" % (
        m.get("T"), m.get("R"), m.get("zt"), m.get("zb_rate"), m.get("max_lbc"), m.get("vol_yi")))
    t = last.get("theme") or {}
    print("  theme top", t.get("top", [])[:5], "rise", t.get("rise", [])[:3])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--print", dest="do_print", action="store_true")
    args = ap.parse_args()
    rows = build()
    if args.update:
        n = write(rows)
        print("written", n, "rows ->", OUT)
    if args.do_print:
        summarize(rows)


if __name__ == "__main__":
    main()
