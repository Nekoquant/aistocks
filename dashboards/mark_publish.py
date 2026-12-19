# -*- coding: utf-8 -*-
"""登记某账号刚发布的看板链接，自动更新发布状态并同步给固定入口 hub。

做四件事：
  1. 写 pub-state.json（各账号 published_at / shareLink）
  2. 复制 pub-state.json 到 hub/ 目录，作为 hub 的同源读取通道
  3. 按最新 published_at 重写 hub/index.html 里的 SNAPSHOT（接口挂掉时的兜底）
  4. 推一份到 Gitee（跨账号免重发的备用通道；被限流时会提示但不算失败）

用法：
  python mark_publish.py review B "https://xxx.app.workbuddy.host/?sharecode=YYY"
  python mark_publish.py watch  C "https://xxx.app.workbuddy.host/?sharecode=ZZZ"

注意：第 2、3 步改的是本地 hub 目录，要让线上 fixed 入口也生效仍需重发一次 hub。
shareLink 必须用发布工具返回的原文，不要自己拼。
"""
import datetime
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "pub-state.json")
HUB = os.path.join(HERE, "hub", "index.html")


def latest_link(st, board):
    group = st.get(board) or {}
    best = None
    for v in group.values():
        if not v.get("shareLink") or not v.get("published_at"):
            continue
        if not best or str(v["published_at"]) > str(best["published_at"]):
            best = v
    return best["shareLink"] if best else None


def update_hub(st):
    """同步 pub-state.json 到 hub 目录，并把 SNAPSHOT 改成当前最新版本"""
    os.makedirs(os.path.dirname(HUB), exist_ok=True)
    shutil.copy2(STATE, os.path.join(os.path.dirname(HUB), "pub-state.json"))

    if not os.path.exists(HUB):
        print("hub/index.html 缺失，跳过 SNAPSHOT 更新")
        return
    html = open(HUB, encoding="utf-8").read()
    rv, wt = latest_link(st, "review"), latest_link(st, "watch")
    if not (rv and wt):
        print("状态不完整，跳过 SNAPSHOT 更新")
        return
    block = ('var SNAPSHOT={\n'
             '    review:"%s",\n'
             '    watch:"%s"\n'
             '  };' % (rv, wt))
    new, n = re.subn(r"var SNAPSHOT=\{[^}]*\};", lambda _m: block, html, count=1)
    if n:
        open(HUB, "w", encoding="utf-8", newline="").write(new)
        print("SNAPSHOT 已更新 -> review %s / watch %s" % (rv[-29:], wt[-29:]))
    else:
        print("未匹配到 SNAPSHOT，请检查 hub/index.html")


def data_generated():
    """读 review-data.json 的 generated，作为「数据到哪一天」的口径。"""
    for name in ("review-data.json", "watch-data.json"):
        p = os.path.join(HERE, name)
        if not os.path.exists(p):
            continue
        try:
            d = json.load(open(p, encoding="utf-8"))
            g = d.get("generated") or (d.get("d") or {}).get("generated")
            if g:
                return g
        except Exception:
            continue
    return None


def mark_stale(st, board, station, now):
    """当前账号发布后，同 board 的其他账号站标记为「待同步」。

    发布动作绑登录账号，脚本代发不了，这里只负责把「谁落后了、落后到哪一版」
    写进 pub-state.json，hub 入口读到就展示提醒，其他账号打开入口即可知道要同步。
    """
    sync = st.setdefault("sync", {})
    group = sync.setdefault(board, {})
    gen = data_generated()
    # 2026-12-19：新 -a 站=A；裸域名主站=C(看板C)；b=B；d=D；旧 c3 停更仅观察。
    # 四个活跃站 A/B/C/D 互相标待同步；旧 M 键仅兼容历史数据，不再参与提醒。
    for other in ("A", "B", "C", "D"):
        if other == station:
            continue
        if not (st.get(board) or {}).get(other):
            continue          # 该账号从没发过这个 board，不算待同步
        group[other] = {
            "stale": True,
            "since": now,
            "source": station,
            "source_at": now,
            "data_generated": gen,
        }
    group.pop(station, None)  # 自己刚发过，不标待同步
    if not group:
        sync.pop(board, None)
    if not sync:
        st.pop("sync", None)


def station_from_link(link):
    """从 shareLink 域名推断站别（2026-12-19 起 A/B/C/D 四号）。

    -a 新站=A；b=B；d=D；无后缀裸域名主站=C(看板C)。
    顺序要紧：-a 要先于 b/d 判断（各自域名都含 -dashboard-）。
    """
    if "-dashboard-a." in link:
        return "A"
    if "-dashboard-b." in link:
        return "B"
    if "-dashboard-d." in link:
        return "D"
    # 旧 c3 域名仍归 C（停更仅观察，不再发）
    if "-dashboard-c3." in link or "-b3." in link:
        return "C"
    # 无 -x 后缀的裸域名 = C 号主站（signal-review-dashboard / stock-live-dashboard-82459）
    return "C"


def main():
    if len(sys.argv) < 3:
        print("usage: mark_publish.py <review|watch> [A|B|C|D|M] <shareLink>")
        print("       station 省略时按链接域名自动推断")
        return 1
    board = sys.argv[1]
    if len(sys.argv) >= 4:
        station, link = sys.argv[2], sys.argv[3]
    else:
        link = sys.argv[2]
        station = station_from_link(link)
    if board not in ("review", "watch") or station not in ("A", "B", "C", "D", "M"):
        print("invalid board/station")
        return 1
    st = json.load(open(STATE, encoding="utf-8"))
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    st[board].setdefault(station, {})
    st[board][station] = {
        "published_at": now,
        "shareLink": link,
        "account": {"A": "A号(九亿猫咪的梦)", "B": "B号(西山雨)", "C": "C号(潇潇)",
                    "D": "D号(156****0002)", "M": "M(历史归档)"}[station],
    }
    st["updated"] = now
    mark_stale(st, board, station, now)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    print("recorded", board, station, now, link)
    pend = (st.get("sync") or {}).get(board) or {}
    if pend:
        print("待同步提醒已登记：%s 站（数据到 %s）" % (
            "/".join(sorted(pend)), pend[sorted(pend)[0]].get("data_generated") or "未知"))

    update_hub(st)

    # 推 Gitee（备用通道，失败不阻断登记）
    try:
        import push_pub_state
        rc = push_pub_state.main()
        print("gitee:", "OK" if rc == 0 else "FAIL(rc=%s) —— 同源通道仍可用" % rc)
    except Exception as e:
        print("gitee: SKIP", repr(e)[:100], "—— 同源通道仍可用")
    print("下一步：重发一次 hub 让线上入口拿到新的同源状态")
    return 0


if __name__ == "__main__":
    sys.exit(main())
