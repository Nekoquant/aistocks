#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""市场情绪采集：涨停池 / 炸板池 / 全市场涨跌 -> data/mood.json

数据源全部为东方财富公开接口，已实测可回补历史（date 参数生效）。

口径说明（与「热点轮动雷达」不完全相同，务必看板上标注）
  zt_count    涨停家数            东财涨停池 tc
  zb_count    炸板家数            东财炸板池 tc（当前未封住的曾涨停股）
  zb_rate     炸板率 = zb / (zt + zb)
  max_lbc     最高连板数（空间高度）
  top_fund    龙头封单（元），涨停池 fund 最大者
  up/down/flat 沪深两市涨跌平家数  ulist.np 指数 f104/f105/f106 合计
  breadth     赚钱广度 = up / (up + down)
  median_pct  中位涨跌幅          全市场抽样 1200 只估算
  drop5/rise5 跌超/涨超 5% 家数    同上抽样估算

注意
  1) 涨停池每页上限 50 条，必须分页取满 tc
  2) ulist.np 与 clist 抽样只有当日数据，历史回补时这些字段为 null
  3) 东财对频率敏感：必须带 UA + 退避重试
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.parse

try:
    from net_proxy import proxy_args, curl_env
except ImportError:  # 单独拷贝脚本时也能跑
    def proxy_args(url=""):
        return []

    def curl_env():
        return None

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "mood.json")
KEEP_DAYS = 120

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
REF = "https://quote.eastmoney.com/"
UT = "7eea3edcaed734bea9cbfc24409ed989"
UT2 = "bd1d9ddb04089700cf9c27f6f7426281"
FS_ALL = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"


def log(msg):
    print("[mood] " + msg, flush=True)


def http_get(url, referer=REF, timeout=25, retry=4):
    """用 curl 发请求。

    不能用 urllib：push2.eastmoney.com 会按 TLS 指纹拦截 Python 的请求
    （实测 urllib 必报 RemoteDisconnected，curl 正常），所以统一走 curl。
    """
    last = None
    px = proxy_args(url)
    for i in range(retry):
        try:
            p = subprocess.run(
                ["curl", "-s", "--max-time", str(timeout)] + px
                + ["-A", UA, "-H", "Referer: " + referer, url],
                capture_output=True, timeout=timeout + 10,
                env=curl_env() if px else None)
            raw = p.stdout
            if raw:
                return raw.decode("utf-8", "ignore")
            last = "empty body (rc=%s)" % p.returncode
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        wait = 2 + i * 2
        log("重试 %d/%d（%s）%ds" % (i + 1, retry, str(last)[:60], wait))
        time.sleep(wait)
    raise RuntimeError("请求失败：%s" % last)


def get_json(url, **kw):
    return json.loads(http_get(url, **kw))


def enc(s):
    return urllib.parse.quote(s, safe="")


# ---------------- 涨停池 / 炸板池（支持历史） ----------------
def fetch_pool(kind, date, pagesize=50, max_pages=12):
    """kind: 'ZT' 涨停池 / 'ZB' 炸板池。返回 (tc, 明细列表)。"""
    api = "getTopicZTPool" if kind == "ZT" else "getTopicZBPool"
    sort = "lbc:desc" if kind == "ZT" else "fbt:asc"
    rows, total = [], 0
    for pn in range(max_pages):
        u = ("https://push2ex.eastmoney.com/" + api + "?ut=" + UT +
             "&dpt=wz.ztzt&Pageindex=" + str(pn) + "&pagesize=" + str(pagesize) +
             "&sort=" + enc(sort) + "&date=" + date)
        j = get_json(u)
        d = j.get("data") or {}
        if not d:
            break
        total = int(d.get("tc") or 0)
        pool = d.get("pool") or []
        if not pool:
            break
        rows.extend(pool)
        if len(rows) >= total:
            break
        time.sleep(0.6)
    return total, rows


def norm_zt(x):
    return {
        "code": x.get("c"),
        "name": x.get("n"),
        "price": round((x.get("p") or 0) / 1000.0, 2),
        "pct": round(x.get("zdp") or 0, 2),
        "lbc": int(x.get("lbc") or 1),
        "fund": round(float(x.get("fund") or 0), 0),
        "zbc": int(x.get("zbc") or 0),
        "hybk": x.get("hybk") or "",
        "days": (x.get("zttj") or {}).get("days"),
    }


# ---------------- 全市场涨跌（仅当日） ----------------
def _gainers_page(pn):
    """按涨幅降序取第 pn 页（每页 100 只），返回 f3 列表。"""
    u = ("https://push2.eastmoney.com/api/qt/clist/get?pn=" + str(pn) +
         "&pz=100&po=1&np=1&ut=" + UT2 +
         "&fltt=2&invt=2&fid=f3&fs=" + enc(FS_ALL) + "&fields=f3")
    j = get_json(u, retry=3)
    out = []
    for x in ((j.get("data") or {}).get("diff") or []):
        v = x.get("f3")
        if isinstance(v, (int, float)):
            out.append(float(v))
    time.sleep(0.8)
    return out


def fetch_breadth_sina():
    """兜底：新浪一次请求拿全市场 A 股涨跌幅，直接算涨跌家数/中位/超5%家数。

    口径与东财对齐：只统计沪深（剔除北交所 bj），因为东财原口径是
    上证+深证两个指数自带的涨跌家数。
    """
    u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeDataSimple?page=1&num=6000&sort=symbol&asc=1&node=hs_a")
    p = subprocess.run(["curl", "-s", "--max-time", "40", "-A", UA,
                        "-H", "Referer: https://finance.sina.com.cn/", u],
                       capture_output=True, timeout=60)
    arr = json.loads(p.stdout.decode("utf-8", "ignore"))
    pcts = []
    for x in arr or []:
        sym = str(x.get("symbol") or "")
        if sym.startswith("bj"):
            continue
        try:
            pcts.append(float(x.get("changepercent")))
        except (TypeError, ValueError):
            continue
    if len(pcts) < 1000:
        raise RuntimeError("新浪全市场样本过少：%d" % len(pcts))
    up = sum(1 for v in pcts if v > 0)
    down = sum(1 for v in pcts if v < 0)
    flat = sum(1 for v in pcts if v == 0)
    return {
        "up": up, "down": down, "flat": flat,
        "breadth": round(up / max(up + down, 1) * 100, 1),
        "median_pct": round(statistics.median(pcts), 2),
        "sample": len(pcts),
        "drop5_count": sum(1 for v in pcts if v <= -5),
        "rise5_count": sum(1 for v in pcts if v >= 5),
        "breadth_source": "sina",
    }


def fetch_breadth():
    """沪深指数自带的涨跌家数（1 次请求）+ 按涨幅分位定位中位数与跌超5%家数。

    分位法比均匀抽样更准：按涨幅降序翻页，中位数落在中间页，
    跌超 5% 的家数用二分查找边界页得到，合计只需约 6 次请求。
    任何一步失败都只丢对应字段，绝不让整个采集失败。
    东财整体不可用时走新浪兜底（fetch_breadth_sina）。
    """
    out = {}
    up = down = flat = 0
    try:
        u = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2&ut=" + UT2 +
             "&secids=1.000001,0.399106&fields=f12,f14,f3,f104,f105,f106")
        j = get_json(u, retry=6)
        for x in (j.get("data") or {}).get("diff") or []:
            up += int(x.get("f104") or 0)
            down += int(x.get("f105") or 0)
            flat += int(x.get("f106") or 0)
        out.update({"up": up, "down": down, "flat": flat,
                    "breadth": round(up / max(up + down, 1) * 100, 1),
                    "breadth_source": "em"})
    except Exception as e:  # noqa: BLE001
        log("东财涨跌家数获取失败：%s" % str(e)[:70])
        try:
            out = fetch_breadth_sina()
            log("改用新浪兜底：涨 %s 跌 %s 平 %s 中位 %s%%（沪深 %s 只）" %
                (out["up"], out["down"], out["flat"], out["median_pct"], out["sample"]))
        except Exception as e2:  # noqa: BLE001
            log("新浪兜底也失败：%s" % str(e2)[:70])
        return out

    total = up + down + flat
    if total < 100:
        return out
    pages = total // 100 + 1

    # 中位数：取中间页的中位数
    try:
        mid = _gainers_page(max(1, round(pages / 2)))
        if mid:
            out["median_pct"] = round(statistics.median(mid), 2)
            out["sample"] = len(mid)
    except Exception as e:  # noqa: BLE001
        log("中位数定位失败：%s" % str(e)[:60])

    # 跌超 5% 家数：二分找「该页最后一只仍 >= -5」的边界页
    try:
        lo, hi = 1, pages
        while lo < hi:
            m = (lo + hi) // 2
            pg = _gainers_page(m)
            if not pg:
                break
            if pg[-1] >= -5:
                lo = m + 1
            else:
                hi = m
        pg = _gainers_page(lo)
        if pg:
            in_page = sum(1 for v in pg if v <= -5)
            out["drop5_count"] = (pages - lo) * 100 + in_page
    except Exception as e:  # noqa: BLE001
        log("跌超5%%定位失败：%s" % str(e)[:60])

    # 涨超 5% 家数
    try:
        pg = _gainers_page(1)
        if pg:
            out["rise5_count"] = sum(1 for v in pg if v >= 5)
    except Exception as e:  # noqa: BLE001
        log("涨超5%%定位失败：%s" % str(e)[:60])
    return out


# ---------------- 量能（两市成交量） ----------------
VOL_SYMS = ("sh000001", "sz399106")   # 上证指数 + 深证综指，覆盖沪深两市
VOL_LOOKBACK = 45


def fetch_volume_series(n=VOL_LOOKBACK):
    """沪深两市成交量序列 {日期: 亿股}。

    口径说明：腾讯指数日K第 6 个字段是成交量（单位：手），这里换算成亿股。
    上证指数 + 深证综指能覆盖沪深两市全量，比只取深证成指（500只）更全。
    成交额接口（push2his）当前被限流，且东财 datacenter 无对应报表，
    因此用成交量作为量能口径 —— 不做「量×均价」的估算，避免造数。
    """
    out = {}
    for sym in VOL_SYMS:
        u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="
             + sym + ",day,,," + str(n) + ",qfq")
        try:
            j = json.loads(http_get(u, referer="https://gu.qq.com/"))
        except Exception as e:  # noqa: BLE001
            log("量能 %s 获取失败：%s" % (sym, str(e)[:60]))
            continue
        node = ((j.get("data") or {}).get(sym)) or {}
        arr = node.get("qfqday") or node.get("day") or []
        for r in arr:
            try:
                d = r[0]
                out[d] = out.get(d, 0.0) + float(r[5]) * 100 / 1e8
            except (ValueError, IndexError, TypeError):
                continue
    return out


def apply_volume(st):
    """给已有各日补量能字段，只增改 vol_* 三个键，绝不覆盖其它字段。

    vol_yi    当日两市成交量（亿股）
    vol_ma10  前 10 个交易日均值（不含当日）
    vol_ratio 相对前 10 日的放量/缩量百分比
    """
    ser = fetch_volume_series()
    if not ser:
        log("量能序列为空，跳过（不动已有数据）")
        return 0
    dates = sorted(ser.keys())
    hit = 0
    for k, rec in (st.get("days") or {}).items():
        ds = "%s-%s-%s" % (k[:4], k[4:6], k[6:8])
        if ds not in ser:
            continue
        idx = dates.index(ds)
        prev = [ser[d] for d in dates[max(0, idx - 10):idx]]
        ma10 = sum(prev) / len(prev) if prev else None
        rec["vol_yi"] = round(ser[ds], 1)
        rec["vol_ma10"] = round(ma10, 1) if ma10 else None
        rec["vol_ratio"] = (round((ser[ds] / ma10 - 1) * 100, 1)
                            if ma10 else None)
        rec["vol_source"] = "tencent_index_vol"
        hit += 1
    log("量能已补 %d 日（最新 %s：%.1f 亿股）"
        % (hit, dates[-1], ser[dates[-1]]))
    return hit


# ---------------- 落盘 ----------------
def load_state():
    if not os.path.exists(OUT):
        return {"schema": 3, "days": {}}
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict) or "days" not in st:
            return {"schema": 3, "days": {}}
        st["schema"] = 3
        return st
    except Exception as e:  # noqa: BLE001
        log("读取旧状态失败，重建：%s" % e)
        return {"schema": 3, "days": {}}


def save_state(st, today, rec):
    st.setdefault("days", {})[today] = rec
    keys = sorted(st["days"].keys())
    for k in keys[:-KEEP_DAYS]:
        st["days"].pop(k, None)
    # 只保留最近 3 日的完整梯队明细，其余裁掉以控制体积
    keep_full = set(sorted(st["days"].keys())[-3:])
    for k, v in st["days"].items():
        if k not in keep_full:
            v.pop("ladder_full", None)
    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)


def load_watch_codes():
    p = os.path.join(BASE, "watchlist.json")
    codes = set()
    if not os.path.exists(p):
        return codes
    try:
        with open(p, "r", encoding="utf-8") as f:
            w = json.load(f)
        for grp in ("focus", "watch"):
            for it in (w.get(grp) or []):
                c = it if isinstance(it, str) else (it.get("code") or "")
                c = "".join(ch for ch in str(c) if ch.isdigit())
                if c:
                    codes.add(c)
    except Exception as e:  # noqa: BLE001
        log("读取 watchlist 失败：%s" % e)
    return codes


def is_trading_day(d):
    """粗判：周末直接跳过（接口对非交易日返回 tc=0）。"""
    import datetime
    try:
        dt = datetime.datetime.strptime(d, "%Y%m%d")
        return dt.weekday() < 5
    except ValueError:
        return False


def collect(date, with_breadth):
    log("采集 %s%s" % (date, "（含全市场涨跌）" if with_breadth else "（历史回补）"))
    zt_total, zt_rows = fetch_pool("ZT", date)
    if zt_total == 0:
        log("%s 无涨停数据（非交易日或数据未生成），跳过" % date)
        return None
    time.sleep(0.6)
    zb_total, zb_rows = fetch_pool("ZB", date)
    log("涨停 %d 家 / 炸板 %d 家" % (zt_total, zb_total))

    watch = load_watch_codes()
    zt = [norm_zt(x) for x in zt_rows]
    for x in zt:
        x["in_watch"] = x["code"] in watch

    ladder = {}
    for x in zt:
        ladder.setdefault(x["lbc"], []).append(x)
    ladder = {str(k): sorted(v, key=lambda r: -r["fund"])
              for k, v in sorted(ladder.items(), key=lambda kv: -kv[0])}

    ind = {}
    for x in zt:
        if x["hybk"]:
            ind[x["hybk"]] = ind.get(x["hybk"], 0) + 1
    ind = dict(sorted(ind.items(), key=lambda kv: -kv[1])[:15])

    top = max(zt, key=lambda r: r["fund"], default=None)
    rec = {
        "date": date,
        "zt_count": zt_total,
        "zb_count": zb_total,
        "zb_rate": round(zb_total / max(zt_total + zb_total, 1) * 100, 1),
        "max_lbc": max((x["lbc"] for x in zt), default=0),
        "top_fund": top["fund"] if top else 0,
        "top_fund_name": top["name"] if top else "",
        "top_fund_code": top["code"] if top else "",
        "ladder_summary": {k: len(v) for k, v in ladder.items()},
        "ladder_top": {k: [{"name": r["name"], "code": r["code"],
                            "hybk": r["hybk"],
                            "fund": r["fund"], "in_watch": r["in_watch"]}
                           for r in v[:5]] for k, v in ladder.items()},
        "ladder_full": ladder,
        "industry": ind,
        "watch_hits": [{"name": x["name"], "code": x["code"], "lbc": x["lbc"],
                        "fund": x["fund"], "hybk": x["hybk"]}
                       for x in zt if x["in_watch"]],
        "broken_top": [{"name": x.get("n"), "code": x.get("c"),
                        "zbc": x.get("zbc"), "hybk": x.get("hybk")}
                       for x in sorted(zb_rows, key=lambda r: -(r.get("zbc") or 0))[:10]],
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if with_breadth:
        log("拉全市场涨跌统计…")
        br = fetch_breadth()
        rec.update(br)
        log("涨 %s 跌 %s 广度 %s%% 中位 %s%%（抽样 %s 只）" %
            (br.get("up"), br.get("down"), br.get("breadth"),
             br.get("median_pct"), br.get("sample")))
    return rec


def report(rec):
    print("\n===== %s 市场情绪 =====" % rec["date"])
    print("涨停 %d 家 | 炸板 %d 家 | 炸板率 %.1f%%" %
          (rec["zt_count"], rec["zb_count"], rec["zb_rate"]))
    print("最高连板 %d 板 | 龙头封单 %.2f 亿（%s）" %
          (rec["max_lbc"], rec["top_fund"] / 1e8, rec["top_fund_name"]))
    if "breadth" in rec:
        print("涨跌 %s/%s/%s | 赚钱广度 %.1f%%" %
              (rec.get("up"), rec.get("down"), rec.get("flat"),
               rec.get("breadth", 0)))
        if rec.get("median_pct") is not None:
            print("中位 %+.2f%% | 跌超5%% %s 家 | 涨超5%% %s 家" %
                  (rec["median_pct"], rec.get("drop5_count"),
                   rec.get("rise5_count")))
        else:
            print("中位涨跌 / 涨跌超5%% 家数：本次未取到（接口限流）")
    print("连板梯队：" + "  ".join("%s板×%d" % (k, v)
                                   for k, v in rec["ladder_summary"].items()))
    if rec["watch_hits"]:
        print("自选池涨停：" + "、".join("%s(%d板)" % (x["name"], x["lbc"])
                                        for x in rec["watch_hits"]))
    print("涨停行业 TOP5：" + "、".join("%s×%d" % (k, v)
                                        for k, v in list(rec["industry"].items())[:5]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="指定交易日 YYYYMMDD（历史回补）")
    ap.add_argument("--backfill", type=int, default=0,
                    help="回补最近 N 个交易日（不含今天）")
    ap.add_argument("--volume", action="store_true",
                    help="只补量能字段（vol_yi/vol_ma10/vol_ratio），不碰其它数据")
    args = ap.parse_args()

    st = load_state()

    if args.volume:
        hit = apply_volume(st)
        if hit:
            os.makedirs(DATA, exist_ok=True)
            tmp = OUT + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            os.replace(tmp, OUT)
            log("已写入 %s" % OUT)
        return

    done = []

    if args.backfill > 0:
        import datetime
        d = datetime.date.today()
        tried = 0
        while tried < args.backfill * 2 and len(done) < args.backfill:
            d -= datetime.timedelta(days=1)
            tried += 1
            ds = d.strftime("%Y%m%d")
            if not is_trading_day(ds) or ds in st["days"]:
                continue
            try:
                rec = collect(ds, with_breadth=False)
            except Exception as e:  # noqa: BLE001
                log("%s 失败：%s" % (ds, str(e)[:80]))
                continue
            if rec:
                save_state(st, ds, rec)
                done.append(ds)
                time.sleep(1.0)
        log("回补完成：%s" % "、".join(done))
        return

    date = args.date or time.strftime("%Y%m%d")
    rec = collect(date, with_breadth=True)
    if not rec:
        log("无数据，退出")
        return

    # 护栏：涨跌家数/广度只能取当日，东财限流时会拿不到。
    # 此时**保留同日已有的值**，绝不把好数据覆盖成 None（2026-12-09 踩过这个坑）。
    old = (st.get("days") or {}).get(date) or {}
    carried = []
    for k in ("up", "down", "flat", "breadth", "median_pct", "sample",
              "drop5_count", "rise5_count"):
        if rec.get(k) is None and old.get(k) is not None:
            rec[k] = old[k]
            carried.append(k)
    if carried:
        log("接口限流，沿用同日已采字段：%s" % "、".join(carried))

    save_state(st, date, rec)
    # 量能独立补采：走腾讯指数日K，和东财限流无关，失败也不影响主流程
    try:
        apply_volume(st)
        os.makedirs(DATA, exist_ok=True)
        tmp = OUT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OUT)
    except Exception as e:  # noqa: BLE001
        log("量能补采失败（不影响主流程）：%s" % str(e)[:60])
    log("已写入 %s（累计 %d 日）" % (OUT, len(st["days"])))
    report(rec)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
