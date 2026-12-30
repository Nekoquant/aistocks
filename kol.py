# -*- coding: utf-8 -*-
"""大V动态抓取 → 语义过滤 → 写 kol-out.json（由 kol_push.py 投递微信）。

分工与盯盘一致：
  kol.py       只做抓取+判定，不碰 token、不发推送
  kol_push.py  只做投递，复用 push.py 的 send() 与去重思路

抓取为什么必须用浏览器：
  雪球  curl 直取返回阿里云 WAF 挑战页（_waf_xxx / aliyun_waf_aa）
  微博  无 cookie 取 m 站接口返 432，带访客 SUB 返 302 跳 passport/sso/signin
  两家都必须在真实浏览器里跑完 JS、拿齐 cookie 才能读。

登录态：
  用持久化 profile（同目录 .kol-profile），登录一次长期复用。
  微博首次需要人工扫码：先跑  python kol.py --login weibo  （会弹可见窗口）
  雪球不登录即可读列表，无需扫码。

用法：
  python kol.py                     # headless 跑一轮，有内容写 kol-out.json
  python kol.py --visible           # 可见窗口跑（调试用，会占前台）
  python kol.py --login weibo       # 弹窗扫码登录微博，登录态存 profile
  python kol.py --seed              # 只记已读基线，不产出（首次接入用）
  python kol.py --only weibo        # 只抓某一平台
  python kol.py --debug             # 打印每条判定理由
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "kol.json")
STATE = os.path.join(HERE, "kol_state.json")
OUT = os.path.join(HERE, "kol-out.json")
WATCH = os.path.join(HERE, "watchlist.json")
PROFILE = os.path.join(HERE, ".kol-profile")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# ---------------------------------------------------------------- 语义词表
# 生活类：命中且无交易词 → 丢弃。宁窄勿宽，避免误杀"喝酒吃药行情"这类。
LIFE_WORDS = [
    "吃饭", "聚餐", "美食", "早餐", "午餐", "晚餐", "宵夜", "咖啡", "奶茶", "火锅",
    "旅游", "度假", "爬山", "徒步", "露营", "机场", "酒店", "自驾", "风景", "打卡",
    "跑步", "健身", "游泳", "球赛", "看球", "电影", "追剧", "演唱会", "综艺",
    "女儿", "儿子", "孩子", "老婆", "老公", "家人", "生日", "婚礼", "同学聚会",
    "宠物", "遛狗", "养猫", "天气", "下雨", "下雪", "台风", "堵车", "感冒", "体检",
    "理发", "穿搭", "自拍", "睡了", "早睡", "熬夜", "周末愉快", "早安", "晚安",
    "红包", "抽奖", "转发抽", "求关注", "求点赞", "互粉",
]

# 交易类：出现任一即保留（用户口径：和交易有关的都推）。
# 词表分三块：题材板块 / 盘口黑话 / 宏观政策。宁可宽，漏掉信息的代价大于多推一条。
TRADE_WORDS = [
    # 题材与板块
    "昇腾", "鸿蒙", "算力", "芯片", "半导体", "封装", "光刻", "存储", "HBM", "CPO",
    "PCB", "机器人", "低空", "商业航天", "卫星", "核电", "核聚变", "固态电池",
    "光伏", "储能", "锂电", "风电", "氢能", "军工", "大飞机", "创新药", "CXO",
    "中药", "白酒", "啤酒", "黄酒", "消费", "免税", "地产", "基建", "钢铁",
    "煤炭", "有色", "黄金", "白银", "铜", "稀土", "化工", "航运", "港口",
    "券商", "银行", "保险", "数据要素", "信创", "国产替代", "大模型", "液冷",
    "服务器", "英伟达", "华为", "苹果链", "特斯拉", "宁德", "比亚迪",
    # 盘口与黑话
    "腰斩", "翻倍", "翻绿", "翻红", "炸板", "封板", "开板", "一字板", "连板",
    "首板", "龙头", "妖股", "高标", "打板", "接力", "低吸", "追高", "抄底",
    "割肉", "被套", "套牢", "套住", "解套", "止损", "止盈", "空仓", "满仓",
    "半仓", "重仓", "轻仓", "融资", "融券", "两融", "北向", "主力", "游资",
    "散户", "龙虎榜", "竞价", "尾盘", "早盘", "午盘", "盘前", "盘后",
    "均线", "缺口", "量能", "缩量", "放量", "分歧", "退潮", "赛道", "主线",
    "题材", "概念", "净值", "预增", "预亏", "扭亏", "商誉", "减值", "计提",
    "送转", "除权", "填权", "贴权", "爆仓", "强平", "ST", "摘帽", "可转债",
    "打新", "中签", "破发", "跌停", "涨停", "大涨", "大跌", "暴涨", "暴跌",
    "跳水", "拉升", "砸盘", "护盘", "杀跌", "反弹", "回调", "筑底", "见顶",
    "见底", "新高", "新低", "破位", "崩盘",
    # 通用交易语
    "股", "仓", "买入", "卖出", "加仓", "减仓", "清仓", "建仓", "持仓", "成本",
    "看多", "看空", "做多", "做空", "利好", "利空", "业绩", "净利", "营收",
    "毛利", "预告", "财报", "年报", "季报", "中报", "订单", "中标", "产能",
    "扩产", "投产", "提价", "涨价", "降价", "缺货", "减持", "增持", "回购",
    "定增", "并购", "重组", "注入", "分拆", "立案", "问询", "退市", "停牌",
    "复牌", "解禁", "分红", "股权", "质押", "估值", "市盈", "市净", "指数",
    "大盘", "港股", "美股", "纳指", "标普", "ETF", "基金", "红利", "周期",
    # 宏观政策
    "政策", "国常会", "政治局", "两会", "发改委", "财政部", "工信部", "央行",
    "证监会", "交易所", "降准", "降息", "加息", "MLF", "LPR", "CPI", "PPI",
    "PMI", "社融", "赤字", "国债", "美债", "收益率", "美元", "人民币", "汇率",
    "关税", "制裁", "出口", "进口", "外贸", "库存", "补库", "去库", "景气",
    "复苏", "衰退", "通胀", "通缩", "美联储", "软着陆", "补贴", "招标", "供给",
]

# 弱信号单字：财经号的黑话常无完整词，靠字面兜底（需 ≥2 个不同字才算数）
WEAK_CHARS = set("股仓盘涨跌板牛熊亏赚套抄割砸拉杀茅宁")

# 纯广告/引流：即使带交易词也丢
AD_PAT = re.compile(r"(点击链接|扫码|加微信|私信我|免费领取|课程|训练营|开户返|邀请码|群内)")

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean(t):
    return WS_RE.sub(" ", TAG_RE.sub(" ", t or "")).strip()


def log(*a):
    print(*a, flush=True)


def in_window(now):
    """计划任务每 30 分钟触发，只在下列窗口内真正跑（避免无脑启浏览器）。

    交易时段 09:30-11:35 / 13:00-15:05，盘后 17:00±5 / 22:00±5。
    节假日不单独判（抓不到新内容自然不推），成本可接受。
    """
    if now.weekday() > 4:
        return False
    hm = now.hour * 60 + now.minute
    return any(a <= hm <= b for a, b in
               [(570, 695), (780, 905), (1015, 1025), (1315, 1325)])


# ---------------------------------------------------------------- 股池
def load_pool():
    """返回 [(匹配串, 展示名)]，代码与别名都参与命中。"""
    items = []
    try:
        d = json.load(open(WATCH, encoding="utf-8"))
    except (OSError, ValueError):
        return items
    for s in d.get("symbols") or []:
        sym = str(s.get("sym") or "").strip()
        alias = str(s.get("alias") or "").strip()
        if sym:
            items.append((sym, alias or sym))
            if sym[:2] in ("sh", "sz", "bj"):
                items.append((sym[2:], alias or sym))
        if len(alias) >= 2:
            items.append((alias, alias))
    # 去重、长的优先（避免"中国平安"被"平安"抢先）
    seen, out = set(), []
    for k, v in sorted(items, key=lambda x: -len(x[0])):
        if k and k not in seen:
            seen.add(k)
            out.append((k, v))
    return out


def load_stock_struct():
    """个股级结构信号 data/stock_struct.json → {name: {封单/连板/反包}}。

    2026-12-17 加：把涨停封单额、连板高度、反包标记挂到大V推送上，
    让「彩田封单百亿就撤」「东信是否反包」这类判断能当场核对。
    """
    try:
        d = json.load(open(os.path.join(HERE, "data", "stock_struct.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for code, v in (d.get("stocks") or {}).items():
        nm = v.get("name")
        if nm:
            out[nm] = v
    return out


def load_slang():
    """黑话映射 data/slang.json → [(黑话, 代码, 展示名, note)]。

    2026-12-17 加：雪球三位大V大量用黑话（电科/263/肉夹馍/彩田），
    watchlist 的 alias 命不中。黑话命中后把标的名并入 hits，让 classify
    能按 pool 命中放行；席位类（code 为空）只在 note 里提示，不冒充标的。
    """
    try:
        d = json.load(open(os.path.join(HERE, "data", "slang.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for k, v in (d.get("slang") or {}).items():
        if not isinstance(v, dict):
            continue
        who = set(str(x) for x in (v.get("who") or []))
        tok = k
        if "@" in k:                      # 键名 "词@uid"：同词不同义按大V隔离
            tok, _, _uid = k.rpartition("@")
            who.add(str(_uid))
        out.append((tok, str(v.get("code") or ""), str(v.get("name") or ""),
                    str(v.get("note") or ""), str(v.get("source") or ""), who))
    return out


def slang_hits(text, slang=None, uid=None):
    """按大V uid 选黑话归属：带 who 的条目只对该 uid 生效且优先于全局同词。

    2026-12-30 加：不同大V同词不同义（猴山：老记录=会稽山，真的不懂真的不会=峨眉山A）。
    """
    su = str(uid) if uid is not None else ""
    picked = {}
    for ent in (slang or []):
        tok, code, name, note, src, who = ent
        if tok not in text:
            continue
        if who:
            if su and su in who:
                picked[tok] = ent
        else:
            picked.setdefault(tok, ent)
    return list(picked.values())


def hit_pool(text, pool, slang=None, uid=None):
    hits = []
    for k, name in pool:
        if k in text:
            if name not in hits:
                hits.append(name)
    # 黑话命中：把对应标的展示名并入（席位类 code 为空时不并入，避免误判为标的）
    for tok, code, name, note, src, who in slang_hits(text, slang, uid):
        if code:
            disp = name or code
            if disp not in hits:
                hits.append(disp)
    return hits


# ---------------------------------------------------------------- 判定
def classify(text, hits):
    """返回 (keep, score, reason)。

    口径（用户 2026-11-26 定）：与交易有关的都推，纯生活的不推。
    因此判定顺序是「先找交易信号，再排生活」，而不是反过来——
    否则股民的日常黑话（腰斩、被套、追高）会被当成生活内容误杀。
    """
    if AD_PAT.search(text):
        return False, 0, "ad"

    low = text.lower()
    strong = [w for w in TRADE_WORDS if w.lower() in low]
    weak = set(ch for ch in text if ch in WEAK_CHARS)
    life = [w for w in LIFE_WORDS if w in text]

    if hits:
        return True, 4 + min(len(strong), 3), "pool:%s" % "/".join(hits[:3])
    if strong:
        return True, 2 + min(len(strong), 3), "trade:%s" % "/".join(strong[:3])
    if len(weak) >= 2:
        return True, 1, "weak:%s" % "".join(sorted(weak)[:3])
    if len(text) < 10:
        return False, 0, "too_short"
    if life:
        return False, 0, "life:%s" % "/".join(life[:2])
    return False, 0, "off_topic"


# ---------------------------------------------------------------- 状态
def load_state():
    try:
        d = json.load(open(STATE, encoding="utf-8"))
        if isinstance(d.get("seen"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"seen": [], "cursor": {}}


def save_state(st):
    st["seen"] = st["seen"][-4000:]          # 只留最近 4000 条
    st["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)


# ---------------------------------------------------------------- 抓取（node 桥）
def node_exe():
    """计划任务环境常常没有 PATH，node 走绝对路径兜底。"""
    p = shutil.which("node")
    if p:
        return p
    cands = sorted(glob.glob(r"C:\Users\Atlas\.workbuddy\binaries\node\versions\*\node.exe"))
    return cands[-1] if cands else "node"


def call_node(kols, timeout=420):
    """调 node kol_fetch.js 抓时间线，Python 侧不跑浏览器。

    为什么走 node：本机 pip 装 playwright 时 PyPI 大文件被限速到 ~1KB/s（40MB 要 10 小时），
    而 npm 6 秒装完 playwright-core，且能直接驱动系统自带 Edge（channel=msedge），
    免去下载 Chromium。headless 运行，不占前台、不抢鼠标键盘。
    """
    script = os.path.join(HERE, "kol_fetch.js")
    if not os.path.exists(script):
        return {"results": {}, "errors": {"_": "kol_fetch.js missing"}}
    try:
        p = subprocess.run(
            [node_exe(), script, json.dumps(kols, ensure_ascii=False)],
            cwd=HERE, capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
    except FileNotFoundError:
        return {"results": {}, "errors": {"_": "node not found"}}
    except subprocess.TimeoutExpired:
        return {"results": {}, "errors": {"_": "node timeout"}}
    for ln in (p.stderr or "").splitlines():
        if ln.strip():
            log("   " + ln.strip())
    raw = (p.stdout or "").strip()
    if not raw:
        return {"results": {}, "errors": {"_": "empty stdout"}}
    try:
        return json.loads(raw.splitlines()[-1])
    except ValueError as e:
        return {"results": {}, "errors": {"_": "bad json: %s" % str(e)[:60]}}


def parse_time(created):
    """微博给 'Thu Nov 26 10:56:43 +0800 2026'，雪球给毫秒时间戳。"""
    if not created:
        return None
    s = str(created).strip()
    if s.isdigit():
        v = int(s)
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v)
    try:
        dt = parsedate_to_datetime(s)
        return dt.astimezone().replace(tzinfo=None) if dt else None
    except (TypeError, ValueError, IndexError):
        return None


def fresh(created, is_top, max_hours=30):
    """置顶帖多是老帖（唐史主任司马迁的置顶停在 2024-12），超龄置顶直接弃。"""
    dt = parse_time(created)
    if dt is None:
        return not is_top
    age = (datetime.now() - dt).total_seconds() / 3600.0
    if age < 0:
        return True
    return age <= max_hours


def do_login(platform):
    """弹一次可见 Edge 扫码，登录态写入 .kol-profile 后长期复用。"""
    script = os.path.join(HERE, "kol_login.js")
    if not os.path.exists(script):
        log("[kol] 缺 kol_login.js")
        return 1
    log("[kol] 即将弹出浏览器窗口，请扫码登录，成功后自动关闭（最多等 5 分钟）")
    try:
        p = subprocess.run(["node", script, platform], cwd=HERE, timeout=330)
        return p.returncode
    except Exception as e:
        log("[kol] 登录流程异常：%s" % e)
        return 1


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--visible", action="store_true", help="可见窗口（会占前台）")
    ap.add_argument("--login", choices=["weibo", "xueqiu"], help="弹窗登录并存 profile")
    ap.add_argument("--seed", action="store_true", help="只记基线不产出")
    ap.add_argument("--only", choices=["xueqiu", "weibo"])
    ap.add_argument("--window", action="store_true", help="不在交易/盘后窗口内直接退出（计划任务用）")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    cfg = json.load(open(CONFIG, encoding="utf-8"))
    kols = [k for k in cfg.get("kols") or [] if k.get("enabled") and k.get("uid")]
    if args.window and not in_window(datetime.now()):
        log("[kol] 不在推送窗口，跳过")
        return 0
    if not kols:
        log("[kol] kol.json 里没有 enabled 且填了 uid 的大V，先补名单")
        return 0
    if args.only:
        kols = [k for k in kols if k["platform"] == args.only]
    flt = cfg.get("filter") or {}
    per_max = int(flt.get("perKolMax") or 6)
    max_age = int(flt.get("maxAgeHours") or 30)

    now = datetime.now()
    log("[kol] %s 抓取 %d 个大V（headless Edge）" % (now.strftime("%m-%d %H:%M"), len(kols)))

    if args.login:
        return do_login(args.login)

    raw = call_node(kols)
    results = raw.get("results") or {}
    errors = raw.get("errors") or {}
    if errors.get("_"):
        log("[kol] 抓取器异常：%s" % errors["_"])

    st = load_state()
    seen = set(st["seen"])
    pool = load_pool()
    slang = load_slang()
    struct = load_stock_struct()
    signals, stats = [], []

    for kol in kols:
        name, plat = kol.get("name") or kol["uid"], kol["platform"]
        uid = str(kol["uid"])
        items = results.get(uid) or []
        if not items:
            err = errors.get(uid, "no_data")
            log("  ✗ %s/%s：%s" % (plat, name, err))
            stats.append({"kol": name, "platform": plat, "error": err, "kept": 0})
            continue

        kept = stale = 0
        for it in items:
            if not fresh(it.get("created"), it.get("isTop"), max_age):
                stale += 1
                continue
            mid = "%s:%s" % (plat, it.get("id"))
            if mid in seen:
                continue
            seen.add(mid)
            text = clean(it.get("text"))
            hits = hit_pool(text, pool, slang, uid)
            # 黑话解码注记：写明命中了哪些黑话→标的，席位类只提示不冒充标的
            hit_slang = []
            for tok, code, sname, note, src, who in slang_hits(text, slang, uid):
                hit_slang.append("%s→%s" % (tok, sname or code or (note[:12] if note else "?")))
            # 命中标的的结构信号（封单/连板/反包），只取命中 hits 的
            hit_struct = []
            for nm in hits:
                v = struct.get(nm)
                if not v:
                    continue
                parts = []
                if v.get("limit_up_amount"):
                    parts.append("封单%.2f亿" % (v["limit_up_amount"] / 1e8))
                if v.get("board_height"):
                    parts.append("%d板" % v["board_height"])
                if v.get("rebound_flag"):
                    parts.append("反包" if v.get("rebound_strict") else "反包(宽)")
                if parts:
                    hit_struct.append("%s:%s" % (nm, "/".join(parts)))
            keep, score, reason = classify(text, hits)
            if args.debug:
                log("    [%s] %-20s %s" % ("KEEP" if keep else "drop", reason, text[:46]))
            if not keep or kept >= per_max:
                continue
            kept += 1
            signals.append({
                "id": mid, "sym": ",".join(hits) or plat, "rule": "kol",
                "src": "雪球" if plat == "xueqiu" else "微博",
                "kol": name, "text": text[:400], "hits": hits,
                "score": score, "reason": reason,
                "slang": hit_slang[:8],
                "struct": hit_struct[:6],
                "bar": now.strftime("%H:%M"),
                "title_fmt": "{names}",
            })
        log("  ✓ %s：拉到 %d 条，采用 %d 条，弃旧帖 %d 条" % (name, len(items), kept, stale))
        stats.append({"kol": name, "platform": plat, "kept": kept,
                      "total": len(items), "stale": stale})

    st["seen"] = list(seen)
    save_state(st)

    if args.seed:
        log("[kol] seed 模式：已记基线 %d 条，不产出" % len(signals))
        return 0

    signals.sort(key=lambda s: -s["score"])
    signals = signals[: int(flt.get("maxPerPush") or 12)]

    if not signals:
        log("[kol] 无符合口径的动态，不产出")
        try:
            os.remove(OUT)
        except OSError:
            pass
        return 0

    payload = {"day": now.strftime("%Y-%m-%d"), "signals": signals, "stats": stats}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    log("[kol] 写出 %s，%d 条" % (os.path.basename(OUT), len(signals)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
