# -*- coding: utf-8 -*-
"""给各看板目录的 index.html 注入微信/社交分享卡片元信息（og / twitter / image_src）。

分享图放站点自身目录 `og.png`，URL 带 sharecode —— 站点对无 sharecode 的静态资源
返回 403，带 sharecode 后同源可抓（且不受第三方图床防盗链影响）。
每个目录用自己的域名 + 自己的 sharecode，重新发布后 sharecode 不变。
"""
import os
import re
import shutil

BASE = os.path.dirname(os.path.abspath(__file__))
SRC_IMG = os.path.join(BASE, "..", "lly_header.png")

SITES = {
    "review":   ("review", "https://signal-review-dashboard.app.workbuddy.host", "3OTNE5OH66"),
    "review_b": ("review", "https://signal-review-dashboard-b.app.workbuddy.host", "OGGBFXW7YR"),
    "review_d": ("review", "https://signal-review-dashboard-d.app.workbuddy.host", "IMV47MLAXV"),
    "review_a": ("review", "https://signal-review-dashboard-a.app.workbuddy.host", "O237YM2WGU"),
    "review_e": ("review", "https://signal-review-dashboard-e.app.workbuddy.host", "RO3LT25XV4"),
    "watch":    ("watch", "https://stock-live-dashboard-82459.app.workbuddy.host", "3DT5F4Q6FT"),
    "watch_b":  ("watch", "https://a-share-watch-dashboard-b.app.workbuddy.host", "UKPLEX4ATY"),
    "watch_d":  ("watch", "https://a-share-watch-dashboard-d.app.workbuddy.host", "KR2YZQLLTQ"),
    "watch_a":  ("watch", "https://a-share-watch-dashboard-a.app.workbuddy.host", "TTI4IMUK42"),
    "watch_e":  ("watch", "https://a-share-watch-dashboard-e.app.workbuddy.host", "MZ5WHWO6LN"),
    "hub":      ("hub", "https://a-share-dashboard-hub.app.workbuddy.host", "732L344HLO"),
}

META = {
    "review": ("信号复盘看板",
               "A股复盘看板：今日主线题材、板块轮动、龙虎榜、ETF 资金流与情绪指标，每日收盘后更新"),
    "watch": ("A股盯盘看板",
              "A股盯盘看板：实时分时、个股异动与资金流向，盘中随时刷新"),
    "hub": ("信号看板 · 固定入口",
            "信号看板固定入口：自动跳转到最近更新的复盘 / 盯盘看板"),
}


def block(title, desc, img):
    return (
        f'<meta name="description" content="{desc}">\n'
        '<meta property="og:type" content="website">\n'
        f'<meta property="og:title" content="{title}">\n'
        f'<meta property="og:description" content="{desc}">\n'
        f'<meta property="og:image" content="{img}">\n'
        '<meta property="og:image:width" content="1080">\n'
        '<meta property="og:image:height" content="1080">\n'
        '<meta property="og:image:type" content="image/png">\n'
        '<meta name="twitter:card" content="summary">\n'
        f'<meta name="twitter:title" content="{title}">\n'
        f'<meta name="twitter:description" content="{desc}">\n'
        f'<meta name="twitter:image" content="{img}">\n'
        f'<meta itemprop="image" content="{img}">\n'
        f'<link rel="image_src" href="{img}">'
    )


for d, (kind, host, code) in SITES.items():
    p = os.path.join(BASE, d, "index.html")
    if not os.path.exists(p):
        print("skip(no dir)", d)
        continue
    # 分享图落到站点目录，爬虫可同源抓取
    shutil.copyfile(SRC_IMG, os.path.join(BASE, d, "og.png"))

    title, desc = META[kind]
    img = f"{host}/og.png?sharecode={code}"
    html = open(p, encoding="utf-8").read()
    blk = block(title, desc, img)

    if "og:image" in html:
        html = re.sub(r'<meta name="description".*?<link rel="image_src"[^>]*>', blk,
                      html, count=1, flags=re.S)
        note = "updated"
    else:
        m = re.search(r"<title>.*?</title>", html)
        if not m:
            print("skip(no title)", d)
            continue
        html = html[:m.start()] + blk + "\n" + html[m.start():]
        note = "inserted"
    open(p, "w", encoding="utf-8").write(html)
    print(f"{d:9s} {note:8s} og={img}")
