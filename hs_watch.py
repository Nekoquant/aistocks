#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会稽山 601579 盘中卖出信号监控（一次性任务，10:30 自动退出）

规则（任一触发即微信推送，附理由；同规则当日只推一次）：
  A 跌破均价线(VWAP) 且 5 分钟收不回
  B 跌破 27.20 短线支撑
  C 跌破昨收 26.64（日内涨幅被吞没）
  D 10:30 前换手 > 15% 且 价格 < 28（放量滞涨）
  E 自当日最高回落 >= 2% 且 换手 >= 12% 且 价格 < 28.5（高位放量回落/尖顶）

只做信号识别与提醒，不构成买卖指令。
用法：python hs_watch.py [--dry]   # --dry 只跑一轮、不真发
"""
import json
import os
import sys
import time
from datetime import datetime

HERE = r"D:\ashare-watchdog"
sys.path.insert(0, HERE)
import review as R
import push as P

CODE = "sh601579"
NAME = "会稽山"
INTERVAL = 20
STOP = (10, 30)
SUP1 = 27.20
PREV_CLOSE = 26.64
STATE = os.path.join(HERE, "data", "hs_watch_state.json")
LOG = os.path.join(HERE, "data", "hs_watch_log.txt")

RULE_DESC = {
    "A": "跌破均价线且5分钟未收回",
    "B": "跌破27.20短线支撑",
    "C": "跌破昨收26.64，日内涨幅被吞没",
    "D": "换手>15%而价格仍<28，放量滞涨",
    "E": "自最高回落≥2%且换手≥12%，高位放量回落",
}


def log(m):
    ts = datetime.now().strftime("%H:%M:%S")
    line = "[%s] %s" % (ts, m)
    print(line, flush=True)
    try:
        d = os.path.dirname(LOG)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"sent": {}, "vwap_break_at": None}


def save_state(st):
    try:
        d = os.path.dirname(STATE)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception as e:
        log("state save fail: %s" % e)


def main(dry=False):
    token = P.load_token()
    if not token and not dry:
        log("缺少 push token，无法推送（push_token.txt / PUSH_TOKEN）")
        return 2
    st = load_state()
    sent = st.setdefault("sent", {})
    log("监控启动 dry=%s 规则A-E %ds/轮 10:30退出 token=%s" % (dry, INTERVAL, "有" if token else "无"))
    while True:
        now = datetime.now()
        if (now.hour, now.minute) >= STOP:
            log("到达10:30，监控结束")
            break
        try:
            q = R.fetch_quotes([CODE]).get(CODE)
        except Exception as e:
            log("取数失败：%s" % e)
            time.sleep(INTERVAL)
            continue
        if not q:
            log("无行情数据")
            time.sleep(INTERVAL)
            continue
        price = q["price"]
        vol = q["volume"] or 0
        amt = q["amt"] or 0
        tover = q["turnover"]
        high = q["high"]
        vwap = (amt / (vol * 100.0)) if vol else 0.0

        hit = []
        # A 均价线破位且5分钟未收回
        if vwap and price < vwap * 0.999:
            if not st.get("vwap_break_at"):
                st["vwap_break_at"] = now.strftime("%H:%M:%S")
                log("跌破均价线 %.3f（现价%.2f），开始计时" % (vwap, price))
            else:
                try:
                    t0 = datetime.strptime(now.strftime("%Y-%m-%d ") + st["vwap_break_at"], "%Y-%m-%d %H:%M:%S")
                    if (now - t0).total_seconds() >= 300 and "A" not in sent:
                        hit.append("A")
                except Exception:
                    st["vwap_break_at"] = now.strftime("%H:%M:%S")
        else:
            if st.get("vwap_break_at"):
                log("收回均价线，计时清零")
            st["vwap_break_at"] = None

        if price < SUP1 and "B" not in sent:
            hit.append("B")
        if price < PREV_CLOSE and "C" not in sent:
            hit.append("C")
        if tover >= 15 and price < 28.0 and "D" not in sent:
            hit.append("D")
        if high and (high - price) / high >= 0.02 and tover >= 12 and price < 28.5 and "E" not in sent:
            hit.append("E")

        if hit:
            lines = ["会稽山 601579 卖出信号提醒（%s）" % now.strftime("%H:%M:%S"), ""]
            for r in hit:
                lines.append("· 触发【%s】%s" % (r, RULE_DESC[r]))
            lines += [
                "",
                "现价 %.2f  涨跌 %+.2f%%  均价线 %.3f" % (price, q["pct"], vwap),
                "日内最高 %.2f  换手 %.2f%%  成交额 %.2f亿" % (high, tover, amt / 1e8),
                "参照：昨收 26.64 / 支撑 27.20 / 涨停 29.30",
                "",
                "以上为盘中量价信号识别，不构成买卖指令。",
            ]
            content = "\n".join(lines)
            title = "【会稽山卖点】%s %s" % ("+".join(hit), now.strftime("%H:%M"))
            ok = True
            if dry:
                log("DRY 将推送：\n" + content)
            else:
                try:
                    resp = P.send(token, title, content)
                    log("已推送 %s -> %s" % (hit, str(resp)[:120]))
                except Exception as e:
                    log("推送失败：%s" % e)
                    ok = False
            if ok:
                for r in hit:
                    sent[r] = now.strftime("%H:%M:%S")
                save_state(st)

        st["last"] = {"t": now.strftime("%H:%M:%S"), "price": price,
                      "vwap": round(vwap, 3), "tover": tover, "high": high}
        save_state(st)
        log("心跳 价=%.2f 均价=%.3f 换手=%.2f%% 最高=%.2f" % (price, vwap, tover, high))

        if dry:
            break
        time.sleep(INTERVAL)

    # 收尾：告知监控已正常结束，便于确认进程存活、区分「没触发」与「断了」
    if not dry:
        last = st.get("last") or {}
        done = ["会稽山监控已于 %s 正常结束。" % datetime.now().strftime("%H:%M"), ""]
        if sent:
            done.append("期间触发并已提醒：" + "、".join("%s(%s)" % (r, sent[r]) for r in sorted(sent)))
        else:
            done.append("期间未触发任何卖出信号（A-E 均未满足）。")
        if last:
            done.append("最后快照 %s 价 %.2f 均价 %.3f 换手 %.2f%%" % (
                last.get("t", ""), last.get("price", 0), last.get("vwap", 0), last.get("tover", 0)))
        done.append("")
        done.append("仅信号识别，不构成买卖指令。")
        if token:
            try:
                P.send(token, "【会稽山监控结束】%s" % datetime.now().strftime("%H:%M"), "\n".join(done))
                log("已推送收尾通知")
            except Exception as e:
                log("收尾推送失败 %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main("--dry" in sys.argv))
