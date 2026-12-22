# -*- coding: utf-8 -*-
"""题材候选池：把「行情侧已经看见的主线」回灌成「决策侧能用的名单」。

背景（2026-12-17 雪球大V分析发现的缺口）：
  data/sector.json 已经算出「信息安全」当日 +4.08% 排名第 1、top3 = 绿盟/电科网安/任子行；
  data/theme_state.json 已经记录「网络安全」从 12-10 第 18 名爬到 12-17 第 3 名。
  但 watchlist.json（328 只）里这条主线的票一只都没有，focus 只有 4 只且与主线零交集。
  根因：板块排名 → 成分股之间没有回灌通道，rank_delta/top3 算了但没人读。

本脚本只做「提示」，不动 watchlist.json：
  输出 data/candidates.json = 在涨但不在池的清单。
  是否入池由人工决定（focus 组手工维护的铁律不变）。

用法：
  python candidate.py              # 跑一轮，写 data/candidates.json
  python candidate.py --print      # 同时打印到终端
  python candidate.py --days 5     # 题材爬升观察窗口（默认 5 个交易日）

筛选口径（两条独立信号，取并集）：
  A. 题材榜爬升：theme_state.json 近 N 日内，题材连续爬升且最新排名进入前 20
  B. 板块强度：sector.json 中 rank <= 5 或 rank_delta >= 10
  候选股 = 上述板块的 top3 成分股 ∪ 题材榜命中题材的板块成分股（题材榜本身只有排名没有成分股，
           故题材侧只用于「提示主线是什么」，个股仍从板块库取）

排除：
  - 已在 watchlist.json 里的票（无论哪个组）
  - ST / 退市风险股（名称含 ST）
"""
import argparse
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = os.path.join(HERE, "watchlist.json")
SECTOR = os.path.join(HERE, "data", "sector.json")
THEME = os.path.join(HERE, "data", "theme_state.json")
OUT = os.path.join(HERE, "data", "candidates.json")

# 题材榜命中关键词 → 映射到板块库里的板块名（题材榜 288 个题材名，板块库 157 个板块名，
# 两套命名不通用，需要人工维护这张对照表；未命中的题材只提示不进个股筛选）
THEME_TO_SECTOR = {
    # 注意：映射必须「板块确实承载该题材」才算。2026-12-17 首版把「通信安全」也映射到
    # 「5G概念」，导致美格智能/日海智能/中恒电气这类 5G 票被误判成安全主线票，
    # 已移除——5G 概念 ≠ 通信安全。
    "AI安全": ["信息安全", "国产软件"],
    "网络安全": ["信息安全"],
    "通信安全": ["信息安全"],
    "量子科技信息": ["信息安全"],
    "华为昇腾": ["华为概念", "国产软件"],
    "华为鸿蒙": ["华为鸿蒙"],
    "华为海思概念": ["华为海思"],
    "华为具身智能": ["机器人概念", "华为概念"],
    "人形机器人": ["机器人概念"],
    "小米机器人": ["机器人概念"],
    "智元机器人": ["机器人概念"],
    "物理AI": ["机器人概念"],
    "AI智能体": ["国产软件"],
    "端侧AI概念": ["消费电子", "国产软件"],
    "AI视觉": ["国产软件"],
    "AI算力基建": ["国产软件"],
    "半导体材料": ["半导体", "芯片"],
    "光刻机": ["半导体"],
    "数字货币概念": ["数字货币"],
    "跨境支付": ["跨境支付"],
    "稳定币": ["数字货币"],
    "数据要素": ["数据要素"],
    "数字政务": ["国产软件"],
    "旅游": ["旅游"],
    "冰雪旅游概念": ["旅游"],
    "复苏消费概念": ["旅游", "食品饮料"],
    "新消费": ["食品饮料"],
    "国潮消费": ["食品饮料"],
    "服务消费概念": ["旅游", "食品饮料"],
    "电力": ["电力"],
    "欧洲电力基建概念": ["电力"],
    "华为储能": ["储能"],
    "机器人出口管制": ["机器人概念"],
    "赛力斯机器人": ["机器人概念", "华为汽车"],
    "大疆扫地机器人": ["机器人概念"],
    "优必选机器人": ["机器人概念"],
    "外骨骼机器人": ["机器人概念"],
    "AGV机器人概念": ["机器人概念"],
    "机器人部队": ["机器人概念"],
}

TOP_RANK = 5          # 板块排名进入前 N 视为强
RANK_DELTA = 10       # 板块排名跃升 >= N 视为异动
DELTA_RANK_CAP = 30   # 跃升类必须同时进前 N，过滤「从 150 爬到 140」这类噪声
THEME_TOP = 20        # 题材榜进入前 N 才算主线


def load(p, default=None):
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def norm(code):
    """统一成 6 位数字代码。"""
    c = str(code or "").strip().upper()
    for p in ("SH", "SZ", "BJ"):
        if c.startswith(p):
            c = c[len(p):]
    return c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=5, help="题材爬升观察窗口（交易日数）")
    ap.add_argument("--print", dest="do_print", action="store_true", help="同时打印到终端")
    args = ap.parse_args()

    watch = load(WATCH, {}) or {}
    sector = load(SECTOR, {}) or {}
    theme = load(THEME, {}) or {}

    ours = {norm(s.get("sym")) for s in watch.get("symbols", [])}
    groups = watch.get("groups", {}) or {}

    sectors = sector.get("sectors") or []
    sec_by_name = {s.get("name"): s for s in sectors}
    sector_date = sector.get("date", "")

    # ---- A. 题材榜爬升 ----
    # 口径：题材主线 = 最新排名进前 THEME_TOP，且相对窗口起点有净爬升。
    # 不要求「逐日单调」——真实主线常先深蹲再爆发（通信安全 12-11→12-17 是
    # 182→231→160→75→1，中途 182→231 属短暂恶化，但整体从 182 爬到第 1，
    # 若按单调递增筛会把这条最典型的主线漏掉）。故只判净爬升 + 最新一日在改善。
    days = theme.get("days") or {}
    day_keys = sorted(days.keys())
    win = day_keys[-args.days:] if day_keys else []
    climbing = []
    if len(win) >= 2:
        for name in set().union(*[set(days.get(d, {}).keys()) for d in win]):
            seq = [days.get(d, {}).get(name) for d in win]
            if seq[-1] is None or seq[-1] > THEME_TOP:
                continue
            first = next((r for r in seq if r is not None), None)
            if first is None:
                continue
            climb = first - seq[-1]
            if climb <= 0:
                continue
            # 最新一日必须仍在改善或持平（排除「冲高后回落到前 20」的假主线）
            prev = seq[-2]
            improving = prev is None or seq[-1] <= prev
            if not improving:
                continue
            climbing.append({
                "theme": name,
                "rank_now": seq[-1],
                "rank_window_start": first,
                "climb": climb,
                "series": seq,
            })
    climbing.sort(key=lambda x: (-x["climb"], x["rank_now"]))

    # ---- B. 板块强度 ----
    # rank_delta>=10 单独用会把大量「从第 150 名爬到第 140 名」的噪声捞进来
    # （实测 12-17 命中 65 个板块，候选股 32 只，等于没筛选）。
    # 故跃升类必须同时满足「进入前 50」，即「既在往上走、也已经挤进前列」。
    strong = []
    for s in sectors:
        rk = s.get("rank")
        dl = s.get("rank_delta")
        hit_rank = rk is not None and rk <= TOP_RANK
        hit_delta = (dl is not None and dl >= RANK_DELTA
                     and rk is not None and rk <= DELTA_RANK_CAP)
        if hit_rank or hit_delta:
            strong.append({
                "name": s.get("name"),
                "code": s.get("code"),
                "pct": s.get("pct"),
                "rank": rk,
                "rank_prev": s.get("rank_prev"),
                "rank_delta": dl,
                "pattern": s.get("pattern"),
                "pct5": s.get("pct5"),
                "pct20": s.get("pct20"),
                "why": ("排名进前%d" % TOP_RANK) if hit_rank
                       else ("跃升%d位且进前%d" % (dl, DELTA_RANK_CAP)),
                "top3": s.get("top3") or [],
            })
    strong.sort(key=lambda x: (x["rank"] if x["rank"] is not None else 999))

    # 题材命中的板块也算强（即使板块自身排名没进前 5）
    theme_sector_names = set()
    for c in climbing:
        for sn in THEME_TO_SECTOR.get(c["theme"], []):
            if sn in sec_by_name:
                theme_sector_names.add(sn)

    strong_names = {s["name"] for s in strong}
    extra = []
    for sn in sorted(theme_sector_names - strong_names):
        s = sec_by_name[sn]
        extra.append({
            "name": sn,
            "code": s.get("code"),
            "pct": s.get("pct"),
            "rank": s.get("rank"),
            "rank_prev": s.get("rank_prev"),
            "rank_delta": s.get("rank_delta"),
            "pattern": s.get("pattern"),
            "pct5": s.get("pct5"),
            "pct20": s.get("pct20"),
            "why": "题材榜主线映射",
            "top3": s.get("top3") or [],
        })

    all_strong = strong + extra

    # ---- 汇总候选股 ----
    # is_mainline 口径（2026-12-17 用户拍板）：该票所在板块是否被「题材榜主线题材」映射到。
    # 注意不能只看板块的 why 字段——「信息安全」今天既满足 rank<=5（why=排名进前5），
    # 又被 AI安全/网络安全/量子科技信息 映射到，但 why 只有前者，会导致主线票漏判为 0。
    # 正确做法：先算出「被主线题材映射到的板块集合」，再看该票的 from_sectors 是否与之相交。
    mainline_sector_names = set()
    for c in climbing:
        for sn in THEME_TO_SECTOR.get(c["theme"], []):
            if sn in sec_by_name:
                mainline_sector_names.add(sn)

    cand = {}
    for s in all_strong:
        for t in s.get("top3") or []:
            code = norm(t.get("code"))
            name = t.get("name") or ""
            if not code or code in ours:
                continue
            if "ST" in name.upper():
                continue
            e = cand.setdefault(code, {
                "code": code,
                "name": name,
                "pct": t.get("pct"),
                "from_sectors": [],
                "reasons": [],
                "is_mainline": False,
                "themes": [],
            })
            if s["name"] not in e["from_sectors"]:
                e["from_sectors"].append(s["name"])
            why = s.get("why") or ""
            r = "%s（%s，%s）" % (s["name"], why, "板块排名%s" % s.get("rank"))
            if r not in e["reasons"]:
                e["reasons"].append(r)

    # 给主线票补上它对应的题材名，便于推送时说明「为什么进池」
    sector_to_themes = {}
    for c in climbing:
        for sn in THEME_TO_SECTOR.get(c["theme"], []):
            sector_to_themes.setdefault(sn, []).append(c["theme"])
    for e in cand.values():
        th = []
        for sn in e["from_sectors"]:
            for t in sector_to_themes.get(sn, []):
                if t not in th:
                    th.append(t)
        e["themes"] = th
        e["is_mainline"] = any(sn in mainline_sector_names for sn in e["from_sectors"])

    # 题材榜主线名单（提示用，无成分股）
    theme_main = [c for c in climbing if c["rank_now"] <= THEME_TOP]

    result = {
        "schema": 1,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sector_date": sector_date,
        "theme_window": win,
        "note": "提示清单，不自动入池。watchlist.json 的 focus 组仍由人工维护。",
        "params": {
            "top_rank": TOP_RANK,
            "rank_delta": RANK_DELTA,
            "theme_top": THEME_TOP,
            "days": args.days,
        },
        "theme_mainlines": theme_main,
        "strong_sectors": all_strong,
        "candidates": sorted(cand.values(), key=lambda x: -(x.get("pct") or 0)),
        "stats": {
            "watchlist_total": len(ours),
            "strong_sector_count": len(all_strong),
            "theme_mainline_count": len(theme_main),
            "candidate_count": len(cand),
            "mainline_candidate_count": sum(1 for v in cand.values() if v.get("is_mainline")),
        },
    }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("[candidate] 板块日期 %s | 强势板块 %d | 题材主线 %d | 候选股 %d（池内 %d 只）"
          % (sector_date, len(all_strong), len(theme_main), len(cand), len(ours)))
    if args.do_print:
        if theme_main:
            print("  题材主线：")
            for c in theme_main[:8]:
                print("    %-14s 第%-3s 名（窗口内爬升 %d）" % (c["theme"], c["rank_now"], c["climb"]))
        print("  强势板块：")
        for s in all_strong[:8]:
            print("    %-12s %+.2f%%  排名%-3s (%s)" % (s["name"], s.get("pct") or 0, s.get("rank"), s.get("why")))
        print("  候选股（不在池内）：")
        for c in result["candidates"][:20]:
            mark = "★主线" if c.get("is_mainline") else "     "
            print("    %s %s %-8s %+.2f%%  ← %s%s"
                  % (mark, c["code"], c["name"], c.get("pct") or 0,
                     " / ".join(c["from_sectors"]),
                     ("  题材:" + ",".join(c["themes"])) if c.get("themes") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
