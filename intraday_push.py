# -*- coding: utf-8 -*-
"""
盘中简报「强信号突破」微信推送 (intraday_push.py)  2026-12-04 上线

定位：本机投递层，只读 intraday.py 的产物 q.json，**不参与自举、不推远端**。
      intraday.py 带 sha256 指纹锁，改它要推远端+改两条任务指纹；本脚本独立，
      任务在简报渲染后多调一步即可，失败静默降级，绝不影响简报主体。

强信号口径（与简报渲染规则第6条一致）：
      一个信号里 types 同时含 vwap_hold（放量上穿均价线站稳≥15分钟）
      和 momentum（近25分钟涨≥2%且量能≥1.8倍）——双信号共振才推。
      单信号不推（简报正文里照常讲，只是不单独打扰微信）。

范围：q.json 的 signals 全部候选池（自选 + 全市场成交额前100），与简报一致。

去重：状态文件 data/intraday_push_state.json 记 {day, pushed:[sym,...]}，
      同一只股当日只推一次（10:10 推过，14:10 不再重复）。跨天自动重置。

推送：复用 push_token.txt（PushPlus / Server酱），与 A股/美股/海外同通道。

用法：
  python intraday_push.py                       # 读 q.json，有强信号则推
  python intraday_push.py --from other.json     # 指定产物文件
  python intraday_push.py --dry                 # 只打印不推送、不写状态
  python intraday_push.py --reset               # 清空当日去重状态
"""
import os
import sys
import json
import urllib.request
from datetime import datetime

from push import resolve_names, log_history   # 复用投递层名字兜底 + 推送留痕

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
Q_FILE = os.path.join(HERE, "q.json")
STATE_FILE = os.path.join(DATA_DIR, "intraday_push_state.json")
LOG_FILE = os.path.join(DATA_DIR, "intraday_push.log")
TOKEN_FILE = os.path.join(HERE, "push_token.txt")


def log(msg):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def load_state(day):
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
        if st.get("day") == day:
            return st   # 当日状态复用；跨日才重置
    except Exception:
        pass
    return {"day": day, "pushed": []}


def save_state(st):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def is_strong(sig):
    types = set(sig.get("types") or [])
    return "vwap_hold" in types and "momentum" in types


def render(strong, day, t):
    """微信友好纯文本，一行一只有理有据。"""
    lines = ["【A股强信号突破】%s %s" % (day, t.strftime("%H:%M"))]
    for s in strong:
        parts = []
        if s.get("hold") and s.get("vr"):
            parts.append("放量上穿均价线站稳%s分钟(量比%s倍)" % (
                s["hold"] * 5, s["vr"]))
        if s.get("ret5") is not None and s.get("vol_ratio"):
            parts.append("近25分钟涨%s%%(量能%s倍)" % (s["ret5"], s["vol_ratio"]))
        why = "＋".join(parts) if parts else "双量价信号共振"
        code = s.get("sym", "-")
        code = code[2:] if code[:2] in ("sh", "sz", "bj") else code  # 去交易所前缀
        lines.append("%s(%s) %.2f %+.2f%% ｜%s" % (
            s.get("name", "-"), code,
            s.get("price", 0), s.get("pct", 0), why))
    lines.append("双信号共振 · 仅为公开行情统计，不构成投资建议")
    return "\n".join(lines)


def send(token, title, content, timeout=12):
    if token.startswith("SCT"):
        url = "https://sctapi.ftqq.com/%s.send" % token
        body = json.dumps({"title": title, "desp": content}).encode()
    else:
        url = "https://www.pushplus.plus/send"
        body = json.dumps({"token": token, "title": title,
                           "content": content, "template": "txt"}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "ignore")
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:200]}


def main():
    args = sys.argv[1:]
    dry = "--dry" in args
    if "--reset" in args:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
        print("state reset:", STATE_FILE)
        return 0

    qpath = Q_FILE
    if "--from" in args:
        i = args.index("--from")
        if i + 1 < len(args):
            qpath = args[i + 1]

    # 静默降级：产物缺失/坏 JSON/非交易时段都不报错、不推
    try:
        with open(qpath, encoding="utf-8") as f:
            q = json.load(f)
    except Exception as e:
        log("skip: q.json unavailable %s" % type(e).__name__)
        print("[push] skip: q.json unavailable")
        return 0
    if q.get("skip") or q.get("error"):
        log("skip: %s" % (q.get("skip") or q.get("error")))
        print("[push] skip:", q.get("skip") or q.get("error"))
        return 0

    day = q.get("day") or datetime.now().strftime("%Y-%m-%d")
    signals = q.get("signals") or []
    strong = [s for s in signals if is_strong(s)]
    if not strong:
        print("[push] 无强信号（单信号 %d 条，不推）" % len(signals))
        return 0

    st = load_state(day)
    fresh = [s for s in strong if s.get("sym") not in st["pushed"]]
    if not fresh:
        print("[push] 强信号 %d 条均当日已推，跳过" % len(strong))
        return 0

    resolve_names(fresh)          # 名字兜底：上游 name 缺失/为代码时补证券简称
    title = "强信号突破 %s · %d只" % (day[5:], len(fresh))
    content = render(fresh, day, datetime.now())
    print(content)

    if dry:
        print("[push] --dry 不推送、不写状态")
        return 0

    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
        resp = send(token, title, content)
        log("PUSH %s -> %s" % (title, str(resp)[:120]))
        print("[push] sent:", str(resp)[:120])
    except Exception as e:
        log("PUSH FAIL %s %s" % (type(e).__name__, str(e)[:80]))
        print("[push] FAIL:", type(e).__name__)
        return 0  # 推送失败不留状态，下一轮可重试

    log_history(fresh, day)        # 真实推送留痕（与 A 股告警同一文件）
    st["pushed"].extend(s.get("sym") for s in fresh if s.get("sym"))
    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
