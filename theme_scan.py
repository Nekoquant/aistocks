#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""热词监测 · 试运行版（只记录，不推送）

五段管线：
  ① 榜单采集   题材榜 / 快讯 / 人气榜 / 股吧 / 大V
  ② 去噪去重   正文哈希去重 + 单作者限权
  ③ 成词打分   官方题材名 + 新词 n-gram（与题材名对齐）
  ④ 先行闸门   试运行阶段只标注不拦（无分时历史，lead time 记 pending）
  ⑤ 落库       每轮全量落盘 + HTML 报告，不回推

数据源（均已实测）：
  淘股吧题材榜  https://www.tgb.cn/ticai/getTiCaiList        288 题材，含排名/昨排名/涨停数/量比
  东财快讯      np-listapi.eastmoney.com getFastNewsList     含 showTime 与 stockList
  东财人气榜    emappdata.eastmoney.com stockrank            含 rk / hisRc（排名变化）
  东财股吧      guba.eastmoney.com/list,<code>.html          5 列：阅读/评论/标题/作者/最后更新
  淘股吧大V     /user/blog/moreTopic?userID=                 需 cookie（~/.aistocks/tgb_cookie）

用法：
  python theme_scan.py                    # 扫一轮，落盘 + 出 HTML
  python theme_scan.py --no-guba          # 跳过股吧抽样（省 20 请求）
  python theme_scan.py --news-hours 8     # 快讯回看小时数
  python theme_scan.py --dry-run          # 只打印不落盘
"""
import argparse
import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SCANDIR = os.path.join(DATA, "theme_scan")
REPDIR = os.path.join(HERE, "reports")
STATE = os.path.join(DATA, "theme_state.json")
COOKIE_FILE = os.path.expanduser("~/.aistocks/tgb_cookie")
VIP_LIST = os.path.join(r"C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50", "data", "vip_list.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# ---------------------------------------------------------------- 参数
NG_MIN, NG_MAX = 2, 4
# 泛前缀：这些词出现在几十个题材名里，拿去数新闻只会数出「科技股」「中国资产」这类套话
GENERIC_KW = set("""
科技 中国 智能 创新 服务 电子 工业 数字 消费 产业 全球 行业 政策 数据 汽车 医药 农业
概念 板块 指数 龙头 方向 预期 新兴 高端 大厂 国产 海外 美国 美元 市场 公司 集团 制造
""".split())

# 题材名的泛后缀：剥掉后才能拿到「量子」「比亚迪」「半导体」这种真核心
SUFFIX = ("出口管制", "产业链", "供应链", "概念", "板块", "指数", "龙头", "方向", "预期",
          "题材", "信息", "科技", "技术", "设备", "材料", "产品", "服务", "应用", "行业",
          "市场", "车辆", "部队", "三剑客", "三巨头")


def core_name(nm):
    """剥掉泛后缀，得到题材的核心词。剥到 2 字为止，避免剥空。"""
    s = nm
    for _ in range(4):
        hit = None
        for suf in SUFFIX:
            if len(s) > len(suf) + 1 and s.endswith(suf):
                hit = suf
                break
        if not hit:
            break
        s = s[: -len(hit)]
    return s
# n-gram 跨词边界的典型碎片：词尾落在这些行情动词/连接词上
BAD_TAIL = ("震荡", "拉升", "涨停", "跌停", "等多", "涨超", "跌超", "回落",
            "走高", "走低", "上板", "开板", "收涨", "收跌", "续涨", "跟涨")
MIN_GRAM_FREQ = 3          # 新词最低频次
MIN_THEME_JUMP = 20        # 题材排名跃升下限（试运行参考值）
THEME_TOP = 30             # 报告展示题材数
WORD_TOP = 40              # 报告展示词数

# 停用词：只挡"到处都有、无信息量"的，宁窄勿宽
STOP = set("""
我们 你们 他们 自己 大家 今天 明天 昨天 今日 昨日 目前 现在 今年 去年 明年 近期 最近 本周 上周 下周
已经 可以 可能 应该 需要 必须 没有 不是 就是 还是 因为 所以 但是 而且 如果 虽然 以及 并且 不过
这个 那个 这些 那些 这样 那样 什么 怎么 为什么 多少 几个 一些 很多 非常 特别 比较 更加 一个 一直
表示 认为 指出 强调 提到 介绍 显示 预计 预期 分析 观察 建议 提醒 关注 注意 消息 报道 记者 继续
市场 公司 股票 股价 板块 概念 指数 行情 资金 机构 投资者 散户 主力 游资 龙头 涨停 跌停 涨跌
上涨 下跌 大涨 大跌 反弹 回调 震荡 走强 走弱 新高 新低 放量 缩量 成交 成交额 换手 市值 收盘 开盘
亿元 万元 百万 千万 百分点 同比 环比 左右 以上 以下 之间 方面 情况 问题 影响 原因 结果 目前看
公告 股份 有限 集团 科技 发展 相关 进行 通过 发布 完成 实现 达到 超过 下降 增长 增加 减少 分别
早盘 午后 盘中 尾盘 午盘 全天 今日收盘 明日 下周 上午 下午 早上 晚上 时间 时候 位置 空间
复盘 实盘 模拟 龙虎榜 榜单 排名 数据 统计 情况 说明 内容 文章 帖子 观点 逻辑 情绪 预期差
买入 卖出 加仓 减仓 清仓 建仓 持仓 仓位 止盈 止损 目标价 打板 接力 首板 二板 三板 连板 炸板
低吸 半路 撬板 排板 隔夜 套利 做多 做空 梭哈 满仓 空仓 小仓 重仓 轻仓 试仓 对冲 波段 趋势
中国 美国 美元 人民币 交易 技术 信息 服务 目标 成立 回购 增持 减持 分红 业绩 营收 净利
目前 有关 方面 等等 情况 一是 二是 三是 其中 此外 同时 另外 总之 整体 部分 主要 重要 重点
异动 记录 分享 感谢 支持 转发 点赞 学习 请教 老师 新手 小白 笔记 思考 计划 策略 机会 风险
不会 达成 平台 个人 高位 收入 等多 分别 相关 有关 公司 表示 目前 已经 可以 需要
个月 半年 全年 低开 高开 平开 资产 净值 规模 份额 价格 金额 数量 比例 幅度 区间 水平
一天 再次 交流 交换 题材 百倍 时候 不能 不要 一样 之后 之前 现在 感觉 应该 其实 真是 确实
""".split())

# 新闻标题套话：只在新闻侧过滤，避免误伤社区里的真实题材词
NEWS_STOP = set("""
涨超 跌超 拉升 跳水 亿美元 亿元 万元 合作 创新 项目 业务 价格 智能 突破 阶段 首次 利润 季度
利率 融资 短线 收盘 开盘 盘前 盘中 消息 公告 宣布 发布 表示 预计 计划 净利 营收 同比 环比
增长 下降 亏损 扭亏 提价 降价 中标 签约 投产 获批 上市 停牌 复牌 解禁 减持 增持 回购 分红
送转 配股 定增 可转债 股权 增资 注资 设立 成立 投资 扩产 产能 订单 销量 产量 出口 进口
关税 补贴 政策 监管 处罚 立案 调查 诉讼 仲裁 违约 债务 评级 目标价 上调 下调 维持 覆盖
跟踪 点评 快讯 报 电 讯 记者 编辑 来源 声明 提示 报告 数据 显示 截至 目前 今日 昨日 本周
""".split())

STOP_CHARS = set("的了和与及或在是有为对从到把被将让给向于以其之而且并也都很更最")

# 停用词的全部 2-4 字子串：挡住「龙虎榜→龙虎/虎榜」这类残片
STOP_SUB = set()
for _w in STOP:
    for _L in range(NG_MIN, NG_MAX + 1):
        for _i in range(0, max(len(_w) - _L + 1, 0)):
            STOP_SUB.add(_w[_i:_i + _L])


# ---------------------------------------------------------------- 基础
def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def load_cookie():
    if os.path.exists(COOKIE_FILE):
        try:
            return open(COOKIE_FILE, encoding="utf-8").read().strip()
        except OSError:
            pass
    return ""


COOKIE = ""


def http_get(url, referer=None, enc="utf-8", timeout=20, retry=1):
    last = None
    for i in range(retry + 1):
        try:
            h = {"User-Agent": UA, "Accept-Encoding": "gzip"}
            if referer:
                h["Referer"] = referer
            if COOKIE:
                h["Cookie"] = COOKIE
            r = urllib.request.Request(url, headers=h)
            d = urllib.request.urlopen(r, timeout=timeout).read()
            if d[:2] == b"\x1f\x8b":
                d = gzip.decompress(d)
            return d.decode(enc, "ignore")
        except Exception as e:      # noqa: BLE001
            last = e
            if i < retry:
                time.sleep(1.2)
    raise last


def http_post_json(url, payload, referer=None, timeout=20):
    body = json.dumps(payload).encode("utf-8")
    h = {"User-Agent": UA, "Accept-Encoding": "gzip",
         "Content-Type": "application/json", "Referer": referer or url}
    r = urllib.request.Request(url, headers=h, data=body)
    d = urllib.request.urlopen(r, timeout=timeout).read()
    if d[:2] == b"\x1f\x8b":
        d = gzip.decompress(d)
    return json.loads(d.decode("utf-8", "ignore"))


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s).replace("\xa0", " ").replace("\u3000", " ")
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- ① 采集
def fetch_themes():
    """淘股吧题材榜：288 个官方题材，含排名与昨日排名。"""
    try:
        t = http_get("https://www.tgb.cn/ticai/getTiCaiList",
                     referer="https://www.tgb.cn/ticai/ranking")
        j = json.loads(t)
        L = (j.get("dto") or {}).get("list") or []
    except Exception as e:      # noqa: BLE001
        log("题材榜失败：%s" % e)
        return []
    out = []
    for x in L:
        name = (x.get("materialName") or "").strip()
        if not name:
            continue
        try:
            cur = int(x.get("sort") or 0)
            hist = int(x.get("sortHistory") or 0)
        except (TypeError, ValueError):
            cur = hist = 0
        out.append({
            "name": name,
            "rank": cur,
            # sortHistory 不是昨日排名：它与 sort 的相关系数只有 -0.06，
            # 且在 hot/limitUp/amount/ratio 四种排序下取值完全不变，
            # 所以是独立的「长期热度排名」维度，不能拿来算跃升。
            "hist": hist,
            "limit_up": x.get("limitUpStocks") or 0,
            "up": x.get("upNum") or 0,
            "down": x.get("downNum") or 0,
            "ratio": x.get("materialAmountRatio") or 0,
            "event_num": x.get("newEventNum") or 0,
            "label": x.get("label") or "",
        })
    log("题材榜 %d 个题材" % len(out))
    return out


def fetch_news(hours=8, max_pages=12):
    """东财快讯：标题 + 时间 + 自带关联股票代码。"""
    cutoff = datetime.now() - timedelta(hours=hours)
    out, sort_end = [], ""
    for p in range(max_pages):
        u = ("https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
             "?client=web&biz=web_724&fastColumn=102&sortEnd=%s&pageSize=100&req_trace=1"
             % urllib.parse.quote(sort_end))
        try:
            j = json.loads(http_get(u, referer="https://kuaixun.eastmoney.com/"))
        except Exception as e:      # noqa: BLE001
            log("快讯第 %d 页失败：%s" % (p + 1, e))
            break
        d = j.get("data") or {}
        L = d.get("fastNewsList") or []
        if not L:
            break
        stop = False
        for x in L:
            st = (x.get("showTime") or "").strip()
            try:
                dt = datetime.strptime(st, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if dt < cutoff:
                stop = True
                continue
            title = (x.get("title") or "").strip()
            if not title:
                continue
            out.append({
                "t": st,
                "title": title,
                "stocks": [c.split(".")[-1] for c in (x.get("stockList") or [])],
            })
        sort_end = d.get("sortEnd") or ""
        if stop or not sort_end:
            break
    log("快讯 %d 条（近 %d 小时）" % (len(out), hours))
    return out


def fetch_pop(topn=100):
    """东财人气榜：code + 当前排名 + 昨日排名。"""
    try:
        j = http_post_json(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            {"appId": "appId01", "globalId": "786e4c21-70dc-435a-93bb-38",
             "srcSecurityCode": "", "sortType": 0, "sortRule": 1,
             "pageSize": topn, "pageNo": 1},
            referer="https://guba.eastmoney.com/rank/")
        L = j.get("data") or []
    except Exception as e:      # noqa: BLE001
        log("人气榜失败：%s" % e)
        return []
    out = []
    for x in L:
        code = (x.get("sc") or "").upper()
        if len(code) < 8:
            continue
        out.append({"code": code, "rank": x.get("rk"), "prev": x.get("hisRc")})
    log("人气榜 %d 只" % len(out))
    return out


def sina_quotes(codes):
    """批量取名称与涨跌幅。codes 形如 sh600519。"""
    out = {}
    codes = [c for c in codes if c]
    for i in range(0, len(codes), 60):
        batch = codes[i:i + 60]
        try:
            t = http_get("https://hq.sinajs.cn/list=" + ",".join(batch),
                         referer="https://finance.sina.com.cn/", enc="gbk")
        except Exception as e:      # noqa: BLE001
            log("行情批次失败：%s" % e)
            continue
        for line in t.strip().split("\n"):
            if '="' not in line:
                continue
            key = line.split("=")[0].split("_")[-1].strip()
            f = line.split('="')[1].split(",")
            if len(f) < 4:
                continue
            try:
                prev_close, price = float(f[2]), float(f[3])
                pct = (price / prev_close - 1) * 100 if prev_close else 0.0
            except (TypeError, ValueError):
                pct = 0.0
            out[key] = {"name": f[0], "pct": round(pct, 2), "code": key}
    return out


def to_sina(code6):
    code6 = str(code6).zfill(6)
    if code6.startswith(("60", "68", "51", "58", "11", "90")):
        return "sh" + code6
    return "sz" + code6


def fetch_guba(codes, limit=40, delay=1.4):
    """东财股吧列表标题。codes 为 6 位。

    东财对连续请求会降级返回 SPA 空壳（约 2.8KB、无 <tr>）。
    这种情况按「被限频」记一次并停止本轮到后续股票，不重试、不硬刷。
    """
    posts = []
    limited = False
    for idx, c in enumerate(codes):
        if idx and delay:
            time.sleep(delay)
        try:
            h = http_get("https://guba.eastmoney.com/list,%s.html" % c,
                         referer="https://guba.eastmoney.com/")
        except Exception as e:      # noqa: BLE001
            log("股吧 %s 失败：%s" % (c, e))
            continue
        if "<tr" not in h:
            log("股吧 %s 返回 SPA 空壳（疑似限频），本轮停止" % c)
            limited = True
            break
        n = 0
        for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", h):
            tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", tr)
            if len(tds) < 5:
                continue
            txt = [strip_tags(x) for x in tds]
            title, tm = txt[2], txt[4]
            if not title or title == "标题" or not re.search(r"\d{1,2}-\d{1,2}", tm):
                continue
            posts.append({"src": "guba", "stock": c, "stocks": [c], "title": title,
                          "author": txt[3], "time": tm,
                          "reads": txt[0], "replies": txt[1]})
            n += 1
            if n >= limit:
                break
    log("股吧 %d 条（%d 只）%s" % (len(posts), len(codes), " · 限频中断" if limited else ""))
    return posts


def fetch_vip_topics(max_users=24, max_posts=12):
    """淘股吧大V主帖标题（需 cookie）。"""
    if not COOKIE:
        log("无淘股吧 cookie，跳过大V")
        return []
    if not os.path.exists(VIP_LIST):
        log("缺 vip_list.json，跳过大V")
        return []
    try:
        vips = json.load(open(VIP_LIST, encoding="utf-8")).get("members") or []
    except (OSError, ValueError):
        return []
    posts = []
    for m in vips[:max_users]:
        uid = m.get("uid")
        if not uid:
            continue
        try:
            h = http_get("https://www.tgb.cn/user/blog/moreTopic?userID=%s" % uid,
                         referer="https://www.tgb.cn/")
        except Exception as e:      # noqa: BLE001
            log("大V %s 失败：%s" % (m.get("name"), e))
            continue
        if "loginyzmcode" in h:
            log("淘股吧登录态失效")
            break
        n = 0
        for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", h, re.S):
            tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", tr)
            if len(tds) < 8:
                continue
            a = re.search(r'<a[^>]+href="(/a/[^"]+)"[^>]*>([\s\S]*?)</a>', tr)
            if not a:
                continue
            title = strip_tags(a.group(2))
            if not title:
                continue
            posts.append({"src": "tgb", "stock": "", "stocks": [], "title": title,
                          "author": m.get("name") or str(uid),
                          "time": strip_tags(tds[3]),
                          "reads": strip_tags(tds[4]), "replies": ""})
            n += 1
            if n >= max_posts:
                break
    log("大V %d 条" % len(posts))
    return posts


# ---------------------------------------------------------------- ② 去噪
def dedupe(posts):
    """正文哈希去重：同一标题跨票/跨人重复只留一条，并累计来源面。"""
    seen = {}
    out = []
    for p in posts:
        key = hashlib.md5(re.sub(r"\W+", "", p["title"]).encode("utf-8")).hexdigest()
        if key in seen:
            seen[key]["dup"] += 1
            continue
        p = dict(p, dup=1)
        seen[key] = p
        out.append(p)
    dropped = len(posts) - len(out)
    log("去重后 %d 条（去除重复 %d 条）" % (len(out), dropped))
    return out


# ---------------------------------------------------------------- ③ 成词
CJK = re.compile(r"[\u4e00-\u9fa5]+")
LAT = re.compile(r"[A-Za-z][A-Za-z0-9]{1,9}")


def cjk_runs(text):
    return CJK.findall(text or "")


def ngrams(posts):
    """抽取 2-4 字中文 n-gram 与英文关键词，按「帖子数」计数（单帖重复只算一次）。"""
    cnt = Counter()
    where = defaultdict(set)       # gram -> 出现过的帖子下标
    nstop = set()                  # 新闻帖才额外过滤套话
    for i, p in enumerate(posts):
        local = set()
        is_news = p.get("src") == "news"
        for run in cjk_runs(p["title"]):
            n = len(run)
            for L in range(NG_MIN, NG_MAX + 1):
                for s in range(0, n - L + 1):
                    g = run[s:s + L]
                    if g[0] in STOP_CHARS or g[-1] in STOP_CHARS:
                        continue
                    if g in STOP or g in STOP_SUB or len(set(g)) == 1:
                        continue
                    if is_news and g in NEWS_STOP:
                        continue
                    if g.endswith(BAD_TAIL) or g.startswith(("等多", "分别", "其中")):
                        continue
                    if any(ch.isdigit() for ch in g):
                        continue
                    local.add(g)
        for w in LAT.findall(p["title"] or ""):
            local.add(w.upper())
        for g in local:
            cnt[g] += 1
            where[g].add(i)
    return cnt, where


def refine_grams(cnt, theme_names):
    """去掉被更长的、频次不相上下的词包含的子串；标注是否命中官方题材。"""
    items = [(g, c) for g, c in cnt.items() if c >= MIN_GRAM_FREQ]
    items.sort(key=lambda x: (-len(x[0]), -x[1]))
    kept = []
    for g, c in items:
        superseded = False
        for g2, c2 in kept:
            if g != g2 and g in g2 and c2 >= c * 0.8:
                superseded = True
                break
        if not superseded:
            kept.append((g, c))
    # 对齐官方题材：两字词歧义太大（「电子」会撞到「电子烟」），只做精确匹配；
    # 三字及以上才允许包含匹配，且优先取最短的那个题材名。
    by_len = sorted(theme_names, key=len)
    theme_hit = {}
    for g, _c in kept:
        if g in theme_names:
            theme_hit[g] = g
            continue
        if len(g) >= 3:
            for tn in by_len:
                if g in tn:
                    theme_hit[g] = tn
                    break
                if len(tn) >= 3 and tn in g:
                    theme_hit[g] = tn
                    break
    return kept, theme_hit


# ---------------------------------------------------------------- 基线状态
def load_state():
    if os.path.exists(STATE):
        try:
            d = json.load(open(STATE, encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("days"), dict):
                return d
        except (OSError, ValueError):
            pass
    return {"schema": 1, "days": {}}


def prev_snapshot(st, today):
    """取今天之前最近一个有记录的交易日的排名快照。"""
    days = st.get("days") or {}
    keys = sorted(k for k in days if k < today)
    if not keys:
        return None, None
    return keys[-1], days[keys[-1]]


def save_state(st, today, ranks, keep=90):
    days = st.setdefault("days", {})
    days[today] = {k: v for k, v in ranks.items() if v}
    for k in sorted(days)[:-keep]:
        days.pop(k, None)
    os.makedirs(DATA, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATE)


# ---------------------------------------------------------------- 主流程
def run(args):
    global COOKIE
    COOKIE = load_cookie()
    stamp = datetime.now()
    day = stamp.strftime("%Y%m%d")

    themes = fetch_themes()

    # 跃升只能靠自建基线算：官方 sortHistory 是长期热度维度，不是昨日排名
    st = load_state()
    base_day, base = prev_snapshot(st, day)
    for t in themes:
        if base and t.get("rank") and base.get(t["name"]):
            t["jump"] = base[t["name"]] - t["rank"]
        else:
            t["jump"] = None
    if base_day:
        log("基线日 %s，可比题材 %d 个" % (base_day, sum(1 for t in themes if t["jump"] is not None)))
    else:
        log("无历史基线，跃升留空（本次作为基线日）")

    news = fetch_news(hours=args.news_hours)
    pop = fetch_pop(100)
    posts = []

    if not args.no_guba and pop:
        top_codes = [p["code"][2:] for p in pop[:args.guba_top] if p["code"][:2] in ("SH", "SZ")]
        posts += fetch_guba(top_codes)

    if not args.no_vip:
        posts += fetch_vip_topics()

    # 新闻并入词源：它自带关联股票，是唯一能领先于盘面的文本
    for n in news:
        posts.append({"src": "news", "stock": "", "stocks": n["stocks"],
                      "title": n["title"], "author": "东财快讯",
                      "time": n["t"][11:16], "reads": "", "replies": ""})

    n_before = len(posts)
    posts = dedupe(posts)
    dup_dropped = n_before - len(posts)

    # 名称与涨跌幅：人气榜 + 股吧涉及的票
    all_codes = set()
    for p in pop:
        all_codes.add(p["code"].lower())
    for p in posts:
        if p.get("stock"):
            all_codes.add(to_sina(p["stock"]))
    quotes = sina_quotes(sorted(all_codes)) if all_codes else {}

    # ---- 题材层打分
    theme_rows = []
    for t in themes:
        if t["rank"] <= 0:
            continue
        # 以「当前排名」为主轴，跃升只作加速项（且仅在有基线时计入）
        score = 0.0
        if 0 < t["rank"] <= 60:
            score += (60 - t["rank"]) / 60.0 * 10.0
        if t.get("jump") is not None:
            score += min(max(t["jump"], 0), 100) / 100.0 * 6.0
        score += min(t["limit_up"], 15) * 0.6
        score += min(max(t["ratio"] - 1.0, 0), 2.0) * 1.5
        if t["up"] and t["down"]:
            score += min(t["up"] / max(t["down"], 1), 8.0) * 0.3
        t2 = dict(t, score=round(score, 2))
        theme_rows.append(t2)
    theme_rows.sort(key=lambda x: (-x["score"], x["rank"]))

    # ---- 词层
    theme_names = [t["name"] for t in themes]
    cnt, where = ngrams(posts)
    kept, theme_hit = refine_grams(cnt, theme_names)

    # 已知股票简称：人气榜/股吧行情 + 自选别名，用于剔除「常山」「九阳」这类名称残片
    stock_names = {}
    for k, v in quotes.items():
        nm = v.get("name")
        if nm and len(nm) >= 2:
            stock_names[nm] = k
    try:
        wl = json.load(open(os.path.join(HERE, "watchlist.json"), encoding="utf-8"))
        for s in wl.get("symbols") or []:
            al = (s.get("alias") or "").strip()
            if len(al) >= 2:
                stock_names.setdefault(al, to_sina(s.get("sym")))
    except (OSError, ValueError):
        pass

    def is_name_fragment(g):
        """短词是某只股票简称的真子串 → 判为名称残片（「常山」「九阳」）。

        但若该词同时出现在官方题材名里（如「量子」之于「量子科技信息」），
        它是真概念，必须保留 —— 否则会把整个事件词干掉。
        """
        if g in stock_names:
            return True          # 完整股票名归人气榜，不算热词
        if g in theme_names or any(g in tn for tn in theme_names):
            return False
        for nm in stock_names:
            if g != nm and g in nm and len(g) <= 3:
                return True
        return False

    word_rows = []
    for g, c in kept:
        if is_name_fragment(g):
            continue
        idxs = where[g]
        srcs = {posts[i]["src"] for i in idxs}
        authors = {posts[i]["author"] for i in idxs if posts[i].get("author")}
        # 社区与快讯分开计数：混在一起会把「快讯 38 条」误读成社区热度
        src_cnt = Counter(posts[i]["src"] for i in idxs)
        c_comm = src_cnt.get("guba", 0) + src_cnt.get("tgb", 0)
        c_news = src_cnt.get("news", 0)
        authors_comm = {posts[i]["author"] for i in idxs
                        if posts[i]["src"] in ("guba", "tgb") and posts[i].get("author")}
        co = set()
        for i in idxs:
            for s in (posts[i].get("stocks") or []):
                co.add(to_sina(s))
            # 新闻有 stockList，股吧/大V 靠标题里出现的简称补
            for nm, code in stock_names.items():
                if nm in posts[i]["title"]:
                    co.add(code)
        strong_co = [q for q in (quotes.get(x) for x in co) if q and q["pct"] >= 5]
        # 打分：广度（作者/平台）> 纯频次，再乘「有强势股共振」与「对齐官方题材」
        score = c * (1 + 0.30 * len(srcs)) * (1 + min(len(authors), 8) / 8.0)
        if strong_co:
            score *= 1.5
        if g in theme_hit:
            score *= 1.3
        word_rows.append({
            "word": g, "freq": c, "platforms": sorted(srcs),
            "c_comm": c_comm, "c_news": c_news,
            "n_author": len(authors), "n_author_comm": len(authors_comm),
            "n_stock": len(co),
            "theme": theme_hit.get(g, ""), "score": round(score, 1),
            "co": sorted(co)[:10],
            "co_detail": [{"code": x, "name": (quotes.get(x) or {}).get("name", ""),
                           "pct": (quotes.get(x) or {}).get("pct")}
                          for x in sorted(co)[:10]],
            "strong_co": [{"name": q["name"], "pct": q["pct"]} for q in strong_co][:5],
        })
    word_rows.sort(key=lambda x: (-x["score"], x["word"]))
    community_words = [w for w in word_rows
                       if w["c_comm"] >= 2 and w["n_author_comm"] >= 2]
    community_words.sort(key=lambda x: (-x["c_comm"], -x["n_author_comm"], x["word"]))
    community_words = community_words[:30]

    # ---- 新闻 × 官方题材关键词
    # 直接按题材名去数会被「AI」「科技」这类泛前缀灌爆（288 个题材里 40 个以 AI 开头）。
    # 做法：从题材名派生关键词，按「关键词」聚合而不是按题材聚合，再做子串抑制。
    kw_map = defaultdict(set)      # keyword -> 用到它的题材名
    for t in themes:
        nm = t["name"]
        core = core_name(nm)
        cands = {nm, core}
        # 两字头必然撞词：「比亚」会撞「纳米比亚」、「稳定」会撞「保持稳定」。
        # 只在两种情况下接受两字关键词：核心词本身就只有两字（量子），或是英文缩写（AI）。
        if len(core) == 2:
            cands.add(core)
        elif len(core) > 2 and re.fullmatch(r"[A-Za-z]{2}", core[:2] or ""):
            cands.add(core[:2])
        for k in cands:
            k = k.strip()
            if not k or " " in k or "\u3000" in k:
                continue          # 「AI PC概念」的前三字是「AI 」，会跟「AI」撞成两行
            kw_map[k].add(nm)

    kw_rows = []
    for k, tset in kw_map.items():
        if k in GENERIC_KW or k[0].isdigit() or len(k) < 2:
            continue
        hits = [n for n in news if k in n["title"]]
        if len(hits) < 3:
            continue
        best = min([t for t in themes if t["name"] in tset],
                   key=lambda t: t["rank"] or 999)
        codes = set()
        for n in hits:
            for c in n["stocks"]:
                if len(str(c)) == 6:
                    codes.add(to_sina(c))
        det = sorted([q for q in (quotes.get(c) for c in codes) if q],
                     key=lambda q: -(q["pct"] or 0))[:5]
        kw_rows.append({
            "kw": k, "n": len(hits),
            "theme": best["name"], "rank": best["rank"], "limit_up": best["limit_up"],
            "stocks": [{"name": q["name"], "pct": q["pct"]} for q in det],
            "samples": [h["title"][:46] for h in hits[:2]],
        })
    # 子串抑制：短词被长词覆盖且长词命中数不低，就只留长词
    kw_rows.sort(key=lambda x: (-len(x["kw"]), -x["n"]))
    kept_kw = []
    for r in kw_rows:
        if any(r["kw"] != o["kw"] and r["kw"] in o["kw"] and o["n"] >= r["n"] * 0.7
               for o in kept_kw):
            continue
        kept_kw.append(r)
    kept_kw.sort(key=lambda x: (-x["n"], x["rank"]))
    news_themes = kept_kw[:16]

    # ---- 闸门（试运行：只标注）
    flagged = []
    for t in theme_rows[:THEME_TOP]:
        why = []
        if t.get("jump") is not None and t["jump"] >= MIN_THEME_JUMP and t["rank"] <= 60:
            why.append("较基线跃升 %d" % t["jump"])
        if t["limit_up"] >= 2:
            why.append("涨停 %d" % t["limit_up"])
        if t["ratio"] >= 1.2:
            why.append("量比 %.2f" % t["ratio"])
        if t["rank"] <= 10 and t["limit_up"] >= 1:
            why.append("排名进前 10")
        if len(why) >= 2:
            flagged.append(dict(t, why=why, lead="pending"))

    payload = {
        "schema": 1,
        "ts": stamp.isoformat(timespec="seconds"),
        "day": day,
        "mode": "trial",
        "sources": {
            "theme": "https://www.tgb.cn/ticai/getTiCaiList",
            "news": "eastmoney getFastNewsList",
            "pop": "eastmoney stockrank getAllCurrentList",
            "guba": "guba.eastmoney.com/list,<code>.html",
            "vip": "/user/blog/moreTopic",
        },
        "counts": {
            "themes": len(themes), "news": len(news), "pop": len(pop),
            "posts": len(posts), "words": len(kept),
        },
        "post_mix": dict(Counter(p["src"] for p in posts)),
        "comm_posts": sum(1 for p in posts if p["src"] in ("guba", "tgb")),
        "comm_authors": len({p.get("author") for p in posts
                             if p["src"] in ("guba", "tgb") and p.get("author")}),
        "dup_dropped": dup_dropped,
        "guba_stocks": args.guba_top if not args.no_guba else 0,
        "vip_users": 0 if args.no_vip else len(json.load(open(VIP_LIST, encoding="utf-8")).get("members") or [])
        if os.path.exists(VIP_LIST) else 0,
        "base_day": base_day,
        "_ranks": {t["name"]: t["rank"] for t in themes if t.get("rank")},
        "themes": theme_rows[:THEME_TOP],
        "flagged": flagged,
        "words": community_words,
        "news_themes": news_themes,
        "word_total": len(word_rows),
        "news": news,
        "pop_top": [
            dict(p, name=(quotes.get(p["code"].lower()) or {}).get("name", ""),
                 pct=(quotes.get(p["code"].lower()) or {}).get("pct"))
            for p in pop[:20]
        ],
        "notes": [
            "试运行：只记录不推送，阈值待历史基线建立后校准",
            "lead time 未计算（缺分时历史），暂标 pending",
            "去重按正文哈希，同题多帖只计一次",
        ],
    }
    return payload


def save(payload, dry=False):
    if dry:
        return None, None
    os.makedirs(SCANDIR, exist_ok=True)
    os.makedirs(REPDIR, exist_ok=True)
    stamp = datetime.now()
    jp = os.path.join(SCANDIR, "%s_%s.json" % (payload["day"], stamp.strftime("%H%M")))
    json.dump(payload, open(jp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return jp, None


# ---------------------------------------------------------------- HTML
def esc(s):
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def render(payload, out_path):
    P = []
    A = P.append
    d = payload
    c = d["counts"]
    A("""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>热词监测 · 试运行 %s</title>""" % d["day"])
    A("""<style>
:root{--up:#c0392b;--down:#1e8449;--bd:#e3e6ea;--mut:#6b7280;--bg:#fff;--tx:#1f2328}
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:var(--tx);font:14px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0 0 6px;font-weight:600}
.sub{color:var(--mut);font-size:13px;margin-bottom:22px}
.card{background:var(--bg);border:1px solid var(--bd);border-radius:10px;padding:20px 22px;margin-bottom:18px}
h2{font-size:16px;margin:0 0 14px;font-weight:600;padding-bottom:10px;border-bottom:1px solid var(--bd)}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--mut);font-weight:500;font-size:12.5px;padding:6px 8px;border-bottom:1px solid var(--bd);white-space:nowrap}
td{padding:7px 8px;border-bottom:1px solid #f0f2f4;vertical-align:top}
tr:last-child td{border-bottom:none}
.num{text-align:right;font-variant-numeric:tabular-nums}
.up{color:var(--up)}.down{color:var(--down)}
.kpi{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:4px}
.kpi div{flex:1;min-width:110px;background:#fafbfc;border:1px solid var(--bd);border-radius:8px;padding:10px 12px}
.kpi b{display:block;font-size:20px;font-weight:600}
.kpi span{color:var(--mut);font-size:12px}
.note{color:var(--mut);font-size:12.5px;margin-top:10px;line-height:1.7}
.chip{display:inline-block;background:#eef2f7;color:#33475b;border-radius:4px;padding:1px 6px;font-size:11.5px;margin-right:4px}
.chip.warn{background:#fdecea;color:#a93226}
.foot{color:var(--mut);font-size:12px;text-align:center;margin-top:26px;line-height:1.8}
@media print{body{background:#fff}.card{break-inside:avoid}}
</style></head><body><div class="wrap">""")
    A("<h1>热词监测 · 试运行</h1>")
    A('<div class="sub">%s ｜ 只记录不推送 ｜ 数据源：淘股吧题材榜 · 东财快讯 · 东财人气榜 · 东财股吧 · 淘股吧大V</div>'
      % esc(d["ts"].replace("T", " ")))
    A('<div class="kpi">')
    for k, lab in [("themes", "官方题材"), ("news", "快讯"), ("pop", "人气榜"),
                   ("posts", "社区帖"), ("words", "候选词")]:
        A('<div><b>%s</b><span>%s</span></div>' % (c.get(k, 0), lab))
    A("</div></div>")

    A('<div class="card"><h2>1. 官方题材榜 · 综合打分前 %d</h2>' % min(THEME_TOP, len(d["themes"])))
    A('<table><tr><th>题材</th><th class="num">今日热度排名</th><th class="num">长期热度</th>'
      '<th class="num">较基线</th><th class="num">涨停</th><th class="num">涨/跌</th>'
      '<th class="num">量比</th><th class="num">得分</th></tr>')
    for t in d["themes"]:
        jv = t.get("jump")
        jc = "up" if (jv or 0) > 0 else ("down" if (jv or 0) < 0 else "")
        A('<tr><td><b>%s</b>%s</td><td class="num">%d</td><td class="num">%d</td>'
          '<td class="num %s">%s</td><td class="num">%d</td><td class="num">%d/%d</td>'
          '<td class="num">%.2f</td><td class="num">%.1f</td></tr>'
          % (esc(t["name"]), ' <span class="chip">新</span>' if t.get("label") else "",
             t["rank"], t.get("hist", 0), jc,
             ("%+d" % jv) if jv is not None else "—",
             t["limit_up"], t["up"], t["down"],
             t["ratio"], t["score"]))
    A("</table>")
    A('<div class="note">得分 = 今日热度排名（前 60 名才计）+ 较基线跃升×6 + 涨停×0.6 + 量比放大×1.5 + 涨跌家数比×0.3，'
      '仅用于排序，不是买卖依据。'
      '「长期热度」是官方 sortHistory 维度，与今日排名相关系数仅 -0.06，两者含义不同，不要互相比较。'
      '「较基线」由本工具自建的每日排名快照算出%s。</div>'
      % ("，本次为首个基线日、暂记 —" if d.get("base_day") is None
         else "（基线日 %s）" % esc(d["base_day"])))

    A('<div class="card"><h2>2. 社区候选词 · 股吧/大V（按广度×共振排序）</h2>')
    thin = len(d.get("words") or []) < 5
    if thin:
        A('<div class="note"><b>本轮社区侧样本不足</b>：共 %d 帖、%d 位作者，'
          '词频达不到统计意义，下面的词只能当线索、不能当热度。'
          '结论以第 1 节（官方题材榜）和第 3 节（快讯）为准。</div>'
          % (d.get("comm_posts", 0), d.get("comm_authors", 0)))
    if d["words"]:
        A('<table><tr><th>词</th><th class="num">社区帖</th><th class="num">作者</th>'
          '<th class="num">快讯</th><th>对齐题材</th><th>共现强势股</th></tr>')
        for w in d["words"]:
            co = "、".join("%s %+.1f%%" % (x["name"], x["pct"]) for x in w["strong_co"]) or "-"
            A('<tr><td><b>%s</b></td><td class="num">%d</td><td class="num">%d</td>'
              '<td class="num">%d</td><td>%s</td><td>%s</td></tr>'
              % (esc(w["word"]), w.get("c_comm", w["freq"]), w.get("n_author_comm", w["n_author"]),
                 w.get("c_news", 0), esc(w["theme"]) or "-", esc(co)))
        A("</table>")
    else:
        A('<div class="note">本轮未提取到达标的社区词。</div>')
    A('<div class="note">只收社区来源（股吧/大V）且至少 2 位作者提到的词，避开单人刷屏；'
      '「社区帖」与「快讯」分开计数，避免把新闻量误读成社区热度。'
      '「对齐题材」用官方 288 个题材名做包含匹配，把网语映射回可交易口径；'
      '没对齐的高频词才是候选新词。</div></div>')

    A('<div class="card"><h2>3. 新闻 × 官方题材 · 快讯提及次数</h2>')
    if d.get("news_themes"):
        A('<table><tr><th>题材</th><th class="num">快讯</th><th class="num">题材排名</th>'
          '<th class="num">涨停</th><th>新闻关联个股（按涨幅）</th></tr>')
        for t in d["news_themes"]:
            st = "、".join("%s %+.1f%%" % (x["name"], x["pct"]) for x in t["stocks"]) or "-"
            A('<tr><td><b>%s</b></td><td class="num">%d</td><td class="num">%d</td>'
              '<td class="num">%d</td><td>%s</td></tr>'
              % (esc(t["theme"]), t["n"], t["rank"], t["limit_up"], esc(st)))
        A("</table>")
        A('<div class="note">这是唯一能领先于盘面的来源：快讯自带 stockList，'
          '「哪个题材被新闻反复提及」不用猜。把「快讯数」和「题材排名」对照看——'
          '新闻多但排名靠后，说明市场还没定价；新闻少但排名已靠前，说明是资金先动。</div>')
    else:
        A('<div class="note">本轮快讯未命中任何题材。</div>')
    A("</div>")

    A('<div class="card"><h2>4. 触发标记（试运行只标注不推）</h2>')
    if d["flagged"]:
        A('<table><tr><th>题材</th><th>触发原因</th><th class="num">排名</th><th>lead</th></tr>')
        for t in d["flagged"][:15]:
            A('<tr><td><b>%s</b></td><td>%s</td><td class="num">%d</td><td>%s</td></tr>'
              % (esc(t["name"]), esc("；".join(t["why"])), t["rank"], esc(t["lead"])))
        A("</table>")
        A('<div class="note">lead 全部为 pending：判定「词早于价」需要分时记录，试运行阶段尚未积累。</div>')
    else:
        A('<div class="note">本轮无题材同时满足两项以上触发条件。</div>')
    A("</div>")

    A('<div class="card"><h2>5. 快讯原文样本（最近 %d 条）</h2>' % min(10, len(d["news"])))
    A('<table><tr><th style="width:96px">时间</th><th>标题</th><th style="width:104px">关联票</th></tr>')
    for n in d["news"][:10]:
        A('<tr><td class="num">%s</td><td>%s</td><td>%s</td></tr>'
          % (esc(n["t"][11:16]), esc(n["title"]),
             esc("、".join(n.get("stocks", [])[:3])) if n.get("stocks") else "-"))
    A("</table></div>")

    A('<div class="card"><h2>6. 口径与边界</h2><table>')
    mix = d.get("post_mix") or {}
    rows = [
        ("扫描范围", "淘股吧题材榜 %d 个 / 东财快讯 %d 条 / 东财人气榜 %d 只 / 东财股吧 %d 只共 %d 条 / 淘股吧 %d 位大V %d 条"
         % (c.get("themes", 0), c.get("news", 0), c.get("pop", 0),
            d.get("guba_stocks", 0), mix.get("guba", 0),
            d.get("vip_users", 0), mix.get("tgb", 0))),
        ("去重", "按标题正文哈希，同题多帖只计一次；本轮剔除 %d 条" % d.get("dup_dropped", 0)),
        ("成词", "官方题材名 + 2-4 字 n-gram（停用词表过滤，被长词包含的子串剔除）"),
        ("未做", "lead time（缺分时历史）、雪球全站热帖（需浏览器）、淘股吧首页（已改 JS 加载）"),
        ("推送", "关闭。试运行只落库出报告"),
    ]
    for k, v in rows:
        A("<tr><td style='width:110px;white-space:nowrap'><b>%s</b></td><td>%s</td></tr>" % (esc(k), esc(v)))
    A("</table>")
    A('<div class="note">%s</div></div>' % esc("；".join(d["notes"])))
    A('<div class="foot">仅为公开社区与公开新闻信息整理，不构成投资建议。<br>'
      '题材榜为平台口径，社区文本不代表事实，赛事与言论均未经核实。</div>')
    A("</div></body></html>")
    open(out_path, "w", encoding="utf-8").write("\n".join(P))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--news-hours", type=int, default=8)
    ap.add_argument("--guba-top", type=int, default=6)
    ap.add_argument("--no-guba", action="store_true")
    ap.add_argument("--no-vip", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    payload = run(args)
    ranks = payload.pop("_ranks", {})
    if not args.dry_run:
        save_state(load_state(), payload["day"], ranks)
    jp, _ = save(payload, args.dry_run)
    rp = None
    if not args.dry_run:
        rp = os.path.join(REPDIR, "theme_scan_%s.html" % payload["day"])
        render(payload, rp)

    print()
    print("题材 TOP8：")
    for t in payload["themes"][:8]:
        jv = t.get("jump")
        print("  %-16s 排名 %3d 长期 %3d 较基线 %-5s 涨停 %2d 得分 %.1f"
              % (t["name"], t["rank"], t.get("hist", 0),
                 ("%+d" % jv) if jv is not None else "—", t["limit_up"], t["score"]))
    print("新闻 × 题材 TOP8：")
    for w in payload.get("news_themes", [])[:8]:
        print("  %-10s 快讯%-3d → %-12s 排名%-3d 涨停%-2d %s"
              % (w["kw"], w["n"], w["theme"], w["rank"], w["limit_up"],
                 "、".join("%s%+.0f%%" % (x["name"], x["pct"]) for x in w["stocks"][:3]) or "-"))
    print("社区词 TOP12：")
    for w in payload["words"][:12]:
        print("  %-10s 帖%-3d 作者%-2d %s  对齐:%s"
              % (w["word"], w["freq"], w["n_author"], "/".join(w["platforms"]), w["theme"] or "-"))
    print()
    print("JSON:", jp)
    print("HTML:", rp)
    print("耗时 %.1fs" % (time.time() - t0))


if __name__ == "__main__":
    sys.exit(main())
