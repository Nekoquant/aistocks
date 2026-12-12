# -*- coding: utf-8 -*-
"""把本地文件批量推到 GitHub 主仓（Git Data API：blob → tree → commit → ref）。

为什么不用 contents API 逐个 PUT：
  每个 PUT 都是一次 commit，50 个文件要 50 次往返，本机实测单次 20s+，
  整仓要十几分钟，还容易撞速率限制。Git Data API 可以把全部文件压成
  一次 commit，请求数只跟文件数线性相关，且不产生中间提交历史。

用法：
    python push_github.py               # 推 boot.py 里 CORE+DATA 清单
    python push_github.py a.py b.json   # 只推指定文件
    python push_github.py --dry         # 只打印清单和体量，不真推
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

import boot
import remote

API = "https://api.github.com"
OWNER = "Nekoquant"
REPO = "aistocks"
BRANCH = "master"

# 远端仓库把看板放在 dashboards/ 下，但本地真实构建目录在 WorkBuddy 工作区，
# 不在部署目录里（两份会不同步，所以不做拷贝）。用环境变量可覆盖。
DASH_DIR = (os.environ.get("DASH_DIR")
            or r"C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards")


def local_path(rel):
    rel = rel.replace("\\", "/")
    if rel.startswith("dashboards/"):
        return os.path.join(DASH_DIR, rel[len("dashboards/"):].replace("/", os.sep))
    return os.path.join(os.getcwd(), rel.replace("/", os.sep))


def gh(method, path, body=None, timeout=60, token=None):
    tok = token or remote.token("github")
    if not tok:
        raise RuntimeError("缺少 GitHub 令牌")
    url = API + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + tok,
        "Accept": "application/vnd.github+json",
        "User-Agent": "ashare-push/1.0",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:300]
        raise RuntimeError("HTTP %s %s %s -> %s" % (e.code, method, path, detail))


def head_commit():
    """取当前分支 head 的 commit sha；空仓返回 None。"""
    try:
        r = gh("GET", "/repos/%s/%s/git/ref/heads/%s" % (OWNER, REPO, BRANCH))
        return r["object"]["sha"]
    except Exception:
        return None


def make_blob(data):
    r = gh("POST", "/repos/%s/%s/git/blobs" % (OWNER, REPO), {
        "content": base64.b64encode(data).decode("ascii"),
        "encoding": "base64",
    })
    return r["sha"]


def build_tree(files, base_tree=None):
    """files: {相对路径: bytes}。按目录递归建树，返回根 tree sha。"""
    root = {}
    for path, data in files.items():
        parts = path.replace("\\", "/").split("/")
        node = root
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = data

    def upload(node, label):
        entries = []
        for name, val in sorted(node.items()):
            if isinstance(val, dict):
                entries.append({
                    "path": name, "mode": "040000", "type": "tree",
                    "sha": upload(val, label + "/" + name),
                })
            else:
                entries.append({
                    "path": name, "mode": "100644", "type": "blob",
                    "sha": make_blob(val),
                })
        body = {"tree": entries}
        if label == "" and base_tree:
            body["base_tree"] = base_tree
        t0 = time.time()
        r = gh("POST", "/repos/%s/%s/git/trees" % (OWNER, REPO), body)
        print("  tree %-28s %d 项  %.1fs" % (label or "/", len(entries), time.time() - t0))
        return r["sha"]

    return upload(root, "")


def main():
    args = [a for a in sys.argv[1:]]
    dry = "--dry" in args
    args = [a for a in args if not a.startswith("--")]

    if args:
        paths = args
    else:
        paths = boot.CORE + boot.DATA

    files = {}
    missing = []
    for rel in paths:
        p = local_path(rel)
        if not os.path.exists(p):
            missing.append(rel)
            continue
        with open(p, "rb") as f:
            files[rel] = f.read()

    total = sum(len(v) for v in files.values())
    print("待推 %d 个文件，共 %.2f MB" % (len(files), total / 1048576.0))
    if missing:
        print("本地缺失（跳过）：" + ", ".join(missing))

    # 公开仓门禁：批量推也要过，别让「一次推 60 个」成为漏检的缝隙
    try:
        import privacy_guard
        blocked = []
        for rel, blob in files.items():
            verdict, hits = privacy_guard.check(rel, blob)
            if verdict == "block":
                blocked.append((rel, hits))
            elif verdict == "warn":
                print("  [privacy] warn %-40s %s" % (rel, hits[0][1][:60]))
        if blocked:
            print("\n拒绝推送：以下文件含硬敏感内容，已中止（未发任何请求）")
            for rel, hits in blocked:
                print("  %-40s %s" % (rel, "；".join(h[1] for h in hits)[:90]))
            print("这些内容应改用 remote.write_private() 进私有仓。")
            return 2
    except ImportError:
        pass

    if dry:
        for k in sorted(files):
            print("  %-46s %8d" % (k, len(files[k])))
        return 0

    parent = head_commit()
    print("父提交：%s" % (parent[:10] if parent else "无（空仓）"))
    base_tree = None
    if parent:
        base_tree = gh("GET", "/repos/%s/%s/git/commits/%s"
                       % (OWNER, REPO, parent))["tree"]["sha"]

    t0 = time.time()
    tree_sha = build_tree(files, base_tree=base_tree)
    msg = "sync: %d files from local workspace" % len(files)
    commit = gh("POST", "/repos/%s/%s/git/commits" % (OWNER, REPO), {
        "message": msg, "tree": tree_sha,
        "parents": [parent] if parent else [],
    })
    sha = commit["sha"]
    if parent:
        gh("PATCH", "/repos/%s/%s/git/refs/heads/%s" % (OWNER, REPO, BRANCH),
           {"sha": sha, "force": False})
    else:
        gh("POST", "/repos/%s/%s/git/refs" % (OWNER, REPO),
           {"ref": "refs/heads/" + BRANCH, "sha": sha})
    print("提交 %s  用时 %.1fs" % (sha[:10], time.time() - t0))
    print("https://github.com/%s/%s/commit/%s" % (OWNER, REPO, sha))
    return 0


if __name__ == "__main__":
    sys.exit(main())
