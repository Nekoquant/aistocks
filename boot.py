# -*- coding: utf-8 -*-
"""云电脑冷启动：把一个空目录变成能直接跑采集与建看板的工作区。

背景（2026-12-12）：
  电脑没开时，云电脑上不存在 D:\\ashare-watchdog，也没有任何 data 快照，
  定时任务第一步就会失败。本脚本负责把「代码 + 配置 + 数据快照」一次性拉齐，
  拉完即可直接 `python build.py`（在 dashboards 里）或跑各采集脚本。

用法：
    python boot.py                  # 全量拉取到当前目录
    python boot.py --core           # 只拉代码与配置，不要数据
    python boot.py --data           # 只补数据快照
    python boot.py --check          # 只体检远端连通性，不下载
    python boot.py --dest D:\\work   # 拉到指定目录
    python boot.py --force          # 覆盖本地已有的 watchlist.json 等用户维护文件

设计约束：
  1. 只用标准库 —— 云电脑上可能没有 pip 环境。
  2. 不依赖 remote.py —— 它本身也要先从远端拉，鸡生蛋问题。
  3. 多源兜底 —— GitCode 快（0.2s）优先，GitHub 抗封，两条 raw 域名互补。
  4. 下载后校验 —— py 文件编译、json 解析，坏了立刻报，不留半成品。
  5. 默认不覆盖用户手工维护的文件（watchlist.json），避免把云端旧快照
     盖回本地最新版 —— 这是 12-12 那次账号迁移踩过的坑。
"""

import argparse
import json
import os
import py_compile
import sys
import time
import urllib.parse
import urllib.request

REPO_OWNER = "Nekoquant"
REPO_NAME = "aistocks"
BRANCH = "master"

# 读取顺序：GitCode（国内 0.2s）→ GitHub raw → GitHub web raw（302 到不同解析）
# 注意两个平台的用户名不是同一个：GitCode 是 neko-quant，GitHub 是 Nekoquant。
# 用同一个 owner 会 404（2026-12-12 实测），所以每个源单独带 owner。
SOURCES = [
    ("gitcode", "neko-quant",
     "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/raw/{path}?ref={branch}"),
    ("github", "Nekoquant",
     "https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"),
    ("github_web", "Nekoquant",
     "https://github.com/{owner}/{repo}/raw/{branch}/{path}"),
]

UA = "Mozilla/5.0 (compatible; ashare-boot/1.0)"

# ---------------------------------------------------------------- 清单
# 代码与配置：缺一个都不算可用
CORE = [
    "run.bat", "boot.py", "push_github.py", "remote.py", "remote.json",
    "privacy_guard.py",
    "watchlist.json", "dynamic.json", "etf_list.json",
    # 采集与复盘
    "alert.py", "intraday.py", "intraday_push.py", "desk.py", "live_amt.py", "review.py", "surge.py",
    "sector_scan.py", "hot_monitor.py", "news_scan.py", "sentiment_index.py",
    "market_mood.py", "lhb_history.py", "etf_flow.py", "etf_watch.py",
    "theme_scan.py", "theme_run.py", "theme_digest.py", "crowd_heat.py",
    "hs_watch.py", "kol.py", "kol_push.py", "overseas_watch.py",
    "position_sync.py", "sync.py", "pool.py", "push.py", "net_proxy.py",
    "ths_sync.py", "checkday.py", "em_probe.py",
    "backtest_signals.py", "generate_backtest_report.py", "xhs_index_check.py",
    "factor_system.py", "factor_snapshot.py", "trade_loop.py",
    # 台账与说明（sync_brief.py 供四号定时任务开工读远端判据/切号清单）
    "sync_brief.py", "notes/SYNC.md", "notes/CLOUD-BOOT.md", "notes/CLOUD-DEV.md",
    # 看板
    "dashboards/build.py", "dashboards/sync_mirrors.py",
    "dashboards/push_dashboard_data.py", "dashboards/push_pub_state.py",
    "dashboards/mark_publish.py", "dashboards/patch_og.py",
    "dashboards/review_template.html", "dashboards/pub-state.json",
    "dashboards/hub/index.html",
]

# 数据快照：云电脑接管时用来「续跑」，没有就只能从零采集（历史序列会断）
DATA = [
    "q.json",
    "data/mood.json", "data/sector.json", "data/hot.json", "data/news.json",
    "data/sentiment.json", "data/theme_state.json", "data/name_cache.json",
    "data/lhb_history.json", "data/backtest_result.json",
    "data/factor_snapshots.jsonl", "data/factor_ic.json", "data/factor_layers.json",
    "dashboards/review-data.json",
]

# 用户手工维护：本地已有就不覆盖，除非 --force
PROTECTED = {"watchlist.json", "etf_list.json", "remote.json"}


def say(msg):
    sys.stdout.write(str(msg) + "\n")
    sys.stdout.flush()


def fetch(path, timeout=25):
    """按源顺序拉一个文件，返回 (bytes, 源名)。全失败返回 (None, 错误摘要)。"""
    errs = []
    for name, owner, tmpl in SOURCES:
        url = tmpl.format(owner=owner, repo=REPO_NAME, branch=BRANCH, path=path)
        if name != "gitcode":
            url += ("&" if "?" in url else "?") + "t=%d" % int(time.time())
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if data:
                return data, name
            errs.append("%s:空" % name)
        except Exception as e:
            errs.append("%s:%s" % (name, type(e).__name__))
    return None, ",".join(errs)


def validate(path, data):
    """下载后校验：py 编译、json 解析。返回 (ok, 说明)。"""
    low = path.lower()
    if low.endswith(".py"):
        tmp = os.path.join(os.path.dirname(os.path.abspath(path)) or ".",
                           ".bootchk_%d.py" % os.getpid())
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            py_compile.compile(tmp, cfile=tmp + "c", doraise=True)
            return True, "py"
        except Exception as e:
            return False, "编译失败 %s" % type(e).__name__
        finally:
            for p in (tmp, tmp + "c"):
                try:
                    os.remove(p)
                except Exception:
                    pass
    if low.endswith(".json"):
        try:
            json.loads(data.decode("utf-8"))
            return True, "json"
        except Exception as e:
            return False, "json 解析失败 %s" % type(e).__name__
    return True, "-"


def run(files, dest, force=False, timeout=25):
    os.makedirs(dest, exist_ok=True)
    ok = skip = fail = 0
    failed = []
    t_all = time.time()
    for rel in files:
        target = os.path.join(dest, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(target) or dest, exist_ok=True)
        if os.path.exists(target) and not force and rel in PROTECTED:
            say("%-42s SKIP  本地已有（要覆盖加 --force）" % rel)
            skip += 1
            continue
        data, src = fetch(rel, timeout=timeout)
        if data is None:
            say("%-42s FAIL  %s" % (rel, src))
            failed.append(rel)
            fail += 1
            continue
        good, note = validate(target, data)
        if not good:
            say("%-42s FAIL  %s" % (rel, note))
            failed.append(rel)
            fail += 1
            continue
        with open(target, "wb") as f:
            f.write(data)
        say("%-42s OK   %-10s %7dB  %s" % (rel, src, len(data), note))
        ok += 1
    say("")
    say("完成 ok=%d skip=%d fail=%d  用时 %.1fs  目录 %s"
        % (ok, skip, fail, time.time() - t_all, dest))
    if failed:
        say("失败清单：" + ", ".join(failed))
    return fail == 0


def check(timeout=12):
    """只体检：用 watchlist.json 探三个源的连通性与耗时。"""
    say("%-12s %-8s %-8s %s" % ("源", "结果", "耗时", "大小"))
    for name, owner, tmpl in SOURCES:
        url = tmpl.format(owner=owner, repo=REPO_NAME, branch=BRANCH,
                          path="watchlist.json")
        if name != "gitcode":
            url += "?t=%d" % int(time.time())
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                n = len(r.read())
            say("%-12s %-8s %-8s %dB" % (name, "OK", "%.2fs" % (time.time() - t0), n))
        except Exception as e:
            say("%-12s %-8s %-8s %s" % (name, "FAIL", "%.2fs" % (time.time() - t0),
                                        type(e).__name__))
    say("")
    say("仓库：GitCode %s/%s ・ GitHub Nekoquant/%s（%s）"
        % (SOURCES[0][1], REPO_NAME, REPO_NAME, BRANCH))


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--core", action="store_true", help="只拉代码与配置")
    ap.add_argument("--data", action="store_true", help="只拉数据快照")
    ap.add_argument("--check", action="store_true", help="只体检不下载")
    ap.add_argument("--dest", default=".", help="目标目录，默认当前目录")
    ap.add_argument("--force", action="store_true", help="覆盖 watchlist 等受保护文件")
    ap.add_argument("--timeout", type=int, default=25)
    a = ap.parse_args()

    dest = os.path.abspath(a.dest)
    if a.check:
        return 0 if check() is None else 0

    if a.core and not a.data:
        files = CORE
    elif a.data and not a.core:
        files = DATA
    else:
        files = CORE + DATA

    say("源：GitCode → GitHub raw → GitHub web raw，共 %d 个文件" % len(files))
    ok = run(files, dest, force=a.force, timeout=a.timeout)
    if not ok:
        say("有文件未拉到，见上面 FAIL 行。核心脚本缺失会导致任务失败。")
        return 1
    say("可直接运行：cd %s && python dashboards/build.py" % dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
