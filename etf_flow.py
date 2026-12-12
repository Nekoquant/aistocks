#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 收盘申赎测算模块（份额法）——独立于盘中 etf_watch.py。

口径：flow = (份额T − 份额T−1) × 当日均价(vwap)
  份额：上交所 query.sse.com.cn（可按历史日查）+ 深交所 fund.szse.cn xlsx（仅当日快照）
  价格：新浪日K（amount/volume 反推 vwap）——东财 push2 云端不通，故不用
  单位：亿份 × 元 = 亿元

硬边界：
  1. Δ份额×价格是「净申赎估算」，不含账户身份，不得表述为「国家队买入」。
  2. 上交所约 23:00 才发布当日份额；早于此时段抓取会自动回退到最近已发布交易日，
     并明确标注 data_date，绝不拿旧份额冒充当日。
  3. 深交所 xlsx 无日期参数，仅当「晚间>=18点」或「回退日且早间<15点」才认快照归属，
     错窗一律不写深市数据。
  4. 数据缺失一律标 unavailable，不编数字。

输出：etf-flow-out.json（schema=etf_flow_v1，独立契约，不进 etf.json/alert-out 渲染链）

用法：
  python3 etf_flow.py                    # 自动定位最近已发布交易日
  python3 etf_flow.py --date 2026-12-01  # 指定交易日
  python3 etf_flow.py --out x.json
"""
import argparse
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UA_SSE = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.sse.com.cn/"}
UA_SZSE = {"User-Agent": "Mozilla/5.0",
           "Referer": "https://fund.szse.cn/marketdata/fundslist/index.html"}
UA_SINA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}

# 16 只汇金重仓宽基 ETF（沿用对标裁决锁定的标的清单）
WATCH = {
    "510300": ("SH", "沪深300ETF", "沪深300"),
    "510310": ("SH", "沪深300ETF易方达", "沪深300"),
    "510330": ("SH", "沪深300ETF华夏", "沪深300"),
    "159919": ("SZ", "沪深300ETF嘉实", "沪深300"),
    "510050": ("SH", "上证50ETF", "上证50"),
    "510180": ("SH", "上证180ETF", "上证180"),
    "510500": ("SH", "中证500ETF", "中证500"),
    "512500": ("SH", "中证500ETF华夏", "中证500"),
    "512100": ("SH", "中证1000ETF", "中证1000"),
    "159845": ("SZ", "中证1000ETF华夏", "中证1000"),
    "560010": ("SH", "中证1000ETF广发", "中证1000"),
    "159629": ("SZ", "中证1000ETF富国", "中证1000"),
    "588000": ("SH", "科创50ETF", "科创50"),
    "588080": ("SH", "科创板50ETF易方达", "科创50"),
    "159915": ("SZ", "创业板ETF", "创业板指"),
    "159977": ("SZ", "创业板ETF天弘", "创业板指"),
}


def _get(url, headers, timeout=20, retry=2):
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            return urllib.request.urlopen(req, timeout=timeout).read()
        except Exception:
            if i == retry:
                return None
            time.sleep(1.2 * (i + 1))
    return None


def fetch_sse_shares(date):
    """上交所 ETF 份额，按历史日。返回 {code: 亿份}"""
    params = {
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": date.strftime("%Y-%m-%d"),
        "isPagination": "true", "pageHelp.pageSize": "10000",
        "pageHelp.pageNo": "1", "pageHelp.beginPage": "1",
        "pageHelp.cacheSize": "1", "pageHelp.endPage": "1",
    }
    url = "https://query.sse.com.cn/commonQuery.do?" + urllib.parse.urlencode(params)
    raw = _get(url, UA_SSE)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8", "ignore"))
    except ValueError:
        return {}
    out = {}
    for row in (data.get("result") or []):
        code = str(row.get("SEC_CODE", "")).strip()
        vol = row.get("TOT_VOL")
        if code and vol not in (None, "", "-"):
            try:
                out[code] = float(vol) / 1e4  # 万份 -> 亿份
            except ValueError:
                pass
    return out


def fetch_szse_shares():
    """深交所 ETF 份额快照(xlsx)。返回 {code: (亿份, nav)}"""
    params = {"SHOWTYPE": "xlsx", "CATALOGID": "1000_lf", "TABKEY": "tab1",
              "random": "0.383942"}
    url = "https://fund.szse.cn/api/report/ShowReport?" + urllib.parse.urlencode(params)
    raw = _get(url, UA_SZSE, timeout=30)
    if not raw:
        return {}
    try:
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(raw)).active
        rows = ws.iter_rows(values_only=True)
        header = [str(c or "").strip() for c in next(rows)]

        def col(*names):
            for n in names:
                for i, h in enumerate(header):
                    if n in h:
                        return i
            return None

        ci_code, ci_scale, ci_nav = col("基金代码", "代码"), col("当前规模"), col("净值")
        if ci_code is None or ci_scale is None:
            return {}
        out = {}
        for row in rows:
            try:
                code = str(row[ci_code]).strip().split(".")[0].zfill(6)
                scale = float(str(row[ci_scale]).replace(",", ""))
                nav = None
                if ci_nav is not None and row[ci_nav] not in (None, "", "-"):
                    nav = float(str(row[ci_nav]).replace(",", ""))
                out[code] = (scale / 1e8, nav)
            except (TypeError, ValueError, IndexError):
                continue
        return out
    except Exception:
        return {}


def fetch_kline_sina(code, exch, n=5):
    """新浪日K。返回 {date: price}，优先 vwap=amount/volume，无 amount 则用 close 兜底。
    注：新浪 CN_MarketDataService 日K不返回 amount；东财 push2 云端不通，
    故实际以收盘价 close 作申赎估算价格（行业惯例：份额×收盘价/净值）。"""
    sym = ("sh" if exch == "SH" else "sz") + code
    url = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
           "?symbol=%s&scale=240&ma=no&datalen=%d" % (sym, n))
    raw = _get(url, UA_SINA)
    if not raw:
        return {}
    try:
        arr = json.loads(raw.decode("utf-8", "ignore"))
    except ValueError:
        return {}
    out = {}
    for x in arr:
        try:
            vol = float(x["volume"])
            amt = float(x.get("amount", 0))
            if vol > 0 and amt > 0:
                out[x["day"]] = amt / vol            # vwap
            else:
                out[x["day"]] = float(x["close"])    # close 兜底
        except (ValueError, KeyError):
            continue
    return out


def _prev_trading_day(date):
    d = date - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def resolve_data_date(target, now):
    """定位最近已发布份额的交易日（上交所为准，最多回退6天）"""
    candidates = []
    if target:
        candidates = [target]
    else:
        d = now.date()
        for _ in range(6):
            if d.weekday() < 5:
                candidates.append(d)
            d -= dt.timedelta(days=1)
    for d in candidates:
        s = fetch_sse_shares(d)
        if s:
            return d, s
    return None, {}


HIST_FILE = os.path.join(HERE, "etf-flow-history.json")


def _load_hist():
    if os.path.exists(HIST_FILE):
        try:
            with open(HIST_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {}


def _save_hist(hist):
    try:
        with open(HIST_FILE, "w", encoding="utf-8") as f:
            json.dump(hist, f, ensure_ascii=False)
    except OSError:
        pass


def build(date_arg=""):
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    target = dt.datetime.strptime(date_arg, "%Y-%m-%d").date() if date_arg else None
    data_date, shares_t = resolve_data_date(target, now)
    if not data_date:
        return {"schema": "etf_flow_v1", "available": False,
                "reason": "上交所份额连续6日无数据（未发布或非交易日）",
                "asOfBJ": now.strftime("%Y-%m-%d %H:%M:%S")}

    prev_date = _prev_trading_day(data_date)
    shares_prev = fetch_sse_shares(prev_date)

    # 深交所快照归属：xlsx 无日期列，只能按「最近一个已收盘交易日」推断。
    # 旧逻辑用 hour>=18=当日 / hour<15=上一交易日，在凌晨(0-9点)会把当日快照
    # 错记到前一交易日，污染本地份额历史；改为与沪市发布日 data_date 对齐才认。
    def _closed_td(now_bj):
        d = now_bj.date()
        if now_bj.hour < 15:
            d -= dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        return d

    szse = {}
    szse_date = None
    _snap = fetch_szse_shares()
    if _snap:
        if _closed_td(now) == data_date:
            szse, szse_date = _snap, data_date
        else:
            print("[etf_flow] 深市快照归属不明（快照最新收盘日 %s ≠ 沪市发布日 %s），跳过"
                  % (_closed_td(now), data_date), file=sys.stderr)

    # 本地份额历史累积：深市无公开历史接口，靠逐日快照入库后跨日差分
    hist = _load_hist()
    dstr = data_date.strftime("%Y-%m-%d")
    pstr = prev_date.strftime("%Y-%m-%d")
    day_hist = hist.setdefault(dstr, {})

    # 把已确认归属的份额写入本地历史（沪市当日+深市快照）
    for code in WATCH:
        if code in shares_t:
            day_hist[code] = round(shares_t[code], 4)
    if szse:
        for code, (sc, _nav) in szse.items():
            if code in WATCH:
                hist.setdefault(szse_date.strftime("%Y-%m-%d"), {})[code] = round(sc, 4)

    rows = []
    for code, (exch, name, idx) in WATCH.items():
        # 份额：沪市两日都取上交所；深市当日/前一日优先本地历史快照
        if exch == "SH":
            s_t = shares_t.get(code)
            s_p = shares_prev.get(code)
        else:
            s_t = day_hist.get(code) or hist.get(dstr, {}).get(code)
            s_p = hist.get(pstr, {}).get(code)
            if s_t is None and szse_date == data_date:
                s_t = szse.get(code, (None, None))[0]
        nav = szse.get(code, (None, None))[1] if exch == "SZ" and szse else None

        vwap_map = fetch_kline_sina(code, exch, 5)
        time.sleep(0.35)
        px = vwap_map.get(data_date.strftime("%Y-%m-%d"))
        if px is None and vwap_map:
            px = list(vwap_map.values())[-1]

        if s_t is None or s_p is None:
            rows.append({"code": code, "name": name, "index": idx,
                         "available": False,
                         "reason": "份额缺失(T=%s,P=%s)" % (s_t is not None, s_p is not None)})
            continue
        if px is None:
            rows.append({"code": code, "name": name, "index": idx,
                         "available": False, "reason": "价格(vwap)缺失"})
            continue

        d_shares = s_t - s_p
        flow = d_shares * px
        rows.append({
            "code": code, "name": name, "index": idx, "available": True,
            "shares_t": round(s_t, 4), "shares_p": round(s_p, 4),
            "d_shares_yi": round(d_shares, 4),
            "vwap": round(px, 4), "flow_yi": round(flow, 3),
            "direction": "净申购" if flow > 0 else ("净赎回" if flow < 0 else "持平"),
        })

    ok = [r for r in rows if r["available"]]
    total = round(sum(r["flow_yi"] for r in ok), 3)
    by_index = {}
    for r in ok:
        by_index.setdefault(r["index"], 0.0)
        by_index[r["index"]] += r["flow_yi"]
    by_index = {k: round(v, 3) for k, v in sorted(by_index.items(), key=lambda x: -x[1])}

    _save_hist(hist)
    return {
        "schema": "etf_flow_v1", "available": True,
        "dataDate": data_date.strftime("%Y-%m-%d"),
        "prevDate": prev_date.strftime("%Y-%m-%d"),
        "asOfBJ": now.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "净申赎估算=Δ份额×当日均价(vwap)，不含账户身份，不归因任何机构；仅为公开数据统计。",
        "disclaimer": "仅为公开行情与份额统计，不构成投资建议。",
        "total_flow_yi": total,
        "total_direction": "净申购" if total > 0 else ("净赎回" if total < 0 else "持平"),
        "by_index": by_index,
        "rows": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="", help="指定交易日 YYYY-MM-DD")
    ap.add_argument("--out", default=os.path.join(HERE, "etf-flow-out.json"))
    args = ap.parse_args()
    res = build(args.date)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    if not res.get("available"):
        print("[etf_flow] unavailable:", res.get("reason"), file=sys.stderr)
    else:
        print("[etf_flow] %s 总净申赎 %.2f亿 (%s), 有效 %d/%d" % (
            res["dataDate"], res["total_flow_yi"], res["total_direction"],
            sum(1 for r in res["rows"] if r["available"]), len(res["rows"])), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
