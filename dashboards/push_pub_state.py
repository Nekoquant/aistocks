# -*- coding: utf-8 -*-
"""推送 pub-state.json（发布状态）到 GitCode，供固定入口 hub 读取。

用法：python push_pub_state.py
每次某账号发布完 review_b/review_c/watch_b/watch_c 后，
先用 mark_publish.py 登记，再跑本脚本推上去。
注意：GitCode 的 access_token 必须放 query（放 body 会 401）。
"""
import base64
import json
import os
import sys
import urllib.request

TOKEN_PATH = r"D:\ashare-watchdog\gitee_token.txt"
API = "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/contents/dashboards/pub-state.json"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pub-state.json")


def _get(url):
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "aistocks/1.0"}), timeout=30
    ) as r:
        return r.read()


def main():
    token = open(TOKEN_PATH, encoding="utf-8").read().strip()
    raw = open(LOCAL, "rb").read()
    sha = None
    try:
        meta = json.loads(_get(API + "?access_token=" + token).decode("utf-8"))
        if isinstance(meta, dict):
            sha = meta.get("sha")
    except Exception:
        pass
    payload = {
        "content": base64.b64encode(raw).decode("ascii"),
        "message": "dashboard pub state",
        "branch": "master",
    }
    method = "PUT"
    if sha:
        payload["sha"] = sha
    else:
        method = "POST"
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        API + "?access_token=" + token, data=body, method=method,
        headers={"Content-Type": "application/json", "User-Agent": "aistocks/1.0"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read().decode("utf-8"))
    print("pushed:", (out.get("content") or {}).get("sha", "")[:10])
    check = json.loads(_get(API + "?access_token=" + token).decode("utf-8"))
    ok = base64.b64decode(check["content"]) == raw
    print("verify:", "OK" if ok else "MISMATCH")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
