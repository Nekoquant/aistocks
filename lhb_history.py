# -*- coding: utf-8 -*-
"""龙虎榜历史回补：把近 N 个交易日的龙虎榜（榜单 + 席位）落成 data/lhb_history.json。

用途：复盘看板「连板梯队」里标出连板期间上过龙虎榜的个股，并支持点击查看明细。

数据源：东财 datacenter-web（与 review.py --mode lhb 同一套接口）。
注意：这个域名和被限流的 push2 / push2his 是不同的，限流期间仍可用。
请求层用 curl —— Python urllib 会被东财 TLS 指纹拦。

用法：
    python lhb_history.py              # 增量补齐到最近交易日
    python lhb_history.py --days 20    # 指定回补窗口
    python lhb_history.py --force      # 忽略已有缓存，全部重拉
"""
import argparse
import json
import os
import subprocess
import time

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "data", "lhb_history.json")
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
SEAT_KEEP = 8          # 每只股票每天保留前 N 个席位（按 |净额|）
DEFAULT_DAYS = 20
SEAT_ALIAS_FILE = os.path.join(BASE, "data", "seat_alias.json")

# 游资/量化俗名映射：公开名录整理，市场共识而非官方认定。
# 同花顺官方龙虎榜接口需要 API Key，本机没配；绝不把这份映射冒充成同花顺官方标注。
ALIASES = {}


def norm_seat_name(name):
    """席位名归一化，兼容券商更名（国泰君安/海通 -> 国泰海通）。"""
    s = str(name or "").replace(" ", "")
    for a, b in (
        ("国泰君安证券股份有限公司", "国泰海通证券股份有限公司"),
        ("海通证券股份有限公司", "国泰海通证券股份有限公司"),
        ("国泰君安证券", "国泰海通证券"), ("海通证券", "国泰海通证券"),
        ("中国国际金融股份有限公司", "中国中金财富证券有限公司"),
    ):
        s = s.replace(a, b)
    return s


def load_aliases():
    global ALIASES
    if ALIASES:
        return ALIASES
    try:
        with open(SEAT_ALIAS_FILE, encoding="utf-8") as f:
            ALIASES = (json.load(f).get("aliases") or {})
    except Exception as e:  # noqa: BLE001
        log("席位俗名映射不可用：%s" % str(e)[:60])
    return ALIASES


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def get_json(url, retry=4):
    last = ""
    for i in range(retry):
        try:
            p = subprocess.run(
                ["curl", "-s", "--max-time", "25", "-A", UA,
                 "-H", "Referer: https://data.eastmoney.com/", url],
                capture_output=True)
            txt = p.stdout.decode("utf-8", "ignore")
            if txt.strip():
                return json.loads(txt)
            last = "empty body"
        except Exception as e:  # noqa: BLE001
            last = str(e)[:60]
        time.sleep(1.2 * (i + 1))
    raise RuntimeError("请求失败：%s" % last)


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _wan(x):
    """元 -> 万元，龙虎榜官方表格口径。"""
    return round(_f(x) / 1e4, 1)


def _yi(x):
    """元 -> 亿元（兼容旧看板字段）。"""
    return round(_f(x) / 1e8, 2)


def trade_days(n):
    """用上证指数日K的日期当交易日历（腾讯接口，稳定）。"""
    u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
         "param=sh000001,day,,,%d,qfq" % (n + 8))
    j = get_json(u)
    node = ((j.get("data") or {}).get("sh000001")) or {}
    arr = node.get("qfqday") or node.get("day") or []
    return [r[0] for r in arr][-n:]


def fetch_board(day):
    """当日榜单全量。"""
    u = (DC + "?reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=ALL"
         "&filter=(TRADE_DATE%%3D%%27%s%%27)&pageNumber=1&pageSize=500"
         "&sortColumns=BILLBOARD_NET_AMT&sortTypes=-1&source=WEB&client=WEB" % day)
    try:
        j = get_json(u)
    except Exception as e:  # noqa: BLE001
        log("  榜单 %s 失败：%s" % (day, str(e)[:50]))
        return []
    return ((j.get("result") or {}).get("data")) or []


def fetch_seats(day, side):
    """当日营业部明细全量（分页）。side: BUY / SELL。"""
    rpt = "RPT_BILLBOARD_DAILYDETAILS" + side
    out, page = [], 1
    while page <= 6:
        u = (DC + "?reportName=%s&columns=ALL"
             "&filter=(TRADE_DATE%%3D%%27%s%%27)&pageNumber=%d&pageSize=500"
             "&sortColumns=%s&sortTypes=-1&source=WEB&client=WEB"
             % (rpt, day, page, side))
        try:
            j = get_json(u)
        except Exception as e:  # noqa: BLE001
            log("  席位 %s %s 第%d页失败：%s" % (day, side, page, str(e)[:40]))
            break
        data = ((j.get("result") or {}).get("data")) or []
        out.extend(data)
        if len(data) < 500:
            break
        page += 1
    return out


def seat_kind(name):
    """席位归类。「自然人 / 中小投资者」是异常股专用分类，不算游资。"""
    if not name:
        return "其他"
    if "机构专用" in name:
        return "机构"
    if "股通专用" in name:
        return "北向"
    if name in ("自然人", "中小投资者", "其他投资者"):
        return "散户口径"
    return "游资"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    old = {}
    if os.path.exists(OUT) and not args.force:
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
        except Exception:  # noqa: BLE001
            old = {}
    by_code = old.get("by_code") or {}
    have_days = set(old.get("days") or [])

    days = trade_days(args.days)
    todo = [d for d in days if d not in have_days]
    log("交易日窗口 %s ~ %s（%d 天），待补 %d 天"
        % (days[0], days[-1], len(days), len(todo)))
    if not todo:
        log("无需补齐")
        return 0

    for day in todo:
        board = fetch_board(day)
        if not board:
            log("%s 无榜单数据，跳过" % day)
            continue
        seats_buy = fetch_seats(day, "BUY")
        seats_sell = fetch_seats(day, "SELL")
        # 席位按代码归组；同一营业部在买/卖两侧会各出现一条，按营业部名合并。
        # 保留万元精度，才能按官方口径分别给出买入前五 / 卖出前五（而不是只留净额前五）。
        aliases = load_aliases()
        seat_map = {}
        for rows, side in ((seats_buy, "BUY"), (seats_sell, "SELL")):
            for x in rows:
                code = str(x.get("SECURITY_CODE") or "").zfill(6)
                nm = (x.get("OPERATEDEPT_NAME") or "").strip()
                if not code or not nm:
                    continue
                node = seat_map.setdefault(code, {})
                cur = node.setdefault(nm, {
                    "name": nm, "kind": seat_kind(nm),
                    "alias": aliases.get(norm_seat_name(nm), ""),
                    "buy_wan": 0.0, "sell_wan": 0.0, "net_wan": 0.0,
                })
                cur["buy_wan"] = max(cur["buy_wan"], _wan(x.get("BUY")))
                cur["sell_wan"] = max(cur["sell_wan"], _wan(x.get("SELL")))
                cur["net_wan"] = round(cur["buy_wan"] - cur["sell_wan"], 1)
        seat_map = {c: list(v.values()) for c, v in seat_map.items()}
        # 榜单去重：同代码多条上榜原因，保留净额最大的一条
        seen = {}
        for x in board:
            code = str(x.get("SECURITY_CODE") or "").zfill(6)
            if not code:
                continue
            if code not in seen or _f(x.get("BILLBOARD_NET_AMT")) > _f(seen[code].get("BILLBOARD_NET_AMT")):
                seen[code] = x
        for code, x in seen.items():
            seats = seat_map.get(code) or []
            # 兼容旧字段：看板精简层与其它脚本仍读 *_yi
            for s in seats:
                s["buy_yi"] = round(s["buy_wan"] / 1e4, 2)
                s["sell_yi"] = round(s["sell_wan"] / 1e4, 2)
                s["net_yi"] = round(s["net_wan"] / 1e4, 2)
            seats.sort(key=lambda s: -abs(s["net_yi"]))
            by_buy = sorted(seats, key=lambda s: -s["buy_wan"])[:5]
            by_sell = sorted(seats, key=lambda s: -s["sell_wan"])[:5]
            buy5 = [{**s, "rank": i + 1} for i, s in enumerate(by_buy)]
            sell5 = [{**s, "rank": i + 1} for i, s in enumerate(by_sell)]
            rec = {
                "d": day,
                "reason": (x.get("EXPLANATION") or "").strip(),
                "pct": round(_f(x.get("CHANGE_RATE")), 2),
                "buy_yi": _yi(x.get("BILLBOARD_BUY_AMT")),
                "sell_yi": _yi(x.get("BILLBOARD_SELL_AMT")),
                "net_yi": _yi(x.get("BILLBOARD_NET_AMT")),
                "buy_wan": _wan(x.get("BILLBOARD_BUY_AMT")),
                "sell_wan": _wan(x.get("BILLBOARD_SELL_AMT")),
                "net_wan": _wan(x.get("BILLBOARD_NET_AMT")),
                "buy5": buy5, "sell5": sell5,
                "seats": seats[:SEAT_KEEP],
            }
            node = by_code.setdefault(code, {"name": x.get("SECURITY_NAME_ABBR", ""),
                                             "hits": []})
            if not node.get("name"):
                node["name"] = x.get("SECURITY_NAME_ABBR", "")
            node["hits"] = [h for h in node["hits"] if h.get("d") != day] + [rec]
        log("%s 榜单 %d 只、席位 %d 条" % (day, len(seen), len(seat_map)))
        time.sleep(0.8)

    for node in by_code.values():
        node["hits"].sort(key=lambda h: h["d"], reverse=True)

    out = {
        "schema": 2,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "alias_source": "公开游资名录/席位科普整理；市场共识，非官方认定，同花顺官方标注需 API Key",
        "days": sorted({h["d"] for n in by_code.values() for h in n["hits"]}),
        "count": len(by_code),
        "seat_keep": SEAT_KEEP,
        "by_code": by_code,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    log("已写入 %s：%d 只个股、%d 个交易日"
        % (OUT, len(by_code), len(out["days"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
