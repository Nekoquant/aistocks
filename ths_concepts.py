# -*- coding: utf-8 -*-
"""同花顺个股「所属概念」全量标签（板块口径还原用）。

背景：r2.py 原先用新浪 157 个概念板块做板块归属，一路向北 R2 卡片里的
「新能源汽车 / 新型工业化 / 比亚迪概念」都不在新浪名单里，导致他推的票在本机
被「无板块归属」直接剔除。实测同花顺 F10 概念页（basic.10jqka.com.cn/<code>/concept.html）
匿名可读、0.02s/页，常规概念+新兴概念可解析，故改用它做板块归属底表。

- 缓存 data/ths_concepts.json：{"day":..., "tags": {code: [概念名...]}}
- 断点续抓：已命中的 code 不再请求；失败重试 3 次（退避 2s）
- 限速：4 线程 + 每请求后 sleep，避免同花顺风控（首轮 10 线程 3 分钟后大量 0 结果）

用法：python ths_concepts.py [--force] [--codes 688279,002896]
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "ths_concepts.json")
H = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120 Safari/537.36"),
     "Accept-Encoding": "identity", "Referer": "https://basic.10jqka.com.cn/"}
TD = re.compile(r"<td[^>]*>\s*([^<]{2,24}?)\s*</td>")


def parse_concepts(html):
    out = []
    for sec in ("常规概念", "新兴概念"):
        i = html.find(sec)
        if i < 0:
            continue
        seg = html[i:i + 9000]
        for m in TD.findall(seg):
            n = m.strip()
            if not n or n == "--" or "\t" in n or len(n) < 2:
                continue
            if n not in out:
                out.append(n)
    return out


def fetch_one(code):
    url = "http://basic.10jqka.com.cn/%s/concept.html" % code
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=12) as r:
                html = r.read().decode("gbk", "replace")
            tags = parse_concepts(html)
            if tags:
                return code, tags
            if attempt == 2:
                return code, []
        except Exception:
            time.sleep(2.0 * (attempt + 1))
    return code, []


def load_cache():
    try:
        return json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        return {"day": "", "tags": {}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--codes", default="")
    args = ap.parse_args()
    import timeline as T
    rows = T.fetch_allmarket()
    codes = []
    for r in rows:
        sym = r.get("symbol", "")
        if sym.startswith(("sh60", "sz00", "sz30", "sh688")):
            codes.append(r["code"])
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    cache = load_cache()
    tags = {} if args.force else dict(cache.get("tags") or {})
    todo = [c for c in codes if c not in tags]
    print("[ths] universe=%d cached=%d todo=%d" % (len(codes), len(tags), len(todo)), flush=True)
    t0 = time.time()
    done = 0
    fail = 0

    def job(c):
        code, tg = fetch_one(c)
        time.sleep(0.12)
        return code, tg

    with cf.ThreadPoolExecutor(4) as ex:
        for code, tg in ex.map(job, todo):
            done += 1
            if tg:
                tags[code] = tg
            else:
                fail += 1
            if done % 200 == 0:
                print("[ths] %d/%d ok=%d fail=%d %.0fs" % (
                    done, len(todo), len(tags), fail, time.time() - t0), flush=True)
                json.dump({"day": time.strftime("%Y-%m-%d"), "tags": tags},
                          open(CACHE, "w", encoding="utf-8"), ensure_ascii=False,
                          separators=(",", ":"))
    json.dump({"day": time.strftime("%Y-%m-%d"), "tags": tags},
              open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("[ths] done tagged=%d fail=%d %.0fs" % (len(tags), fail, time.time() - t0), flush=True)


if __name__ == "__main__":
    main()
