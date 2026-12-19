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
PUBAPI = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/pub-state.json"

# 目录 -> (看板, 站别)；live_ver 从 pub-state.json 取该站别的 shareLink
# 2026-12-19：A=-a 新站，B=-b，D=-d，C=裸域名主站(看板C)；旧 c3 用 C3 标记仅观察(不 publishes)。
STATIONS = {
    "review_a": ("review", "A"),
    "review_b": ("review", "B"),
    "review_c": ("review", "C3"),
    "review_d": ("review", "D"),
    "review":   ("review", "C"),
    "watch_a":  ("watch",  "A"),
    "watch_b":  ("watch",  "B"),
    "watch_c":  ("watch",  "C3"),
    "watch_d":  ("watch",  "D"),
    "watch":    ("watch",  "C"),
}


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "aistocks/1.0"})
    toker = (os.environ.get("GITCODE_TOKEN") or "").strip()
    if toker:
        url += ("&" if "?" in url else "?") + "access_token=" + toker
        req = urllib.request.Request(url, headers={"User-Agent": "aistocks/1.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def remote_ver():
    d = _get_json(API + "?ref=master")
    return json.loads(base64.b64decode(d["content"]).decode("utf-8"))


def live_ver(station):
    """线上那一站真实在跑的版本：抓页面 <meta feature-ver>。

    这一步很关键 —— 本地代码新、但线上还是旧页，是 A/B 站的典型状态。
    """
    board, seat = STATIONS[station]
    try:
        d = _get_json(PUBAPI + "?ref=master")
        st = json.loads(base64.b64decode(d["content"]).decode("utf-8"))
        link = ((st.get(board) or {}).get(seat) or {}).get("shareLink") or ""
    except Exception:
        return None, ""
    if not link:
        return None, ""
    try:
        req = urllib.request.Request(link, headers={"User-Agent": "aistocks/1.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            html = r.read().decode("utf-8", "replace")
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:40])
    key = '<meta name="feature-ver" content="'
    i = html.find(key)
    return (html[i + len(key):html.find('"', i + len(key))] if i >= 0 else ""), link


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
    return name if name in STATIONS else "review_a"


def check(station, rv):
    lver, lgen, path = local_ver(station)
    rver = rv.get("feature_ver", "?")
    lv, link = live_ver(station)
    board, seat = STATIONS[station]
    print("LOCAL   %-9s feature-ver=%s  generated=%s" % (station, lver, lgen))
    print("LIVE    %-9s feature-ver=%s  %s"
          % (seat, "(抓不到)" if lv is None else (lv or "(无版本戳)"), link))
    print("REMOTE  %-9s feature_ver=%s  built_at=%s  generated=%s"
          % ("VERSION.json", rver, rv.get("built_at", "?"), rv.get("generated", "?")))

    if lver is None:
        print("STATUS  UNKNOWN  这个目录下没有 index.html")
        print("NEXT    cd dashboards && python build.py")
        return 2

    if lv is None:
        # 线上抓不到（站点挂了/网络），退回只看本地代码
        print("STATUS  %s    线上抓不到，仅按本地代码判断"
              % ("FRESH" if lver == rver else "STALE"))
        return 0 if lver == rver else 1

    if lv == rver:
        print("STATUS  FRESH    线上已是当前基线（%s）" % rver)
        if lver != rver:
            print("        本地这份副本是旧的，不影响线上；要在本机继续改就先 build.py")
        return 0

    # 线上落后
    if lver == rver:
        print("STATUS  STALE    本地代码已是最新，线上还是 %s → 只需重发 %s 目录"
              % (lv or "旧版", station))
        print("NEXT    重发 %s 目录（发布工具按目录认 App，别新建）；"
              "A/B 站要先切回原账号" % station)
    else:
        print("STATUS  STALE    线上 %s，本地 %s，基线 %s → 先重建再重发"
              % (lv or "旧版", lver, rver))
        print("NEXT    cd dashboards && python build.py && python push_dashboard_data.py")
        print("        然后重发 %s 目录；A/B 站要先切回原账号" % station)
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
