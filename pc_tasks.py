# -*- coding: utf-8 -*-
"""Windows Task Scheduler entrypoints for pure local A-share scripts.

Usage:
    python pc_tasks.py open       # 09:26 first intraday data of the day
    python pc_tasks.py em_probe   # 15:50 eastmoney push2 availability probe

All output is appended to data/pc_tasks.log so failures can be inspected
without a WorkBuddy session.
"""
import datetime
import json
import os
import subprocess
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "data", "pc_tasks.log")
PY = sys.executable


def log(msg):
    line = "%s %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def run(script, *args):
    cmd = [PY, os.path.join(HERE, script)] + list(args)
    log("$ " + " ".join(cmd))
    p = subprocess.run(cmd, cwd=HERE, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                       errors="replace")
    if p.stdout:
        log(p.stdout.rstrip())
    log("exit=%s" % p.returncode)
    return p.returncode


def load(path, default=None):
    try:
        with open(os.path.join(HERE, path), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def note(text):
    run("sync.py", "note", text)


def task_open():
    run("live_amt.py", "--breadth", "--print")
    run("sentiment_index.py", "--live")
    run("desk.py", "--intraday", "--print")
    amt = load("data/live_amt.json", {})
    desk = load("data/desk.json", {})
    today = datetime.date.today().isoformat()
    if amt.get("date") != today or desk.get("date") != today:
        log("WARN: data date mismatch (live_amt=%s desk=%s today=%s)" %
            (amt.get("date"), desk.get("date"), today))
        note("9:26 开盘首份数据：数据日期异常，未参与今日决策")
        return
    yi = amt.get("amount_yi")
    verdict = desk.get("verdict")
    note("9:26 开盘首份数据：成交额%s亿、结论%s" % (yi, verdict))
    log("DONE open: amount_yi=%s verdict=%s" % (yi, verdict))


def task_em_probe():
    run("em_probe.py")
    d = load("data/em_probe.json", {})
    streak = d.get("streak", {})
    days = d.get("days", {})
    today = datetime.date.today().isoformat()
    rec = days.get(today, {})
    def okflag(v):
        if isinstance(v, dict):
            return "OK" if v.get("ok") else "FAIL"
        return str(v)

    push2 = okflag(rec.get("push2", "?"))
    push2his = okflag(rec.get("push2his", "?"))
    verdict = rec.get("verdict", "?")
    ok_days = streak.get("ok_days", 0)
    need = streak.get("need", 3)
    note("%s 东财探测：push2=%s push2his=%s verdict=%s 连续全通 %s 天（阈值 %s）" %
         (today, push2, push2his, verdict, ok_days, need))
    log("DONE em_probe: verdict=%s streak=%s" % (verdict, ok_days))


TASKS = {"open": task_open, "em_probe": task_em_probe}


def task_factor_snapshot():
    run("factor_snapshot.py", "--update", "--print")
    run("factor_system.py", "--layers")
    rows = 0
    try:
        with open(os.path.join(HERE, "data", "factor_snapshots.jsonl"), encoding="utf-8") as f:
            rows = sum(1 for line in f if line.strip())
    except Exception:
        pass
    note("盘后因子快照：%d 天，已更新" % rows)
    log("DONE factor_snapshot: rows=%d" % rows)


TASKS = {"open": task_open, "em_probe": task_em_probe,
         "factor_snapshot": task_factor_snapshot}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in TASKS:
        print("usage: python pc_tasks.py {%s}" % "|".join(TASKS))
        return 2
    log("=== task %s start ===" % sys.argv[1])
    try:
        TASKS[sys.argv[1]]()
    except Exception:
        log("ERROR:\n" + traceback.format_exc())
        return 1
    log("=== task %s end ===" % sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
