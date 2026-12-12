#!/usr/bin/env python3
"""盘中告警的投递层：读 alert-out.json，去重后推微信。

与 alert.py 的分工：
  alert.py  只负责判定，输出 JSON（不碰 token、不发网络请求）
  push.py   只负责投递：token 留本机，当天同一只票同一规则只推一次
  标题格式  由 alert.py 在 alert-out.json 里下发 title_fmt，push.py 只渲染
             （2026-11-12 起：调标题措辞只改云端，本机 push.py 不必再动）

去重为什么放在这里：
  1. 修复历史遗留的 high 规则重复（alert.py 已改为当日首次，这里是第二层保险）
  2. 定时任务重试、触发器重叠都会导致同一信号跑两遍，靠本文件挡掉
  3. 状态落在本机 push_state.json，跨天自动重置

token 读取顺序：
  1. 同目录 push_token.txt（推荐，权限自己控制）
  2. 环境变量 PUSH_TOKEN

用法：
  python push.py              # 读 alert-out.json，有信号才推
  python push.py --dry-run    # 只打印将要推送的内容，不发
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(HERE, "alert-out.json")
STATE_FILE = os.path.join(HERE, "push_state.json")
TOKEN_FILE = os.path.join(HERE, "push_token.txt")
NAME_CACHE = os.path.join(HERE, "data", "name_cache.json")
HISTORY_FILE = os.path.join(HERE, "data", "push_history.jsonl")

# 异动信号质量阈值（2026-12-04 回测定，详见 backtest_signals.py / data/backtest_result.json）
# flow-dyn：净占比 15~25% 那批 T+1 胜率仅 43.5%、T+5 平均 -2.07%；>=25% 则 70% / +4.90%
# dyn_pct ：涨幅 5~7% 那批胜率偏低；>=7% 时 T+1 胜率 58.1%、T+5 平均 +7.22%
MIN_FLOW_RATIO = 25.0
MIN_DYN_PCT = 5.0


def _bare(sym):
    """sh600519 / 600519 -> 600519"""
    s = str(sym or "").strip()
    return s[2:] if s[:2] in ("sh", "sz", "bj") and s[2:].isdigit() else s


def load_name_cache():
    try:
        with open(NAME_CACHE, encoding="utf-8") as f:
            c = json.load(f)
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def save_name_cache(cache):
    try:
        os.makedirs(os.path.dirname(NAME_CACHE), exist_ok=True)
        with open(NAME_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except OSError:
        pass


def resolve_names(signals):
    """兜底修复「推送显示股票代码而非名字」。

    根因：alert.py 的 name 来自东财 ulist / 资金榜接口，偶发失败时上游直接
    退化成「名称=代码」（surge.fetch_names 注释已自述），push.py 又无脑取
    name or sym，于是微信里满屏 sh688xxx。

    这里在投递层用腾讯行情批量补名（一次 HTTP，<0.2s），并把成功结果落到
    data/name_cache.json 长期复用。取不到才保留代码，绝不编造。
    只改本机 push.py，不碰远端 alert.py / 指纹。
    """
    if not signals:
        return
    cache = load_name_cache()
    missing = []
    for s in signals:
        bare = _bare(s.get("sym"))
        n = (s.get("name") or "").strip()
        core = n.split()[0] if n else ""
        if (not n) or core in (s.get("sym"), bare) or (len(core) == 6 and core.isdigit()):
            if bare.isdigit() and len(bare) == 6 and bare not in cache:
                missing.append(bare)
    # 去重且分批（腾讯单次 URL 不宜过长）
    missing = sorted(set(missing))
    resolved = {}
    for i in range(0, len(missing), 60):
        chunk = missing[i:i + 60]
        q = ",".join(("sh" if c.startswith(("6", "5", "9")) else "sz") + c for c in chunk)
        try:
            req = urllib.request.Request("http://qt.gtimg.cn/q=" + q,
                                         headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=6).read().decode("gbk", "ignore")
            for line in raw.split(";"):
                if "~" not in line or '"' not in line:
                    continue
                f = line.split('"')[1].split("~")
                if len(f) > 2 and f[1] and f[2].isdigit():
                    resolved[f[2]] = f[1]
        except Exception:
            pass
    if not resolved and not cache:
        return
    cache.update(resolved)
    save_name_cache(cache)
    for s in signals:
        bare = _bare(s.get("sym"))
        nm = resolved.get(bare) or cache.get(bare)
        if not nm:
            continue
        old = (s.get("name") or "").strip()
        m = re.search(r"([+-]\d+\.\d+%)\s*$", old)
        suffix = (" " + m.group(1)) if m else ""
        new_name = nm + suffix
        # 只有原本是代码（或空）时才替换，避免覆盖上游已有的正常简称
        core = old.split()[0] if old else ""
        if old and not ((len(core) == 6 and core.isdigit()) or core == s.get("sym")):
            continue
        s["name"] = new_name
        txt = s.get("text", "")
        if old and old in txt:
            s["text"] = txt.replace(old, new_name, 1)
        elif bare in txt:
            s["text"] = txt.replace(bare, nm, 1)


def load_token():
    for p in (TOKEN_FILE,):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                t = f.read().strip()
            if t:
                return t
    return os.environ.get("PUSH_TOKEN", "").strip()


def load_signals():
    if not os.path.exists(OUT_FILE):
        return None, "no alert-out.json"
    try:
        with open(OUT_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return None, "bad json: %s" % e
    return data, None


def dedupe(signals, day):
    """当天同一 (代码, 规则) 只保留一次。返回待推送列表。

    注意：这里只做过滤，不落盘。落盘由 mark_sent() 在推送成功之后执行——
    否则发送失败时信号会被永久标记为「已推送」，当天再也不会重试。
    """
    state = {"day": day, "sent": []}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                old = json.load(f)
            if old.get("day") == day and isinstance(old.get("sent"), list):
                state = old
        except (OSError, ValueError):
            pass

    sent = set(state["sent"])
    fresh = []
    for s in signals:
        key = "%s|%s" % (s.get("sym", ""), s.get("rule", ""))
        if key in sent:
            continue
        sent.add(key)
        fresh.append(s)

    return fresh


def mark_sent(signals, day):
    """推送成功后才把 (代码, 规则) 记入当日状态，失败则留待下一轮重试。"""
    state = {"day": day, "sent": []}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                old = json.load(f)
            if old.get("day") == day and isinstance(old.get("sent"), list):
                state = old
        except (OSError, ValueError):
            pass
    sent = set(state["sent"])
    for s in signals:
        sent.add("%s|%s" % (s.get("sym", ""), s.get("rule", "")))
    state["sent"] = sorted(sent)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
    except OSError:
        pass


def log_history(signals, day):
    """推送成功后逐批落盘正文明细，供日后用「真实推送」回测（取代规则回放）。

    只记信号字段，不写 token；单行 JSON，append 不覆盖。失败静默降级。
    """
    try:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "day": day,
               "signals": [{k: s.get(k) for k in
                            ("sym", "name", "rule", "bar", "price", "pct",
                             "ratio", "net", "types", "text") if s.get(k) is not None}
                           for s in signals]}
        with open(HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def quality_filter(signals):
    """按回测结论丢弃低质量异动信号，降频且提质（本机投递层，不动远端）。

    被过滤的信号不写 push_state —— 若后续涨势确认（如 dyn_pct 从 6% 升到
    8%），仍会在下一轮正常推送，不会误永久静默。
    """
    out = []
    for s in signals:
        rule = s.get("rule")
        if rule == "flow-dyn":
            try:
                if float(s.get("ratio") or 0) < MIN_FLOW_RATIO:
                    continue
            except (TypeError, ValueError):
                continue
        elif rule == "dyn_pct":
            try:
                if float(s.get("pct") or 0) < MIN_DYN_PCT:
                    continue
            except (TypeError, ValueError):
                continue
        out.append(s)
    return out


def format_message(signals, day, title_fmt=None):
    names = []
    for s in signals:
        n = s.get("name") or s.get("sym")
        if n not in names:
            names.append(n)
    joined = "、".join(names[:3])
    # 2026-11-12 用户需求：去掉「自选异动 N 条 ·」前缀——现在 watch / focus /
    # 动态池三类信号混在同一批推送里，「自选」措辞已不准确，且通知栏越短越好。
    # 标题「格式」改由云端 alert.py 下发（title_fmt，支持 {n} 条数 / {names} 名单），
    # 以后调措辞只改云端、无需再动本机文件；「名单数据」仍用上面去重后的 fresh 生成，
    # 保证标题与正文同源。老版 alert.py 不带 title_fmt 时走极简兜底（完全去前缀）。
    fmt = title_fmt or "{names}"
    try:
        title = fmt.format(n=len(signals), names=joined)
    except (KeyError, IndexError, ValueError, AttributeError):
        title = joined
    if not title.strip():
        title = "行情提醒"      # PushPlus 不接受空标题
    lines = ["%s（%s）" % (day, signals[0].get("bar", ""))]
    for s in signals:
        lines.append("- " + s.get("text", ""))
    lines += ["", "仅供盯盘参考，不构成投资建议。"]
    return title, "\n".join(lines)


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


def main():
    dry = "--dry-run" in sys.argv

    data, err = load_signals()
    if err:
        print("[push] skip:", err)
        return 0

    if data.get("skip"):
        print("[push] skip: off_hours")
        return 0

    signals = data.get("signals") or []
    if not signals:
        print("[push] 无信号，不推送")
        return 0

    day = data.get("day") or datetime.now().strftime("%Y-%m-%d")
    fresh = dedupe(signals, day)
    if not fresh:
        print("[push] 全部已推送过（当日去重），跳过")
        return 0

    before = len(fresh)
    fresh = quality_filter(fresh)
    if not fresh:
        print("[push] %d 条均为低质量异动（回测阈值过滤），跳过" % before)
        return 0
    if len(fresh) != before:
        print("[push] 质量过滤：%d -> %d 条" % (before, len(fresh)))
    resolve_names(fresh)          # 名字兜底：代码 -> 证券简称（腾讯行情 + 本地缓存）
    title, content = format_message(fresh, day, data.get("title_fmt"))

    if dry:
        print("[push] dry-run")
        print("标题:", title)
        print(content)
        return 0

    token = load_token()
    if not token:
        print("[push] 缺少 token：请在 push_token.txt 写入，或设 PUSH_TOKEN")
        return 1

    try:
        resp = send(token, title, content)
    except Exception as e:
        print("[push] 失败:", type(e).__name__, str(e)[:160])
        return 1

    code = resp.get("code", resp.get("errno"))
    ok = (code in (0, 200, "0", "200")) or resp.get("success") is True
    print("[push]", "成功" if ok else "失败", json.dumps(resp, ensure_ascii=False)[:200])
    if ok:
        log_history(fresh, day)        # 真实推送留痕，供日后回测
        mark_sent(fresh, day)          # 只有真发成功才记账，失败留待下一分钟重试
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
