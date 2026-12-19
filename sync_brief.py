#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_brief.py — 定时任务开工第一步：读远端判据，产出"今天该同步什么"的简报。

只读远端，不改任何文件、不发布。设计目标：四个号的看板刷新任务都由 build.py
公共调用本脚本，一次改动四号生效；让"判据在远端文件里"真正被每天定时执行，
而不是靠人主动来读日志。

读三样远端文件（notes/SYNC.md 变更记录、dashboards/切号任务清单.md、VERSION.json），
对比本地功能基线，自动识别当前号，输出简明动作提示。

用法：
    python sync_brief.py                 # 自动识别当前号（尽力而为）
    python sync_brief.py --station C     # 显式指定
    python sync_brief.py --quiet         # 只输出结论行（给 build.py 用）

失败一律降级：打印一条 [sync_brief] 说明到 stderr，exit 0，绝不阻塞 build.py。
"""
import os
import sys
import json
import re
import datetime
import urllib.parse

WD = os.environ.get("WATCHDOG_DIR", r"D:\ashare-watchdog")
if WD not in sys.path:
    sys.path.insert(0, WD)

# 稳定事实：账号 uid 前缀 → 代号（2026-12-19 确立，见 accounts.json / 切号任务清单.md）
UID_PREFIX = {
    "b9076b54": "A",   # 九亿猫咪的梦
    "e16e8894": "B",   # 西山雨
    "be827290": "C",   # 潇潇（原 A 号）
    "f6eb1dea": "D",   # 156****0002
}


def _say(msg=""):
    try:
        sys.stdout.write(str(msg) + "\n")
    except Exception:
        pass


def _warn(msg):
    try:
        sys.stderr.write("[sync_brief] " + str(msg) + "\n")
    except Exception:
        pass


def _remote_text(path):
    """走 remote 多源层（GitHub 主 + GitCode 镜像）读远端纯文本。

    path 由调用方给出：中文文件名在调用处已 quote，这里不再二次编码。
    """
    import remote
    return remote.read_text(path, timeout=12)


def _local_baseline():
    """读本地功能基线：优先 dashboards/VERSION.json，退化到 build.py 里的 FEATURE_VER。"""
    cands = [
        os.path.join(os.path.dirname(WD), "WorkBuddy", "2026-11-09-23-38-50",
                     "dashboards", "VERSION.json"),
        r"C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards\VERSION.json",
    ]
    for p in cands:
        try:
            d = json.load(open(p, encoding="utf-8"))
            if d.get("feature_ver"):
                return d["feature_ver"], d.get("built_at", "")
        except Exception:
            pass
    # 退化：从 build.py 源码里抠 FEATURE_VER（云电脑路径可能不同）
    for root in (os.path.join(WD, "dashboards"),
                 os.path.join(os.path.dirname(WD), "WorkBuddy", "2026-11-09-23-38-50", "dashboards")):
        p = os.path.join(root, "build.py")
        try:
            m = re.search(r'FEATURE_VER\s*=\s*"([^"]+)"', open(p, encoding="utf-8").read())
            if m:
                return m.group(1), ""
        except Exception:
            pass
    return None, ""


def _detect_station(explicit=None):
    if explicit and explicit.upper() in UID_PREFIX.values():
        return explicit.upper(), "显式指定"
    # 从当前登录 uid 反查（本机 workbuddy-desktop.info）
    p = r"C:\Users\Atlas\.workbuddy\auth\workbuddy-desktop.info"
    try:
        s = open(p, encoding="utf-8", errors="replace").read()
        uids = re.findall(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", s)
        for uid in uids:
            pre = uid[:8]
            if pre in UID_PREFIX:
                return UID_PREFIX[pre], "当前登录 uid=" + pre
    except Exception:
        pass
    return None, "未识别（云电脑/无登录信息，按任务提示词里写死的号执行）"


def _recent_changes(text, n=6):
    """从 SYNC.md 的「## 变更记录」段抽最近变更行（新在上，取前 n 条）。

    SYNC.md 结构：变更记录段是倒序（最新在最上），后面还有「本机实况」等自动段，
    直接取全文尾部会拿到最旧的记录，必须锁定变更记录段再取前面几条。
    """
    lines = text.splitlines()
    start = 0
    for i, line in enumerate(lines):
        if line.strip().startswith("## 变更记录"):
            start = i + 1
            break
    hits = []
    for line in lines[start:]:
        if line.strip().startswith("##") and "变更记录" not in line:
            break  # 遇到下一个二级标题就停（如「本机实况」）
        m = re.match(r"^\s*-\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(.*)$", line)
        if m:
            hits.append((m.group(1), m.group(2).strip(), line.strip()[:220]))
    return hits[:n]


def _station_rows(text):
    """从切号任务清单.md 第一节抽四号表格行 + 关键说明。"""
    rows = []
    for line in text.splitlines():
        if re.match(r"^\|\s*[ABCD]\s*\|", line):
            rows.append(line.strip()[:240])
    return rows


def main():
    args = sys.argv[1:]
    explicit = None
    quiet = False
    if "--station" in args:
        i = args.index("--station")
        if i + 1 < len(args):
            explicit = args[i + 1]
    if "--quiet" in args:
        quiet = True

    station, how = _detect_station(explicit)

    data = {}
    for key, path in (
        ("sync", "notes/SYNC.md"),
        ("sheet", "dashboards/" + urllib.parse.quote("切号任务清单.md")),
        ("ver", "dashboards/VERSION.json"),
    ):
        try:
            data[key] = _remote_text(path)
        except Exception as e:
            _warn("读远端 %s 失败：%s %s" % (path, type(e).__name__, str(e)[:80]))
            data[key] = None

    remote_ver, remote_built = None, ""
    if data.get("ver"):
        try:
            j = json.loads(data["ver"])
            remote_ver = j.get("feature_ver")
            remote_built = j.get("built_at", "")
        except Exception:
            pass
    local_ver, local_built = _local_baseline()

    if quiet:
        # 给 build.py 用的一行结论
        st = station or "?"
        cmp = "一致" if (remote_ver and remote_ver == local_ver) else ("本地落后→先 boot.py 拉代码" if remote_ver and local_ver and remote_ver > local_ver else "待核")
        _say("SYNC_BRIEF 号=%s 远端基线=%s 本地基线=%s %s" % (st, remote_ver or "?", local_ver or "?", cmp))
        return 0

    _say("========== 远端同步判据 sync_brief ==========")
    _say("生成时间: " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    _say("当前号: %s  (%s)" % (station or "未识别", how))
    _say("")
    _say("【功能基线对比】")
    _say("  远端 VERSION.json: %s  built %s" % (remote_ver or "(读不到)", remote_built or "?"))
    _say("  本地 build.py    : %s  built %s" % (local_ver or "(读不到)", local_built or "?"))
    if remote_ver and local_ver:
        if remote_ver == local_ver:
            _say("  → 代码版本一致，看板功能无需拉新代码。")
        elif remote_ver > local_ver:
            _say("  → 本地代码落后！先跑 boot.py 拉最新代码，再重建看板。")
        else:
            _say("  → 本地代码领先远端，记得把改动推到远端供其他号同步。")
    _say("")

    if data.get("sync"):
        ch = _recent_changes(data["sync"], 6)
        _say("【远端最新变更 notes/SYNC.md · 最近 %d 条】" % len(ch))
        for date, body, _raw in ch:
            _say("  - %s  %s" % (date, body[:150]))
    else:
        _say("【远端最新变更】读不到（降级，按本地 notes/SYNC.md 判断）")

    _say("")
    if data.get("sheet"):
        rows = _station_rows(data["sheet"])
        _say("【四号发布参数 · 远端切号任务清单.md】")
        for r in rows:
            _say("  " + r)
    else:
        _say("【四号发布参数】读不到（降级，按本地切号任务清单.md 判断）")

    _say("")
    _say("【本号动作提示】")
    if station:
        _say("  1. 功能基线若落后 → 先 boot.py 拉代码；一致则跳过。")
        _say("  2. 重建看板后重发【%s 号自己的目录】（见上表），其他号目录跨账号会 SITES_ACCOUNT_MISMATCH。" % station)
    else:
        _say("  1. 未识别当前号，按本任务提示词里写死的号与目录执行。")
        _say("  2. 只发本号目录，别发其他号目录（跨账号会 SITES_ACCOUNT_MISMATCH）。")
    _say("  3. 线上是否 STALE 用 python dashboards/check_station.py --all 确认。")
    _say("  4. 发完登记：python mark_publish.py <review|watch> <号> <shareLink>。")
    _say("============================================")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        _warn("未预期错误：%s %s（已降级，不阻塞）" % (type(e).__name__, str(e)[:120]))
        sys.exit(0)
