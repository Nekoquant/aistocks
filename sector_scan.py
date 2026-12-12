#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""题材轮动扫描：东财概念板块 -> data/sector.json

数据源（均已实测可用）
  板块列表   push2.eastmoney.com  clist/get  fs=m:90+t:3      567 个概念板块
  板块日K    push2his.eastmoney.com stock/kline/get  secid=90.BKxxxx   可回补 2600+ 日
  板块成分股 push2.eastmoney.com  clist/get  fs=b:BKxxxx
  涨停池     push2ex.eastmoney.com getTopicZTPool（用于算板块内涨停家数）

板块日K 字段顺序：日期,开,收,高,低,成交量,成交额,振幅,涨跌幅,涨跌额,换手率

输出内容
  sectors      每个板块的动量/量能/位置/形态/综合分/排名
  calendar     近 N 日热度日历（行=板块，格=当日涨跌幅排名）
  rank_change  今日排名上升前 N / 下滑前 N
  momentum_ic  动量 IC 序列与因子状态（动量占优 / 反转占优 / 均衡）
  prediction   今日主线：综合分前 5 板块 + 每板块动量最强 3 只成分股

注意：push2 域名对频率敏感（urllib 会被 TLS 指纹拦截），统一走 curl + 退避重试。
"""
import argparse
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
import sys
import time
import urllib.parse

try:
    from net_proxy import proxy_args, curl_env
except ImportError:  # 单独拷贝脚本时也能跑
    def proxy_args():
        return []

    def curl_env():
        return None

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "sector.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
REF = "https://quote.eastmoney.com/"
UT2 = "bd1d9ddb04089700cf9c27f6f7426281"
UT = "7eea3edcaed734bea9cbfc24409ed989"

# 统计型/非题材板块，需要剔除
EXCLUDE_KEYS = ("昨日连板", "昨日涨停", "昨日打", "百元股", "低价股",
                "高价股", "破净", "ST板块", "退市", "融资融券", "转融券",
                "沪股通", "深股通", "标准普尔", "富时罗素", "MSCI",
                "机构重仓", "基金重仓", "社保重仓", "QFII", "北向资金",
                "预盈预增", "预亏预减", "次新股", "创业成份", "深证成份",
                "上证成份", "中证", "沪深300", "上证50", "科创板", "创业板",
                "北京板块", "广东板块", "上海板块", "浙江板块", "江苏板块",
                # 2026-12-09 实测补充：指数/组合/属性型，非题材
                "破增发价", "宁组合", "茅指数", "外资背景", "央企", "国企",
                "专精特新", "高送转", "举牌", "股权转让", "壳资源",
                "含可转债", "可转债", "AH股", "B股", "GDR", "分拆上市",
                "养老金", "保险重仓", "券商重仓", "信托重仓", "QFII重仓",
                "深股通重仓", "沪股通重仓", "标普道琼斯", "富时", "深证100",
                "上证180", "上证380", "中字头", "低价", "高价", "绩优股",
                "亏损股", "微盘股", "超级品牌", "大盘股", "中盘股", "小盘股")

KLINE_LMT = 45          # 拉多少根日K（够算 20 日位置 + 20 日 IC）
CAL_DAYS = 10           # 热度日历天数（只展示最近 10 个交易日）
TOP_N = 20              # 日历展示板块数（按今日排名取前 N）
MIN_LIST = 300          # 板块列表低于此数视为残缺
MIN_KLINE_RATE = 0.6    # 日K成功率低于此值视为残缺，不覆盖正式文件
PRED_N = 5              # 今日主线输出前 N 个板块（前端按名次 1..N 展示）
PRED_STOCKS = 3         # 每个主线板块展示的成分股数

# ---------- 合成模式（东财板块日K 不可用时的替代） ----------
# 东财 push2/push2his 断供时，用「新浪板块列表 + 新浪成分股 + 腾讯个股日K」
# 自建合成板块指数：等权日均收益累乘成指数点位。
# 口径差异：东财 BK 指数是成交额加权官方口径，这里是等权合成，涨跌幅会有偏差，
# 输出里 source="synth" + method 字段，前端必须标注「自建合成，非官方指数」。
# 全量成分股等权合成：实测 3 个板块 178 只 6.4s 全成功；157 板块去重约 3000 只、~2 分钟。
# 不用「涨幅前 N」——那是每天挑当天最强的股票回溯，会系统性高估（幸存者偏差）。
# 也不用「成交额前 N」——大票占比过高，与新浪板块快照偏离更大（实测 -1.29% vs -0.51%）。
SYNTH_TOPN = 100        # 每板块最多取 100 只（接口 num 上限，基本等于全量）
SYNTH_NUM = 100         # 每板块拉多少只成分股（用于统计涨跌家数 + 取前 N）
MIN_SYNTH_LIST = 100    # 新浪概念板块低于此数视为残缺（正常约 157 个）


def log(msg):
    print("[sector] " + msg, flush=True)


def enc(s):
    return urllib.parse.quote(s, safe="")


def http_get(url, timeout=25, retry=6):
    """东财接口对频率敏感，rc=56（连接重置）常见，必须多轮退避重试。

    本机 IP 被东财掐断时自动改走本地 Clash 内核（MonoCloud，见 net_proxy.py）；
    内核不在就退回直连，行为与原来完全一致。
    """
    last = None
    px = proxy_args(url)
    for i in range(retry):
        try:
            p = subprocess.run(
                ["curl", "-s", "--max-time", str(timeout)] + px
                + ["-A", UA, "-H", "Referer: " + REF, url],
                capture_output=True, timeout=timeout + 10,
                env=curl_env() if px else None)
            if p.stdout:
                return p.stdout.decode("utf-8", "ignore")
            last = "empty (rc=%s)" % p.returncode
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(2 + i * 2.5)
    raise RuntimeError("请求失败：%s | %s" % (str(last)[:60], url[:90]))


def get_json(url, **kw):
    return json.loads(http_get(url, **kw))


# ---------------- 数据拉取 ----------------
def _sector_page(pn, retry=4):
    u = ("https://push2.eastmoney.com/api/qt/clist/get?pn=" + str(pn) +
         "&pz=100&po=1&np=1&ut=" + UT2 +
         "&fltt=2&invt=2&fid=f3&fs=" + enc("m:90+t:3") +
         "&fields=f12,f14,f2,f3,f62,f104,f105,f136")
    j = get_json(u, retry=retry)
    return (j.get("data") or {}).get("diff") or []


def fetch_sector_list():
    """逐页串行拉取（东财 push2 对并发极敏感，实测并发必被重置）。"""
    out = []
    failed = []
    for pn in range(1, 7):
        got = []
        try:
            got = _sector_page(pn, retry=5)
        except Exception as e:  # noqa: BLE001
            log("板块列表第 %d 页失败：%s" % (pn, str(e)[:50]))
        if not got:
            failed.append(pn)
        for x in got:
            nm = (x.get("f14") or "").strip()
            if not nm or any(k in nm for k in EXCLUDE_KEYS):
                continue
            out.append({
                "code": x.get("f12"), "name": nm, "price": x.get("f2"),
                "pct": x.get("f3") or 0, "net_inflow": x.get("f62") or 0,
                "up": x.get("f104") or 0, "down": x.get("f105") or 0,
                "lead": x.get("f136") or "",
            })
        time.sleep(1.8)

    # 失败页补两轮，间隔拉长
    for rnd in (1, 2):
        if not failed:
            break
        log("补拉板块列表页（第 %d 轮）：%s" % (rnd, failed))
        still = []
        for pn in failed:
            try:
                got = _sector_page(pn, retry=6)
            except Exception as e:  # noqa: BLE001
                log("  第 %d 页仍失败：%s" % (pn, str(e)[:50]))
                still.append(pn)
                time.sleep(4)
                continue
            if not got:
                still.append(pn)
            for x in got:
                nm = (x.get("f14") or "").strip()
                if not nm or any(k in nm for k in EXCLUDE_KEYS):
                    continue
                out.append({
                    "code": x.get("f12"), "name": nm, "price": x.get("f2"),
                    "pct": x.get("f3") or 0, "net_inflow": x.get("f62") or 0,
                    "up": x.get("f104") or 0, "down": x.get("f105") or 0,
                    "lead": x.get("f136") or "",
                })
            time.sleep(3)
        failed = still

    seen, uniq = set(), []
    for x in out:
        if x["code"] not in seen:
            seen.add(x["code"])
            uniq.append(x)
    log("板块列表 %d 个（已剔除统计型板块）%s" % (
        len(uniq), ("，仍有 %d 页失败" % len(failed)) if failed else ""))
    return uniq


def fetch_kline(code, lmt=KLINE_LMT):
    """板块日K。返回 [{d, o, c, h, l, v, amt, amp, pct, turn}]"""
    u = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=90." + code +
         "&fields1=f1,f2,f3,f4,f5,f6"
         "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
         "&klt=101&fqt=1&end=20500101&lmt=" + str(lmt))
    j = get_json(u, retry=3)
    ks = ((j.get("data") or {}).get("klines")) or []
    out = []
    for line in ks:
        p = line.split(",")
        if len(p) < 11:
            continue
        try:
            out.append({
                "d": p[0], "o": float(p[1]), "c": float(p[2]),
                "h": float(p[3]), "l": float(p[4]),
                "v": float(p[5]), "amt": float(p[6]),
                "amp": float(p[7]), "pct": float(p[8]),
                "chg": float(p[9]), "turn": float(p[10]),
            })
        except ValueError:
            continue
    return out


def fetch_sector_list_sina():
    """新浪概念板块兜底（东财 push2 被限流时用）。

    只有当日快照：名称/家数/均价/涨跌额/涨跌幅/成交量/成交额/领涨股。
    **没有板块日K**，所以动量、20日位置、形态、热度日历、IC 全部做不了。
    返回的字段名与东财路径不同，由 main() 走降级分支单独处理。
    """
    p = subprocess.run(
        ["curl", "-s", "--max-time", "25", "-A", UA,
         "-H", "Referer: https://finance.sina.com.cn/",
         "https://vip.stock.finance.sina.com.cn/q/view/newFLJK.php?param=class"],
        capture_output=True, timeout=40)
    txt = p.stdout.decode("gbk", "ignore")
    if "=" not in txt:
        raise RuntimeError("新浪板块返回异常")
    js = txt.split("=", 1)[1].strip().rstrip(";")
    d = json.loads(js)
    out = []
    for k, v in d.items():
        parts = str(v).split(",")
        if len(parts) < 13:
            continue
        nm = parts[1].strip()
        if not nm or any(x in nm for x in EXCLUDE_KEYS):
            continue
        try:
            out.append({
                "code": k, "name": nm,
                "count": int(float(parts[2])),
                "price": float(parts[3]),
                "pct": round(float(parts[5]), 2),
                "amount": float(parts[7]),
                "lead_code": parts[8],
                "lead_pct": round(float(parts[9]), 2),
                "lead_name": parts[12].strip(),
            })
        except (ValueError, IndexError):
            continue
    log("新浪板块列表 %d 个" % len(out))
    return out


def fetch_constituents_sina(node, limit=3):
    """新浪板块成分股按涨幅降序取前 N（= 板块龙头股）。

    东财 push2 被限流时，sector_scan 会走新浪降级模式，此时 fetch_constituents
    拿不到成分股，「板块分区 + 3 只龙头股」就会整块空掉。
    新浪这个接口实测在降级期间可用，所以单独做一个兜底。
    返回 [{"code","name","pct"}]，失败返回 []（前端按「暂无龙头股」渲染，绝不编造）。
    """
    if not node:
        return []
    u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page=1&num=" + str(limit) +
         "&sort=changepercent&asc=0&node=" + str(node) + "&symbol=&_s_r_a=page")
    try:
        p = subprocess.run(
            ["curl", "-s", "--max-time", "20", "-A", UA,
             "-H", "Referer: https://finance.sina.com.cn/", u],
            capture_output=True, timeout=30)
        arr = json.loads(p.stdout.decode("utf-8", "ignore"))
    except Exception as e:  # noqa: BLE001
        log("新浪成分股 %s 失败：%s" % (node, str(e)[:50]))
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for x in arr[:limit]:
        try:
            out.append({
                "code": str(x.get("code") or ""),
                "name": str(x.get("name") or ""),
                "pct": round(float(x.get("changepercent") or 0), 2),
            })
        except (TypeError, ValueError):
            continue
    return [o for o in out if o["code"] and o["name"]]


def fetch_constituents_sina_full(node, num=SYNTH_NUM):
    """新浪板块成分股全量（num 上限内），按成交额降序。

    合成板块指数要用它：① 统计涨跌家数；② 按成交额取前 N 只作为合成样本。
    **不能按涨幅排序取前 N**——那样等于每天挑当天涨得最好的几只回溯历史，
    会系统性高估板块收益（幸存者偏差），所以这里的 sort 固定为 amount。
    """
    if not node:
        return []
    u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "Market_Center.getHQNodeData?page=1&num=" + str(num) +
         "&sort=amount&asc=0&node=" + str(node) + "&symbol=&_s_r_a=page")
    try:
        p = subprocess.run(
            ["curl", "-s", "--max-time", "20", "-A", UA,
             "-H", "Referer: https://finance.sina.com.cn/", u],
            capture_output=True, timeout=30)
        arr = json.loads(p.stdout.decode("utf-8", "ignore"))
    except Exception as e:  # noqa: BLE001
        log("新浪成分股全量 %s 失败：%s" % (node, str(e)[:50]))
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for x in arr:
        code = str(x.get("code") or "")
        name = str(x.get("name") or "")
        if len(code) != 6 or not name:
            continue
        try:
            out.append({
                "code": code, "name": name,
                "pct": round(float(x.get("changepercent") or 0), 2),
                "amount": float(x.get("amount") or 0),
            })
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda r: -r["amount"])
    return out


def build_synth_kl_map(sectors, topn=SYNTH_TOPN, lmt=KLINE_LMT):
    """合成板块日K：新浪成分股 + 腾讯个股日K → 等权指数。

    返回 {板块code: [{d,o,c,h,l,v,amt,amp,pct,chg,turn}]}，结构与东财 fetch_kline 一致，
    下游的动量/量能/位置/形态/日历/IC/预判全部原样复用。
    同时把 up/down/count 回填到 sectors（新浪当日涨跌家数，按成分股全量统计）。
    """
    cons = {}
    total = len(sectors)
    log("合成：拉 %d 个板块的成分股（新浪，3 线程）…" % total)

    def cjob(s):
        return s["code"], fetch_constituents_sina_full(s["code"], SYNTH_NUM)

    done = 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        for code, arr in ex.map(cjob, sectors):
            cons[code] = arr
            done += 1
            if done % 40 == 0:
                log("  成分股 %d/%d" % (done, total))
    got_cons = sum(1 for v in cons.values() if v)
    log("合成：成分股成功 %d / %d 个板块" % (got_cons, total))

    # 涨跌家数按成分股全量统计（新浪没有板块级涨跌家数）
    for s in sectors:
        arr = cons.get(s["code"]) or []
        if arr:
            s["count"] = len(arr)
            s["up"] = sum(1 for x in arr if x["pct"] > 0)
            s["down"] = sum(1 for x in arr if x["pct"] < 0)

    # 去重收集样本股票（同一只股票常在多个概念板块里）
    codes, seen = [], set()
    for s in sectors:
        for x in (cons.get(s["code"]) or [])[:topn]:
            if x["code"] not in seen:
                seen.add(x["code"])
                codes.append(x["code"])
    log("合成：样本股票 %d 只（去重后），拉腾讯日K（5 线程）…" % len(codes))

    kl_cache = {}

    def kjob(c):
        return c, fetch_stock_kline(c, lmt)

    with ThreadPoolExecutor(max_workers=5) as ex:
        for c, kl in ex.map(kjob, codes):
            if kl and len(kl) >= 22:
                kl_cache[c] = kl
    log("合成：个股日K 成功 %d / %d" % (len(kl_cache), len(codes)))

    # 全局交易日历：不能对每板块取严格日期交集 —— 只要有一只停牌/退市股的 K 线
    # 停在一年前（实测 2025-09-26），交集就变成空集，整个板块被丢掉。
    # 改为「覆盖 >=50% 股票且至少 3 只」的日期，按升序取最近 lmt 天。
    from collections import Counter
    cnt = Counter()
    for kl in kl_cache.values():
        for k in kl:
            cnt[k["d"]] += 1
    min_cov = max(3, int(len(kl_cache) * 0.5))
    cal = sorted(d for d, n in cnt.items() if n >= min_cov)[-lmt:]
    log("合成：全局交易日历 %d 天（%s ~ %s）" % (
        len(cal), cal[0] if cal else "-", cal[-1] if cal else "-"))

    out = {}
    for s in sectors:
        arr = [x for x in (cons.get(s["code"]) or [])[:topn]
               if x["code"] in kl_cache]
        if len(arr) < 3 or len(cal) < 22:
            continue
        idx = {x["code"]: {k["d"]: k for k in kl_cache[x["code"]]} for x in arr}
        series = []
        base = 1000.0
        prev_c = base
        for i, d in enumerate(cal):
            if i == 0:
                series.append({"d": d, "o": base, "c": base, "h": base, "l": base,
                               "v": 0.0, "amt": 0.0, "amp": 0.0,
                               "pct": 0.0, "chg": 0.0, "turn": 0.0})
                continue
            pd = cal[i - 1]
            rets, amps, vsum = [], [], 0.0
            for x in arr:
                k = idx[x["code"]].get(d)
                kp = idx[x["code"]].get(pd)
                if not k or not kp or not kp["c"]:
                    continue   # 当日停牌/无数据：该股跳过，不影响其它股票
                rets.append(k["c"] / kp["c"] - 1)
                amps.append((k["h"] - k["l"]) / kp["c"] * 100 if kp["c"] else 0.0)
                vsum += k["v"]
            if len(rets) < 3:
                # 样本太少不写这一天，保持序列连续（用前值占位，pct=0）
                series.append({"d": d, "o": round(prev_c, 2), "c": round(prev_c, 2),
                               "h": round(prev_c, 2), "l": round(prev_c, 2),
                               "v": 0.0, "amt": 0.0, "amp": 0.0,
                               "pct": 0.0, "chg": 0.0, "turn": 0.0})
                continue
            pct = sum(rets) / len(rets) * 100
            c = prev_c * (1 + pct / 100)
            series.append({
                "d": d, "o": round(prev_c, 2), "c": round(c, 2),
                "h": round(max(prev_c, c), 2), "l": round(min(prev_c, c), 2),
                "v": vsum, "amt": 0.0,
                "amp": round(sum(amps) / len(amps), 2) if amps else 0.0,
                "pct": round(pct, 2), "chg": round(c - prev_c, 2), "turn": 0.0,
            })
            prev_c = c
        if len(series) >= 22:
            # 当日这一根用新浪板块快照涨幅覆盖：新浪板块涨幅是「成交额/成交量」均价口径，
            # 等权合成无法精确复现，直接用快照更权威、能和板块榜单对账；
            # 历史序列仍是等权合成，只用于趋势/排名/动量（页面会标注口径）。
            if s.get("pct") is not None and len(series) >= 2:
                last = series[-1]
                prev_c = series[-2]["c"]
                last["pct"] = round(float(s["pct"]), 2)
                last["c"] = round(prev_c * (1 + last["pct"] / 100), 2)
                last["h"] = round(max(prev_c, last["c"]), 2)
                last["l"] = round(min(prev_c, last["c"]), 2)
                last["chg"] = round(last["c"] - prev_c, 2)
            out[s["code"]] = series
            s["synth_n"] = len(arr)
    log("合成：有效板块 %d / %d" % (len(out), total))
    return out


def fetch_constituents(code, limit=100):
    """板块成分股（按涨幅降序），用于今日预判选股。"""
    u = ("https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=" + str(limit) +
         "&po=1&np=1&ut=" + UT2 +
         "&fltt=2&invt=2&fid=f3&fs=" + enc("b:" + code) +
         "&fields=f2,f3,f6,f8,f12,f14,f20")
    try:
        j = get_json(u, retry=3)
    except Exception as e:  # noqa: BLE001
        log("成分股 %s 失败：%s" % (code, str(e)[:50]))
        return []
    return (j.get("data") or {}).get("diff") or []


def fetch_stock_kline(code6, lmt=30):
    """个股日K（腾讯 qfq），腾讯被 WAF 拦时回落新浪（不复权）。"""
    pre = "sh" if code6[0] in "69" else ("sz" if code6[0] in "03" else "bj")
    u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=" +
         pre + code6 + ",day,,," + str(lmt) + ",qfq")
    try:
        j = get_json(u, retry=1)
        node = ((j.get("data") or {}).get(pre + code6)) or {}
        arr = node.get("qfqday") or node.get("day") or []
        out = []
        for r in arr:
            try:
                out.append({"d": r[0], "o": float(r[1]), "c": float(r[2]),
                            "h": float(r[3]), "l": float(r[4]), "v": float(r[5])})
            except (ValueError, IndexError):
                continue
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    # 新浪兜底
    try:
        u2 = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService."
              "getKLineData?symbol=" + pre + code6 + "&scale=240&datalen=" + str(lmt))
        p = subprocess.run(
            ["curl", "-s", "--max-time", "20", "-A", UA,
             "-H", "Referer: https://finance.sina.com.cn/", u2],
            capture_output=True, timeout=30)
        arr = json.loads(p.stdout.decode("utf-8", "ignore"))
        out = []
        for r in arr or []:
            try:
                out.append({"d": r["day"], "o": float(r["open"]),
                            "c": float(r["close"]), "h": float(r["high"]),
                            "l": float(r["low"]), "v": float(r.get("volume") or 0)})
            except (KeyError, ValueError, TypeError):
                continue
        return out
    except Exception:  # noqa: BLE001
        return []


# ---------------- 指标计算 ----------------
def ma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def pct_change(closes, n):
    """近 n 日涨幅 %"""
    if len(closes) < n + 1:
        return None
    base = closes[-n - 1]
    if not base:
        return None
    return round((closes[-1] / base - 1) * 100, 2)


def pos_in_range(closes, n=20):
    """20 日位置：现价在近 n 日高低区间中的百分位"""
    if len(closes) < n:
        return None
    seg = closes[-n:]
    hi, lo = max(seg), min(seg)
    if hi == lo:
        return 50.0
    return round((closes[-1] - lo) / (hi - lo) * 100, 1)


def vol_ratio(kl, short=5, long=20):
    """量比：近 short 日均量 / 近 long 日均量"""
    vs = [k["v"] for k in kl]
    if len(vs) < long:
        return None
    a = sum(vs[-short:]) / short
    b = sum(vs[-long:]) / long
    if not b:
        return None
    return round(a / b, 2)


def classify(closes, pct5, pct10):
    """形态分类：加速上行 / 上升趋势 / 横盘震荡 / 下降趋势"""
    m5, m10, m20 = ma(closes, 5), ma(closes, 10), ma(closes, 20)
    if m5 is None or m10 is None or m20 is None:
        return "数据不足"
    bull = m5 > m10 > m20
    bear = m5 < m10 < m20
    if bull:
        if pct5 is not None and pct10 is not None and pct5 > pct10 * 0.6 and pct5 > 3:
            return "加速上行"
        return "上升趋势"
    if bear:
        return "下降趋势"
    return "横盘震荡"


def spearman(a, b):
    """Spearman 秩相关"""
    n = len(a)
    if n < 5 or len(b) != n:
        return None

    def rank(v):
        idx = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[idx[j + 1]] == v[idx[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                r[idx[k]] = avg
            i = j + 1
        return r

    ra, rb = rank(a), rank(b)
    ma_, mb_ = sum(ra) / n, sum(rb) / n
    num = sum((ra[i] - ma_) * (rb[i] - mb_) for i in range(n))
    da = sum((x - ma_) ** 2 for x in ra)
    db = sum((x - mb_) ** 2 for x in rb)
    if da <= 0 or db <= 0:
        return None
    return num / ((da ** 0.5) * (db ** 0.5))


def norm01(vals):
    """min-max 归一化到 0-1，None 记 0"""
    xs = [v for v in vals if v is not None]
    if not xs:
        return [0.0] * len(vals)
    lo, hi = min(xs), max(xs)
    if hi == lo:
        return [0.5] * len(vals)
    return [((v - lo) / (hi - lo)) if v is not None else 0.0 for v in vals]


def run_sina(args):
    """降级模式：只用新浪当日快照，产出「当日热度榜 + 领涨股」。

    没有板块日K，所以 5/10 日动量、20 日位置、形态、热度日历、动量 IC、
    今日预判全部为空；输出里 degraded=True，前端据此降级渲染。
    排名跃升靠自建快照 data/sector_state.json（留 90 天），需积累天数。
    """
    src = fetch_sector_list_sina()
    if args.limit:
        src = src[:args.limit]
    if not src:
        log("新浪源也无数据，退出")
        return 1

    order = sorted(src, key=lambda r: -r["pct"])
    for i, r in enumerate(order):
        r["rank"] = i + 1
        # 降级模式缺的字段补空，前端统一按 null 渲染
        for k in ("pct5", "pct10", "pct20", "vol_ratio", "pos20",
                  "amp20", "net_inflow", "up", "down", "turn", "score"):
            r.setdefault(k, None)
        r.setdefault("pattern", "")

    # 昨日排名（自建快照）
    state_path = os.path.join(DATA, "sector_state.json")
    state = {}
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:  # noqa: BLE001
            state = {}
    days = state.get("days") or {}
    today = time.strftime("%Y-%m-%d")
    prev_keys = sorted([k for k in days if k < today])
    prev = days.get(prev_keys[-1]) if prev_keys else {}
    for r in order:
        old = prev.get(r["code"])
        if old:
            r["rank_prev"] = old
            r["rank_delta"] = old - r["rank"]

    days[today] = {r["code"]: r["rank"] for r in order}
    keep = sorted(days.keys())[-90:]
    state = {"schema": 1, "days": {k: days[k] for k in keep}}
    os.makedirs(DATA, exist_ok=True)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, state_path)

    # 板块龙头股：降级模式也要有，否则「板块分区」卡片是空的。
    # 只给涨幅前 20 的板块取，减少请求量；取不到就留空，前端显示「暂无龙头股」。
    if not args.no_pred:
        for r in order[:20]:
            r["top3"] = fetch_constituents_sina(r["code"], 3)
            time.sleep(0.35)
        log("降级模式龙头股：%d 个板块" % sum(1 for r in order[:20] if r.get("top3")))

    up = sorted([r for r in order if r.get("rank_delta")],
                key=lambda r: -r["rank_delta"])[:5]
    down = sorted([r for r in order if r.get("rank_delta")],
                  key=lambda r: r["rank_delta"])[:3]

    out = {
        "schema": 2,
        "source": "sina",
        "degraded": True,
        "date": today,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(order),
        "list_count": len(src),
        "kline_rate": 0,
        "sectors": order[:60],
        "calendar": {"dates": [], "rows": []},
        "rank_change": {
            "up": [{"name": r["name"], "code": r["code"], "pct": r["pct"],
                    "delta": r["rank_delta"], "rank": r["rank"],
                    "pattern": ""} for r in up],
            "down": [{"name": r["name"], "code": r["code"], "pct": r["pct"],
                      "delta": r["rank_delta"], "rank": r["rank"],
                      "pattern": ""} for r in down],
        },
        "momentum_ic": {"series": [], "mean20": None, "state": "降级模式无此项"},
        "prediction": [],
        "pattern_stat": {},
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("已写入 %s（降级模式）" % OUT)

    print("\n===== %s 题材轮动（降级：新浪当日快照）=====" % today)
    print("板块 %d 个；动量/日历/IC/预判不可用（无板块日K）" % len(order))
    print("涨幅 TOP10：" + "  ".join(
        "%s %+.2f%%" % (r["name"], r["pct"]) for r in order[:10]))
    if up:
        print("热度上升：" + "、".join("%s(↑%d)" % (r["name"], r["rank_delta"]) for r in up))
    if down:
        print("热度下滑：" + "、".join(
            "%s(↓%d)" % (r["name"], -r["rank_delta"]) for r in down))
    return 0


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个板块（调试用）")
    ap.add_argument("--no-pred", action="store_true", help="跳过今日预判（省请求）")
    ap.add_argument("--source", choices=["auto", "em", "sina", "synth"], default="auto",
                    help="auto=东财优先、残缺自动降级新浪；em=只用东财；"
                         "sina=强制降级（只有当日快照）；synth=新浪成分股+腾讯日K 自建合成板块指数")
    args = ap.parse_args()

    if args.source == "sina":
        return run_sina(args)

    synth_mode = (args.source == "synth")
    if synth_mode:
        sectors = fetch_sector_list_sina()
    else:
        sectors = fetch_sector_list()
    if args.limit:
        sectors = sectors[:args.limit]
    if not sectors:
        log("板块列表为空（source=%s）" % args.source)
        if args.source in ("em", "synth"):
            return 1
        log("降级到新浪源")
        return run_sina(args)

    kl_map = {}
    if synth_mode:
        # 新浪没有主力净流入，留 0 并在输出里标 fund_flow=False，前端显示 "-"
        for s in sectors:
            s.setdefault("net_inflow", 0.0)
        log("合成模式：跳过东财板块日K，改用「新浪成分股 + 腾讯个股日K」合成")
        kl_map = build_synth_kl_map(sectors)
    else:
        # 拉日K（并发降到 3，push2his 同样对频率敏感）
        log("拉板块日K（%d 个，3 线程）…" % len(sectors))

        def job(sec):
            try:
                return sec["code"], fetch_kline(sec["code"])
            except Exception:  # noqa: BLE001
                return sec["code"], None

        with ThreadPoolExecutor(max_workers=3) as ex:
            for code, kl in ex.map(job, sectors):
                if kl:
                    kl_map[code] = kl
                time.sleep(0.25)
        log("日K 首轮：成功 %d / %d" % (len(kl_map), len(sectors)))
        for rnd in (1, 2):
            retry = [s for s in sectors if s["code"] not in kl_map]
            if not retry:
                break
            log("补拉板块日K（第 %d 轮，%d 个）…" % (rnd, len(retry)))
            with ThreadPoolExecutor(max_workers=2) as ex:
                for code, kl in ex.map(job, retry):
                    if kl:
                        kl_map[code] = kl
                    time.sleep(0.5)
            log("日K 累计：成功 %d / %d" % (len(kl_map), len(sectors)))

    kline_rate = len(kl_map) / float(len(sectors))
    min_list = MIN_SYNTH_LIST if synth_mode else MIN_LIST
    if len(sectors) < min_list or kline_rate < MIN_KLINE_RATE:
        log("数据残缺：板块 %d 个（门槛 %d）、日K 成功率 %.0f%%（门槛 %.0f%%）"
            % (len(sectors), min_list, kline_rate * 100, MIN_KLINE_RATE * 100))
        log("不覆盖正式 sector.json，避免残缺样本污染看板")
        if args.source == "synth":
            return 2
        if args.source == "em":
            return 2
        # auto：东财残缺时回退「合成」而不是「新浪快照」——合成有完整日历/动量/形态，
        # 新浪快照只有当日榜，等于白丢一整块。重新起一个子进程跑 synth 分支。
        log("降级到合成模式（--source synth，约 3~4 分钟）")
        return subprocess.call(
            [sys.executable, os.path.abspath(__file__), "--source", "synth"])

    # 计算指标
    rows = []
    for s in sectors:
        kl = kl_map.get(s["code"])
        if not kl or len(kl) < 22:
            continue
        closes = [k["c"] for k in kl]
        p5, p10, p20 = (pct_change(closes, n) for n in (5, 10, 20))
        vr = vol_ratio(kl)
        pos = pos_in_range(closes, 20)
        amp20 = round(sum(k["amp"] for k in kl[-20:]) / 20, 2)
        rows.append({
            "code": s["code"], "name": s["name"],
            "price": round(closes[-1], 2),
            "pct": round(kl[-1]["pct"], 2),
            "pct5": p5, "pct10": p10, "pct20": p20,
            "vol_ratio": vr, "pos20": pos, "amp20": amp20,
            "net_inflow": round((s.get("net_inflow") or 0) / 1e8, 2),   # 亿元（新浪源无此项，恒为 0）
            "up": s.get("up"), "down": s.get("down"),
            "pattern": classify(closes, p5, p10),
            "turn": round(kl[-1]["turn"], 2),
            "date": kl[-1]["d"],
            "sample_n": s.get("synth_n"),
        })
    if not rows:
        log("无有效板块，退出")
        return 1
    log("有效板块 %d 个，最新交易日 %s" % (len(rows), rows[0]["date"]))

    # 综合分：5日动量33% + 10日动量28% + 量能扩张19% + 振幅14% + 资金流入6%
    n5 = norm01([r["pct5"] for r in rows])
    n10 = norm01([r["pct10"] for r in rows])
    nv = norm01([r["vol_ratio"] for r in rows])
    na = norm01([r["amp20"] for r in rows])
    nf = norm01([r["net_inflow"] for r in rows])
    for i, r in enumerate(rows):
        r["score"] = round(
            (n5[i] * 33 + n10[i] * 28 + nv[i] * 19 + na[i] * 14 + nf[i] * 6) / 10, 2)

    # 今日排名（按涨幅）
    order = sorted(rows, key=lambda r: -r["pct"])
    for i, r in enumerate(order):
        r["rank"] = i + 1
    # 昨日排名
    prev_rank = {}
    for s in sectors:
        kl = kl_map.get(s["code"])
        if kl and len(kl) >= 2:
            prev_rank[s["code"]] = kl[-2]["pct"]
    prev_order = sorted(prev_rank.items(), key=lambda kv: -kv[1])
    prev_idx = {c: i + 1 for i, (c, _) in enumerate(prev_order)}
    for r in rows:
        r["rank_prev"] = prev_idx.get(r["code"])
        if r["rank_prev"]:
            r["rank_delta"] = r["rank_prev"] - r["rank"]

    # 热度日历：近 CAL_DAYS 日每日涨跌幅排名
    dates = None
    for s in sectors:
        kl = kl_map.get(s["code"])
        if kl and len(kl) >= CAL_DAYS + 1:
            dates = [k["d"] for k in kl[-(CAL_DAYS + 1):]]
            break
    calendar = {"dates": [], "rows": []}
    if dates:
        cal_dates = dates[1:]           # 去掉基准日
        per_day = {}                    # date -> {code: pct}
        for s in sectors:
            kl = kl_map.get(s["code"])
            if not kl or len(kl) < CAL_DAYS + 1:
                continue
            seg = kl[-(CAL_DAYS + 1):]
            for k in seg[1:]:
                per_day.setdefault(k["d"], {})[s["code"]] = k["pct"]
        rank_by_day = {}
        for d, mp in per_day.items():
            od = sorted(mp.items(), key=lambda kv: -kv[1])
            rank_by_day[d] = {c: i + 1 for i, (c, _) in enumerate(od)}
        calendar["dates"] = [d[5:] for d in cal_dates]
        # 行序：今日（最后一列）排名升序，今日无数据的板块不入选
        today = cal_dates[-1]
        cand = []
        for s in sectors:
            rk = [rank_by_day.get(d, {}).get(s["code"]) for d in cal_dates]
            tr = rank_by_day.get(today, {}).get(s["code"])
            if not tr:
                continue
            vals = [x for x in rk if x]
            avg = (sum(vals) / len(vals)) if vals else tr
            cand.append((tr, avg, s, rk))
        cand.sort(key=lambda t: t[0])
        name_by_code = {s["code"]: s["name"] for s in sectors}
        for tr, avg, s, rk in cand[:TOP_N]:
            calendar["rows"].append({
                "code": s["code"], "name": s["name"],
                "avg_rank": round(avg, 1),
                "today_rank": tr,
                "ranks": rk,
                "top10_days": sum(1 for x in rk if x and x <= 10),
            })
        log("热度日历：%d 日 × %d 板块" % (len(cal_dates), len(calendar["rows"])))

    # 排名变化
    up = sorted([r for r in rows if r.get("rank_delta")],
                key=lambda r: -r["rank_delta"])[:5]
    down = sorted([r for r in rows if r.get("rank_delta")],
                  key=lambda r: r["rank_delta"])[:3]
    rank_change = {
        "up": [{"name": r["name"], "code": r["code"], "pct": r["pct"],
                "delta": r["rank_delta"], "rank": r["rank"],
                "pattern": r["pattern"]} for r in up],
        "down": [{"name": r["name"], "code": r["code"], "pct": r["pct"],
                  "delta": r["rank_delta"], "rank": r["rank"],
                  "pattern": r["pattern"]} for r in down],
    }

    # 动量 IC：板块 5 日收益排名 vs 次日收益排名
    # 按「日期」对齐而不是按「下标」对齐 —— 否则会被 K 线最短的那个板块截断（实测只有 6 个点）
    ic_series = []
    close_by = {c: {k["d"]: k["c"] for k in kl} for c, kl in kl_map.items()}
    all_dates = sorted(set().union(*[set(m.keys()) for m in close_by.values()])) \
        if close_by else []
    if len(all_dates) >= 8:
        tail = all_dates[-23:]
        for i in range(5, len(tail) - 1):
            d0, d1, d2 = tail[i - 5], tail[i], tail[i + 1]
            r5, r1 = [], []
            for m in close_by.values():
                if d0 in m and d1 in m and d2 in m and m[d0] and m[d1]:
                    r5.append(m[d1] / m[d0] - 1)
                    r1.append(m[d2] / m[d1] - 1)
            ic = spearman(r5, r1)
            if ic is not None:
                ic_series.append({"date": d2, "ic": round(ic, 4)})
    mean20 = None
    if ic_series:
        tail = ic_series[-20:]
        mean20 = round(sum(x["ic"] for x in tail) / len(tail), 4)
    state = "数据不足"
    if mean20 is not None:
        if mean20 > 0.03:
            state = "动量占优"
        elif mean20 < -0.03:
            state = "反转占优"
        else:
            state = "多空均衡"

    # 板块龙头股（涨幅前 3）：完整模式下从东财成分股取，东财被限流时回落新浪。
    # 前端「板块分区」卡片要显示 3 只龙头股，缺了就整块空掉。
    if not args.no_pred:
        def top3_job(r):
            if synth_mode:
                # 合成模式没有东财成分股接口，直接用新浪（按涨幅降序，即当日龙头）
                return r["code"], fetch_constituents_sina(r["code"], 3)
            try:
                cons = fetch_constituents(r["code"], 6)
                got = [{"code": str(x.get("f12") or ""), "name": str(x.get("f14") or ""),
                        "pct": round(x.get("f3") or 0, 2)} for x in cons]
                got = [g for g in got if g["code"] and g["name"]]
                if got:
                    return r["code"], got[:3]
            except Exception:  # noqa: BLE001
                pass
            return r["code"], fetch_constituents_sina(r["code"], 3)

        t3 = {}
        with ThreadPoolExecutor(max_workers=3) as ex:
            for code, arr in ex.map(top3_job, order[:20]):
                t3[code] = arr
        for r in order[:20]:
            r["top3"] = t3.get(r["code"]) or []
        log("龙头股：%d 个板块" % sum(1 for r in order[:20] if r.get("top3")))

    # 今日预判：综合分 TopN 主线 -> 成分股动量最强 3 只
    prediction = []
    if not args.no_pred:
        topn = sorted(rows, key=lambda r: -r["score"])[:PRED_N]
        log("今日预判主线：" + "、".join("%s(%.2f)" % (r["name"], r["score"])
                                          for r in topn))
        for r in topn:
            if synth_mode:
                # 新浪全量成分股 → 映射成东财字段名，下游选股逻辑完全复用
                raw = fetch_constituents_sina_full(r["code"], SYNTH_NUM)
                cons = [{"f12": x["code"], "f14": x["name"], "f3": x["pct"],
                         "f6": x["amount"], "f8": 0} for x in raw]
            else:
                cons = fetch_constituents(r["code"], 60)
            time.sleep(0.6)
            cand = []
            picks = [x for x in cons
                     if "ST" not in (x.get("f14") or "").upper()
                     and len(x.get("f12") or "") == 6][:40]

            def sjob(x):
                try:
                    return x, fetch_stock_kline(x.get("f12"), 30)
                except Exception:  # noqa: BLE001
                    return x, []

            kls = []
            with ThreadPoolExecutor(max_workers=5) as ex:
                for x, kl in ex.map(sjob, picks):
                    if len(kl) >= 22:
                        kls.append((x, kl))
            for x, kl in kls:
                nm = x.get("f14") or ""
                c6 = x.get("f12") or ""
                closes = [k["c"] for k in kl]
                m5, m10, m20 = ma(closes, 5), ma(closes, 10), ma(closes, 20)
                cand.append({
                    "code": c6, "name": nm,
                    "pct": round(x.get("f3") or 0, 2),
                    "pct5": pct_change(closes, 5),
                    "pct10": pct_change(closes, 10),
                    "vol_ratio": vol_ratio(kl),
                    "pos20": pos_in_range(closes, 20),
                    "ma_bull": bool(m5 and m10 and m20 and m5 > m10 > m20),
                    "turn": round(x.get("f8") or 0, 2),
                    "amount": round((x.get("f6") or 0) / 1e8, 2),
                })
                time.sleep(0.15)
            # 排序：多头排列优先，再按 10 日涨幅
            cand.sort(key=lambda c: (not c["ma_bull"],
                                     -(c["pct10"] or -999)))
            prediction.append({
                "theme": r["name"], "code": r["code"],
                "pct": r["pct"], "pct5": r["pct5"],
                "score": r["score"], "pattern": r["pattern"],
                "up": r["up"], "down": r["down"],
                "net_inflow": r["net_inflow"],
                "stocks": cand[:PRED_STOCKS],
                "candidate_count": len(cand),
            })

    out = {
        "schema": 2,
        "source": "synth" if synth_mode else "em",
        "degraded": False,
        "method": "synth_equal_weight" if synth_mode else "em_official",
        "fund_flow": (not synth_mode),
        "synth": ({"topn": SYNTH_TOPN, "weight": "等权",
                   "sample": "每板块成交额前 %d 只成分股" % SYNTH_TOPN}
                  if synth_mode else None),
        "date": rows[0]["date"],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rows),
        "list_count": len(sectors),
        "kline_rate": round(kline_rate, 3),
        "sectors": sorted(rows, key=lambda r: r["rank"]),
        "calendar": calendar,
        "rank_change": rank_change,
        "momentum_ic": {"series": ic_series, "mean20": mean20, "state": state},
        "prediction": prediction,
        "pattern_stat": {},
    }
    for r in rows:
        p = out["pattern_stat"].get(r["pattern"], 0)
        out["pattern_stat"][r["pattern"]] = p + 1

    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("已写入 %s" % OUT)

    # 简报
    print("\n===== %s 题材轮动 =====" % out["date"])
    print("板块 %d 个 | 形态：" % len(rows) + "  ".join(
        "%s×%d" % (k, v) for k, v in out["pattern_stat"].items()))
    print("涨幅 TOP5：" + "  ".join(
        "%s %+.2f%%" % (r["name"], r["pct"]) for r in order[:5]))
    if mean20 is not None:
        print("动量IC(近20日) = %+.4f → %s" % (mean20, state))
    print("热度上升：" + "、".join(
        "%s(↑%d)" % (r["name"], r["delta"]) for r in rank_change["up"]))
    print("热度下滑：" + "、".join(
        "%s(↓%d)" % (r["name"], -r["delta"]) for r in rank_change["down"]))
    for p in prediction:
        print("预判主线 %s（综合 %.2f，%s）→ %s" % (
            p["theme"], p["score"], p["pattern"],
            "、".join("%s %+.1f%%" % (s["name"], s["pct"]) for s in p["stocks"])
            or "无"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
