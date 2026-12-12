#!/usr/bin/env python3
"""持仓驱动股池同步：券商对账单 → focus 组（买入入池 / 清仓 T+3 降级）。

分工（沿用本机 push.py 的做法：本文件只在本机，不进 Gitee）：
  数据入口  D:\\ashare-watchdog\\inbox\\   券商导出的对账单/交割单丢这里
  成交台账  data\\trades_ledger.json     全量成交（按行指纹去重，只追加）
  持仓状态  data\\positions.json         由台账重算，纯函数、幂等
  远端配置  Gitee contents API → watchlist.json 的 groups

规则
  1. 某代码累计持仓 0 → >0，建仓日 = 该笔成交日
  2. 持仓 >0 → 0，清仓日 = 该笔成交日，其后第 3 个交易日降级
  3. 清仓后又在 3 个交易日内买回 → 取消待移除，恢复在池
  4. 新买入 → groups 置 "focus"，symbols 缺条目时补默认 pct 5 规则
  5. 清仓满 3 个交易日 → focus 降级为 "watch"（不删除，保留观察）

交易日历取自腾讯上证指数日 K，节假日自动跳过，无需维护节假日表。
T+3 用「清仓日之后已走过的交易日数」判定，不依赖未来日历，清仓当天也不会算错。

用法
  python position_sync.py import                 # 扫描 inbox 并入台账
  python position_sync.py status                 # 持仓明细 + 移除倒计时
  python position_sync.py plan                   # 只算要改什么，不写文件
  python position_sync.py apply --dry            # 打印变更，不提交
  python position_sync.py apply --push           # 提交 Gitee 并推微信回执

安全阀
  --limit N（默认 5）单轮最多新增 N 只，超出只报告不写入。
  提交前重新取 sha，避免并发覆盖；任一步失败即退出，不留半截状态。
"""
import base64
import csv
import hashlib
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.join(HERE, "inbox")
PROCESSED = os.path.join(INBOX, "processed")
LEDGER = os.path.join(HERE, "data", "trades_ledger.json")
POS_FILE = os.path.join(HERE, "data", "positions.json")
CAL_FILE = os.path.join(HERE, "data", "trading_days.json")
TOKEN_FILE = os.path.join(HERE, "gitee_token.txt")
TOKEN_PUSH = os.path.join(HERE, "push_token.txt")

REPO = "neko-quant/aistocks"
PATH = "watchlist.json"
API = "https://api.gitcode.com/api/v5/repos/%s/contents/%s" % (REPO, PATH)

DEFAULT_RULE = [{"type": "pct", "value": 5}]


# ---------------------------------------------------------------- 交易日历
def fetch_trading_days(count=160):
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
           "?param=sh000001,day,,,%d,qfq" % count)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
    data = json.loads(raw)["data"]["sh000001"]
    arr = data.get("day") or data.get("qfqday") or []
    days = sorted({r[0] for r in arr if r and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[0])})
    if not days:
        raise RuntimeError("empty trading calendar")
    return days


def trading_days():
    """升序交易日列表；网络失败退回本地缓存。"""
    if os.path.exists(CAL_FILE):
        try:
            with open(CAL_FILE, encoding="utf-8") as f:
                cached = json.load(f)["days"]
            last = datetime.strptime(cached[-1], "%Y-%m-%d")
            if cached and (datetime.now() - last).days < 3:
                return cached
        except (OSError, ValueError, KeyError, IndexError):
            pass
    try:
        days = fetch_trading_days()
    except Exception as ex:
        if os.path.exists(CAL_FILE):
            sys.stderr.write("[warn] 日历拉取失败(%s)，用缓存\n" % ex)
            with open(CAL_FILE, encoding="utf-8") as f:
                return json.load(f)["days"]
        raise
    os.makedirs(os.path.dirname(CAL_FILE), exist_ok=True)
    tmp = CAL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "days": days}, f, ensure_ascii=False)
    os.replace(tmp, CAL_FILE)
    return days


def elapsed_trading_days(clear_date, days, today):
    """清仓日之后已经走过几个交易日（含 today）。不依赖未来日历。"""
    return len([d for d in days if clear_date < d <= today])


def shift_trading_day(day, n, days):
    """day 之后第 n 个交易日；只用于展示预计日期，超出日历就返回空。"""
    if day not in days:
        later = [d for d in days if d > day]
        if not later:
            return ""
        day = later[0]
    i = days.index(day)
    return days[i + n] if i + n < len(days) else ""


# ---------------------------------------------------------------- 对账单解析
DATE_RE = re.compile(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})")

H_DATE = ("成交日期", "发生日期", "交易日期", "成交时间", "日期")
H_CODE = ("证券代码", "股票代码", "代码")
H_NAME = ("证券名称", "股票名称", "名称")
H_SIDE = ("买卖标志", "买卖方向", "委托方向", "业务名称", "操作", "摘要", "买卖")
H_QTY = ("成交数量", "成交股数", "发生数量", "数量")
H_PRICE = ("成交均价", "成交价格", "成交价", "价格")


def _norm(s):
    return re.sub(r"[\s\"'　]", "", str(s or "")).strip()


def _pick(header, candidates):
    for c in candidates:
        for i, h in enumerate(header):
            if h == c:
                return i
    for c in candidates:
        for i, h in enumerate(header):
            if c in h:
                return i
    return -1


def _rows_from_text(text):
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return []
    sample = "\n".join(lines[:5])
    for delim in ("\t", ",", ";"):
        if sample.count(delim) >= 2:
            return [r for r in csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)]
    return [re.split(r"\s{2,}", l.strip()) for l in lines]


def _rows_from_html(text):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)
        cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ") for c in cells]
        if cells:
            rows.append([_norm(c) for c in cells])
    return rows


def _rows_from_xlsx(path):
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "ignore")
            for si in re.findall(r"<si>(.*?)</si>", xml, re.S):
                shared.append(_norm("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S))))
        sheets = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
        if not sheets:
            return []
        xml = z.read(sheets[0]).decode("utf-8", "ignore")
        rows = []
        for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
            cells = []
            for attrs, body in re.findall(r"<c\b([^>]*)>(.*?)</c>", row, re.S):
                v = re.search(r"<v>(.*?)</v>", body, re.S)
                if not v:
                    it = re.search(r"<is>.*?<t[^>]*>(.*?)</t>", body, re.S)
                    cells.append(_norm(it.group(1)) if it else "")
                    continue
                val = v.group(1)
                if 't="s"' in attrs:
                    try:
                        val = shared[int(val)]
                    except (ValueError, IndexError):
                        pass
                cells.append(_norm(val))
            if any(cells):
                rows.append(cells)
        return rows


def parse_statement(path):
    """解析单个对账单 → [{date, code, name, side, qty, price}]"""
    fn = os.path.basename(path)
    with open(path, "rb") as f:
        head = f.read(8)
    if head[:2] == b"PK":
        rows = _rows_from_xlsx(path)
    else:
        with open(path, "rb") as f:
            blob = f.read()
        if blob[:4] == b"\xd0\xcf\x11\xe0":
            raise RuntimeError("%s 是二进制 .xls，请在客户端另存为 CSV 再放入 inbox" % fn)
        text = None
        for enc in ("utf-8-sig", "gbk", "utf-16"):
            try:
                text = blob.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise RuntimeError("%s 编码无法识别" % fn)
        low = text.lower()
        rows = _rows_from_html(text) if ("<tr" in low or "<table" in low) else _rows_from_text(text)

    hi = ci = ni = si = qi = pi = -1
    for i, r in enumerate(rows[:30]):
        r = [_norm(x) for x in r]
        c, q = _pick(r, H_CODE), _pick(r, H_QTY)
        if c >= 0 and q >= 0:
            hi, ci, qi = i, c, q
            ni, si, pi = _pick(r, H_NAME), _pick(r, H_SIDE), _pick(r, H_PRICE)
            break
    if hi < 0:
        raise RuntimeError("%s 未找到表头（需含「证券代码」与「成交数量」）" % fn)

    out = []
    for r in rows[hi + 1:]:
        if len(r) <= max(ci, qi):
            continue
        code = re.sub(r"\D", "", r[ci] or "")
        if len(code) != 6:
            continue
        side_raw = r[si] if 0 <= si < len(r) else ""
        if "撤" in side_raw or "废" in side_raw:
            continue
        if "买" in side_raw:
            side = "B"
        elif "卖" in side_raw:
            side = "S"
        else:
            continue
        try:
            qty = abs(float(re.sub(r"[^\d.]", "", r[qi]) or 0))
        except ValueError:
            continue
        if qty <= 0:
            continue
        price = 0.0
        if 0 <= pi < len(r):
            try:
                price = float(re.sub(r"[^\d.]", "", r[pi]) or 0)
            except ValueError:
                price = 0.0
        src = r[0] if r and DATE_RE.search(r[0] or "") else " ".join(r)
        m = DATE_RE.search(src or "")
        if not m:
            continue
        out.append({
            "date": "%s-%s-%s" % m.groups(), "code": code,
            "name": _norm(r[ni]) if 0 <= ni < len(r) else "",
            "side": side, "qty": qty, "price": price,
        })
    return out


# ---------------------------------------------------------------- 台账
def load_ledger():
    if not os.path.exists(LEDGER):
        return []
    with open(LEDGER, encoding="utf-8") as f:
        return json.load(f).get("trades", [])


def save_ledger(trades):
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "trades": trades}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LEDGER)


def fp(t, seq=0):
    raw = "%s|%s|%s|%s|%s|%d" % (t["date"], t["code"], t["side"], t["qty"], t["price"], seq)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def cmd_import():
    os.makedirs(INBOX, exist_ok=True)
    files = [f for f in sorted(os.listdir(INBOX))
             if os.path.isfile(os.path.join(INBOX, f))
             and os.path.splitext(f)[1].lower() in (".csv", ".txt", ".xls", ".xlsx", ".tsv")]
    if not files:
        print("inbox 为空：把券商对账单/交割单放到 %s" % INBOX)
        return 0

    trades = load_ledger()
    seen = {t.get("id") or fp(t) for t in trades}
    added_total, ok_files = 0, []
    for fn in files:
        p = os.path.join(INBOX, fn)
        try:
            rows = parse_statement(p)
        except Exception as ex:
            print("[skip] %s → %s" % (fn, ex))
            continue
        # 同一文件内「同日同价同量」的多笔部分成交，用出现序号区分，避免互相误去重
        occ, new = {}, 0
        for t in rows:
            key = (t["date"], t["code"], t["side"], t["qty"], t["price"])
            seq = occ.get(key, 0)
            occ[key] = seq + 1
            h = fp(t, seq)
            if h in seen:
                continue
            t["id"] = h
            t["src"] = fn
            trades.append(t)
            seen.add(h)
            new += 1
        added_total += new
        ok_files.append(fn)
        print("[ok] %s → %d 笔，新增 %d 笔" % (fn, len(rows), new))

    if added_total:
        save_ledger(trades)
    os.makedirs(PROCESSED, exist_ok=True)
    for fn in ok_files:
        os.replace(os.path.join(INBOX, fn), os.path.join(PROCESSED, fn))
    print("台账共 %d 笔（本轮新增 %d）；已归档到 inbox/processed/" % (len(trades), added_total))
    return 0


# ---------------------------------------------------------------- 持仓重算
def build_positions(trades, days):
    """按日期重放成交 → 每只票的持仓与清仓倒计时。纯函数、幂等。"""
    trades = sorted(trades, key=lambda t: (t["date"], t.get("id", "")))
    pos = {}
    for t in trades:
        p = pos.setdefault(t["code"], {"code": t["code"], "name": "", "qty": 0.0,
                                       "open_date": "", "last_trade": "", "clear_date": ""})
        if t.get("name"):
            p["name"] = t["name"]
        p["last_trade"] = t["date"]
        if t["side"] == "B":
            if p["qty"] <= 0:
                p["open_date"] = t["date"]
                p["clear_date"] = ""
            p["qty"] += t["qty"]
        else:
            p["qty"] -= t["qty"]
            if p["qty"] <= 1e-6:
                p["qty"] = 0.0
                p["clear_date"] = t["date"]

    today = datetime.now().strftime("%Y-%m-%d")
    for p in pos.values():
        if p["qty"] > 0:
            p["status"] = "持仓"
            p["elapsed"] = 0
            p["remove_due"] = ""
        elif p["clear_date"]:
            p["status"] = "已清仓"
            p["elapsed"] = elapsed_trading_days(p["clear_date"], days, today)
            p["remove_due"] = shift_trading_day(p["clear_date"], 3, days)
        else:
            p["status"] = "无持仓"
            p["elapsed"] = 0
            p["remove_due"] = ""
    return pos


def save_positions(pos):
    os.makedirs(os.path.dirname(POS_FILE), exist_ok=True)
    tmp = POS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "positions": pos}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, POS_FILE)


def refresh_positions(trades=None):
    if trades is None:
        trades = load_ledger()
    pos = build_positions(trades, trading_days())
    save_positions(pos)
    return pos


# ---------------------------------------------------------------- 远端配置
def gitee_get():
    token = open(TOKEN_FILE, encoding="utf-8").read().strip()
    url = "%s?access_token=%s" % (API, urllib.parse.quote(token))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    d = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
    return d["sha"], base64.b64decode(d["content"]).decode("utf-8")


def gitee_put(content, sha, message):
    token = open(TOKEN_FILE, encoding="utf-8").read().strip()
    body = json.dumps({
        "access_token": token,
        "content": base64.b64encode(content.encode("utf-8")).decode(),
        "sha": sha,
        "message": message,
    }).encode()
    req = urllib.request.Request(
        API, data=body, method="PUT",
        headers={"Content-Type": "application/json;charset=UTF-8",
                 "User-Agent": "Mozilla/5.0"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read().decode())


def send_wechat(title, content, timeout=12):
    """复用 push_token.txt（PushPlus / Server酱都认）。失败不影响主流程。"""
    if not os.path.exists(TOKEN_PUSH):
        return "no token"
    token = open(TOKEN_PUSH, encoding="utf-8").read().strip()
    if not token:
        return "empty token"
    try:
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
            return r.read().decode("utf-8", "ignore")[:120]
    except Exception as ex:
        return "FAILED: %s" % ex


def build_plan(pos, groups, days):
    today = datetime.now().strftime("%Y-%m-%d")
    to_add, to_demote, waiting = [], [], []
    for c, p in sorted(pos.items()):
        cur = groups.get(c)
        if p["qty"] > 0 and cur != "focus":
            to_add.append(p)
        elif p["qty"] == 0 and p.get("clear_date"):
            elapsed = elapsed_trading_days(p["clear_date"], days, today)
            if elapsed >= 3:
                if cur == "focus":
                    to_demote.append(p)
            else:
                waiting.append(p)
    return to_add, to_demote, waiting


def apply_plan(payload, to_add, to_demote, message, dry, limit, push=False):
    data = json.loads(payload)
    groups = data.setdefault("groups", {})
    symbols = data.setdefault("symbols", [])
    sym_by = {s.get("sym"): s for s in symbols}

    capped, overflow = to_add[:limit], to_add[limit:]

    for p in capped:
        c = p["code"]
        groups[c] = "focus"
        if c not in sym_by:
            s = {"sym": c, "alias": p.get("name") or c,
                 "rules": [dict(r) for r in DEFAULT_RULE]}
            symbols.append(s)
            sym_by[c] = s
        elif not sym_by[c].get("alias"):
            sym_by[c]["alias"] = p.get("name") or c

    for p in to_demote:
        groups[p["code"]] = "watch"

    if not capped and not to_demote:
        print("配置无需改动。")
        return 0, ""

    new_payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    print("—— groups 变更 ——")
    for p in capped:
        print("  + %s %s → focus（建仓 %s）" % (p["code"], p.get("name", ""), p["open_date"]))
    for p in to_demote:
        print("  ~ %s %s → watch（清仓 %s，已满 3 个交易日）"
              % (p["code"], p.get("name", ""), p["clear_date"]))
    if overflow:
        print("  ! 另有 %d 只超出单轮上限(%d)未写入，待确认：%s"
              % (len(overflow), limit, ", ".join(x["code"] for x in overflow)))

    if dry:
        print("\n[dry] 不提交。原 %d 字符 → 新 %d 字符" % (len(payload), len(new_payload)))
        return 0, new_payload

    sha, _ = gitee_get()
    r = gitee_put(new_payload, sha, message)
    commit = (r.get("commit") or {}).get("sha", "?")[:10]
    print("[gitee] committed: %s" % commit)

    if push:
        day = datetime.now().strftime("%m-%d %H:%M")
        lines = ["【股池持仓同步】%s" % day]
        if capped:
            lines.append("加入 focus %d 只：" % len(capped))
            for x in capped:
                lines.append("  + %s %s（建仓 %s）"
                             % (x["code"], x.get("name", ""), x["open_date"]))
        if to_demote:
            lines.append("降级 watch %d 只：" % len(to_demote))
            for x in to_demote:
                lines.append("  - %s %s（清仓 %s，已满 3 个交易日）"
                             % (x["code"], x.get("name", ""), x["clear_date"]))
        if overflow:
            lines.append("超限未写入 %d 只：%s"
                         % (len(overflow), ", ".join(x["code"] for x in overflow)))
        lines.append("commit %s" % commit)
        print("[push] %s" % send_wechat("股池已同步", "\n".join(lines)))

    return 1, new_payload


# ---------------------------------------------------------------- 命令
def cmd_status():
    trades = load_ledger()
    if not trades:
        print("台账为空，先跑 import")
        return 0
    pos = refresh_positions(trades)
    days = trading_days()
    today = datetime.now().strftime("%Y-%m-%d")
    hold = [p for p in pos.values() if p["qty"] > 0]
    clear = [p for p in pos.values() if p["qty"] == 0 and p.get("clear_date")]
    print("持仓 %d 只 / 已清仓 %d 只（基准日 %s）" % (len(hold), len(clear), today))
    print("\n%-8s %-10s %10s %-12s %-12s %s"
          % ("代码", "名称", "持仓", "建仓日", "清仓日", "移除"))
    for p in sorted(pos.values(), key=lambda x: (x["qty"] <= 0, x["code"])):
        if p["qty"] > 0:
            flag = "持仓中"
        elif p.get("clear_date"):
            e = p.get("elapsed", 0)
            flag = ("已满 3 个交易日 → 降级 watch" if e >= 3
                    else "还有 %d 个交易日" % (3 - e))
        else:
            flag = "-"
        print("%-8s %-10s %10.0f %-12s %-12s %s"
              % (p["code"], (p.get("name") or "")[:8], p["qty"],
                 p.get("open_date", ""), p.get("clear_date", ""), flag))
    return 0


def cmd_plan(do_apply=False, dry=False, limit=5, push=False):
    trades = load_ledger()
    if not trades:
        print("台账为空，先跑 import")
        return 0
    days = trading_days()
    pos = refresh_positions(trades)

    sha, payload = gitee_get()
    groups = json.loads(payload).get("groups", {})
    to_add, to_demote, waiting = build_plan(pos, groups, days)

    print("远端 %s（sha %s）" % (PATH, sha[:8]))
    print("待加入 focus %d 只 / 待降级 %d 只 / 倒计时中 %d 只"
          % (len(to_add), len(to_demote), len(waiting)))
    for p in waiting:
        print("  · %s %s 清仓 %s → 已过 %d/3 个交易日"
              % (p["code"], p.get("name", ""), p["clear_date"], p.get("elapsed", 0)))

    if not do_apply:
        for p in to_add:
            print("  + 待加 %s %s" % (p["code"], p.get("name", "")))
        for p in to_demote:
            print("  ~ 待降 %s %s" % (p["code"], p.get("name", "")))
        return 0

    msg = "chore(watchlist): 持仓同步 %s 新增%d 降级%d" % (
        datetime.now().strftime("%Y-%m-%d"), len(to_add[:limit]), len(to_demote))
    apply_plan(payload, to_add, to_demote, msg, dry, limit, push)
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    dry = "--dry" in sys.argv
    push = "--push" in sys.argv
    limit = 5
    if "--limit" in sys.argv:
        try:
            limit = int(sys.argv[sys.argv.index("--limit") + 1])
        except (ValueError, IndexError):
            sys.exit("--limit 需要一个整数")

    if cmd == "import":
        return cmd_import()
    if cmd == "status":
        return cmd_status()
    if cmd == "plan":
        return cmd_plan(False, dry, limit, push)
    if cmd == "apply":
        return cmd_plan(True, dry, limit, push)
    sys.exit("unknown command: %s" % cmd)


if __name__ == "__main__":
    sys.exit(main())
