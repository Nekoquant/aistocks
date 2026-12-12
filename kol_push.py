# -*- coding: utf-8 -*-
"""大V动态投递层：读 kol-out.json，去重后推微信（复用 push.py 的 send）。

与 push.py 的关系：
  通道完全同一套（PushPlus / Server酱，token 都是 push_token.txt）
  但状态文件独立（kol_push_state.json），避免和盯盘 push_state.json 互相覆盖。
  去重键 = signal id（xueqiu:xxx / weibo:xxx），发送成功才落账。

用法：
  python kol_push.py              # 有内容才推
  python kol_push.py --dry-run    # 只打印
"""
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import push  # 同目录，复用 send() 与 token 读取

OUT = os.path.join(HERE, "kol-out.json")
STATE = os.path.join(HERE, "kol_push_state.json")
MAX_LINES = 12


def load_state(day):
    if os.path.exists(STATE):
        try:
            with open(STATE, encoding="utf-8") as f:
                old = json.load(f)
            if old.get("day") == day and isinstance(old.get("sent"), list):
                return old
        except (OSError, ValueError):
            pass
    return {"day": day, "sent": []}


def mark_sent(ids, day):
    st = load_state(day)
    st["sent"] = sorted(set(st["sent"]) | set(ids))[-2000:]
    try:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except OSError:
        pass


def build(signals):
    """标题优先带博主名（通知栏要能一眼看出是谁说的），正文单条截 150 字。"""
    kols = []
    for s in signals:
        n = s.get("kol")
        if n and n not in kols:
            kols.append(n)

    if len(signals) == 1:
        s = signals[0]
        head = (s.get("text") or "").replace("\n", " ")[:16]
        title = "%s：%s" % (s.get("kol", ""), head)
    else:
        shown = "、".join(kols[:2])
        if len(kols) > 2:
            shown += "等%d人" % len(kols)
        title = "%s · %d条" % (shown or "大V动态", len(signals))

    lines = []
    for s in signals[:MAX_LINES]:
        tag = "%s·%s" % (s.get("src", ""), s.get("kol", ""))
        body = (s.get("text") or "").strip()
        if len(body) > 150:
            body = body[:150] + "…"
        lines.append("【%s】%s" % (tag, body))
        lines.append("")
    lines.append("仅供盯盘参考，不构成投资建议。")
    return title, "\n".join(lines).strip()


def main():
    dry = "--dry-run" in sys.argv
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not os.path.exists(OUT):
        print("[kol-push] 无 kol-out.json，跳过")
        return 0
    try:
        data = json.load(open(OUT, encoding="utf-8"))
    except (OSError, ValueError) as e:
        print("[kol-push] 读取失败:", e)
        return 1

    signals = data.get("signals") or []
    if not signals:
        print("[kol-push] 无信号")
        return 0

    day = data.get("day") or datetime.now().strftime("%Y-%m-%d")
    st = load_state(day)
    sent = set(st["sent"])
    fresh = [s for s in signals if s.get("id") not in sent]
    if not fresh:
        print("[kol-push] 当日全部已推送，跳过")
        return 0

    title, content = build(fresh)
    if dry:
        print("[kol-push] dry-run")
        print("标题:", title)
        print(content)
        return 0

    token = push.load_token()
    if not token:
        print("[kol-push] 缺少 token")
        return 1

    try:
        resp = push.send(token, title, content)
    except Exception as e:
        print("[kol-push] 发送失败:", type(e).__name__, str(e)[:160])
        return 1

    code = resp.get("code", resp.get("errno"))
    ok = (code in (0, 200, "0", "200")) or resp.get("success") is True
    print("[kol-push]", "成功" if ok else "失败", json.dumps(resp, ensure_ascii=False)[:200])
    if ok:
        mark_sent([s.get("id") for s in fresh], day)   # 成功才记账，失败下轮重试
        try:
            os.remove(OUT)                              # 推完即清，避免重复捡起
        except OSError:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
