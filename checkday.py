#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""收盘后只读核查：11-12 三项实测的取证脚本。

只读 alert.log / push_state.json / sync.log / alert-out.json，不写任何生产文件，
不改规则、不发消息、不碰 Gitee。跑法：

    python checkday.py
    python checkday.py --date 2026-11-12

三个关注点（对应台账待办「11-12 三项实测」）：

1. 六路并发是否真在 40 秒量级
   run.bat 每轮打两条带时间戳的行：
       [<星期> <日期> <时刻>] start session=
       [<星期> <日期> <时刻>] alert.py rc=<n>
   两者之差就是这一轮的真实耗时（含下载脚本 + 判定）。
   为什么耗时能替代 errors：alert.py 里 judge_one 单只抛异常只记 errors、
   进程仍返回 0，所以 rc 看不出问题；但如果 321 只全都抛异常（例如旧 surge.py
   缺 VOLUP_SLOTS_MIN），每只都在 gate 阶段就返回、不会去拉 K 线，
   整轮会塌到几秒。正常的 10:00 半小时时点要拉近千次 K 线，40 秒量级。
   所以「耗时正常 + 有信号」就等价于「判定阶段真的跑过了」。

2. 推送量 vs PushPlus 免费版 200 条/天
   push_state.json 的 sent 是当天已成功发送的去重键（代码|规则），
   与 alert.log 里 [push] 行数交叉核对；重点是**有没有失败重试**
   （失败不落盘 → 下一分钟重发，是超额连锁的唯一先兆）。

3. 动态池是否被 15:05 的 AShareSync-Daily 顺带刷新
   看 sync.log 的 `dynamic pool:` 一行，应为 `committed` / `skip: already up to date`，
   不应是 `skipped: <异常>`。
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))

# [周三 2026/11/11 19:58:31.16] start session=
LINE = re.compile(r"^\[([^\]]*)\]\s*(.*)$")
STAMP = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?")

# 半小时时点（判定最重、也是最该盯的几轮）
HOT_SLOTS = ("10:00", "10:30", "11:00", "13:30", "14:00", "14:30", "15:00")


def read_text(path):
    if not os.path.exists(path):
        return None
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def parse_rounds(log_text):
    """把 alert.log 切成一轮一轮，返回 [{day, start, end, rc, dur}]。

    兼容旧格式（没有 start session 行）：只有 alert.py rc 的轮次记为孤立点。
    """
    rounds = []
    pending = None
    for raw in (log_text or "").split("\n"):
        m = LINE.match(raw.rstrip("\r"))
        if not m:
            continue
        inside, msg = m.group(1), m.group(2).strip()
        s = STAMP.search(inside)
        if not s:
            continue
        y, mo, d, hh, mi, ss, frac = s.groups()
        micro = int((frac or "0").ljust(6, "0")[:6])
        try:
            ts = datetime(int(y), int(mo), int(d), int(hh), int(mi), int(ss), micro)
        except ValueError:
            continue
        day = "%04d-%02d-%02d" % (int(y), int(mo), int(d))

        if msg.startswith("start session"):
            pending = {"day": day, "start": ts, "end": None, "rc": None}
        elif msg.startswith("alert.py rc="):
            rc_txt = msg.split("=", 1)[1].strip() or "?"
            if pending is not None:
                pending["end"] = ts
                pending["rc"] = rc_txt
                rounds.append(pending)
                pending = None
            else:
                rounds.append({"day": day, "start": None, "end": ts, "rc": rc_txt})
    if pending is not None:                 # 最后一轮没有 rc 行（被杀/仍在跑）
        pending["rc"] = "NO_RC"
        rounds.append(pending)
    for r in rounds:
        if r["start"] and r["end"]:
            r["dur"] = round((r["end"] - r["start"]).total_seconds(), 1)
        else:
            r["dur"] = None
    return rounds


def fmt_runs(rounds):
    """把连续轮次折成 [起, 止] 时段，便于人读。"""
    if not rounds:
        return "（无）"
    days = sorted({r["day"] for r in rounds})
    out = []
    for day in days:
        ts = sorted(r["start"] or r["end"] for r in rounds if r["day"] == day)
        out.append("%s %s ~ %s（%d 轮）" % (day, ts[0].strftime("%H:%M"), ts[-1].strftime("%H:%M"), len(ts)))
    return "；".join(out)


def pct(sorted_vals, q):
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, int(round((len(sorted_vals) - 1) * q))))
    return sorted_vals[i]


def main():
    ap = argparse.ArgumentParser(description="收盘后只读核查（11-12 三项实测）")
    ap.add_argument("--date", default="", help="只看某天，默认取日志里最后一天")
    ap.add_argument("--dir", default=HERE, help="部署目录，默认脚本所在目录")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    d = args.dir
    log = read_text(os.path.join(d, "alert.log")) or ""
    rounds = parse_rounds(log)

    days = sorted({r["day"] for r in rounds})
    day = args.date or (days[-1] if days else "")
    today = [r for r in rounds if r["day"] == day]

    warn = sum(1 for l in log.split("\n") if "WARN" in l)
    err = sum(1 for l in log.split("\n") if "ERROR" in l)
    stale = sum(1 for l in log.split("\n") if "STALE" in l)
    rollback = sum(1 for l in log.split("\n") if "rolled back" in l)

    push_lines = [l for l in log.split("\n") if "[push]" in l]
    push_kind = Counter()
    for l in push_lines:
        if "skip" in l:
            push_kind["skip"] += 1
        elif "成功" in l or "sent" in l.lower():
            push_kind["sent"] += 1
        else:
            push_kind["other"] += 1
    push_rc = [l for l in log.split("\n") if "push.py rc=" in l]
    push_rc_bad = [l for l in push_rc if not re.search(r"rc=0\b", l)]

    # 上报量
    state_path = os.path.join(d, "push_state.json")
    sent_keys, state_day = [], ""
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            state_day = st.get("day", "")
            sent_keys = st.get("sent", []) or []
        except Exception as e:
            sent_keys = []
            state_day = "读取失败: %s" % e
    rule_counter = Counter(k.split("|")[1] if "|" in k else k for k in sent_keys)
    sym_counter = {k.split("|")[0] for k in sent_keys if "|" in k}

    # 末轮 errors（alert-out.json 每轮覆盖，只能拿到最后一轮）
    out_path = os.path.join(d, "alert-out.json")
    last_out = None
    if os.path.exists(out_path):
        try:
            with open(out_path, "r", encoding="utf-8") as f:
                o = json.load(f)
            last_out = {
                "ts": o.get("ts"),
                "day": o.get("day"),
                "skip": o.get("skip"),
                "error": o.get("error"),
                "focus": o.get("focus"),
                "signals": len(o.get("signals", []) or []),
                "errors": len(o.get("errors", []) or []),
                "err_kinds": dict(Counter(x.get("code") for x in (o.get("errors") or [])).most_common(5)),
                "rules": dict(Counter(s.get("rule") for s in (o.get("signals") or [])).most_common(8)),
            }
        except Exception as e:
            last_out = {"error": str(e)}

    # 动态池
    sync_log = read_text(os.path.join(d, "sync.log")) or ""
    pool_lines = [l.strip() for l in sync_log.split("\n") if "dynamic pool" in l]
    snap_lines = [l.strip() for l in sync_log.split("\n") if "snapshot" in l]

    # 只有落在交易时段内的轮次才具参考性：盘后轮次会被 alert.py 的时间闸门
    # 直接挡掉（只跑资金榜），几秒就跑完，拿它判读「偏快」是误判。
    def in_session(r):
        t = (r["start"] or r["end"]).strftime("%H:%M")
        return ("09:30" <= t <= "11:30") or ("13:00" <= t <= "15:01")

    today_session = [r for r in today if in_session(r)]
    off_session_only = bool(today) and not today_session

    # 耗时统计
    durs = sorted(r["dur"] for r in today if r["dur"] is not None)
    hot = {}
    for r in today:
        if r["dur"] is None:
            continue
        hm = (r["start"] or r["end"]).strftime("%H:%M")
        if hm in HOT_SLOTS:
            hot.setdefault(hm, []).append(r["dur"])

    slow = sorted((r for r in today if r["dur"] is not None), key=lambda x: -x["dur"])[:8]
    bad_rc = [r for r in today if r["rc"] not in ("0", None)]

    report = {
        "day": day,
        "days_in_log": days,
        "rounds": len(today),
        "rounds_in_session": len(today_session),
        "off_session_only": off_session_only,
        "span": fmt_runs(today),
        "duration": {
            "min": durs[0] if durs else None,
            "median": pct(durs, 0.5),
            "p90": pct(durs, 0.9),
            "max": durs[-1] if durs else None,
        },
        "hot_slots": {k: v for k, v in sorted(hot.items())},
        "slowest": [{"at": (r["start"] or r["end"]).strftime("%H:%M:%S"), "sec": r["dur"], "rc": r["rc"]}
                    for r in slow],
        "bad_rc_rounds": [{"at": (r["start"] or r["end"]).strftime("%H:%M:%S"), "rc": r["rc"]} for r in bad_rc],
        "log": {"warn": warn, "error": err, "stale": stale, "rolled_back": rollback},
        "push": {"lines": len(push_lines), "kinds": dict(push_kind),
                 "rc_lines": len(push_rc), "rc_nonzero": len(push_rc_bad),
                 "rc_nonzero_samples": push_rc_bad[:5]},
        "push_state": {"day": state_day, "sent": len(sent_keys), "symbols": len(sym_counter),
                       "rules": dict(rule_counter.most_common(10))},
        "last_alert_out": last_out,
        "dynamic_pool": {"lines": pool_lines[-3:], "snapshot": snap_lines[-2:]},
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    def yn(v):
        return "该数据不可用" if v is None else v

    print("=" * 66)
    print("A股盯盘 · 收盘后核查　日志日：%s" % (day or "（日志里没有带时间戳的轮次）"))
    print("=" * 66)
    print()
    print("【一】六路并发耗时")
    print("  轮次      : %s（其中交易时段内 %d 轮）" % (report["rounds"] or "0", report["rounds_in_session"]))
    print("  实际时段  : %s" % report["span"])
    du = report["duration"]
    print("  单轮耗时  : 最快 %s s ／ 中位 %s s ／ p90 %s s ／ 最慢 %s s"
          % (yn(du["min"]), yn(du["median"]), yn(du["p90"]), yn(du["max"])))
    if off_session_only:
        print("  判读      : 本次日志只有盘后轮次。alert.py 的时间闸门会直接挡掉判定"
              "（只跑资金榜），几秒跑完是正常的，**不能据此判断并发或 errors**。"
              "请在交易日盘后、或在盘中用 --force 才能测真实耗时。")
    else:
        # 判读基准只能用「半小时时点」那几轮：平时轮次只做 pct 这类廉价检查，
        # 只有 10:00 / 10:30 / ... 才真正把 321 只的日K、60minK 拉一遍。
        # 拿全天中位数判读会一直误报「偏快」。
        slot_vals = sorted(v for vs in hot.values() for v in vs) if hot else []
        probe = slot_vals or ([du["max"]] if du["max"] is not None else [])
        if not probe:
            print("  判读      : 该数据不可用")
        else:
            ref = pct(probe, 0.5)
            basis = "半小时时点中位" if slot_vals else "全天最慢一轮"
            if ref <= 15:
                verdict = ("偏快：%s 只要 %.1fs。321 只若都在 gate 阶段就抛异常"
                           "（例如旧 surge.py 缺常量），会不拉 K 线直接返回，"
                           "现象正是「快 + 无信号 + rc 仍为 0」，需查 errors" % (basis, ref))
            elif ref <= 60:
                verdict = "正常：%s %.1fs，40 秒量级，判定阶段确实在拉 K 线" % (basis, ref)
            elif ref <= 120:
                verdict = "偏慢：%s %.1fs，已接近 120 s 预算，留意被杀风险" % (basis, ref)
            else:
                verdict = "超时：%s %.1fs，整轮可能被杀、当轮信号全丢" % (basis, ref)
            print("  判读      : %s" % verdict)
    if hot:
        print("  半小时时点：")
        for k in sorted(hot):
            v = hot[k]
            print("    %s  轮次 %d  耗时 %s" % (k, len(v), ", ".join("%.1fs" % x for x in v)))
    else:
        print("  半小时时点：该数据不可用（当天日志没有落在 %s 的轮次）" % "/".join(HOT_SLOTS))
    if report["slowest"]:
        print("  最慢的几轮：")
        for s in report["slowest"][:5]:
            print("    %s  %6.1fs  rc=%s" % (s["at"], s["sec"], s["rc"]))
    if bad_rc:
        print("  ⚠ rc 非 0 的轮次：")
        for b in report["bad_rc_rounds"]:
            print("    %s  rc=%s" % (b["at"], b["rc"]))
    else:
        print("  rc 全部为 0（注意：rc=0 不代表 errors=0，见下）")
    print()

    print("【二】推送量 vs PushPlus 200 条/天")
    ps = report["push_state"]
    print("  push_state: day=%s  已推送 %d 条  涉及 %d 只" % (ps["day"] or "空", ps["sent"], ps["symbols"]))
    if ps["rules"]:
        print("  规则分布  : %s" % "，".join("%s×%d" % (k, v) for k, v in ps["rules"].items()))
    pu = report["push"]
    print("  alert.log : [push] 行 %d 条（%s），push.py rc 行 %d 条、其中非 0 %d 条"
          % (pu["lines"], "，".join("%s×%d" % (k, v) for k, v in pu["kinds"].items()) or "无",
             pu["rc_lines"], pu["rc_nonzero"]))
    if pu["rc_nonzero"]:
        print("  ⚠ 出现发送失败（失败不落盘 → 下一分钟重发，是超额连锁的先兆）：")
        for s in pu["rc_nonzero_samples"]:
            print("    %s" % s.strip()[:110])
    else:
        print("  未发现发送失败重试")
    print("  余量      : %s 条" % ("该数据不可用" if not ps["sent"] else (200 - ps["sent"])))
    print()

    print("【三】动态池（15:05 AShareSync-Daily）")
    if pool_lines:
        for l in pool_lines[-3:]:
            print("  %s" % l)
    else:
        print("  该数据不可用：sync.log 里没有 dynamic pool 一行")
    if snap_lines:
        print("  台账刷新  : %s" % snap_lines[-1])
    print()

    print("【四】判定健康度（alert-out.json 末轮，每轮覆盖只能拿最后一轮）")
    if last_out and last_out.get("skip"):
        print("  时间 %s  本轮被时间闸门跳过（skip=%s），不带判定结果"
              % (last_out.get("ts"), last_out.get("skip")))
        print("  → 说明末轮是盘后最后一轮；盘中各轮的 errors 已被覆盖，只能靠【一】的耗时间接判读")
    elif last_out and last_out.get("error"):
        print("  时间 %s  配置读取失败：%s" % (last_out.get("ts"), last_out.get("error")))
    elif last_out and last_out.get("focus") is not None:
        print("  时间 %s  聚焦 %s 只  信号 %d 条  失败 %d 条"
              % (last_out["ts"], last_out["focus"], last_out["signals"], last_out["errors"]))
        if last_out["errors"]:
            print("  ⚠ 失败类型: %s" % last_out["err_kinds"])
        if last_out["rules"]:
            print("  信号规则  : %s" % "，".join("%s×%d" % (k, v) for k, v in last_out["rules"].items()))
    else:
        print("  该数据不可用")
    print()

    print("【五】日志健康")
    lg = report["log"]
    print("  WARN %d ／ ERROR %d ／ STALE %d ／ 回滚 %d" % (lg["warn"], lg["error"], lg["stale"], lg["rolled_back"]))
    if lg["rolled_back"]:
        print("  ⚠ 出现过成对回滚：说明某次下载的新代码 import 失败，已自动退回上一份，需查 fetch.err")
    print()
    print("提示：11-12 三项实测若全部正常，才可删除 alert.py.bak-1111 / surge.py.bak-1111")
    return 0


if __name__ == "__main__":
    sys.exit(main())
