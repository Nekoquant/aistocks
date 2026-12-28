# -*- coding: utf-8 -*-
"""把 build.py 生成的 review-data.json 推到 GitCode，供线上看板运行时加载。

用法：python push_dashboard_data.py
凭据：D:\\ashare-watchdog\\gitee_token.txt（文件名沿用旧名，内容是 GitCode 令牌）
路径：dashboards/review-data.json（仓库 neko-quant/aistocks）
注意：
1) 回读校验必须走 contents API，不能用 raw（raw 有 CDN 缓存）。
2) GitCode 的 access_token 必须放 query，放 body 会 401（2026-12-12 实测）。
"""
import base64
import json
import os
import sys
import urllib.request

# 令牌位置：GITCODE_TOKEN_FILE 环境变量优先，其次按候选链回落到第一个存在的文件
_TOKEN_CANDS = [
    os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "gitee_token.txt")),
    r"D:\ashare-watchdog\gitee_token.txt",
    os.path.expanduser(os.path.join("~", ".aistocks", "gitcode_token")),
]


def _token_path():
    env = os.environ.get("GITCODE_TOKEN_FILE")
    if env:
        return env
    for p in _TOKEN_CANDS:
        if os.path.exists(p):
            return p
    return _TOKEN_CANDS[0]


TOKEN_PATH = _token_path()
REPO = "neko-quant/aistocks"
PATH = "dashboards/review-data.json"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review-data.json")
API = "https://api.gitcode.com/api/v5/repos/%s/contents/%s" % (REPO, PATH)


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "aistocks/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def _req(url, data=None, method="GET"):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        url, data=body, method=method,
        headers={"Content-Type": "application/json", "User-Agent": "aistocks/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _push_file(local, repo_path):
    """把一个本地文件推到仓库对应路径，回读校验。返回 True/False。"""
    api = "https://api.gitcode.com/api/v5/repos/%s/contents/%s" % (REPO, repo_path)
    token = open(TOKEN_PATH, encoding="utf-8").read().strip()
    raw = open(local, "rb").read()
    sha = None
    try:
        meta = json.loads(_get(api + "?access_token=" + token).decode("utf-8"))
        if isinstance(meta, dict):
            sha = meta.get("sha")
    except Exception as e:
        print("lookup %s:" % repo_path, type(e).__name__, str(e)[:80])
    payload = {
        "content": base64.b64encode(raw).decode("ascii"),
        "message": "dashboard %s" % os.path.basename(local),
        "branch": "master",
    }
    method = "PUT"
    if sha:
        payload["sha"] = sha
    else:
        method = "POST"  # 新文件必须 POST，PUT 只用于更新
    out = json.loads(_req(api + "?access_token=" + token, payload, method).decode("utf-8"))
    print("pushed %-28s sha: %s" % (repo_path, (out.get("content") or {}).get("sha", "")[:10]))
    check = json.loads(_get(api + "?access_token=" + token).decode("utf-8"))
    got = base64.b64decode(check["content"])
    ok = got == raw
    print("verify %-28s %s remote bytes: %d" % (repo_path, "OK" if ok else "MISMATCH", len(got)))
    return ok


def main():
    if not os.path.exists(LOCAL):
        print("ERR: local data not found:", LOCAL)
        return 1
    if not os.path.exists(TOKEN_PATH):
        print("ERR: 令牌文件不存在：", TOKEN_PATH)
        return 1
    pkg = json.loads(open(LOCAL, "rb").read().decode("utf-8"))
    print("local generated:", (pkg.get("d") or {}).get("generated", "?"),
          "bytes:", os.path.getsize(LOCAL))
    ok = _push_file(LOCAL, PATH)
    # 盯盘池：页面运行时拉它，三站数据就不再依赖"谁今天发过"
    wlocal = os.path.join(os.path.dirname(LOCAL), "watch-data.json")
    if os.path.exists(wlocal):
        ok = _push_file(wlocal, "dashboards/watch-data.json") and ok
    else:
        print("watch-data.json 缺失，跳过（先跑 build.py）")
    # 盘中时轴回放数据（逐分钟快照 + 逐5分钟演算），随看板运行时加载
    tlocal = os.path.join(os.path.dirname(LOCAL), "timeline.json")
    if os.path.exists(tlocal):
        ok = _push_file(tlocal, "dashboards/timeline.json") and ok
    else:
        print("timeline.json 缺失，跳过（先跑 build.py）")
    # 8+1 交易台面板数据（desk.py 产出，盘中每 5 分钟更新，看板运行时加载）
    d8local = os.path.join(os.path.dirname(LOCAL), "desk-data.json")
    if os.path.exists(d8local):
        ok = _push_file(d8local, "dashboards/desk-data.json") and ok
    else:
        print("desk-data.json 缺失，跳过（先跑 desk.py 与 build.py）")
    # 盘前 R2 最终标的（r2.py 09:25 竞价产出，盘中增量刷新）
    r2local = os.path.join(os.path.dirname(LOCAL), "r2-data.json")
    if os.path.exists(r2local):
        ok = _push_file(r2local, "dashboards/r2-data.json") and ok
    else:
        print("r2-data.json 缺失，跳过（先跑 r2.py 与 build.py）")
    # 创板择时反核策略模拟盘：实时净值 + 今日/明日候选标的（09:25 竞价后更新一次）
    simlocal = os.path.join(os.path.dirname(LOCAL), "sim-data.json")
    if os.path.exists(simlocal):
        ok = _push_file(simlocal, "dashboards/sim-data.json") and ok
    else:
        print("sim-data.json 缺失，跳过（先跑 sim_dashboard.py 与 build.py）")
    # 版本清单一起推：别的账号/别的机器打开仓库就能比对自己是不是旧代码
    vlocal = os.path.join(os.path.dirname(LOCAL), "VERSION.json")
    if os.path.exists(vlocal):
        ok = _push_file(vlocal, "dashboards/VERSION.json") and ok
    else:
        print("VERSION.json 缺失，跳过（先跑 build.py）")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
