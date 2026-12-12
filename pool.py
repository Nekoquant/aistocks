#!/usr/bin/env python3
"""动态自选池生成器：昨日成交额 >= 10 亿 且 换手率 >= 1% 的 A 股。

生成 dynamic.json 并写回 Gitee。动态池独立于 watchlist.json 的手动自选，
由本脚本每天盘后跑一次（快照性质），供 alert.py 做资金异动榜单扫描。

用法：
    python3 pool.py              # 生成并写回 Gitee
    python3 pool.py --dry-run    # 只打印结果，不写
    python3 pool.py --show       # 打印远端 dynamic.json 概况
"""
import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

OWNER = "neko-quant"
REPO = "aistocks"
BRANCH = "master"
PATH = "dynamic.json"

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.expanduser("~/.aistocks/token")
LOCAL_TOKEN = os.path.join(HERE, "gitee_token.txt")  # PC 端 SYSTEM 身份读这个

API = f"https://api.gitcode.com/api/v5/repos/{OWNER}/{REPO}/contents/{PATH}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# 筛选阈值
MIN_AMOUNT = 1e9      # 成交额 >= 10 亿元
MIN_TURNOVER = 1.0    # 换手率 >= 1%

CLIST = ("https://push2.eastmoney.com/api/qt/clist/get?pn={pn}&pz=100&po=1&np=1"
         "&fltt=2&invt=2&fid=f6&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
         "&fields=f12,f14,f6,f8")

# 交易日判断：上证指数快照里带行情时间戳（如 20261111161427）。
# 非交易日腾讯返回的是上一交易日的时间戳，日期 != 今天 -> 不生成，
# 避免周末/节假日把 dynamic.json 的 day 写成非交易日、污染池子。
QUOTE_DAY = "https://qt.gtimg.cn/q=sh000001"

# 备用数据源：新浪全市场 A 股行情榜（按成交额降序，amount=元 / turnoverratio=%）。
# 东财 clist 盘后偶尔整体拒绝连接，此时用新浪兜底，避免当天池子缺更、次日滞后。
SINA_CLIST = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
              "Market_Center.getHQNodeData?page={pn}&num=100&sort=amount&asc=0"
              "&node=hs_a&symbol=&_s_r_a=page")


def die(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def load_token(required=True):
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if not tok and os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            tok = f.read().strip()
    if not tok and os.path.exists(LOCAL_TOKEN):
        with open(LOCAL_TOKEN, "r", encoding="utf-8") as f:
            tok = f.read().strip()
    if not tok and required:
        die("缺少 Gitee 令牌（GITEE_TOKEN / ~/.aistocks/token / gitee_token.txt）。")
    return tok


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def is_trading_today():
    """今天是否交易日。True / False；**取数失败返回 None**（与"确实非交易日"分开）。

    2026-11-13 复盘：原版异常一律返回 False，refresh() 于是把网络故障也写成
    "skip: not a trading day" —— 断更和节假日长得一模一样，日志里没人看得出。
    """
    import re
    try:
        req = urllib.request.Request(QUOTE_DAY, headers=UA)
        t = urllib.request.urlopen(req, timeout=10).read().decode("gbk", "ignore")
        m = re.search(r"~(\d{14})~", t) or re.search(r"\b(20\d{12})\b", t)
        if not m:
            return None
        return m.group(1)[:8] == datetime.now(CST).strftime("%Y%m%d")
    except Exception:
        return None


def refresh(force=False, day_override="", verbose=True):
    """盘后刷新动态池：用当日全天成交额/换手率生成，写回 Gitee 供次日盯盘。

    - 交易日守卫：非交易日且未 force -> 跳过（不写非交易日日期）。
    - 幂等：远端 day 已等于目标日且未 force -> 跳过（多触发源不重复提交）。
    - 写回走带 sha 的读-改-写，与 sync.py 台账提交互不冲突（不同文件）。
    - 任何失败都不抛到调用方，返回状态串，供 sync.py snapshot 降级记录。
    """
    today = day_override or datetime.now(CST).strftime("%Y-%m-%d")
    if not force and not day_override:
        trading = is_trading_today()
        if trading is None:
            # 与"今天休市"分开报：这条才是要人看的，前者是正常的。
            return "skip: trading-day check failed (quote unreachable)"
        if not trading:
            return "skip: not a trading day"
    try:
        token = load_token(required=False)
        # 2026-12-12：远端仓库被平台封禁后，写回必然失败。此时仍要能生成本地池子
        # （否则动态池彻底断供），所以无令牌/远端不可用都退化为「只写本地」。
        old = sha = None
        if token:
            try:
                old, sha = remote_get(token)
            except SystemExit:
                old = sha = None
        if old and old.get("day") == today and not force:
            return "skip: already up to date (%s)" % today
        local = load_local()
        if local and local.get("day") == today and not force and old is None:
            return "skip: local already up to date (%s)" % today
        codes, src = fetch_pool_any()
        if not codes:
            return "skip: empty pool (both data sources unavailable)"
        # source 落盘（2026-11-13 复盘）：11-12 走 sina 兜底 379 只、11-13 走
        # eastmoney 325 只，同一套阈值因源不同差 15%。以前源只写在 commit message 里，
        # 事后翻 dynamic.json 无法归因。alert.py 的 fetch_dynamic 只读 symbols，兼容。
        obj = {"day": today, "symbols": codes, "source": src}
        # 本机权威副本先落盘：远端写不进去（封禁/限流/无令牌）也不断供。
        saved = save_local(obj)
        if not token:
            msg = "local-only %s (%d symbols, source=%s) -> %s" % (
                today, len(codes), src, saved)
            if verbose:
                print(msg)
            return msg
        try:
            res = remote_put(token, obj, sha,
                             "pool: 动态自选池更新 %s（%d 只，源 %s）" % (today, len(codes), src))
        except SystemExit:
            msg = "local-only %s (%d symbols, source=%s) 远端写入失败(仓库不可用)" % (
                today, len(codes), src)
            if verbose:
                print(msg)
            return msg
        commit = (res.get("commit") or {}).get("sha") or ""
        msg = "updated %s (%d symbols, source=%s) %s" % (today, len(codes), src, commit[:8])
        if verbose:
            print(msg)
        return msg
    except SystemExit as e:
        return "error: %s" % e
    except Exception as e:
        return "error: %s: %s" % (type(e).__name__, e)


def _fetch_page(pn):
    """拉一页列表。返回 diff 列表；失败返回 None。"""
    u = CLIST.format(pn=pn)
    for _ in range(3):
        try:
            req = urllib.request.Request(u, headers={
                **UA, "Referer": "https://quote.eastmoney.com/"})
            with urllib.request.urlopen(req, timeout=15) as r:
                j = json.loads(r.read().decode("utf-8", "ignore"))
            return (j.get("data") or {}).get("diff") or []
        except Exception:
            continue
    return None


def fetch_pool():
    """拉全市场列表，筛出成交额>=10亿 且 换手率>=1% 的代码集合。"""
    codes = []
    fail_streak = 0
    for pn in range(1, 60):
        diff = _fetch_page(pn)
        if diff is None:
            fail_streak += 1
            if fail_streak >= 3:   # 连续 3 页失败，视为被限流，停止
                break
            continue
        fail_streak = 0
        stop = False
        for row in diff:
            amt = _f(row.get("f6"))
            turn = _f(row.get("f8"))
            if amt < MIN_AMOUNT:
                stop = True
                break
            if turn >= MIN_TURNOVER:
                codes.append(row.get("f12", ""))
        if stop:
            break
    return sorted(set(c for c in codes if c))


def fetch_pool_sina():
    """备用数据源：新浪全市场行情榜。按成交额降序翻页，跌破阈值即停。"""
    codes = []
    fail_streak = 0
    for pn in range(1, 20):
        arr = None
        for _ in range(3):
            try:
                req = urllib.request.Request(SINA_CLIST.format(pn=pn), headers={
                    **UA, "Referer": "https://finance.sina.com.cn/"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    t = r.read().decode("gbk", "ignore")
                if t.strip().startswith("["):
                    arr = json.loads(t)
                break
            except Exception:
                continue
        if arr is None:
            fail_streak += 1
            if fail_streak >= 2:
                break
            continue
        fail_streak = 0
        if not arr:
            break
        stop = False
        for row in arr:
            amt = _f(row.get("amount"))
            if amt < MIN_AMOUNT:
                stop = True
                break
            if _f(row.get("turnoverratio")) >= MIN_TURNOVER:
                sym = row.get("symbol") or ""
                if len(sym) >= 8 and sym[:2] in ("sh", "sz"):
                    codes.append(sym[2:])
        if stop:
            break
    return sorted(set(c for c in codes if c))


def fetch_pool_any():
    """东财优先；东财整站不可用时用新浪兜底。返回 (codes, 数据源标记)。"""
    codes = fetch_pool()
    if codes:
        return codes, "eastmoney"
    codes = fetch_pool_sina()
    if codes:
        return codes, "sina(fallback)"
    return [], "none"


# ---------------------------------------------------------------- Gitee 读写

def save_local(obj):
    """把池子落本地 dynamic.json（原子替换）。

    与远端格式完全一致，alert.py / surge.py / sync.py 自检都以同一结构读取。
    失败只忽略：落不了本地不影响远端已写成功的事实。
    """
    try:
        p = os.path.join(HERE, "dynamic.json")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return p
    except Exception:
        return ""


def load_local():
    """读本地缓存的池子（无则 None）。"""
    try:
        p = os.path.join(HERE, "dynamic.json")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return None


def remote_get(token):
    q = urllib.parse.urlencode({"access_token": token, "ref": BRANCH})
    req = urllib.request.Request(f"{API}?{q}", headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        die(f"读取远端 dynamic.json 失败：HTTP {e.code}")
    except Exception as e:
        die(f"读取远端 dynamic.json 失败：{type(e).__name__} {e}")
    if not isinstance(j, dict):
        return None, None   # 文件不存在（Gitee 对缺失文件返回空数组）
    text = base64.b64decode(j.get("content") or "").decode("utf-8")
    return json.loads(text), j.get("sha")


def remote_put(token, obj, sha, message):
    body = {
        "access_token": token,
        "content": base64.b64encode(
            json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii"),
        "message": message,
        "branch": BRANCH,
    }
    if sha:
        body["sha"] = sha
    req = urllib.request.Request(
        API, data=json.dumps(body).encode("utf-8"),
        method=("PUT" if sha else "POST"),
        headers={**UA, "Content-Type": "application/json;charset=UTF-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        die(f"写入 dynamic.json 失败：HTTP {e.code} "
            f"{e.read().decode('utf-8', 'ignore')[:200]}")


def main():
    ap = argparse.ArgumentParser(description="动态自选池生成器")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写 Gitee")
    ap.add_argument("--show", action="store_true", help="打印远端 dynamic.json 概况")
    ap.add_argument("--day", default="", help="覆盖 day 字段（默认今天）")
    ap.add_argument("--force", action="store_true",
                    help="忽略幂等与交易日守卫，强制重写（补跑/改阈值后用）")
    args = ap.parse_args()

    if args.show:
        token = load_token(required=False)
        obj = None
        if token:
            try:
                obj, _ = remote_get(token)
            except SystemExit:
                obj = None
        if obj is None:
            try:
                req = urllib.request.Request(
                    f"https://api.gitcode.com/api/v5/repos/{OWNER}/{REPO}/raw/{PATH}?ref={BRANCH}",
                    headers=UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    obj = json.loads(r.read().decode("utf-8", "ignore"))
            except Exception:
                obj = None
        src_tag = "远端"
        if obj is None:              # 2026-12-12：raw 被风控时退回本地缓存，别让 --show 直接死
            obj = load_local()
            src_tag = "本地缓存"
        if obj:
            print(f"day={obj.get('day')}  symbols={len(obj.get('symbols', []))} 只  （{src_tag}）")
        else:
            die("dynamic.json 读取失败（远端与本地缓存均不可用）")
        return 0

    if args.dry_run:
        codes, src = fetch_pool_any()
        print(f"[dry-run] 动态池 {len(codes)} 只（成交额>=10亿 且 换手率>=1%，源 {src}）")
        print("  前 20 只：", codes[:20])
        return 0

    result = refresh(force=args.force, day_override=args.day)
    print("动态池：" + result)
    return 0 if not result.startswith("error") else 1


if __name__ == "__main__":
    main()
