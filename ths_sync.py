#!/usr/bin/env python3
"""同花顺自选股每日同步检测（方案①：只报变动清单，等用户确认后才改 aistocks 配置）。

数据源：新版同花顺客户端登录后，自选股落在
  C:\\同花顺软件\\同花顺\\mx_<账号>\\SelfStockInfo.json
字段：C=代码 M=市场 P=加自选价 T=加自选日期(YYYYMMDD)
每次增删/云同步都会重写该文件，靠 mtime 变化触发 diff 意义不大，
直接做全量集合对比：当前清单 vs 上次快照。

本脚本分工（沿用 alert.py / push.py 的分层习惯）：
  ths_sync.py  检测 + 渲染 + 投递三合一（自选股变动频率低，不拆文件）
  快照落 data/ths_zxg_snapshot.json；待确认变动落 data/ths_zxg_pending.json

用法：
  python ths_sync.py init           # 建立基线快照（首次 / 手动重置）
  python ths_sync.py check          # 对比 + 报告；有变动则更新快照、写 pending
  python ths_sync.py check --push   # 同上，且把报告推微信
  python ths_sync.py check --dry    # 只对比打印，不动快照不推送（测试用）
  python ths_sync.py status         # 查看未确认的 pending 变动
  python ths_sync.py clear          # 用户确认后清掉 pending

铁律：本脚本永不自动改 watchlist.json / 远端配置，改配置必须用户在会话里确认。
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
THS_DIR = r"C:\同花顺软件\同花顺"
SNAP_FILE = os.path.join(HERE, "data", "ths_zxg_snapshot.json")
PEND_FILE = os.path.join(HERE, "data", "ths_zxg_pending.json")
TOKEN_FILE = os.path.join(HERE, "push_token.txt")


def find_self_stock_json():
    """在 THS_DIR 下找 mx_*/SelfStockInfo.json，返回最新修改的一个。"""
    best = None
    best_mtime = -1
    if not os.path.isdir(THS_DIR):
        return None, "THS not installed: %s" % THS_DIR
    for name in os.listdir(THS_DIR):
        if not name.startswith("mx_"):
            continue
        p = os.path.join(THS_DIR, name, "SelfStockInfo.json")
        if os.path.isfile(p):
            mt = os.path.getmtime(p)
            if mt > best_mtime:
                best, best_mtime = p, mt
    if best is None:
        return None, "no mx_*/SelfStockInfo.json (client not run/logged in?)"
    return best, None


def load_current():
    path, err = find_self_stock_json()
    if err:
        return None, err
    with open(path, "rb") as f:
        raw = f.read()
    try:
        items = json.loads(raw.decode("utf-8-sig"))
    except ValueError as e:
        return None, "bad json: %s" % e
    cur = {}
    for x in items:
        if not isinstance(x, dict) or "C" not in x:
            continue
        cur[(x["C"], x.get("M", ""))] = {
            "C": x["C"], "M": x.get("M", ""), "P": x.get("P", ""), "T": x.get("T", ""),
        }
    return {"path": path, "mtime": os.path.getmtime(path), "items": cur}, None


def load_snapshot():
    if not os.path.exists(SNAP_FILE):
        return None
    try:
        with open(SNAP_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    items = {}
    for x in data.get("items", []):
        items[(x["C"], x.get("M", ""))] = x
    return items


def save_snapshot(src):
    os.makedirs(os.path.dirname(SNAP_FILE), exist_ok=True)
    data = {
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": list(src["items"].values()),
    }
    tmp = SNAP_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, SNAP_FILE)


# ---------- 分类与取名 ----------

M_LABEL = {"17": "沪A", "22": "沪A", "33": "深A", "35": "深A", "19": "深A",
           "36": "场内基金", "20": "场内基金", "177": "港股", "16": "指数",
           "66": "特殊", "88": "指数", "65": "期货", "UCXF": "外盘"}


def classify(code, m):
    if code.startswith("HK"):
        return "港股"
    if code in ("lh2701", "jd2612") or m == "66":
        return "特殊"
    if not re.fullmatch(r"\d{6}", code or ""):
        return M_LABEL.get(m, "其他")
    if code.startswith(("11", "12")):
        return "可转债"
    if code.startswith(("51", "56", "58", "15", "16", "50")):
        return "场内基金"
    if m in ("17", "22"):
        return "沪A"
    if m in ("33", "35", "19"):
        return "深A"
    return M_LABEL.get(m, "其他")


def fetch_names(entries):
    """给变动条目取证券简称。A股/ETF走腾讯行情；港股走 hk 前缀；取不到就空。"""
    want = {}
    for e in entries:
        c, m = e["C"], e.get("M", "")
        if re.fullmatch(r"\d{6}", c or ""):
            if c.startswith(("5", "6")) or m in ("17", "22", "20"):
                want[c] = "sh" + c
            else:
                want[c] = "sz" + c
        elif c.startswith("HK") and c[2:].isdigit():
            want[c] = "hk" + c[2:].zfill(5)
    if not want:
        return {}
    names = {}
    codes = list(want.values())
    for i in range(0, len(codes), 50):
        batch = ",".join(codes[i:i + 50])
        try:
            req = urllib.request.Request(
                "http://qt.gtimg.cn/q=" + batch,
                headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=10).read().decode("gbk", "ignore")
        except Exception:
            continue
        for line in raw.split(";"):
            line = line.strip()
            if "=" not in line or "~" not in line:
                continue
            key = line.split("=")[0].strip().replace("v_", "")
            parts = line.split("~")
            if len(parts) > 1:
                names[key] = parts[1]
    out = {}
    for c, key in want.items():
        out[c] = names.get(key, "")
    return out


def render(added, removed, total, cat_count):
    """渲染推送文本（纯文本，微信友好）。"""
    lines = []
    day = datetime.now().strftime("%m-%d %H:%M")
    lines.append("【同花顺自选股变动】%s" % day)
    if added:
        lines.append("＋ 新增 %d 只：" % len(added))
        for e in added:
            nm = e.get("name") or "-"
            t = e.get("T", "")
            td = "%s-%s-%s" % (t[:4], t[4:6], t[6:8]) if len(t) == 8 else t
            lines.append("  %s %s (%s)%s" % (e["C"], nm, e["cat"],
                                             " 加自选日" + td if td else ""))
    if removed:
        lines.append("－ 移除 %d 只：" % len(removed))
        for e in removed:
            nm = e.get("name") or "-"
            lines.append("  %s %s (%s)" % (e["C"], nm, e["cat"]))
    lines.append("当前共 %d 只：%s" % (total, " / ".join(
        "%s%d" % (k, v) for k, v in sorted(cat_count.items(), key=lambda kv: -kv[1]))))
    lines.append("（变动清单待你确认后，我再改 aistocks 配置）")
    return "\n".join(lines)


def send(token, title, content, timeout=12):
    if token.startswith("SCT"):
        url = "https://sctapi.ftqq.com/%s.send" % token
        body = json.dumps({"title": title, "desp": content}).encode()
    else:
        url = "https://www.pushplus.plus/send"
        body = json.dumps({"token": token, "title": title,
                           "content": content, "template": "txt"}).encode()
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "ignore")
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw[:200]}


def diff_report(cur, snap_items, dry=False, push=False):
    cur_items = cur["items"]
    added_keys = [k for k in cur_items if k not in snap_items]
    removed_keys = [k for k in snap_items if k not in cur_items]
    if not added_keys and not removed_keys:
        print("今日无变化（共 %d 只）" % len(cur_items))
        return

    added = [dict(cur_items[k]) for k in added_keys]
    removed = [dict(snap_items[k]) for k in removed_keys]
    for e in added + removed:
        e["cat"] = classify(e["C"], e["M"])
    names = fetch_names(added + removed)
    for e in added + removed:
        e["name"] = names.get(e["C"], "")

    cats = {}
    for e in cur_items.values():
        c = classify(e["C"], e["M"])
        cats[c] = cats.get(c, 0) + 1

    text = render(added, removed, len(cur_items), cats)
    print(text)

    if dry:
        return

    # 更新快照（推过就不再重复报）
    save_snapshot(cur)
    # pending 只记变动，等用户确认
    pend = {
        "reported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "added": [{"C": e["C"], "M": e["M"], "T": e["T"], "name": e.get("name", ""),
                   "cat": e["cat"]} for e in added],
        "removed": [{"C": e["C"], "M": e["M"], "T": e["T"], "name": e.get("name", ""),
                     "cat": e["cat"]} for e in removed],
    }
    os.makedirs(os.path.dirname(PEND_FILE), exist_ok=True)
    tmp = PEND_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pend, f, ensure_ascii=False)
    os.replace(tmp, PEND_FILE)

    if push:
        token = ""
        if os.path.exists(TOKEN_FILE):
            token = open(TOKEN_FILE, encoding="utf-8").read().strip()
        if token:
            try:
                r = send(token, "同花顺自选股有变动，待确认", text)
                print("[push] %s" % json.dumps(r, ensure_ascii=False)[:120])
            except Exception as ex:
                print("[push] FAILED: %s" % ex)
        else:
            print("[push] no token, skipped")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    dry = "--dry" in sys.argv
    push = "--push" in sys.argv

    if cmd == "init":
        cur, err = load_current()
        if err:
            sys.exit("init failed: " + err)
        save_snapshot(cur)
        print("snapshot saved: %d entries (mtime %s)" % (
            len(cur["items"]), datetime.fromtimestamp(cur["mtime"])))
        return

    if cmd == "status":
        if os.path.exists(PEND_FILE):
            with open(PEND_FILE, encoding="utf-8") as f:
                print(json.dumps(json.load(f), ensure_ascii=False, indent=1))
        else:
            print("no pending changes")
        return

    if cmd == "clear":
        if os.path.exists(PEND_FILE):
            os.remove(PEND_FILE)
            print("pending cleared")
        else:
            print("no pending changes")
        return

    if cmd == "check":
        cur, err = load_current()
        if err:
            sys.exit("check failed: " + err)
        snap = load_snapshot()
        if snap is None:
            print("no snapshot yet, run 'init' first — auto-init now")
            save_snapshot(cur)
            print("snapshot saved: %d entries" % len(cur["items"]))
            return
        diff_report(cur, snap, dry=dry, push=push)
        return

    sys.exit("unknown command: %s" % cmd)


if __name__ == "__main__":
    main()
