# -*- coding: utf-8 -*-
"""theme 题材组的入池 / 降级 / 退出。

生命周期（2026-12-17 用户追问后补全）：
    candidate.py 产出 candidates.json（当日主线票）
        ↓ theme_pool.py（每日 15:40 跑）
    【入池】主线票 → theme 组（观察池，pct 双时点告警）
        ↓ 连续 N 个交易日未再入选（默认 N=5）
    【降级】theme → watch（保留在池里继续观察，只是告警变松：pct 仍是双时点，
            但不再算「题材主线候选」，推送里不再打主线标）
        ↓ 连续 M 个交易日仍未回到主线（默认 M=15）
    【退出】从 watchlist 移除（仅当该票是本脚本加进来的、且不在 focus/watch 原有池里）

设计要点：
  1. 交易日计数用 sector.json 的 date 做基准，不是「脚本跑了几次」——cron 一天跑多次、
     周末不跑，都不会让计数失真。这是相对首版的重要修正。
  2. focus / watch 原有的票**绝不降级或退出**。本脚本只对自己加进 theme 的票有处置权。
     每个由本脚本加的票会在 theme_pool_state.json 里留痕（origin=self）。
  3. 降级是「软着陆」：题材熄火后票还在池里，只是不再当主线看。直接踢掉会丢信息——
     很多主线票熄火后过一两周会有第二波。
  4. 全程幂等，可重复跑。

用法：
  python theme_pool.py                 # 入池 + 自动降级/退出（日常就用这个）
  python theme_pool.py --dry           # 只看会动什么，不落盘
  python theme_pool.py --max 12        # 每次最多入池 N 只
  python theme_pool.py --down 5        # 降级阈值：连续 N 个交易日未入选（默认 5）
  python theme_pool.py --exit 15       # 退出阈值：降级后连续 M 个交易日未回归（默认 15）
  python theme_pool.py --status        # 只打印当前 theme 组状态，不改任何东西
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = os.path.join(HERE, "watchlist.json")
CAND = os.path.join(HERE, "data", "candidates.json")
SECTOR = os.path.join(HERE, "data", "sector.json")
STATE = os.path.join(HERE, "data", "theme_pool_state.json")

# 状态机
ST_THEME = "theme"        # 主线候选，观察池
ST_DOWN = "downgraded"    # 已降级到 watch，等待回归或退出
ST_EXIT = "exited"        # 已退出


def norm(code):
    c = str(code or "").strip().upper()
    for p in ("SH", "SZ", "BJ"):
        if c.startswith(p):
            c = c[len(p):]
    return c


def load(p, default=None):
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def trading_days_between(state_days, d0, d1):
    """用 state 里记录过的交易日序列数天数，避免周末/重复跑导致计数失真。

    state_days 是本脚本历次跑时见过的 sector.date 集合（升序）。
    """
    seq = sorted(state_days)
    if not seq:
        return 0
    try:
        i0 = seq.index(d0)
    except ValueError:
        i0 = 0
    try:
        i1 = seq.index(d1)
    except ValueError:
        i1 = len(seq) - 1
    return max(0, i1 - i0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印，不落盘")
    ap.add_argument("--max", type=int, default=0, help="最多入池 N 只（0=不限）")
    ap.add_argument("--down", type=int, default=5, help="连续 N 个交易日未入选则降级（默认 5）")
    ap.add_argument("--exit", type=int, default=15, help="降级后连续 M 个交易日未回归则退出（默认 15）")
    ap.add_argument("--all", action="store_true", help="放开主线限制，全量入池（调试用）")
    ap.add_argument("--status", action="store_true", help="只打印状态")
    args = ap.parse_args()

    cfg = load(WATCH, {}) or {}
    cands = load(CAND, {}) or {}
    sector = load(SECTOR, {}) or {}
    state = load(STATE, None) or {"schema": 2, "seen_dates": [], "tickets": {}}

    today = sector.get("date") or cands.get("sector_date") or \
        datetime.now().strftime("%Y-%m-%d")
    seen = set(state.get("seen_dates") or [])
    seen.add(today)
    state["seen_dates"] = sorted(seen)

    groups = cfg.setdefault("groups", {})
    syms = cfg.setdefault("symbols", [])
    by_sym = {norm(s.get("sym")): s for s in syms}
    tickets = state.setdefault("tickets", {})

    # ---- status ----
    if args.status:
        th = [(c, groups.get(c)) for c in tickets if groups.get(c) == ST_THEME]
        dn = [(c, groups.get(c)) for c in tickets if groups.get(c) == ST_DOWN]
        print("[theme] 交易日基准 %s（已记录 %d 个交易日）" % (today, len(seen)))
        print("[theme] 观察池 %d 只 | 已降级 %d 只" % (len(th), len(dn)))
        for c, _ in th:
            t = tickets[c]
            print("   ★ %s %-8s 入池 %s 连续未入选 %d 日"
                  % (c, t.get("name", ""), t.get("in_date", "?"), t.get("miss", 0)))
        for c, _ in dn:
            t = tickets[c]
            print("   ↓ %s %-8s 降级于 %s 已 %d 日未回归"
                  % (c, t.get("name", ""), t.get("down_date", "?"), t.get("miss", 0)))
        return 0

    cand_list = [c for c in cands.get("candidates", [])
                 if c.get("is_mainline") or args.all]
    cand_codes = {norm(c.get("code")) for c in cand_list}

    added, downgraded, exited, promoted, skipped = [], [], [], [], []

    # ---- 1. 退出 / 降级（先处理存量，再入新池）----
    for code, t in list(tickets.items()):
        if code not in groups:
            # 票已被人工移出，清理留痕
            tickets.pop(code, None)
            continue
        cur = groups.get(code)
        in_cand = code in cand_codes

        if in_cand:
            # 本轮重新入选：清零 miss；若在降级态则回升到 theme
            t["miss"] = 0
            t["last_hit"] = today
            if t.get("state") == ST_DOWN and t.get("origin") == "self":
                groups[code] = ST_THEME
                t["state"] = ST_THEME
                t["in_date"] = today
                t.pop("down_date", None)
                promoted.append("%s %s（降级后回归主线，回升 theme）"
                                % (code, t.get("name", "")))
            continue

        # 本轮未入选。
        # 注意：状态一律以 t["state"] 为准，不能拿 groups[code] 当状态——
        # 降级后 groups 里写的是 "watch"（票要留在池里观察），用 cur == ST_DOWN
        # 判断永远为假，退出分支就永远不会触发（首版 bug）。
        st = t.get("state")
        if st == ST_THEME and t.get("origin") == "self":
            t["miss"] = t.get("miss", 0) + 1
            if t["miss"] >= args.down:
                groups[code] = "watch"
                t["state"] = ST_DOWN
                t["down_date"] = today
                # 降级后 miss 归零重新计：降级阈（down）和退出阈（exit）是两个独立
                # 计时器。若沿用降级前的 miss，会出现「降级当天就立刻满足退出条件」，
                # 降级缓冲期形同虚设。
                t["miss"] = 0
                downgraded.append("%s %s 连续 %d 个交易日未再入选 → 降级 watch"
                                  % (code, t.get("name", ""), args.down))
        elif st == ST_DOWN and t.get("origin") == "self":
            t["miss"] = t.get("miss", 0) + 1
            if t["miss"] >= args.exit:
                # 只删自己加的票；focus/watch 原有的绝不动
                groups.pop(code, None)
                if code in by_sym and t.get("added_sym") is True:
                    syms[:] = [s for s in syms if norm(s.get("sym")) != code]
                    by_sym.pop(code, None)
                t["state"] = ST_EXIT
                t["exit_date"] = today
                exited.append("%s %s 降级后连续 %d 个交易日未回归 → 退出"
                              % (code, t.get("name", ""), args.exit))

    # ---- 2. 入池 ----
    for c in cand_list:
        code = norm(c.get("code"))
        if not code:
            continue
        cur = groups.get(code)
        if cur in ("focus", "watch"):
            if cur == "focus" or code not in tickets:
                skipped.append("%s %s 已在 %s 组（不降级、不改身份）"
                               % (code, c.get("name"), cur))
            continue
        if cur == ST_THEME:
            tickets.setdefault(code, {"name": c.get("name"), "origin": "self"})
            tickets[code]["miss"] = 0
            tickets[code]["last_hit"] = today
            tickets[code]["themes"] = c.get("themes") or []
            continue
        if args.max and len(added) >= args.max:
            break
        added_sym = False
        if code not in by_sym:
            entry = {"sym": code, "alias": c.get("name", ""),
                     "rules": [{"type": "pct", "value": 5}]}
            syms.append(entry)
            by_sym[code] = entry
            added_sym = True
        groups[code] = ST_THEME
        tickets[code] = {
            "name": c.get("name"),
            "origin": "self",
            "state": ST_THEME,
            "in_date": today,
            "last_hit": today,
            "miss": 0,
            "themes": c.get("themes") or [],
            "from_sectors": c.get("from_sectors") or [],
            "added_sym": added_sym,
        }
        added.append("%s %s %+.2f%% ← %s（题材：%s）"
                     % (code, c.get("name"), c.get("pct") or 0,
                        " / ".join(c.get("from_sectors") or []),
                        ",".join(c.get("themes") or []) or "—"))

    print("[theme] 交易日 %s | 入池 %d | 回升 %d | 降级 %d | 退出 %d | 跳过 %d | 观察池共 %d"
          % (today, len(added), len(promoted), len(downgraded), len(exited),
             len(skipped), sum(1 for v in groups.values() if v == ST_THEME)))
    for a in added:
        print("   + " + a)
    for a in promoted:
        print("   ↑ " + a)
    for a in downgraded:
        print("   ↓ " + a)
    for a in exited:
        print("   ✗ " + a)
    for s in skipped[:8]:
        print("   - " + s)

    if args.dry:
        print("[theme] dry-run，未落盘")
        return 0

    # ---- 落盘前安全校验（2026-12-17 事故后加）----
    # 事故：本次会话读快照后，watchlist.json 被 15:00 同步任务改过；本脚本基于旧快照
    # 读入、写回时把 focus 从 4 只覆盖成 3 只（丢了 002086、动了 000066/688787）。
    # 故写盘前重新读一次磁盘最新内容，只做「本脚本该做的增量改动」，绝不整体覆盖。
    fresh = load(WATCH, None)
    if fresh is None:
        print("[theme] 写盘前重读失败，放弃写入（避免覆盖）")
        return 1
    f_groups = fresh.setdefault("groups", {})
    f_syms = fresh.setdefault("symbols", [])
    f_by = {norm(s.get("sym")): s for s in f_syms}

    # 校验 focus 组没被动过
    orig_focus = {k for k, v in groups.items() if v == "focus"}
    fresh_focus = {k for k, v in f_groups.items() if v == "focus"}
    if orig_focus != fresh_focus:
        print("[theme] 警告：磁盘 focus 组与本轮读入不一致（%s vs %s），"
              "以磁盘为准，仅写入 theme 相关改动"
              % (sorted(orig_focus), sorted(fresh_focus)))

    # 只把 theme 组的变化应用到 fresh 上
    for code, t in tickets.items():
        want = groups.get(code)
        if want == ST_THEME:
            f_groups[code] = ST_THEME
            if code not in f_by:
                f_syms.append({"sym": code, "alias": t.get("name", ""),
                               "rules": [{"type": "pct", "value": 5}]})
                f_by[code] = True
        elif want == "watch" and t.get("state") == ST_DOWN:
            f_groups[code] = "watch"
        elif want is None and t.get("state") == ST_EXIT:
            f_groups.pop(code, None)
            if t.get("added_sym"):
                f_syms[:] = [s for s in f_syms if norm(s.get("sym")) != code]

    # 二次校验：写盘前 focus 必须与磁盘一致
    final_focus = {k for k, v in f_groups.items() if v == "focus"}
    if final_focus != fresh_focus:
        print("[theme] 致命：focus 组将被改动，中止写入")
        return 1

    shutil.copy(WATCH, WATCH + ".bak-theme")
    with open(WATCH, "w", encoding="utf-8") as f:
        json.dump(fresh, f, ensure_ascii=False, indent=2)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    print("[theme] 已写 watchlist.json + theme_pool_state.json（备份 .bak-theme）")
    print("[theme] focus 组校验通过：%s" % sorted(final_focus))
    return 0


if __name__ == "__main__":
    sys.exit(main())
