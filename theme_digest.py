# -*- coding: utf-8 -*-
"""热词监测 → 微信摘要推送。

theme_scan.py 只落 JSON + HTML，没有推送能力，所以此前从未发出过一条。
本脚本读取当日最新快照，压成一条纯文本摘要，经 push.py 的推送层发出。

设计要点：
  · 不重复推：按 day 记 theme_digest_state.json，同一天只推一次
  · 样本不足时把它写在第一行，而不是藏起来
  · 只推「结论」，不推原始长表；HTML 留给会话里看

用法：
  python theme_digest.py              # 推当日
  python theme_digest.py --dry-run    # 只打印
  python theme_digest.py --date 20261208
"""
import argparse
import glob
import json
import os
import sys
import time

import push

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN_DIR = os.path.join(HERE, "data", "theme_scan")
STATE = os.path.join(HERE, "data", "theme_digest_state.json")
MIN_POSTS = 250          # 低于此数视为社区样本不足
MIN_AUTHORS = 30


def load_state():
    if os.path.exists(STATE):
        try:
            with open(STATE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {"sent": {}}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def latest_snapshot(day=None):
    files = sorted(glob.glob(os.path.join(SCAN_DIR, "*.json")))
    if day:
        files = [f for f in files if os.path.basename(f).startswith(day)]
    return files[-1] if files else None


def build(d):
    lines = []
    posts = d.get("comm_posts") or 0
    authors = d.get("comm_authors") or 0
    thin = posts < MIN_POSTS or authors < MIN_AUTHORS
    if thin:
        lines.append("【样本不足】社区 %d 帖 / %d 作者，词层仅供参考，以题材榜+快讯为准"
                     % (posts, authors))

    # ① 题材跃升（自建快照，第二轮起才有）
    jumps = [t for t in d.get("themes", []) if t.get("jump")]
    if jumps:
        jumps.sort(key=lambda t: -t["jump"])
        lines.append("")
        lines.append("① 题材排名跃升")
        for t in jumps[:3]:
            lines.append("  %s +%d 位 → 第%d名（涨停%d）"
                         % (t["name"], t["jump"], t["rank"], t.get("limit_up") or 0))
    else:
        lines.append("")
        lines.append("① 题材跃升：基线不足（首日无对比）")

    # ② 题材强信号
    fl = d.get("flagged") or []
    if fl:
        lines.append("")
        lines.append("② 题材强信号 %d 条" % len(fl))
        for t in fl[:3]:
            why = "、".join(t.get("why") or [])[:40]
            lines.append("  %s（第%d）— %s" % (t["name"], t["rank"], why))

    # ③ 达标词
    ws = d.get("words") or []
    if ws:
        lines.append("")
        lines.append("③ 达标热词")
        for w in ws[:4]:
            lines.append("  %s ×%d（社区%d/快讯%d，跨%d票）"
                         % (w["word"], w["freq"], w.get("c_comm") or 0,
                            w.get("c_news") or 0, w.get("n_stock") or 0))

    # ④ 新闻命中的官方题材
    nt = d.get("news_themes") or []
    if nt:
        lines.append("")
        lines.append("④ 快讯命中题材")
        for t in nt[:3]:
            lines.append("  %s（第%d，%d 条快讯）" % (t["kw"], t.get("rank") or 0, t["n"]))

    lines.append("")
    lines.append("快照 %d 题材 / %d 快讯 / %d 帖，完整表见 HTML"
                 % ((d.get("counts") or {}).get("themes") or 0,
                    (d.get("counts") or {}).get("news") or 0, posts))
    lines.append("仅为公开信息整理，不构成投资建议")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", default="")
    a = ap.parse_args()

    f = latest_snapshot(a.date or None)
    if not f:
        print("[digest] 无快照")
        return 0
    with open(f, encoding="utf-8") as fh:
        d = json.load(fh)
    day = d.get("day") or time.strftime("%Y%m%d")

    st = load_state()
    if st["sent"].get(day) and not a.dry_run:
        print("[digest] %s 已推过，跳过" % day)
        return 0

    content = build(d)
    title = "题材监测 %s-%s-%s" % (day[:4], day[4:6], day[6:])
    if a.dry_run:
        print("[dry-run] %s\n%s" % (title, content))
        return 0

    token = push.load_token()
    if not token:
        print("[digest] 无推送 token")
        return 1
    try:
        r = push.send(token, title, content)
    except Exception as e:
        print("[digest] 推送失败:", e)
        return 1
    ok = str(r.get("code", "")) in ("0", "200") or r.get("errno") == 0
    print("[digest] %s %s" % ("已推送" if ok else "返回异常", json.dumps(r, ensure_ascii=False)[:200]))
    if ok:
        st["sent"][day] = time.strftime("%Y-%m-%d %H:%M")
        save_state(st)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
