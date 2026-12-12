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

TOKEN_PATH = r"D:\ashare-watchdog\gitee_token.txt"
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


def main():
    if not os.path.exists(LOCAL):
        print("ERR: local data not found:", LOCAL)
        return 1
    token = open(TOKEN_PATH, encoding="utf-8").read().strip()
    raw = open(LOCAL, "rb").read()
    pkg = json.loads(raw.decode("utf-8"))
    gen = (pkg.get("d") or {}).get("generated", "?")
    print("local generated:", gen, "bytes:", len(raw))

    # 先查 sha（存在则更新，不存在则创建）
    sha = None
    try:
        meta = json.loads(_get(API + "?access_token=" + token).decode("utf-8"))
        if isinstance(meta, dict):
            sha = meta.get("sha")
    except Exception as e:
        print("lookup:", type(e).__name__, str(e)[:80])

    payload = {
        "content": base64.b64encode(raw).decode("ascii"),
        "message": "dashboard data %s" % gen,
        "branch": "master",
    }
    method = "PUT"
    if sha:
        payload["sha"] = sha
    else:
        method = "POST"  # 新文件必须 POST，PUT 只用于更新
    out = json.loads(_req(API + "?access_token=" + token, payload, method).decode("utf-8"))
    print("pushed sha:", (out.get("content") or {}).get("sha", "")[:10])

    # 回读校验（走 API，不用 raw）
    check = json.loads(_get(API + "?access_token=" + token).decode("utf-8"))
    got = base64.b64decode(check["content"])
    ok = got == raw
    print("verify:", "OK" if ok else "MISMATCH", "remote bytes:", len(got))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
