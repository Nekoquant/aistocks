#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync.py —— 云端与 Windows 常开电脑之间的同步台账工具

两侧都通过 Gitee 仓库里的 notes/SYNC.md 交换进度，不需要人工转告。
本文件不判定行情、不推送消息，只读写那一份 markdown。

用法：
    python sync.py show                     # 打印远端台账（不需要令牌）
    python sync.py note "改了什么/为什么"    # 追加一条变更记录并提交
    python sync.py note "..." --side cloud  # 标明是本侧来源
    python sync.py snapshot                 # 生成/刷新「本机实况」自动段并提交
    python sync.py snapshot --dry-run       # 只打印，不提交
    python sync.py precheck                 # 09:25 开盘前自检，全绿静默、故障才写台账

令牌读取顺序：环境变量 GITEE_TOKEN → ~/.aistocks/token（与 wl.py 相同）。
"""
import base64
import datetime
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

OWNER = "neko-quant"
REPO = "aistocks"
BRANCH = "master"
PATH = "notes/SYNC.md"

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.expanduser("~/.aistocks/token")
WATCHDOG_DIR = os.environ.get("WATCHDOG_DIR", r"D:\ashare-watchdog")

API = "https://api.gitcode.com/api/v5/repos/%s/%s/contents/%s" % (OWNER, REPO, PATH)
RAW = "https://api.gitcode.com/api/v5/repos/%s/%s/raw/%s?ref=%s" % (OWNER, REPO, PATH, BRANCH)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

MARK_A = "<!-- AUTO:LOCAL:START -->"
MARK_B = "<!-- AUTO:LOCAL:END -->"


def say(msg=""):
    try:
        sys.stdout.write(str(msg) + "\n")
    except BrokenPipeError:
        # `sync.py show | head` 截断很常见，别把栈打印得像真故障。
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except Exception:
            pass


SYNC_LOG = os.path.join(WATCHDOG_DIR, "sync.log")


def _log(msg):
    """计划任务里没有控制台，所有动作额外落一份日志。"""
    try:
        if os.path.exists(SYNC_LOG) and os.path.getsize(SYNC_LOG) > 1000000:
            os.remove(SYNC_LOG)
        with open(SYNC_LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def die(msg, code=1):
    _log("FAIL " + msg)
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ 令牌

def load_token(required=True):
    """令牌查找顺序。

    注意：计划任务以 SYSTEM 身份运行时 `~` 指向 systemprofile，读不到用户目录，
    所以除了 ~/.aistocks/token 还要有本机部署目录下的副本或显式 --token-file。
    """
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if not tok:
        for p in (TOKEN_FILE, os.path.join(WATCHDOG_DIR, "gitee_token.txt")):
            if p and os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    tok = f.read().strip()
                if tok:
                    break
    if not tok and required:
        die("缺少 Gitee 令牌（已查 %s 与 %s）。" % (
            TOKEN_FILE, os.path.join(WATCHDOG_DIR, "gitee_token.txt")))
    return tok


# ------------------------------------------------------------------ Gitee 读写

def _open(req, timeout=30):
    return urllib.request.urlopen(req, timeout=timeout)


def api_get(token):
    """返回 (文本, sha)；文件不存在时返回 (None, None)。

    2026-12-12 起优先走 remote 多源层（GitHub 主 + GitCode 镜像）：原来直连 GitCode，
    那边一封号台账就读不到，把「平台封号」误报成「仓库没有这个文件」。
    两边都读不到才回退直连实现兜底。
    """
    try:
        import remote as _r
        text, sha, _src = _r.read_with_sha(PATH)
        if text is not None:
            return text, sha
        return None, None
    except Exception:
        pass
    url = API + "?" + urllib.parse.urlencode(
        {"access_token": token, "ref": BRANCH})
    try:
        with _open(urllib.request.Request(url, headers=UA)) as r:
            j = json.loads(r.read().decode("utf-8"))
        if isinstance(j, list):          # 文件不存在时 Gitee 返回空数组而非 404
            return None, None
        return base64.b64decode(j["content"]).decode("utf-8"), j.get("sha")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        if e.code == 401:
            die("令牌无效（401）。重新配置：python wl.py token <新令牌>")
        die("读取远端失败（HTTP %d）：%s" % (e.code, e.read().decode("utf-8", "ignore")[:200]))


def raw_get():
    """无令牌时走公开 raw，加时间戳绕开 60 秒缓存。"""
    url = RAW + "&t=%d" % int(datetime.datetime.now().timestamp())
    with _open(urllib.request.Request(url, headers=UA)) as r:
        return r.read().decode("utf-8")


def api_put(token, text, sha, message):
    """写台账：走 remote 多源层，GitHub 主仓 + GitCode 镜像双写。

    remote 不可用（被裁掉/损坏）时退回下面的直连实现，保证记账这条硬纪律不断。
    """
    try:
        import remote as _r
    except Exception:
        return _api_put_direct(token, text, sha, message)
    r = _r.write(PATH, text, message)
    if not r["primary"].get("ok"):
        raise RuntimeError("主仓写入失败：%s" % r["primary"].get("error"))
    return r


def _api_put_direct(token, text, sha, message):
    body = {
        "access_token": token,
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "message": message,
        "branch": BRANCH,
    }
    if sha:
        body["sha"] = sha
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        API, data=data, method=("PUT" if sha else "POST"),
        headers=dict(UA, **{"Content-Type": "application/json;charset=UTF-8"}))
    with _open(req) as r:
        return json.loads(r.read().decode("utf-8"))


def mutate(token, message, fn, tries=3):
    """读-改-写；两侧同时写时用 sha 冲突重试，避免互相覆盖。"""
    last = ""
    for i in range(tries):
        text, sha = api_get(token)
        if text is None:
            die("远端还没有 %s。先建一次骨架再同步。" % PATH)
        new = fn(text)
        if new == text:
            say("内容无变化，不提交。")
            return None
        try:
            return api_put(token, new, sha, message)
        except urllib.error.HTTPError as e:
            last = "HTTP %d %s" % (e.code, e.read().decode("utf-8", "ignore")[:200])
            if e.code in (400, 409, 422):
                say("第 %d 次提交遇到冲突，重新读取后重试…" % (i + 1))
                continue
            if e.code == 401:
                die("令牌无效（401）。")
            die("提交失败：%s" % last)
        except Exception as e:  # 网络抖动
            last = "%s: %s" % (type(e).__name__, e)
            continue
    die("连续 %d 次提交失败，最后一次：%s" % (tries, last))


# ------------------------------------------------------------------ 变更记录

def insert_entry(text, entry):
    lines = text.split("\n")
    idx = None
    for i, ln in enumerate(lines):
        if ln.strip().startswith("## ") and "变更记录" in ln:
            idx = i
            break
    if idx is None:  # 没有该章节就追加到末尾
        return text.rstrip("\n") + "\n\n## 变更记录（最新在上）\n" + entry + "\n"
    # 找到章节标题后的第一条列表位置
    ins = idx + 1
    for i in range(idx + 1, len(lines)):
        if lines[i].strip() == "":
            ins = i + 1
            continue
        break
    lines.insert(ins, entry)
    return "\n".join(lines)


def _local_note(entry):
    """远端不可用时台账落地：追加到 notes/SYNC.local.md。

    2026-12-12：Gitee 账号被平台封禁后，仓库读写全断（raw 403 "creator blocked"、
    API 404 "Not Found Project"）。收工记账是硬纪律，不能因为远端没了就丢，所以写
    另一个本地文件而不是伪造 SYNC.md —— 避免日后远端恢复时两个来源互相分叉。
    """
    try:
        p = os.path.join(WATCHDOG_DIR, "notes", "SYNC.local.md")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        new = not os.path.exists(p)
        with open(p, "a", encoding="utf-8") as f:
            if new:
                f.write("# 本机台账（远端不可用时的兜底，恢复后手工合并回 SYNC.md）\n\n")
            f.write(entry + "\n")
        return p
    except Exception as e:
        return "本地台账写入失败: %s: %s" % (type(e).__name__, e)


def cmd_note(args):
    body = " ".join(args.text).strip()
    if not body:
        die("note 后面要跟一句说明。")
    side = args.side
    entry = "- %s [%s] %s" % (now_str(), side, body)

    def fn(text):
        # 顺手更新文件头的「最后更新」
        out = []
        for ln in text.split("\n"):
            if ln.startswith("最后更新："):
                ln = "最后更新：%s [%s]" % (now_str(), side)
            out.append(ln)
        return insert_entry("\n".join(out), entry)

    try:
        token = load_token()
        r = mutate(token, "sync: [%s] %s" % (side, body[:50]), fn)
        if r:
            say("已提交：%s" % entry)
            _log("note[%s] %s" % (side, body))
        else:
            _log("note[%s] skipped (no change)" % side)
    except SystemExit:
        # 远端不可用（封禁/无令牌/未建骨架）：照样把这一笔记下来，只是落在本地。
        p = _local_note(entry)
        say("远端不可用，已写入本地台账：%s" % p)
        _log("note[%s] remote unavailable -> %s" % (side, p))


# ------------------------------------------------------------------ 本机实况

def _ps(cmd):
    """跑 PowerShell 取 UTF-8 JSON，失败返回 None。"""
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, timeout=40)
        out = p.stdout.decode("utf-8", "ignore").strip()
        return json.loads(out) if out else None
    except Exception:
        return None


def _fmt_ts(v):
    """PowerShell 序列化出来的 /Date(1794239607000)/ 转成本地时间。"""
    if not isinstance(v, str):
        return str(v)
    if v.startswith("/Date(") and v.endswith(")/"):
        try:
            ms = int(v[6:-2].split("+")[0].split("-")[0])
            return datetime.datetime.fromtimestamp(ms / 1000.0).strftime("%m-%d %H:%M")
        except Exception:
            return v
    return v


def _task_info(name):
    cmd = ("$t=Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue;"
           "if($t){$t|Get-ScheduledTaskInfo|"
           "Select-Object LastRunTime,LastTaskResult,NextRunTime|ConvertTo-Json -Compress}" % name)
    j = _ps(cmd)
    if not j:
        return None
    res = j.get("LastTaskResult")
    last = "从未运行" if res == 267011 else _fmt_ts(j.get("LastRunTime"))
    # 267009 = 0x41301 任务正在运行。AShareSync-Daily 里跑的就是本脚本，所以
    # 快照永远拍到"运行中"；不标注的话每轮都会被读成故障（2026-11-13 复盘踩过）。
    if res == 267009:
        res = "267009(正在运行·快照取自本轮)"
    return "%s 上次=%s 结果=%s 下次=%s" % (
        name, last, res, _fmt_ts(j.get("NextRunTime")))


def _sha12(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except Exception:
        return "缺失"


def _hhmmss(line):
    """从 alert.log 的一行里取第一个 HH:MM:SS，转成当日秒数。"""
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", line)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


PUSH_OK = "[push] 成功"
PUSH_FAIL = "[push] 失败"
# 复盘要看的两个半小时时点（秒）。10:00 是一天里最重的一轮；14:30 额外判 macd_day。
WATCH_SLOTS = {600: "10:00", 870: "14:30"}


def _log_stats(path, today_tag):
    """统计 alert.log：轮次、缺 rc 轮次、关键时点耗时、推送成功/失败。

    2026-11-13 复盘新增。原版只数 "start session=" 与 WARN/ERROR，导致三件事在
    台账里根本无法回答：
      ① 上下午各跑满多少轮 —— 不分场次；
      ② 有 "start session" 没有 "alert.py rc" 的被杀轮次（超时被杀恰恰不写 rc）
         一个都不计；
      ③ 推送失败写的是 "[push] 失败"、run.bat 写 "push.py rc=1"，两个都不含
         " WARN "/" ERROR "，所以"历史 WARN 0 / ERROR 0"对推送失败完全瞎。
    """
    stats = {"runs": 0, "today": 0, "warn": 0, "error": 0,
             "am": 0, "pm": 0, "no_rc": 0, "rc_bad": 0,
             "push_ok": 0, "push_fail": 0, "slot_ms": {}}
    cur = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                if " WARN " in ln:
                    stats["warn"] += 1
                if " ERROR " in ln:
                    stats["error"] += 1
                if PUSH_OK in ln:
                    stats["push_ok"] += 1
                    continue
                if PUSH_FAIL in ln:
                    stats["push_fail"] += 1
                    continue
                if "start session=" in ln:
                    if cur is not None:          # 上一轮没等到 rc 就被下一轮顶掉
                        stats["no_rc"] += 1
                    stats["runs"] += 1
                    # run.bat 写的是 %date%（中文机默认 2026/11/13）；两种分隔符都认，
                    # 免得哪天区域设置变成 2026-11-13 就把"今日轮次"静默算成 0。
                    is_today = today_tag in ln or today_tag.replace("/", "-") in ln
                    if is_today:
                        stats["today"] += 1
                    label = ln.split("session=", 1)[1].strip().upper()
                    if is_today and label.startswith("AM"):
                        stats["am"] += 1
                    elif is_today and label.startswith("PM"):
                        stats["pm"] += 1
                    cur = {"t": _hhmmss(ln), "today": is_today}
                    continue
                if "alert.py rc=" in ln and cur is not None:
                    rc = ln.split("rc=", 1)[1].strip()
                    if rc not in ("0", ""):
                        stats["rc_bad"] += 1
                    if cur["today"] and cur["t"] is not None:
                        end = _hhmmss(ln)
                        if end is not None:
                            cost = end - cur["t"]
                            if cost < 0:              # 跨零点兜底
                                cost += 86400
                            for slot in WATCH_SLOTS:
                                if slot <= cur["t"] // 60 <= slot + 3:
                                    stats["slot_ms"].setdefault(
                                        WATCH_SLOTS[slot], []).append(cost)
                    cur = None
        if cur is not None:
            stats["no_rc"] += 1
    except Exception:
        return None
    return stats


def build_snapshot():
    d = datetime.datetime.now()
    lines = ["_更新时间：%s_" % d.strftime("%Y-%m-%d %H:%M"), ""]

    # 自选（focus 组）
    wl = os.path.join(WATCHDOG_DIR, "watchlist.json")
    focus, total = [], 0
    try:
        cfg = json.load(open(wl, encoding="utf-8"))
        g = cfg.get("groups", {})
        total = len(cfg.get("symbols", []))
        focus = ["%s %s" % (s["sym"], s.get("alias", ""))
                 for s in cfg["symbols"] if g.get(s["sym"], "focus") == "focus"]
    except Exception:
        pass
    lines.append("- 自选 %d 只，其中 focus %d 只：%s" % (total, len(focus), "、".join(focus) or "读取失败"))
    # 指纹覆盖全部会落盘的共享代码/配置：两侧版本不一致时台账里一眼可见，
    # 这是「整文件 PUT 互相覆盖」事故最便宜的防线（无需额外 guard.py）。
    # dynamic.json 不落盘（alert.py 直接拉 raw），故不列入指纹。
    _fp = lambda name: _sha12(os.path.join(WATCHDOG_DIR, name))
    lines.append("- 配置指纹：watchlist.json %s ／ alert.py %s ／ push.py %s" % (
        _sha12(wl), _fp("alert.py"), _fp("push.py")))
    lines.append("- 模块指纹：surge.py %s ／ sync.py %s ／ pool.py %s" % (
        _fp("surge.py"), _fp("sync.py"), _fp("pool.py")))

    # 计划任务（三条都记，AShareSync-Daily 的结果码能验证 SYSTEM 身份是否生效）
    tasks = [t for t in (_task_info("AShareAlert-AM"), _task_info("AShareAlert-PM"),
                         _task_info("AShareSync-Daily")) if t]
    if tasks:
        lines.append("- 计划任务：" + " ／ ".join(tasks))
    else:
        lines.append("- 计划任务：查询失败（非 Windows 或权限不足）")

    # 日志
    st = _log_stats(os.path.join(WATCHDOG_DIR, "alert.log"), d.strftime("%m/%d"))
    if st:
        lines.append("- 日志累计 %d 轮，今日 %d 轮，历史 WARN %d 条、ERROR %d 条" % (
            st["runs"], st["today"], st["warn"], st["error"]))
        lines.append("- 今日轮次 AM %d / PM %d；缺 rc %d 轮、rc≠0 %d 轮" % (
            st["am"], st["pm"], st["no_rc"], st["rc_bad"]))
        parts = []
        for key in ("10:00", "14:30"):
            v = st["slot_ms"].get(key) or []
            if v:
                parts.append("%s %d 轮 %s" % (
                    key, len(v), "/".join("%ds" % x for x in sorted(v))))
        if parts:
            lines.append("- 半小时时点耗时（含时点后 3 分钟窗口）：" + " ／ ".join(parts))

    # 当日推送计数
    try:
        state = json.load(open(os.path.join(WATCHDOG_DIR, "push_state.json"), encoding="utf-8"))
        if state.get("day") == d.strftime("%Y-%m-%d"):
            # 注意口径：sent 的长度是"信号条数"（代码|规则），不是 PushPlus 请求次数
            # —— 一条消息可带多条信号。真次数看日志里的 "[push] 成功" 行数。
            lines.append("- 今日信号 %d 条（去重键 %s，非推送次数）；日志内推送成功 %d 次、失败 %d 次" % (
                len(state.get("sent", [])), "代码|规则",
                st["push_ok"] if st else 0, st["push_fail"] if st else 0))
    except Exception:
        pass

    lines.append("- 运行环境：%s %s，Python %s" % (
        platform.system(), platform.release(), platform.python_version().replace(" ", "")))
    return "\n".join(lines)


def _strip_time(block):
    """比较时忽略第一行时间戳，避免"什么都没变也天天提交"。"""
    return "\n".join(ln for ln in block.split("\n") if not ln.startswith("_更新时间："))


def cmd_snapshot(args):
    body = build_snapshot()

    def fn(text):
        i, j = text.find(MARK_A), text.find(MARK_B)
        if i < 0 or j < 0 or j < i:
            die("台账里找不到自动段标记 %s / %s" % (MARK_A, MARK_B))
        old = text[i + len(MARK_A):j]
        if _strip_time(old).strip() == _strip_time(body).strip():
            return text                      # 内容没变，不产生提交
        head = text[:i + len(MARK_A)]
        tail = text[j:]
        return head + "\n" + body + "\n" + tail

    if args.dry_run:
        say(body)
        return
    # 2026-12-12：远端被封禁后 mutate 会 die。若直接抛出，后面的「盘后刷新动态池」
    # 就永远跑不到（池子断供比台账断更严重）。所以台账失败只记日志，继续往下走。
    try:
        token = load_token()
        r = mutate(token, "sync: 刷新本机实况 %s" % now_str(), fn)
        if r:
            say("已刷新本机实况并提交。")
            _log("snapshot committed")
        else:
            _log("snapshot ran, no change")
    except SystemExit:
        say("远端不可用，跳过台账刷新（本地动态池照常刷新）。")
        _log("snapshot skipped: remote unavailable")

    # 盘后顺带刷新动态池（本任务每天 15:05，收盘后全天数据完整）。
    # 复用 pool.refresh()：交易日守卫 + 幂等，写的是 dynamic.json 而非台账，
    # 与本函数上面的提交互不冲突。失败只记日志，绝不影响台账刷新。
    try:
        sys.path.insert(0, HERE)
        import pool as _pool
        _log("dynamic pool: %s" % _pool.refresh(verbose=False))
    except Exception as e:
        _log("dynamic pool skipped: %s: %s" % (type(e).__name__, e))


# ------------------------------------------------------------------ CLI

def cmd_show(args):
    """有令牌走 API（不受缓存影响），没令牌退回公开 raw。"""
    tok = load_token(required=False)
    if tok:
        text, _ = api_get(tok)
        if text is not None:
            say(text)
            return
    say(raw_get())


def _sections(text):
    """按二级标题切块，返回 {标题文字: [行]}。"""
    out, cur = {}, None
    for ln in text.split("\n"):
        if ln.startswith("## "):
            cur = ln[3:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(ln)
    return out


def _pick(sec, *keys):
    for name, lines in sec.items():
        if any(k in name for k in keys):
            return lines
    return []


def cmd_head(args):
    """轻量读：最后更新 + 最近 3 条变更 + 未完成待办。

    高频探测用（每次动共享文件之前跑一次），输出约 10 行；
    要全量对齐时再用 show。
    """
    tok = load_token(required=False)
    text = None
    if tok:
        text, _ = api_get(tok)
    if text is None:
        text = raw_get()

    sec = _sections(text)
    out = []
    for ln in text.split("\n"):
        if ln.startswith("最后更新："):
            out.append(ln)
            break

    todo = [ln.strip() for ln in _pick(sec, "待办") if ln.strip().startswith("- [ ]")]
    if todo:
        out.append("未完成待办 %d 条：" % len(todo))
        out.extend("  " + t for t in todo)

    log = [ln.strip() for ln in _pick(sec, "变更记录") if ln.strip().startswith("- ")]
    if log:
        out.append("最近变更：")
        for t in log[:3]:
            out.append("  " + (t if len(t) <= 80 else t[:80] + "…"))

    say("\n".join(out) if out else "台账解析失败，用 show 看全文。")


# ---------------------------------------------------------------- 09:25 自检

def _raw_file(name):
    """公开 raw 取仓库里的单个文件，加时间戳绕 60 秒缓存。"""
    url = "https://api.gitcode.com/api/v5/repos/%s/%s/raw/%s?ref=%s&t=%d" % (
        OWNER, REPO, name, BRANCH, int(datetime.datetime.now().timestamp()))
    with _open(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return r.read().decode("utf-8")


def _file_text(name):
    """取仓库单个文件内容：带令牌 contents API 优先，公开 raw 兜底。

    2026-12-12：本机出口 IP 的 Gitee 匿名读被风控（raw 恒 403），原先自检只走 raw
    会把「IP 被限流」误报成「仓库不可达」。API+令牌实测正常，故改为 API 优先。
    """
    tok = load_token(required=False)
    if tok:
        try:
            url = ("https://api.gitcode.com/api/v5/repos/%s/%s/contents/%s?%s" % (
                OWNER, REPO, name,
                urllib.parse.urlencode({"access_token": tok, "ref": BRANCH})))
            with _open(urllib.request.Request(url, headers=UA), timeout=25) as r:
                j = json.loads(r.read().decode("utf-8"))
            if isinstance(j, dict) and j.get("content"):
                return base64.b64decode(j["content"]).decode("utf-8")
        except Exception:
            pass
    return _raw_file(name)


def _prev_workday(d):
    x = d - datetime.timedelta(days=1)
    while x.weekday() >= 5:
        x -= datetime.timedelta(days=1)
    return x.strftime("%Y-%m-%d")


def cmd_precheck(args):
    """09:25 开盘前自检（2026-11-13 复盘第二批）。

    全绿：只写本机 sync.log，不提交、不推消息 —— 安静，避免每天一条噪音。
    硬故障：往台账「变更记录」追加一条 [local] 并返回 rc=1，云端下次 show 看得见，
    计划任务的 LastTaskResult 也直接暴露。只查链路可用性，不做任何行情判定。
    """
    d = datetime.datetime.now()
    today = d.strftime("%Y-%m-%d")
    fails, warns = [], []

    # ① 推送令牌：只判存在/非空，绝不打印内容（本仓库是公开的）
    p = os.path.join(WATCHDOG_DIR, "push_token.txt")
    try:
        if not open(p, encoding="utf-8").read().strip():
            fails.append("push_token.txt 为空")
    except OSError:
        fails.append("push_token.txt 缺失")

    # ② 本地告警代码可编译。run.bat 的 import 自检只在「拉取之后」触发，
    #    开盘前没机会验；09:25 补一次，避免 09:30 整轮空跑。
    for name in ("alert.py", "surge.py"):
        try:
            src = open(os.path.join(WATCHDOG_DIR, name), encoding="utf-8").read()
            compile(src, name, "exec")
        except Exception as e:
            fails.append("%s 不可编译: %s" % (name, type(e).__name__))

    # ③ 仓库 raw 可达 + 本机 alert.py 与远端一致（11-11 15:03 两侧分叉事故的防线）
    try:
        remote = _file_text("alert.py")
        local = open(os.path.join(WATCHDOG_DIR, "alert.py"), encoding="utf-8").read()
        if remote != local:
            warns.append("alert.py 本机与远端不一致（run.bat 下一轮会拉平）")
    except Exception as e:
        # 2026-12-12：账号被平台封禁后远端长期不可达。本地文件已由 ② 验证可编译、
        # 能正常跑，所以这里只提醒不判失败——否则自检天天红，反而掩盖真问题。
        warns.append("远端不可达（%s）：自举失效，以本地文件为准" % type(e).__name__)

    # ④ 动态池：非空、day 合法且不在未来才过硬；落后于上一工作日只提醒不判失败
    #    （节假日正常落后，硬判会天天误报）
    try:
        # 2026-12-12：本地缓存在 pool.refresh 成功时生成，优先用它（raw 仍可能被风控）。
        j = None
        _lp = os.path.join(WATCHDOG_DIR, "dynamic.json")
        if os.path.exists(_lp):
            try:
                with open(_lp, "r", encoding="utf-8") as _f:
                    j = json.load(_f)
            except Exception:
                j = None
        if j is None:
            j = json.loads(_file_text("dynamic.json"))
        pool_day = j.get("day") or ""
        syms = j.get("symbols") or []
        if not syms:
            fails.append("dynamic.json 池子为空")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pool_day):
            fails.append("dynamic.json day 非法或缺失")
        elif pool_day > today:
            fails.append("dynamic.json day 在未来: %s" % pool_day)
        elif pool_day < _prev_workday(d):
            warns.append("dynamic.json day=%s 早于上一工作日 %s（节假日可能正常）" % (
                pool_day, _prev_workday(d)))
    except Exception as e:
        fails.append("dynamic.json 不可读: %s" % type(e).__name__)

    # ⑤ 昨日两条告警任务的结果码：0=成功，267009=正在运行，267011=从未运行
    for name in ("AShareAlert-AM", "AShareAlert-PM"):
        info = _task_info(name)
        if info is None:
            warns.append("%s 任务信息不可查（非 Windows 或权限不足）" % name)
            continue
        m = re.search(r"结果=(\S+)", info)
        res = m.group(1).split("(")[0] if m else "?"
        if res not in ("0", "267009", "267011"):
            fails.append("%s 上次结果 %s" % (name, res))

    if fails:
        body = "precheck FAIL: " + "；".join(fails)
        if warns:
            body += "；WARN: " + "；".join(warns)
        _log(body)
        tok = load_token(required=False)
        if tok:
            entry = "- %s [local] 【09:25 自检】%s" % (now_str(), body)
            mutate(tok, "sync: precheck FAIL %s" % now_str(),
                   lambda text: insert_entry(text, entry))
            say("已写台账：" + body)
        else:
            say("无 Gitee 令牌，仅写本机 sync.log：" + body)
        return 1
    tail = ("（WARN: %s）" % "；".join(warns)) if warns else ""
    say("precheck ok" + tail)
    _log("precheck ok" + tail)
    return 0


def main():
    global TOKEN_FILE
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    import argparse
    ap = argparse.ArgumentParser(description="跨端同步台账")
    ap.add_argument("--token-file", default="",
                    help="令牌文件绝对路径（计划任务用，SYSTEM 下 ~ 不可靠）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("show", help="打印远端台账")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("head", help="轻量读：最后更新 + 最近 3 条变更 + 未完成待办")
    p.set_defaults(func=cmd_head)

    p = sub.add_parser("note", help="追加一条变更记录")
    p.add_argument("text", nargs="+")
    p.add_argument("--side", default="local", choices=["local", "cloud"])
    p.set_defaults(func=cmd_note)

    p = sub.add_parser("snapshot", help="刷新「本机实况」自动段并顺带更新动态池")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("precheck", help="09:25 开盘前自检（全绿静默，故障才写台账）")
    p.set_defaults(func=cmd_precheck)

    args = ap.parse_args()
    if args.token_file:
        TOKEN_FILE = args.token_file
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
