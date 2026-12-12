# -*- coding: utf-8 -*-
"""发布前自检：这个站的功能代码是不是最新的一版？

用法（在仓库任意位置都行）：
    python dashboards/check_station.py            # 按当前目录名判断是哪个站
    python dashboards/check_station.py review_c   # 指定站
    python dashboards/check_station.py --all      # 六个站一起看

判据只有一条：站点目录 index.html 里的 <meta name="feature-ver"> 是否等于仓库
dashboards/VERSION.json 里的 feature_ver。相等 = 代码是最新的；不等 = 这个站很久没重
build，页面功能落后（数据不落后，数据是运行时拉的）。

为什么不用数据日期：三站都从 review-data.json 实时拉数据，谁都不会缺今天的行情；
真正会落后的是 HTML/JS 里的功能代码。

退出码：0=FRESH，1=STALE，2=UNKNOWN（读不到远端/本地文件）
匿名可读，不需要令牌。远端令牌可用 GITCODE_TOKEN 环境变量，仅在被限流时才需要。
"""
import base64
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/VERSION.json"

# 目录 -> (看板, 站别)；mark_publish 用得到
STATIONS = {
    "review":   ("review", "A"),
    "review_b": ("review", "B"),
    "review_c": ("review", "C"),
    "watch":    ("watch",  "A"),
    "watch_b":  ("watch",  "B"),
    "watch_c":  ("watch",  "C"),
}


def remote_ver():
    url = API + "?ref=master"
    tok = (os.environ.get("GITCODE_TOKEN") or "").strip()
    if tok:
        url += "&access_token=" + tok
    req = urllib.request.Request(url, headers={"User-Agent": "aistocks/1.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        d = json.loads(r.read().decode("utf-8"))
    return json.loads(base64.b64decode(d["content"]).decode("utf-8"))


def local_ver(station):
    p = os.path.join(HERE, station, "index.html")
    if not os.path.exists(p):
        return None, None, p
    html = open(p, encoding="utf-8", errors="replace").read()
    ver, gen = "", ""
    key = '<meta name="feature-ver" content="'
    i = html.find(key)
    if i >= 0:
        j = html.find('"', i + len(key))
        ver = html[i + len(key):j]
    i = html.find('"generated": "')
    if i >= 0:
        j = html.find('"', i + len('"generated": "'))
        gen = html[i + len('"generated": "'):j]
    return ver or "(无)", gen or "(无)", p


def guess_station():
    name = os.path.basename(os.getcwd())
    return name if name in STATIONS else "review_c"


def check(station, rv):
    lver, lgen, path = local_ver(station)
    rver = rv.get("feature_ver", "?")
    ok = lver == rver
    board, seat = STATIONS[station]
    print("LOCAL   %-9s feature-ver=%s  generated=%s" % (station, lver, lgen))
    print("REMOTE  %-9s feature_ver=%s  built_at=%s  generated=%s"
          % ("VERSION.json", rver, rv.get("built_at", "?"), rv.get("generated", "?")))
    if lver is None:
        print("STATUS  UNKNOWN  这个目录下没有 index.html")
        print("NEXT    cd dashboards && python build.py")
        return 2
    if lver == "(无)":
        print("STATUS  STALE    页面里没有版本戳（比任何基线都旧），必须重 build")
        print("NEXT    cd dashboards && python build.py && python push_dashboard_data.py")
        print("        然后重发 %s 目录（发布工具按目录认 App，别新建）" % station)
        return 1
    if ok:
        print("STATUS  FRESH    代码已是当前基线，不用重发")
        return 0
    print("STATUS  STALE    这个站落后于仓库基线，需要重 build + 重发")
    print("NEXT    cd dashboards && python build.py && python push_dashboard_data.py")
    print("        然后重发 %s 目录（发布工具按目录认 App，别新建）；"
          "A/B 站要先切回原账号" % station)
    print("        发完登记：python mark_publish.py %s %s <shareLink>" % (board, seat))
    return 1


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    try:
        rv = remote_ver()
    except Exception as e:
        print("STATUS  UNKNOWN  读不到远端 VERSION.json：%s: %s"
              % (type(e).__name__, str(e)[:80]))
        print("NEXT    检查网络；或先按 AGENTS.md 里的三步走（build + 发布）")
        return 2
    print("基线    feature_ver=%s  built_at=%s" % (rv.get("feature_ver"), rv.get("built_at")))
    targets = list(STATIONS) if "--all" in sys.argv else [args[0] if args else guess_station()]
    worst = 0
    for s in targets:
        if s not in STATIONS:
            print("跳过未知目录:", s)
            continue
        if len(targets) > 1:
            print("-" * 58)
        worst = max(worst, check(s, rv))
    return worst


if __name__ == "__main__":
    sys.exit(main())
