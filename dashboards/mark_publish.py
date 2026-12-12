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


def station_from_link(link):
    """从 shareLink 域名推断是哪个账号的站：A/B/C。"""
    if "-dashboard-c3." in link or "-b3." in link:
        return "C"
    if "-dashboard-b." in link:
        return "B"
    return "A"


def main():
    if len(sys.argv) < 3:
        print("usage: mark_publish.py <review|watch> [A|B|C] <shareLink>")
        print("       station 省略时按链接域名自动推断")
        return 1
    board = sys.argv[1]
    if len(sys.argv) >= 4:
        station, link = sys.argv[2], sys.argv[3]
    else:
        link = sys.argv[2]
        station = station_from_link(link)
    if board not in ("review", "watch") or station not in ("A", "B", "C"):
        print("invalid board/station")
        return 1
    st = json.load(open(STATE, encoding="utf-8"))
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    st[board][station] = {
        "published_at": now,
        "shareLink": link,
        "account": {"A": "主账号", "B": "账号B", "C": "账号C"}[station],
    }
    st["updated"] = now
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    print("recorded", board, station, now, link)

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
