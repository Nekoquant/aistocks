# -*- coding: utf-8 -*-
"""东方财富个股「所属板块」全量标签（概念口径，datacenter-web，匿名可读）。

背景：同花顺 F10 概念页（basic.10jqka.com.cn）在批量抓取后被 403 限流，
东财 push2 系列域名本机长期断供；但 datacenter-web.eastmoney.com 可用，
RPT_F10_CORETHEME_BOARDTYPE 返回个股所属板块（BOARD_NAME / BOARD_CODE / IS_PRECISE）。

口径：只保留 IS_PRECISE=1 的**概念板块**（汽车芯片、人形机器人、减速器…），
剔除沪股通/融资融券/机构重仓/地域/行业等非题材口径。

缓存：data/em_boards.json  {"day":..., "tags": {code: [板块名...]}}
用法：python em_boards.py [--force]
"""
import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "em_boards.json")
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
     "Accept-Encoding": "identity", "Referer": "https://data.eastmoney.com/"}
API = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
       "?reportName=RPT_F10_CORETHEME_BOARDTYPE&columns=ALL"
       "&filter=(SECUCODE%3D%22{sc}%22)&pageNumber=1&pageSize=100&source=HSF10&client=PC")


def fetch_one(code):
    sc = code + (".SH" if code.startswith(("6", "9")) else ".SZ")
    url = API.format(sc=sc)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=12) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            rows = (j.get("result") or {}).get("data") or []
            names = []
            for x in rows:
                if str(x.get("IS_PRECISE")) != "1":
                    continue
                nm = (x.get("BOARD_NAME") or "").strip()
                if nm and nm not in names:
                    names.append(nm)
            return code, names
        except Exception:
            time.sleep(1.0 * (attempt + 1))
    return code, []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    sys.path.insert(0, HERE)
    import timeline as T
    rows = T.fetch_allmarket()
    codes = [r["code"] for r in rows
             if r.get("symbol", "").startswith(("sh60", "sz00", "sz30", "sh688"))]
    tags = {}
    if not args.force:
        try:
            tags = (json.load(open(CACHE, encoding="utf-8")) or {}).get("tags") or {}
        except Exception:
            tags = {}
    todo = [c for c in codes if c not in tags]
    print("[em] universe=%d cached=%d todo=%d" % (len(codes), len(tags), len(todo)), flush=True)
    t0 = time.time()
    done = fail = 0
    with cf.ThreadPoolExecutor(8) as ex:
        for code, names in ex.map(fetch_one, todo):
            done += 1
            if names:
                tags[code] = names
            else:
                fail += 1
            if done % 500 == 0:
                print("[em] %d/%d tagged=%d fail=%d %.0fs" % (
                    done, len(todo), len(tags), fail, time.time() - t0), flush=True)
                json.dump({"day": time.strftime("%Y-%m-%d"), "tags": tags},
                          open(CACHE, "w", encoding="utf-8"), ensure_ascii=False,
                          separators=(",", ":"))
    json.dump({"day": time.strftime("%Y-%m-%d"), "tags": tags},
              open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("[em] done tagged=%d fail=%d %.0fs" % (len(tags), fail, time.time() - t0), flush=True)


if __name__ == "__main__":
    main()
