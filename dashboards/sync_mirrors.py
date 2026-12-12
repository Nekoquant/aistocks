# -*- coding: utf-8 -*-
"""把主构建（review/ watch/）同步到三个账号各自的发布目录。

发布能力绑定"本地目录"，所以每个账号必须有一个独立目录。
每次 build.py 之后跑本脚本，保证三个账号下次发布时拿到的是同一份最新功能版本。
数据本身已外置到 Gitee（review-data.json），三个目录看到的数据天然一致。

关键：index.html 里 og:image / twitter:image / itemprop:image / image_src 四行
必须保留各子站自己的域名与 sharecode（社交卡片指向自己的站点），
复制后按目录回填，避免镜像把 A 的分享卡域名带到 B/C。

用法：python sync_mirrors.py
"""
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PAIRS = [("review", ["review_b", "review_c"]),
         ("watch", ["watch_b", "watch_c"])]
ASSETS = {"index.html", "echarts.min.js", "sw.js", "icon.svg", "manifest.json"}

# 需要按目录保留的 meta 行（含自站域名 + sharecode）
META_PATTERNS = [
    r'<meta property="og:image" content="[^"]*"[^>]*>',
    r'<meta name="twitter:image" content="[^"]*"[^>]*>',
    r'<meta itemprop="image" content="[^"]*"[^>]*>',
    r'<link rel="image_src" href="[^"]*"[^>]*>',
]


def extract_meta(html):
    """按顺序取出四行 meta（缺失则为 None）"""
    out = []
    for pat in META_PATTERNS:
        m = re.search(pat, html)
        out.append(m.group(0) if m else None)
    return out


def restore_meta(html, saved):
    """把 saved 里的 meta 按顺序写回（仅当目标存在对应行）"""
    for pat, line in zip(META_PATTERNS, saved):
        if not line:
            continue
        html = re.sub(pat, lambda _m, s=line: s, html, count=1)
    return html


def sync_file(src_path, dst_path, keep_meta):
    with open(src_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        content = f.read()
    if keep_meta:
        content = restore_meta(content, keep_meta)
    with open(dst_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(content)


def main():
    for src, dsts in PAIRS:
        sp = os.path.join(HERE, src)
        if not os.path.isdir(sp):
            print("MISSING source:", sp)
            return 1
        for dst in dsts:
            dp = os.path.join(HERE, dst)
            os.makedirs(dp, exist_ok=True)

            # 1. 先记住该目录 index.html 自己的社交卡片 meta
            keep_meta = None
            dst_index = os.path.join(dp, "index.html")
            if os.path.exists(dst_index):
                with open(dst_index, "r", encoding="utf-8", errors="surrogateescape") as f:
                    keep_meta = extract_meta(f.read())

            # 2. 清掉旧文件（只清受控资源，不碰别的）
            for fn in os.listdir(dp):
                if fn in ASSETS:
                    os.remove(os.path.join(dp, fn))

            # 3. 复制（index.html 走带 meta 回填的通道）
            for fn in ASSETS:
                s = os.path.join(sp, fn)
                if not os.path.exists(s):
                    continue
                d = os.path.join(dp, fn)
                if fn == "index.html":
                    sync_file(s, d, keep_meta)
                else:
                    shutil.copy2(s, d)

            n = len([f for f in os.listdir(dp) if f in ASSETS])
            kept = "meta:" + ("kept" if keep_meta and any(keep_meta) else "none")
            print("synced %s -> %s (%d files, %s)" % (src, dst, n, kept))
    return 0


if __name__ == "__main__":
    sys.exit(main())
