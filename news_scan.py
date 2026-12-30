#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""题材新闻采集 -> data/news.json

数据源（均实测可用，2026-12-09 验证）
  东财 7×24 快讯  np-listapi.eastmoney.com  自带 stockList（关联个股）
  同花顺 7×24     news.10jqka.com.cn/tapp/news/push/stock/  补充源
  华尔街见闻 7×24  api-one-wscn.awtmt.com  海外财经为主

开盘啦「明天炒什么」（2026-12-09 实测匿名可读，无需登录/积分）
  列表：POST applhb.longhuvip.com/w1/api/index.php  a=InfoList&c=Topic
  详情：同上  a=InfoGet&c=Topic&ID=<列表ID>
  返回标题、正文、官方 HotVal、互动数 Num、投票标记 IsVote、来源、时间。
  官网网页端只有教程/资讯，数据走 APP 接口；这里走官方接口原值，不臆造。

新闻热度口径（自建，不是参考站口径）
  参考站的热度数字来自其 APP 题材榜的阅读/互动量，公开接口拿不到，无法逆向。
  这里按「题材词命中条数 + 关联个股涨幅」自建一个 0-100 的热度分，
  口径写在 output.heat_rule 里，前端必须原样展示，不能说成「阅读量」。
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "news.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

EM_URL = ("https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
          "?client=web&biz=web_724&fastColumn=102&sortEnd=%s&pageSize=%d&req_trace=1")
THS_URL = ("https://news.10jqka.com.cn/tapp/news/push/stock/"
           "?page=1&tag=&track=website&pagesize=%d")
# 华尔街见闻真实域名（api.wallstreetcn.com 对本机 403，这个域名可直取）
WSCN_URL = ("https://api-one-wscn.awtmt.com/apiv1/content/lives"
            "?channel=global-channel&client=pc&limit=%d&first_page=true&accept=live")

# 同花顺「今天炒什么」——网页版公开接口，curl 直连即可，不需要 APP / 登录。
# 关键：它自带真实 heat 值（25.5万那种），这正是参考站的同类口径，
# 比我们之前自建的「题材词命中条数」强得多。
JTSM_URL = ("https://news.10jqka.com.cn/app/concept_v2_api/open/api/"
            "concept/event/jtcsm/v1/event/list")
JTSM_QUOTE_URL = ("https://news.10jqka.com.cn/app/concept_v2_api/open/api/"
                  "concept/event/jtcsm/v1/event/quote")
JTSM_REF = "https://news.10jqka.com.cn/app/hot_concept/v2/main"

# 开盘啦「明天炒什么」官方 APP 接口：实测匿名可读，Token/UserID 留空即可。
KPL_TOPIC_URL = "https://applhb.longhuvip.com/w1/api/index.php"
KPL_TOPIC_REF = "https://www.kaipanla.com/"
KPL_BASE = {
    "PhoneOSNew": "1",
    "DeviceID": "d66474b3-fd78-3a95-a56d-76e29e765ea3",
    "VerSion": "6.2.20.2",
    "Token": "",
    "Red": "0",
    "apiv": "w47",
    "UserID": "",
}

# 泛词后缀：剥掉后剩下的才是题材核心词。
# 只接受「核心词本身两字或以上」或英文缩写，避免把「板块」「概念」这类词当题材。
TAIL = ("概念", "板块", "指数", "行业", "产业链", "主题", "题材", "方向", "领域")


def log(msg):
    print("[news] " + msg, flush=True)


def curl_json(url, ref, timeout=20):
    try:
        p = subprocess.run(
            ["curl", "-4", "-s", "--max-time", str(timeout), "--noproxy", "*",
             "-A", UA, "-H", "Referer: " + ref, url],
            capture_output=True, timeout=timeout + 10)
        txt = p.stdout.decode("utf-8", "ignore")
        if not txt.strip():
            return None
        return json.loads(txt)
    except Exception as e:  # noqa: BLE001
        log("请求失败 %s：%s" % (url[:60], str(e)[:60]))
        return None


def curl_post_form(url, params, ref, timeout=20):
    """开盘啦 APP 接口：表单 POST，返回 JSON。Token/UserID 为空即匿名。"""
    try:
        body = urllib.parse.urlencode(params).encode("utf-8")
        p = subprocess.run(
            ["curl", "-4", "-s", "--max-time", str(timeout), "--noproxy", "*",
             "-A", UA, "-H", "Referer: " + ref,
             "-H", "Content-Type: application/x-www-form-urlencoded; charset=UTF-8",
             "-X", "POST", "--data-binary", "@-", url],
            input=body, capture_output=True, timeout=timeout + 10)
        txt = p.stdout.decode("utf-8", "ignore")
        if not txt.strip():
            return None
        return json.loads(txt)
    except Exception as e:  # noqa: BLE001
        log("POST 请求失败 %s：%s" % (url[:60], str(e)[:60]))
        return None


def fetch_em(pages=10, size=100):
    """东财快讯（真翻页，覆盖昨晚至今）。返回 [{time, full_time, title, text, stocks:[{code,name}]}]

    stockList 实测是 secid 字符串数组（如 "0.300967" / "1.600519"），
    不是对象数组 —— 早期按对象解析会直接抛 AttributeError。
    2026-12-30 修正：原实现忽略 data.sortEnd 游标，pages 次都在重复拉同一页
    （仅覆盖最近约 1 小时），导致昨晚的场外政策新闻全部缺失。现用 sortEnd 真翻页。
    名称走 name_cache.json + 腾讯行情补，拿不到就只留代码，前端显示代码。
    """
    out = []
    codes = set()
    end = ""
    for _ in range(pages):
        url = EM_URL % (urllib.parse.quote(end), size)
        j = curl_json(url, "https://finance.eastmoney.com/")
        if not j:
            break
        data = j.get("data") or {}
        lst = data.get("fastNewsList") or []
        if not lst:
            break
        for x in lst:
            stocks = []
            for sid in (x.get("stockList") or []):
                if not isinstance(sid, str) or "." not in sid:
                    continue
                mkt, code = sid.split(".", 1)
                code = code.strip()
                if len(code) != 6 or not code.isdigit():
                    continue
                stocks.append({"code": code, "name": ""})
                codes.add(code)
            full = (x.get("showTime") or "").strip()
            out.append({
                "time": full[5:16],
                "full_time": full,
                "title": (x.get("title") or "").strip(),
                "text": (x.get("summary") or "").strip(),
                "stocks": stocks[:6],
                "src": "东财",
            })
        end = str(data.get("sortEnd") or "")
        if not end:
            break
        time.sleep(0.2)
    if codes:
        fill_names(out, codes)
    return out


def load_name_cache():
    p = os.path.join(DATA, "name_cache.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:  # noqa: BLE001
        return {}


def fill_names(rows, codes):
    """用腾讯行情批量补名称；失败就留空，绝不编造。"""
    cache = load_name_cache()
    todo = [c for c in codes if not cache.get(c)]
    if todo:
        q = ",".join(("sh" if c[0] in "69" else ("sz" if c[0] in "03" else "bj")) + c
                     for c in todo[:60])
        try:
            p = subprocess.run(
                ["curl", "-4", "-s", "--max-time", "15", "--noproxy", "*",
                 "https://qt.gtimg.cn/q=" + q],
                capture_output=True, timeout=25)
            for line in p.stdout.decode("gbk", "ignore").split(";"):
                if "=" not in line or "~" not in line:
                    continue
                body = line.split("=", 1)[1].strip().strip('"')
                a = body.split("~")
                if len(a) < 3:
                    continue
                code = re.sub(r"\D", "", a[2])
                if len(code) == 6 and a[1]:
                    cache[code] = a[1]
        except Exception as e:  # noqa: BLE001
            log("腾讯补名称失败：%s" % str(e)[:50])
        # 落回缓存文件，后续脚本也能用
        try:
            tmp = os.path.join(DATA, "name_cache.json") + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(tmp, os.path.join(DATA, "name_cache.json"))
        except Exception:  # noqa: BLE001
            pass
    for r in rows:
        for s in r.get("stocks") or []:
            s["name"] = cache.get(s["code"], "")
    return rows


def fetch_ths(size=50):
    out = []
    j = curl_json(THS_URL % size, "https://news.10jqka.com.cn/")
    if not j:
        return out
    for x in (((j.get("data") or {}).get("list")) or []):
        tags = [str(t.get("name") or "") for t in (x.get("tags") or [])]
        ts = x.get("ctime") or ""
        tm = ""
        if ts.isdigit():
            tm = time.strftime("%m-%d %H:%M", time.localtime(int(ts)))
        out.append({
            "time": tm,
            "title": (x.get("title") or "").strip(),
            "text": (x.get("digest") or "").strip(),
            "stocks": [],
            "tags": [t for t in tags if t][:4],
            "src": "同花顺",
        })
    return out


def fetch_wscn(size=30):
    """华尔街见闻 7×24 快讯（海外财经为主）。

    真实域名是 api-one-wscn.awtmt.com，不是 api.wallstreetcn.com ——
    后者对本机一律 403（直连、挂代理都是 403），曾据此误判「见闻拿不到」。
    用浏览器抓包才找到这个域名，curl 直连即可取，无需代理。
    content 字段是 HTML 片段，这里剥标签取纯文本。
    """
    out = []
    j = curl_json(WSCN_URL % size, "https://wallstreetcn.com/live/global")
    if not j:
        return out
    for x in (((j.get("data") or {}).get("items")) or []):
        raw = str(x.get("content") or "")
        txt = re.sub(r"<[^>]+>", "", raw).replace("&nbsp;", " ").strip()
        txt = re.sub(r"\s+", " ", txt)
        if not txt:
            continue
        ts = x.get("display_time")
        tm = ""
        if isinstance(ts, (int, float)):
            tm = time.strftime("%m-%d %H:%M", time.localtime(int(ts)))
        out.append({
            "time": tm,
            "title": txt[:60],
            "text": txt,
            "stocks": [],
            "tags": [],
            "src": "华尔街见闻",
        })
    return out


def fetch_jtcsm(days=3):
    """同花顺「今天炒什么」网页版：带真实 heat 的热门事件 + 题材 + 龙头股。

    返回 [{date, events:[{title, heat, themes, topStocks, risePercent, limitUpCount}]}]
    行情（涨幅/涨停家数）走单独的 quote 接口，按 eventId 批量取。
    """
    j = curl_json(JTSM_URL, JTSM_REF)
    if not j or j.get("status_code") != 0:
        return []
    raw_days = (j.get("data") or [])[:days]
    ids = [e.get("eventId") for d in raw_days for e in (d.get("eventList") or [])
           if e.get("eventId")]
    quote = {}
    if ids:
        body = json.dumps({"eventIds": ids}).encode("utf-8")
        try:
            p = subprocess.run(
                ["curl", "-4", "-s", "--max-time", "20", "--noproxy", "*",
                 "-A", UA, "-H", "Referer: " + JTSM_REF,
                 "-H", "Content-Type: application/json",
                 "-X", "POST", "--data-binary", "@-", JTSM_QUOTE_URL],
                input=body, capture_output=True, timeout=30)
            qj = json.loads(p.stdout.decode("utf-8", "ignore"))
            for q in ((qj.get("data") or []) if qj.get("status_code") == 0 else []):
                quote[q.get("eventId")] = q
        except Exception as e:  # noqa: BLE001
            log("题材行情接口失败：%s" % str(e)[:60])

    out = []
    for d in raw_days:
        evs = []
        for e in (d.get("eventList") or []):
            q = quote.get(e.get("eventId")) or {}
            themes = []
            for t in (e.get("themes") or []):
                nm = (t.get("showName") or "").strip()
                if nm and nm not in themes:
                    themes.append(nm)
            tops = []
            for s in (e.get("topStocks") or [])[:3]:
                code = str(s.get("stockCode") or "").strip()
                nm = (s.get("stockName") or "").strip()
                if code and nm:
                    tops.append({"code": code, "name": nm,
                                 "pct": round(float(s.get("risePercent") or 0), 2)})
            evs.append({
                "title": (e.get("title") or "").strip(),
                "heat": int(e.get("heat") or 0),
                "themes": themes[:4],
                "tops": tops,
                "pct": round(float(q.get("risePercent") or 0), 2),
                "limitUpCount": int(q.get("limitUpCount") or 0),
            })
        if evs:
            out.append({"date": d.get("date") or "", "events": evs})
    return out


def fetch_kpl_topic(days=3, limit=12):
    """开盘啦「明天炒什么」官方接口：列表 + 正文详情。

    2026-12-09 实测：applhb.longhuvip.com 的 c=Topic 无需登录，
    Token/UserID 留空即可返回真实数据。列表给标题/HotVal，
    a=InfoGet&ID 给正文、来源、时间、互动数和投票标记。
    投票选项/评论明细接口未收录，不臆造。
    """
    p = dict(KPL_BASE)
    p.update({"a": "InfoList", "c": "Topic", "st": "20", "Index": "0"})
    j = curl_post_form(KPL_TOPIC_URL, p, KPL_TOPIC_REF)
    if not j or j.get("errcode") not in (None, 0, "0"):
        return []
    groups = (j.get("List") or [])[:days]
    rows = []
    for g in groups:
        day = g.get("Day") or ""
        for it in (g.get("List") or []):
            iid = str(it.get("ID") or "").strip()
            if not iid:
                continue
            rows.append({
                "id": iid,
                "date": day,
                "title": (it.get("Title") or "").strip(),
                "hot": int(it.get("HotVal") or 0),
                "vote": str(it.get("IsVote") or "0") == "1",
                "list_ts": int(it.get("Time") or 0),
            })
    rows.sort(key=lambda x: x["list_ts"], reverse=True)
    rows = rows[:limit]

    out = []
    for r in rows:
        d = dict(KPL_BASE)
        d.update({"a": "InfoGet", "c": "Topic", "ID": r["id"]})
        det = curl_post_form(KPL_TOPIC_URL, d, KPL_TOPIC_REF)
        if not det:
            continue
        content = re.sub(r"\s+", " ", str(det.get("Content") or "")).strip()
        out.append({
            "id": r["id"],
            "date": r["date"],
            "title": (det.get("Title") or r["title"]).strip(),
            "time": (det.get("Time") or "").strip(),
            "source": (det.get("Source") or "").strip(),
            "hot": int(det.get("HotVal") or r["hot"]),
            "interact": int(det.get("Num") or 0),
            "vote": r["vote"],
            "content": content[:1800],
        })
        time.sleep(0.2)
    return out


def core_word(name):
    """题材名剥泛词后缀，返回核心词；不合格返回 None。"""
    s = str(name or "").strip()
    for suf in TAIL:
        if s.endswith(suf) and len(s) - len(suf) >= 2:
            s = s[: -len(suf)]
            break
    s = re.sub(r"[（(].*?[)）]", "", s).strip()
    if len(s) < 2:
        return None
    # 纯数字/纯符号不算题材
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", s):
        return None
    return s


def load_theme_words():
    """题材词表：淘股吧题材榜 + 板块榜两套名字合并，剥后缀得到核心词。

    只用一套会导致命中偏少：题材榜偏新题材（量子科技、AI安全），
    板块榜偏老题材（信息安全、智能电网），快讯里两边都会出现。
    合并后统一用「核心词 → 原始名」映射，前端展示用原始名。
    """
    names = set()
    p = os.path.join(DATA, "theme_state.json")
    try:
        with open(p, encoding="utf-8") as f:
            st = json.load(f)
        days = st.get("days") or {}
        for k in sorted(days)[-3:]:
            names.update((days[k] or {}).keys())
    except Exception:  # noqa: BLE001
        pass
    p2 = os.path.join(DATA, "sector.json")
    try:
        with open(p2, encoding="utf-8") as f:
            sec = json.load(f)
        for x in (sec.get("sectors") or []):
            if x.get("name"):
                names.add(x["name"])
    except Exception:  # noqa: BLE001
        pass
    words = {}
    for n in names:
        c = core_word(n)
        if c:
            words.setdefault(c, n)
    return words


def build(items, words):
    """聚合：每条新闻命中哪些题材词、关联哪些个股。"""
    rows = []
    hit_cnt = {}
    for it in items:
        blob = (it.get("title") or "") + " " + (it.get("text") or "")
        hits = []
        for c, full in words.items():
            if c in blob:
                hits.append(full)
        # 命中词太多说明是泛新闻，截断并按词长降序（长词更具体）
        hits = sorted(set(hits), key=lambda x: -len(x))[:3]
        for h in hits:
            hit_cnt[h] = hit_cnt.get(h, 0) + 1
        rows.append({
            "time": it.get("time", ""),
            "title": (it.get("title") or "")[:70],
            "text": (it.get("text") or "")[:140],
            "stocks": it.get("stocks") or [],
            "tags": it.get("tags") or [],
            "themes": hits,
            "src": it.get("src", ""),
        })
    return rows, hit_cnt


# 场外宏观线索（昨晚政策/消息面对次日盘面的催化，自建关键词归组）
MACRO_RULES = [
    ("央企稳市/中特估", ("国资委", "央企", "中央企业", "中特估", "中国诚通", "中国国新", "回购增持", "市值管理")),
    ("资本市场政策", ("证监会", "稳市", "印花税", "IPO", "退市", "中长期资金", "险资")),
    ("货币与流动性", ("央行", "降准", "降息", "MLF", "逆回购", "LPR", "流动性")),
    ("产业与科技", ("工信部", "发改委", "人工智能", "算力", "半导体", "机器人", "新能源汽车")),
    ("外贸与外部", ("关税", "出口", "外交部", "美联储", "美股", "地缘")),
]


def macro_tags(text):
    """给一条场外新闻打宏观线索标签（可多标签）。"""
    s = str(text or "")
    return [name for name, kws in MACRO_RULES if any(k in s for k in kws)]


def main():
    import datetime
    words = load_theme_words()
    log("题材词表 %d 个" % len(words))
    if not words:
        log("题材词表为空（theme_state.json 缺失），新闻将不带题材标签")

    em = fetch_em()
    ths = fetch_ths()
    wscn = fetch_wscn()
    jtcsm = fetch_jtcsm()
    kpl_topic = fetch_kpl_topic()
    log("东财 %d 条 / 同花顺 %d 条 / 华尔街见闻 %d 条 / 今天炒什么 %d 天 / 明天炒什么 %d 条"
        % (len(em), len(ths), len(wscn), len(jtcsm), len(kpl_topic)))
    if not em and not ths and not wscn and not jtcsm and not kpl_topic:
        log("四个源都为空，保留旧文件不覆盖")
        return 1

    # 隔夜场外窗口：前一日 17:00 ~ 当日 09:30（覆盖晚间公告、部委发文与早间快讯）
    today = datetime.date.today().isoformat()
    yday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    lo, hi = yday + " 17:00", today + " 09:30"
    overnight_items = [x for x in em if lo <= (x.get("full_time") or "") <= hi]
    overnight_rows, _ = build(overnight_items, words)
    for r in overnight_rows:
        r["macro"] = macro_tags(r["title"] + " " + r["text"])
    overnight_rows.sort(key=lambda r: r.get("time") or "", reverse=True)
    macro_cnt = {}
    for r in overnight_rows:
        for m in r["macro"]:
            macro_cnt[m] = macro_cnt.get(m, 0) + 1
    overnight_macro = [{"name": k, "count": v}
                       for k, v in sorted(macro_cnt.items(), key=lambda kv: -kv[1])]
    # 展示 80 条：按宏观类别均衡（每类最多 16 条），避免早盘快讯把昨晚部委发文挤掉
    buckets = {}
    for r in overnight_rows:
        for m in r["macro"]:
            buckets.setdefault(m, []).append(r)
    prio, seen = [], set()
    for m in sorted(buckets, key=lambda k: -macro_cnt[k]):
        for r in sorted(buckets[m], key=lambda r: r.get("time") or "", reverse=True)[:16]:
            if id(r) not in seen:
                seen.add(id(r))
                prio.append(r)
    rest = [r for r in overnight_rows if id(r) not in seen]
    overnight_show = sorted((prio + rest)[:80], key=lambda r: r.get("time") or "", reverse=True)

    # 去重（同标题只留一条，东财优先）
    seen = set()
    items = []
    for it in em + ths + wscn:
        key = (it.get("title") or "")[:30]
        if not key or key in seen:
            continue
        seen.add(key)
        items.append(it)

    rows, hit_cnt = build(items, words)

    # 题材热度榜：命中条数降序
    themes = [{"name": k, "count": v}
              for k, v in sorted(hit_cnt.items(), key=lambda kv: (-kv[1], kv[0]))][:15]

    # 展示条数按源均衡：直接 rows[:80] 会把排在最后的华尔街见闻整段切掉，
    # 三个源必须轮流取，保证每个源都有内容上屏。
    per_src = {}
    for r in rows:
        per_src.setdefault(r.get("src") or "-", []).append(r)
    cap = max(12, 80 // max(1, len(per_src)))
    balanced = []
    for k in sorted(per_src):
        balanced.extend(per_src[k][:cap])
    balanced.sort(key=lambda r: r.get("time") or "", reverse=True)

    out = {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sources": ["东财7×24快讯", "同花顺7×24快讯", "华尔街见闻7×24快讯",
                    "同花顺「今天炒什么」(真实热度)", "开盘啦「明天炒什么」(官方)"],
        "count": len(rows),
        "themes": themes,
        "items": balanced[:80],
        "overnight": {"window": lo + " ~ " + hi, "count": len(overnight_rows),
                      "macro": overnight_macro, "items": overnight_show},
        "jtcsm": jtcsm,
        "kpl_topic": kpl_topic,
        "heat_rule": ("「今天炒什么」热度是同花顺官方 heat 原值；「明天炒什么」HotVal 是开盘啦"
                      "官方热度原值，互动数取接口 Num，投票标记取 IsVote。三者不同源、不可直接"
                      "比较。下方「题材提及次数」为自建口径 = 该词在近 24 小时快讯中被提及的条数。"
                      "overnight 为自建隔夜场外窗口（前一日 17:00~当日 09:30 的东财快讯），"
                      "macro 标签为关键词归组，供复盘结合场外信息归因，非官方分类。"),
        "missing": [],
        "missing_reason": ("开盘啦「明天炒什么」已通过官方 APP 接口匿名接入（标题、正文、官方热度、"
                           "互动数、投票标记）；投票选项明细与评论内容接口未收录，未展示。"),
    }
    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("已写入 %s：%d 条，题材 %d 个" % (OUT, len(rows), len(themes)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
