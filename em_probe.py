# -*- coding: utf-8 -*-
"""东财板块接口每日探测：判断 push2 / push2his 是否恢复。

背景（2026-12-09）：本机 IP 被东财板块专用域名掐断，板块列表（push2 clist）与
板块日K（push2his kline）直连、代理、浏览器三路全部失败，板块轮动只能降级。
synth 模式已用成分股合成顶上，本脚本负责每天试一次，连续成功到阈值后提示切回东财。

判定口径（与生产 sector_scan.py 一致）
  · 只测**直连**：push2 / push2his 不在 net_proxy 白名单里，生产也是直连，
    走代理测出来 502 没有参考意义。
  · push2  ：clist/get fs=m:90+t:3 返回 data.diff 非空
  · push2his：stock/kline/get secid=90.BK0475 返回 klines 非空

用法
  python em_probe.py            # 探测一次并落盘，打印结果
  python em_probe.py --json     # 只输出一行 JSON（给定时任务读）
  python em_probe.py --show     # 只看历史记录，不探测

输出 data/em_probe.json
  {schema, updated_at, days:{YYYY-MM-DD:{ts,push2:{ok,ms,rc},push2his:{...},verdict}},
   streak:{ok_days,last_ok,ready,need}}
"""
import argparse
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "em_probe.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
REF = "https://quote.eastmoney.com/"
UT2 = "bd1d9ddb04089700cf9c27f6f7426281"

KLINE_SECID = "90.BK0475"   # 银行板块，长期存在；探测只看能不能拿到 K 线
NEED_DAYS = 3               # 连续 3 天全通 → 可以切回东财


def log(msg):
    print("[probe] " + msg, flush=True)


def _curl(url, timeout=12):
    t0 = time.time()
    try:
        p = subprocess.run(
            ["curl", "-s", "--max-time", str(timeout), "--noproxy", "*",
             "-A", UA, "-H", "Referer: " + REF, url],
            capture_output=True, timeout=timeout + 6)
        body = p.stdout.decode("utf-8", "ignore")
        return body, p.returncode, int((time.time() - t0) * 1000)
    except Exception:  # noqa: BLE001
        return "", -1, int((time.time() - t0) * 1000)


def probe_push2():
    u = ("https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=3&po=1&np=1"
         "&ut=" + UT2 + "&fltt=2&invt=2&fid=f3&fs=m%3A90%2Bt%3A3"
         "&fields=f12,f14,f3")
    body, rc, ms = _curl(u)
    try:
        j = json.loads(body)
        diff = (j.get("data") or {}).get("diff") or []
        ok = len(diff) > 0
        return {"ok": ok, "ms": ms, "rc": rc, "n": len(diff),
                "note": "" if ok else "返回 diff 为空"}
    except Exception:  # noqa: BLE001
        return {"ok": False, "ms": ms, "rc": rc, "n": 0,
                "note": "空响应/解析失败"}


def probe_push2his():
    u = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=" + KLINE_SECID +
         "&fields1=f1,f2,f3&fields2=f51,f53&klt=101&fqt=1&lmt=3&end=20500101")
    body, rc, ms = _curl(u)
    try:
        j = json.loads(body)
        ks = ((j.get("data") or {}).get("klines")) or []
        ok = len(ks) > 0
        return {"ok": ok, "ms": ms, "rc": rc, "n": len(ks),
                "note": "" if ok else "返回 klines 为空"}
    except Exception:  # noqa: BLE001
        return {"ok": False, "ms": ms, "rc": rc, "n": 0,
                "note": "空响应/解析失败"}


def load_state():
    if not os.path.exists(OUT):
        return {"schema": 1, "days": {}}
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("days", {})
        return d
    except Exception:  # noqa: BLE001
        return {"schema": 1, "days": {}}


def compute_streak(days):
    """从最近一天往前数连续 verdict=ok 的天数（允许当天只测部分，按 ok 才算）。"""
    keys = sorted(days.keys(), reverse=True)
    ok_days, last_ok, run = 0, None, 0
    for k in keys:
        if days[k].get("verdict") == "ok":
            run += 1
            if last_ok is None:
                last_ok = k
        else:
            break
    ok_days = run
    return {"ok_days": ok_days, "last_ok": last_ok,
            "ready": ok_days >= NEED_DAYS, "need": NEED_DAYS}


def save(state):
    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="只输出一行 JSON")
    ap.add_argument("--show", action="store_true", help="只看历史，不探测")
    args = ap.parse_args()

    state = load_state()
    if args.show:
        days = state.get("days") or {}
        for k in sorted(days.keys()):
            r = days[k]
            print("%s  push2=%s  push2his=%s  → %s" % (
                k, "OK" if r["push2"]["ok"] else "FAIL",
                "OK" if r["push2his"]["ok"] else "FAIL", r.get("verdict")))
        print("连续全通 %d 天（需 %d）" % (
            compute_streak(days)["ok_days"], NEED_DAYS))
        return 0

    p2 = probe_push2()
    p2h = probe_push2his()
    verdict = "ok" if (p2["ok"] and p2h["ok"]) else (
        "partial" if (p2["ok"] or p2h["ok"]) else "fail")
    today = time.strftime("%Y-%m-%d")
    state.setdefault("days", {})[today] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "push2": p2, "push2his": p2h, "verdict": verdict,
    }
    keep = sorted(state["days"].keys())[-90:]
    state["days"] = {k: state["days"][k] for k in keep}
    state["schema"] = 1
    state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    streak = compute_streak(state["days"])
    state["streak"] = streak
    save(state)

    if args.json:
        print(json.dumps({"date": today, "push2": p2["ok"], "push2his": p2h["ok"],
                          "verdict": verdict, "streak": streak}, ensure_ascii=False))
        return 0

    log("%s  push2=%s(%dms)  push2his=%s(%dms)  → %s" % (
        today, "OK" if p2["ok"] else "FAIL", p2["ms"],
        "OK" if p2h["ok"] else "FAIL", p2h["ms"], verdict))
    if verdict != "ok":
        log("失败原因：push2=%s；push2his=%s" % (
            p2["note"] or "无", p2h["note"] or "无"))
    log("连续全通 %d 天（阈值 %d）%s" % (
        streak["ok_days"], NEED_DAYS,
        "→ 可以切回东财" if streak["ready"] else "→ 继续观察"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
