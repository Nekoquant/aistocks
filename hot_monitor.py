#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""热门股异动监控 -> data/hot.json

规则（移植自「热点轮动雷达」的异动监控口径，阈值可调）
  严重异动  10 日涨幅 >= +100%  或  30 日涨幅 >= +200%
  临近异动  距严重异动阈值不足 10 个百分点
  关注      连板 >= 3  或  10 日涨幅 >= +50%
  正常      其余

口径说明：这是「量化代理」口径，用于提前发现可能被交易所重点监控的个股，
不是交易所官方异动名单。

数据源
  个股日K   腾讯 web.ifzq.gtimg.cn（qfq 前复权）
  连板数     东财涨停池 lbc
  股票范围   自选池（watchlist.json）+ 当日涨停池
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "hot.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
REF = "https://quote.eastmoney.com/"
UT = "7eea3edcaed734bea9cbfc24409ed989"

ZT_10D = 100.0      # 10 日涨幅阈值 %
ZT_30D = 200.0      # 30 日涨幅阈值 %
NEAR = 10.0         # 临近异动的剩余空间（百分点）
WATCH_10D = 50.0    # 关注档 10 日涨幅阈值 %

_TENCENT_OK = True
_TENCENT_FAIL = 0


def log(msg):
    print("[hot] " + msg, flush=True)


def http_get(url, timeout=25, retry=4):
    last = None
    for i in range(retry):
        try:
            p = subprocess.run(
                ["curl", "-s", "--max-time", str(timeout),
                 "-A", UA, "-H", "Referer: " + REF, url],
                capture_output=True, timeout=timeout + 10)
            if p.stdout:
                return p.stdout.decode("utf-8", "ignore")
            last = "empty (rc=%s)" % p.returncode
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(1.5 + i * 2)
    raise RuntimeError("请求失败：%s" % str(last)[:60])


def fetch_kline_sina(code6, lmt=60):
    """新浪日K兜底（腾讯 web.ifzq 被 WAF 拦时用）。

    注意：新浪这个接口是**不复权**，腾讯 qfq 是前复权。除权除息日两者
    会有差异，兜底结果里会打上 kline_src=sina 供下游标注。
    """
    pre = "sh" if code6[0] in "69" else ("sz" if code6[0] in "03" else "bj")
    u = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService."
         "getKLineData?symbol=" + pre + code6 + "&scale=240&datalen=" + str(lmt))
    try:
        p = subprocess.run(
            ["curl", "-s", "--max-time", "20", "-A", UA,
             "-H", "Referer: https://finance.sina.com.cn/", u],
            capture_output=True, timeout=30)
        arr = json.loads(p.stdout.decode("utf-8", "ignore"))
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for r in arr:
        try:
            out.append({"d": r["day"], "c": float(r["close"]),
                        "v": float(r.get("volume") or 0)})
        except (KeyError, ValueError, TypeError):
            continue
    return out


def fetch_kline(code6, lmt=35):
    """腾讯日K，字段：日期,开,收,高,低,量；失败回落新浪。

    腾讯被 WAF 拦时如果每只都重试 3 轮，376 只会拖到十几分钟。
    所以连续失败 5 次后全局切到新浪，不再碰腾讯。
    """
    global _TENCENT_OK, _TENCENT_FAIL
    if _TENCENT_OK:
        pre = "sh" if code6[0] in "69" else ("sz" if code6[0] in "03" else "bj")
        u = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=" +
             pre + code6 + ",day,,," + str(lmt) + ",qfq")
        try:
            j = json.loads(http_get(u, retry=1))
            node = ((j.get("data") or {}).get(pre + code6)) or {}
            arr = node.get("qfqday") or node.get("day") or []
            out = []
            for r in arr:
                try:
                    out.append({"d": r[0], "c": float(r[2]), "v": float(r[5])})
                except (ValueError, IndexError):
                    continue
            if out:
                _TENCENT_FAIL = 0
                return out
            _TENCENT_FAIL += 1
        except Exception:  # noqa: BLE001
            _TENCENT_FAIL += 1
        if _TENCENT_FAIL >= 5:
            _TENCENT_OK = False
            log("腾讯日K连续失败 %d 次，本轮全局改用新浪（不复权）" % _TENCENT_FAIL)
    return fetch_kline_sina(code6, max(lmt, 60))


def pct_n(closes, n):
    if len(closes) < n + 1:
        return None
    base = closes[-n - 1]
    if not base:
        return None
    return round((closes[-1] / base - 1) * 100, 1)


def load_watchlist():
    """watchlist v2：symbols=[{sym,alias,rules}]，groups={code:'focus'|'watch'}。"""
    p = os.path.join(BASE, "watchlist.json")
    res = {}
    if not os.path.exists(p):
        return res
    try:
        with open(p, "r", encoding="utf-8") as f:
            w = json.load(f)
        groups = w.get("groups") or {}
        for it in (w.get("symbols") or []):
            if isinstance(it, str):
                c, alias = it, ""
            else:
                c, alias = (it.get("sym") or ""), (it.get("alias") or "")
            c = "".join(ch for ch in str(c) if ch.isdigit())
            if len(c) != 6:
                continue
            grp = groups.get(c) or "watch"
            res[c] = {"tag": "重点" if grp == "focus" else "自选",
                      "alias": alias, "group": grp}
    except Exception as e:  # noqa: BLE001
        log("读取 watchlist 失败：%s" % e)
    return res


def load_zt_pool():
    """当日涨停池（拿连板数与名称）。"""
    out = {}
    for pn in range(3):
        u = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=" + UT +
             "&dpt=wz.ztzt&Pageindex=" + str(pn) +
             "&pagesize=50&sort=lbc%3Adesc&date=" + time.strftime("%Y%m%d"))
        try:
            j = json.loads(http_get(u, retry=3))
        except Exception as e:  # noqa: BLE001
            log("涨停池第 %d 页失败：%s" % (pn, str(e)[:50]))
            continue
        d = j.get("data") or {}
        pool = d.get("pool") or []
        if not pool:
            break
        for x in pool:
            out[x.get("c")] = {"name": x.get("n"), "lbc": int(x.get("lbc") or 1),
                               "hybk": x.get("hybk") or "",
                               "fund": float(x.get("fund") or 0)}
        if len(out) >= int(d.get("tc") or 0):
            break
        time.sleep(0.6)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只扫前 N 只（调试）")
    args = ap.parse_args()

    watch = load_watchlist()
    log("自选池 %d 只" % len(watch))
    zt = load_zt_pool()
    log("当日涨停池 %d 只" % len(zt))

    codes = sorted(set(list(watch.keys()) + list(zt.keys())))
    if args.limit:
        codes = codes[:args.limit]
    log("扫描 %d 只…" % len(codes))

    def job(c):
        return c, fetch_kline(c)

    rows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, kl in ex.map(job, codes):
            if len(kl) < 31:
                continue
            closes = [k["c"] for k in kl]
            p10 = pct_n(closes, 10)
            p30 = pct_n(closes, 30)
            p5 = pct_n(closes, 5)
            info = zt.get(c, {})
            lbc = info.get("lbc", 0)
            winfo = watch.get(c) or {}
            # 名称优先级：涨停池名称 > 自选别名 > 空
            name = info.get("name") or winfo.get("alias") or ""
            # 距异动距离：两个阈值里更近的那个还差多少
            gaps = []
            if p10 is not None:
                gaps.append(ZT_10D - p10)
            if p30 is not None:
                gaps.append(ZT_30D - p30)
            gap = round(min(gaps), 1) if gaps else None

            if (p10 is not None and p10 >= ZT_10D) or (p30 is not None and p30 >= ZT_30D):
                status = "严重异动"
            elif gap is not None and gap <= NEAR:
                status = "临近异动"
            elif lbc >= 3 or (p10 is not None and p10 >= WATCH_10D):
                status = "关注"
            else:
                status = "正常"

            rows.append({
                "code": c, "name": name,
                "tag": winfo.get("tag", ""),
                "group": winfo.get("group", ""),
                "in_watch": c in watch,
                "in_zt": c in zt,
                "lbc": lbc,
                "hybk": info.get("hybk", ""),
                "price": round(closes[-1], 2),
                "pct5": p5, "pct10": p10, "pct30": p30,
                "gap": gap,
                "status": status,
                "date": kl[-1]["d"],
            })

    if not rows:
        log("无有效数据")
        return 1

    rows.sort(key=lambda r: (r["gap"] if r["gap"] is not None else 999))
    stat = {}
    for r in rows:
        stat[r["status"]] = stat.get(r["status"], 0) + 1

    out = {
        "schema": 1,
        "date": rows[0]["date"],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rule": {"zt_10d": ZT_10D, "zt_30d": ZT_30D, "near": NEAR,
                 "watch_10d": WATCH_10D},
        "kline_src": "tencent_qfq" if _TENCENT_OK else "sina_raw",
        "stat": stat,
        "rows": rows,
    }
    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("已写入 %s" % OUT)

    print("\n===== %s 异动监控 =====" % out["date"])
    print("扫描 %d 只 | " % len(rows) + "  ".join(
        "%s×%d" % (k, v) for k, v in stat.items()))
    show = [r for r in rows if r["status"] != "正常"][:12]
    for r in show:
        print("%-8s %-6s %s板 10日%+7.1f%% 30日%+7.1f%% 距异动 %5.1f%%  [%s]%s" %
              (r["name"] or r["code"], r["code"], r["lbc"] or "-",
               r["pct10"] or 0, r["pct30"] or 0, r["gap"] or 0,
               r["status"], " ★自选" if r["in_watch"] else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
