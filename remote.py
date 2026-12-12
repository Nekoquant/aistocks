# -*- coding: utf-8 -*-
"""远端多源访问层：GitHub（主，抗封）+ GitCode（镜像，国内快）+ Gitee（历史兜底）。

为什么要有这一层（2026-12-12 账号被封两次的教训）：
  Gitee 先后封了 neko9e、neko-quant 两个号，raw 与 API 同时 403，alert.py 每分钟
  「download failed, using STALE」，配置链路全断。境内平台（Gitee/GitCode/AtomGit）
  同属一套内容风控，只换家不改结构，迟早再封一次。所以：
    - 写入主仓放 GitHub（内容风控几乎为零，不会因为荐股内容封号）
    - GitCode 做同步镜像（国内 raw 实测 0.2s，GitHub raw 约 25% 超时）
    - 读取优先镜像、失败再翻主仓，任一通道存活就不影响盘中

设计约束（都是踩过的坑）：
1) 读取顺序默认 gitcode → github raw → github web raw → gitee，全部带超时，
   任何一条通就不继续等。GitHub raw 单域名实测有 25% 超时率，必须留第二条链路
   （github.com/{o}/{r}/raw/... 会 302 到 raw 域名，走不同解析，能互补）。
2) 写入必须主仓成功才算成功；镜像写失败只记结果，不抛异常，避免把主链路带崩。
3) 令牌查找：环境变量 → ~/.aistocks/<name>_token → WATCHDOG_DIR/<name>_token.txt。
   PC 端计划任务以 SYSTEM 身份跑，`~` 指向 systemprofile，所以部署目录那份副本是必需的。
4) 只用标准库。部署目录是 D:\\ashare-watchdog，没有 pip 依赖的环境。

配置 D:\\ashare-watchdog\\remote.json：
{
  "primary": "github",
  "mirrors": ["gitcode"],
  "read_order": ["gitcode", "github", "gitee"],
  "provider": {
    "github":  {"owner": "", "repo": "aistocks", "branch": "master"},
    "gitcode": {"owner": "", "repo": "aistocks", "branch": "master"},
    "gitee":   {"owner": "", "repo": "aistocks", "branch": "master"}
  }
}
owner 留空表示该源不可用，读取会自动跳过。
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
WATCHDOG_DIR = os.environ.get("WATCHDOG_DIR", HERE)
CONFIG_FILE = os.path.join(WATCHDOG_DIR, "remote.json")

UA = {"User-Agent": "Mozilla/5.0 (compatible; ashare-watchdog/2.0)"}

# 每个源的 raw 直链模板（按优先级顺序写在 read_order 里）
# 注意 GitCode：gitcode.com/{o}/{r}/raw/... 返回的是 HTML 页面壳（6155B），不是文件内容；
# 真正的纯文本直链在 api 域名下，且公开仓匿名可读（2026-12-12 实测 60222B 与本地一致）。
RAW_TMPL = {
    "gitcode": "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/raw/{path}",
    # GitHub 两条链路：cdn 域名快但会抖，web 域名会 302 过去但解析不同，互为备份
    "github": "https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}",
    "github_web": "https://github.com/{owner}/{repo}/raw/{branch}/{path}",
    "gitee": "https://gitee.com/{owner}/{repo}/raw/{branch}/{path}",
}

API_TMPL = {
    "github": "https://api.github.com/repos/{owner}/{repo}/contents/{path}",
    # GitCode 是 Gitee v5 兼容实现，参数/字段与 Gitee 一致
    "gitcode": "https://api.gitcode.com/api/v5/repos/{owner}/{repo}/contents/{path}",
    "gitee": "https://gitee.com/api/v5/repos/{owner}/{repo}/contents/{path}",
}

_DEFAULT = {
    "primary": "github",
    "mirrors": ["gitcode"],
    "read_order": ["gitcode", "github", "github_web", "gitee"],
    "private": {"github": {"owner": "", "repo": "", "branch": "master"}},
    "provider": {
        "github": {"owner": "", "repo": "aistocks", "branch": "master"},
        "gitcode": {"owner": "", "repo": "aistocks", "branch": "master"},
        "gitee": {"owner": "", "repo": "aistocks", "branch": "master"},
    },
}


def _say(msg):
    try:
        sys.stdout.write(str(msg) + "\n")
    except Exception:
        pass


# ------------------------------------------------------------------ 配置 / 令牌

def load_config():
    cfg = json.loads(json.dumps(_DEFAULT))     # 深拷贝，别污染模块级默认值
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                user = json.load(f)
            for k in ("primary", "mirrors", "read_order"):
                if k in user:
                    cfg[k] = user[k]
            for name, p in (user.get("private") or {}).items():
                cfg["private"].setdefault(name, {}).update(p)
            for name, p in (user.get("provider") or {}).items():
                cfg["provider"].setdefault(name, {}).update(p)
        except Exception as e:
            _say("[remote] remote.json 解析失败，用默认配置：%s" % e)
    return cfg


def token(name):
    """令牌查找顺序：环境变量 → ~/.aistocks/<name>_token → 部署目录副本。"""
    env = os.environ.get(name.upper() + "_TOKEN", "").strip()
    if env:
        return env
    cands = [
        os.path.expanduser("~/.aistocks/%s_token" % name),
        os.path.join(WATCHDOG_DIR, "%s_token.txt" % name),
    ]
    for p in cands:
        try:
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    v = f.read().strip()
                if v:
                    return v
        except Exception:
            continue
    return ""


def configured(cfg, name):
    p = cfg["provider"].get(name) or {}
    return bool(p.get("owner")) and bool(p.get("repo"))


def _fill(tmpl, cfg, name, path):
    p = cfg["provider"][name]
    return tmpl.format(owner=p["owner"], repo=p["repo"],
                       branch=p.get("branch") or "master", path=path)


# ------------------------------------------------------------------ 读

def _fetch(url, timeout, headers=None):
    req = urllib.request.Request(url, headers=dict(UA, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def read(path, timeout=8, cfg=None, binary=False):
    """多源读取，返回第一条成功的原始字节；全失败返回 None。

    不校验内容，只保证「拿到东西」。调用方自己做 marker / json / compile 校验。
    """
    cfg = cfg or load_config()
    for name in cfg["read_order"]:
        if name.startswith("github"):
            base = "github"
        else:
            base = name
        if not configured(cfg, base):
            continue
        url = _fill(RAW_TMPL[name], cfg, base, path)
        # 破缓存 + 分支：GitCode 的分支走 ref 参数，其余源分支已经在路径里
        q = {"t": int(time.time())}
        if base == "gitcode":
            q["ref"] = cfg["provider"][base].get("branch") or "master"
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
        try:
            data = _fetch(url, timeout)
            if data:
                return data
        except Exception:
            continue
    return None


def read_text(path, timeout=8, cfg=None, encoding="utf-8"):
    data = read(path, timeout=timeout, cfg=cfg)
    if data is None:
        return None
    try:
        return data.decode(encoding)
    except Exception:
        return data.decode(encoding, "ignore")


def sha_of(path, name, timeout=15, cfg=None):
    """取某个源上该文件的 sha；文件不存在或无令牌返回 None。

    写入前必须先拿**同一个源**的 sha —— 拿 A 源的 sha 去更新 B 源会被拒。
    """
    cfg = cfg or load_config()
    if not configured(cfg, name):
        return None
    tok = token(name)
    if not tok:
        return None
    try:
        j = _api_get(cfg, name, path, tok, timeout)
    except Exception:
        return None
    return (j or {}).get("sha")


def read_with_sha(path, timeout=15, cfg=None):
    """返回 (文本, sha, 源名)；文件不存在返回 (None, None, None)。

    有些写入场景必须先拿 sha（更新的前置条件），raw 直链给不了，只能走 API。
    """
    cfg = cfg or load_config()
    for name in ("github", "gitcode", "gitee"):
        if not configured(cfg, name):
            continue
        tok = token(name)
        if not tok:
            continue
        try:
            j = _api_get(cfg, name, path, tok, timeout)
        except Exception:
            continue
        if j is None:
            continue
        try:
            content = base64.b64decode(j.get("content") or "").decode("utf-8", "ignore")
        except Exception:
            continue
        return content, j.get("sha"), name
    return None, None, None


def _api_get(cfg, name, path, tok, timeout=15):
    url = _fill(API_TMPL[name], cfg, name, path)
    branch = cfg["provider"][name].get("branch") or "master"
    headers = {}
    if name == "github":
        url += "?" + urllib.parse.urlencode({"ref": branch})
        headers["Authorization"] = "Bearer " + tok
        headers["Accept"] = "application/vnd.github+json"
    else:
        url += "?" + urllib.parse.urlencode({"access_token": tok, "ref": branch})
    try:
        data = _fetch(url, timeout, headers)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    try:
        j = json.loads(data.decode("utf-8"))
    except Exception:
        return None
    if isinstance(j, list) or not isinstance(j, dict) or "content" not in j:
        return None       # Gitee 文件不存在时返回 [] 而非 404
    return j


# ------------------------------------------------------------------ 写

def _api_put(cfg, name, path, data, message, sha, tok, timeout=25):
    url = _fill(API_TMPL[name], cfg, name, path)
    branch = cfg["provider"][name].get("branch") or "master"
    b64 = base64.b64encode(data).decode("ascii")
    if name == "github":
        body = {"message": message, "content": b64, "branch": branch}
        if sha:
            body["sha"] = sha
        headers = dict(UA, **{
            "Authorization": "Bearer " + tok,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     method="PUT", headers=headers)
    else:
        # GitCode / Gitee：令牌必须放 query。GitCode 放 body 会回 401（2026-12-12 实测）
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"access_token": tok})
        body = {"content": b64, "message": message, "branch": branch}
        if sha:
            body["sha"] = sha
        headers = dict(UA, **{"Content-Type": "application/json;charset=UTF-8"})
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     method=("PUT" if sha else "POST"), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def write(path, data, message, cfg=None, sha_map=None, verify=True, tier="public"):
    """写主仓 + 同步镜像。返回 {'primary': 结果, 'mirrors': {name: 结果}}。

    data 可以是 str 或 bytes。sha_map 可传入 {name: sha}（调用方已知 sha 时省一次 GET）。
    GitHub 是新建/更新一把梭（有 sha 就更新，没有就创建）；GitCode 沿用 Gitee 语义
    （POST 新建 / PUT 更新），所以镜像侧自己查一次 sha。

    tier="public" 时先过 privacy_guard：命中令牌/私钥/密码/身份证/银行卡直接抛
    PrivacyBlocked，**一个字节都不会发出去**。个人数据请改用 write_private()。
    """
    cfg = cfg or load_config()
    if isinstance(data, str):
        data = data.encode("utf-8")
    if tier == "public":
        try:
            import privacy_guard as _pg
            _pg.assert_public(path, data)
        except ImportError:
            pass        # 门禁脚本缺席时放行，避免老环境整体写不进去
    out = {"primary": None, "mirrors": {}}

    prim = cfg.get("primary") or "github"
    if not configured(cfg, prim):
        # 主仓没配好时退到第一个可用源，别让整条链路哑掉
        for cand in ("gitcode", "gitee"):
            if configured(cfg, cand):
                prim = cand
                break
    tok = token(prim)
    if not tok:
        raise RuntimeError("缺少 %s 令牌（查 ~/.aistocks/%s_token 与 %s/%s_token.txt）"
                           % (prim, prim, WATCHDOG_DIR, prim))
    sha = (sha_map or {}).get(prim)
    if sha is None:
        sha = sha_of(path, prim, cfg=cfg)
    out["primary"] = {"provider": prim, "ok": False}
    try:
        r = _api_put(cfg, prim, path, data, message, sha, tok)
        out["primary"]["ok"] = True
        out["primary"]["sha"] = (r.get("content") or {}).get("sha") if isinstance(r, dict) else None
    except Exception as e:
        out["primary"]["error"] = "%s: %s" % (type(e).__name__, e)

    for name in (cfg.get("mirrors") or []):
        if name == prim or not configured(cfg, name):
            continue
        mtok = token(name)
        res = {"provider": name, "ok": False}
        if not mtok:
            res["error"] = "无令牌"
            out["mirrors"][name] = res
            continue
        msha = (sha_map or {}).get(name)
        if msha is None:
            msha = sha_of(path, name, cfg=cfg)
        try:
            r = _api_put(cfg, name, path, data, message, msha, mtok)
            res["ok"] = True
            res["sha"] = (r.get("content") or {}).get("sha") if isinstance(r, dict) else None
        except Exception as e:
            res["error"] = "%s: %s" % (type(e).__name__, e)
        out["mirrors"][name] = res

    if verify and out["primary"].get("ok"):
        # 回读校验：只认主仓 API 读回来的内容，别被镜像/CDN 缓存骗过去
        try:
            j = _api_get(cfg, prim, path, tok)
            back = base64.b64decode((j or {}).get("content") or "").decode("utf-8", "ignore")
            out["verify"] = (back.encode("utf-8") == data)
        except Exception as e:
            out["verify"] = "err: %s" % e
    return out


def _private_cfg(cfg):
    """私有仓配置：只走 GitHub 私有仓，镜像一律切断（私有内容绝不进 GitCode）。"""
    p = ((cfg.get("private") or {}).get("github") or {})
    if not p.get("owner") or not p.get("repo"):
        raise RuntimeError("私有仓未配置：remote.json 里缺 private.github.owner / repo")
    c = json.loads(json.dumps(cfg))
    c["primary"] = "github"
    c["mirrors"] = []
    c["provider"]["github"]["owner"] = p["owner"]
    c["provider"]["github"]["repo"] = p["repo"]
    c["provider"]["github"]["branch"] = p.get("branch") or "master"
    for n in ("gitcode", "gitee"):
        c["provider"][n]["owner"] = ""
    return c


def write_private(path, data, message, cfg=None):
    """写私有仓。个人数据（持仓明细、账户流水、备注）一律走这里。

    不镜像、不做公开门禁 —— 门禁的目的是挡住公开仓，私有仓本身就是安全边界。
    """
    cfg = cfg or load_config()
    out = write(path, data, message, cfg=_private_cfg(cfg), verify=True, tier="private")
    out["tier"] = "private"
    return out


def read_private(path, timeout=20, cfg=None):
    """读私有仓，返回文本；不存在或失败返回 None。"""
    cfg = cfg or load_config()
    tok = token("github")
    if not tok:
        return None
    try:
        j = _api_get(_private_cfg(cfg), "github", path, tok, timeout)
    except Exception:
        return None
    if not j:
        return None
    return base64.b64decode(j.get("content") or "").decode("utf-8", "ignore")


def probe(cfg=None):
    """连通性体检：打印每个源的读能力，给排障用。"""
    cfg = cfg or load_config()
    rows = []
    probe_path = os.environ.get("REMOTE_PROBE_PATH", "watchlist.json")
    for name in cfg["read_order"]:
        base = "github" if name.startswith("github") else name
        if not configured(cfg, base):
            rows.append((name, "未配置", "-", "-"))
            continue
        url = _fill(RAW_TMPL[name], cfg, base, probe_path)
        if base == "gitcode":
            url += "?ref=%s" % (cfg["provider"][base].get("branch") or "master")
        t0 = time.time()
        try:
            data = _fetch(url, 10)
            rows.append((name, "OK", "%.2fs" % (time.time() - t0), "%dB" % len(data)))
        except Exception as e:
            rows.append((name, "FAIL", "%.2fs" % (time.time() - t0),
                         type(e).__name__))
    for name in ("github", "gitcode", "gitee"):
        if configured(cfg, name):
            rows.append((name + " token", "有" if token(name) else "缺", "-", "-"))
    for r in rows:
        _say("%-12s %-8s %-8s %s" % r)
    return rows


if __name__ == "__main__":
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "probe").lower()
    if cmd == "probe":
        probe()
    elif cmd == "get":
        p = sys.argv[2]
        d = read(p)
        _say("MISS" if d is None else "OK %d bytes" % len(d))
        if d:
            sys.stdout.write(d.decode("utf-8", "ignore")[:2000] + "\n")
    else:
        _say("用法: remote.py [probe|get <path>]")
