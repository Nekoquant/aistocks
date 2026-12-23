#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""情绪温度 / 修复指数 / 神秘力量（宽基ETF协同放量） -> data/sentiment.json

三个指标全部是**自建口径**，参考站的具体算法拿不到（其页面未公开、无源码），
这里按公开数据各自定义，并在 output.rule 里写明公式，前端必须原样展示。

情绪温度 T（0-100，0 冰点 / 100 过热）
  五个分项各自归一化到 0-100 后加权：
    涨停家数      25%  相对近 20 日区间
    炸板率        20%  反向（炸板率越高越冷）
    最高连板      15%  相对近 20 日区间
    赚钱广度      25%  上涨家数占比
    跌超5%家数    15%  反向
  广度/跌超5%历史缺失时（东财不支持回补），按可用分项重新归一化权重，
  并在 conf 里标注「量信度」，不假装有完整数据。

修复指数 R（-100 恶化 ~ +100 修复）
  描述修复的**方向与斜率**，不描述绝对水平：
    R = 0.6 × 温度日变化(放大到±100) + 0.4 × 广度日变化(放大到±100)
  正值 = 情绪在修复，负值 = 在恶化。

神秘力量（宽基ETF协同放量）
  只用 etf_watch.py 产出的「偏买/偏卖超额」估算，
  **不是净申赎，也不识别任何机构身份** —— 措辞必须带「测算」。
"""
import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "sentiment.json")


def log(msg):
    print("[sentiment] " + msg, flush=True)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def norm_range(v, lo, hi):
    """把 v 映射到 0-100；区间退化时返回 50（中性），不臆造极值。"""
    if v is None:
        return None
    if hi is None or lo is None or hi <= lo:
        return 50.0
    return clamp((v - lo) / (hi - lo) * 100.0, 0.0, 100.0)


def word_of(T):
    """温度分档文案（收盘与实时共用）。"""
    if T < 25:
        return "冰点区", "恐慌在扩散，抄底仍需等待"
    if T < 45:
        return "偏冷", "情绪偏弱，赚钱效应不足"
    if T < 60:
        return "中性", "多空均衡，结构性机会为主"
    if T < 78:
        return "偏热", "情绪升温，注意追高风险"
    return "过热", "情绪过热，警惕退潮"


def build_temp(days, keys):
    """逐日算温度。返回 {date: {T, parts, conf}}"""
    zt = [days[k].get("zt_count") for k in keys if days[k].get("zt_count") is not None]
    zbr = [days[k].get("zb_rate") for k in keys if days[k].get("zb_rate") is not None]
    lbc = [days[k].get("max_lbc") for k in keys if days[k].get("max_lbc") is not None]
    d5 = [days[k].get("drop5_count") for k in keys if days[k].get("drop5_count") is not None]

    zt_lo, zt_hi = (min(zt), max(zt)) if zt else (None, None)
    lbc_lo, lbc_hi = (min(lbc), max(lbc)) if lbc else (None, None)
    zbr_lo, zbr_hi = (min(zbr), max(zbr)) if zbr else (None, None)
    d5_lo, d5_hi = (min(d5), max(d5)) if d5 else (None, None)

    out = {}
    for k in keys:
        d = days[k]
        parts = {}
        w = {}
        if d.get("zt_count") is not None and zt_hi is not None:
            parts["zt"] = norm_range(d["zt_count"], zt_lo, zt_hi)
            w["zt"] = 0.25
        if d.get("zb_rate") is not None and zbr_hi is not None:
            # 反向：炸板率越高越冷
            parts["zbr"] = 100.0 - norm_range(d["zb_rate"], zbr_lo, zbr_hi)
            w["zbr"] = 0.20
        if d.get("max_lbc") is not None and lbc_hi is not None:
            parts["lbc"] = norm_range(d["max_lbc"], lbc_lo, lbc_hi)
            w["lbc"] = 0.15
        if d.get("breadth") is not None:
            parts["breadth"] = clamp(float(d["breadth"]), 0.0, 100.0)
            w["breadth"] = 0.25
        if d.get("drop5_count") is not None and d5_hi is not None:
            # 反向：跌超5%越多越冷
            parts["drop5"] = 100.0 - norm_range(d["drop5_count"], d5_lo, d5_hi)
            w["drop5"] = 0.15
        if not w:
            out[k] = {"T": None, "parts": {}, "conf": "无"}
            continue
        tot = sum(w.values())
        T = sum(parts[n] * w[n] for n in w) / tot
        conf = "高" if tot >= 0.95 else ("中" if tot >= 0.6 else "低")
        out[k] = {"T": round(T, 1), "parts": {n: round(v, 1) for n, v in parts.items()},
                  "conf": conf, "coverage": round(tot, 2)}
    return out


def main():
    p = os.path.join(DATA, "mood.json")
    try:
        with open(p, encoding="utf-8") as f:
            mood = json.load(f)
    except Exception as e:  # noqa: BLE001
        log("读 mood.json 失败：%s" % e)
        return 1
    days = mood.get("days") or {}
    keys = sorted(days)
    if not keys:
        log("mood.json 无数据")
        return 1

    temps = build_temp(days, keys)
    have = [k for k in keys if temps[k]["T"] is not None]
    if not have:
        log("无任何可算温度的交易日")
        return 1

    last = have[-1]
    prev = have[-2] if len(have) >= 2 else None
    T = temps[last]["T"]
    dT = (T - temps[prev]["T"]) if prev else None

    # 修复指数：温度日变化 + 广度日变化
    def breadth_of(k):
        b = days[k].get("breadth")
        return float(b) if b is not None else None

    R = None
    dB = None
    if dT is not None:
        b1, b0 = breadth_of(last), breadth_of(prev)
        if b1 is not None and b0 is not None:
            dB = b1 - b0
            R = clamp(0.6 * (dT * 2.0) + 0.4 * (dB * 2.0), -100, 100)
        else:
            # 广度历史缺失时只用温度变化，并明确降级
            R = clamp(dT * 2.0, -100, 100)
    R = round(R, 1) if R is not None else None
    R_prev = None
    if len(have) >= 3:
        k2, k1, k0 = have[-3], have[-2], have[-1]
        dt2 = temps[k1]["T"] - temps[k2]["T"]
        b2, b1 = breadth_of(k1), breadth_of(k2)
        if b1 is not None and b2 is not None:
            R_prev = round(clamp(0.6 * dt2 * 2 + 0.4 * (b1 - b2) * 2, -100, 100), 1)
        else:
            R_prev = round(clamp(dt2 * 2, -100, 100), 1)

    # 恐慌加速连续天数：温度连续下降
    panic_days = 0
    for i in range(len(have) - 1, 0, -1):
        if temps[have[i]]["T"] < temps[have[i - 1]]["T"]:
            panic_days += 1
        else:
            break

    # 神秘力量：读 etf.json 的偏买/偏卖超额（测算，非净申赎）
    force = None
    try:
        with open(os.path.join(BASE, "etf.json"), encoding="utf-8") as f:
            e = json.load(f)
        tot = e.get("total") or {}
        force = {
            "day": e.get("day", ""),
            "as_of": e.get("as_of", ""),
            "net_yi": tot.get("net_yi"),
            "buy_yi": tot.get("buy_yi"),
            "sell_yi": tot.get("sell_yi"),
            "n_etf": e.get("n_etf"),
            "n_index": e.get("n_index"),
            "note": e.get("note", ""),
            "disclaimer": e.get("disclaimer", ""),
            # 多口径对照（2026-12-10 新增）：金额加总 / 单指数上限 / 广度 / 原始成交额
            "capped": tot.get("capped"),
            "cap": tot.get("cap"),
            "capped_net_yi": tot.get("capped_net_yi"),
            "n_etf_hit": tot.get("n_etf_hit"),
            "n_idx_hit": tot.get("n_idx_hit"),
            "top_sym": tot.get("top_sym"),
            "top_sym_share": tot.get("top_sym_share"),
            "actual_yi": tot.get("actual_yi"),
            "prev_yi": tot.get("prev_yi"),
            "mult": tot.get("mult"),
            "by_idx": tot.get("by_idx"),
        }
        # 份额法（主流口径）：Δ份额 × 收盘价，读 etf_flow.py 的独立产出
        try:
            fp = os.path.join(BASE, "etf-flow-out.json")
            if os.path.exists(fp):
                with open(fp, encoding="utf-8") as ff:
                    fl = json.load(ff)
                if fl.get("available"):
                    rows = fl.get("rows") or []
                    ok = [r for r in rows if r.get("available")]
                    force["share"] = {
                        "date": fl.get("dataDate", ""),
                        "prev": fl.get("prevDate", ""),
                        "total_yi": fl.get("total_flow_yi"),
                        "direction": fl.get("total_direction", ""),
                        "by_index": fl.get("by_index") or {},
                        "n_ok": len(ok),
                        "n_total": len(rows),
                        "n_sh": sum(1 for r in ok if r["code"].startswith("5")),
                        "n_sz": sum(1 for r in ok if r["code"].startswith("1")),
                        "rows": [{"code": r["code"], "name": r["name"], "index": r["index"],
                                  "flow_yi": r.get("flow_yi"), "d_shares_yi": r.get("d_shares_yi")}
                                 for r in ok],
                    }
        except Exception:  # noqa: BLE001
            log("etf-flow-out.json 不可用，份额法留空")
    except Exception:  # noqa: BLE001
        log("etf.json 不可用，神秘力量留空")

    # 温度文案
    word, risk = word_of(T)

    out = {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "date": last,
        "temp": {
            "T": T,
            "word": word,
            "risk": risk,
            "delta": round(dT, 1) if dT is not None else None,
            "prev_date": prev,
            "panic_days": panic_days,
            "conf": temps[last]["conf"],
            "coverage": temps[last]["coverage"],
            "parts": temps[last]["parts"],
        },
        "repair": {
            "R": R,
            "R_prev": R_prev,
            "delta_T": round(dT, 1) if dT is not None else None,
            "delta_breadth": round(dB, 1) if dB is not None else None,
            "breadth_missing": dB is None,
        },
        "force": force,
        "series": [{"d": k, "T": temps[k]["T"], "conf": temps[k]["conf"]} for k in have],
        "rule": {
            "temp": ("情绪温度 T = 涨停家数25% + 炸板率20%(反向) + 最高连板15% + "
                     "赚钱广度25% + 跌超5%家数15%(反向)，各分项按近 " + str(len(keys)) +
                     " 日区间归一化到 0-100。"
                     "缺失分项按剩余权重重新归一化，并在「量信度」标注。"),
            "repair": ("修复指数 R = 0.6×温度日变化 + 0.4×广度日变化（均放大 2 倍后截断到 ±100）。"
                       "只描述修复方向与斜率，不描述绝对水平。广度历史缺失时退化为纯温度变化。"),
            "force": ("神秘力量有两种测算：①成交额口径（右上框）＝各 5 分钟窗口成交额减去 20 日同窗中位数后"
                      "按 K 线方向切买入/卖出侧，再把同一指数的多只 ETF 合并、任一指数按总规模上限归一；"
                      "②份额法（下方，主流口径）＝（T 日份额 − T-1 日份额）× T 日收盘价，交易所披露、T+1 公布。"),
        },
    }
    os.makedirs(DATA, exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("已写入 %s：T=%.1f R=%s" % (OUT, T, R))
    return 0


def _write_live(zt, zbr, lbc, br, d5, as_of, day):
    """用实时五项算 T/R 并写入 sentiment.json 的 live 字段（收盘 temp/repair 不动）。

    区间仍取 mood.json 全部交易日的历史 min/max（与收盘 T 完全同口径），
    R 以昨日收盘 T / 广度 为基准算「截至当前的修复方向与斜率」。
    """
    today = time.strftime("%Y-%m-%d")
    if not day or day != today:
        log("实时快照日期=%s 非今日 %s，跳过实时 T/R" % (day, today))
        return 1
    try:
        mood = json.load(open(os.path.join(DATA, "mood.json"), encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log("读 mood.json 失败：%s" % e)
        return 1
    days = mood.get("days") or {}
    keys = sorted(days)
    if not keys:
        return 1
    temps = build_temp(days, keys)
    have = [k for k in keys if temps[k]["T"] is not None]
    if not have:
        return 1
    last = have[-1]
    base_T = temps[last]["T"]
    base_br = days[last].get("breadth")

    def hist(k):
        return [days[d].get(k) for d in keys if days[d].get(k) is not None]

    parts, w = {}, {}
    if zt is not None and hist("zt_count"):
        v = hist("zt_count")
        parts["zt"] = norm_range(zt, min(v), max(v))
        w["zt"] = 0.25
    if zbr is not None and hist("zb_rate"):
        v = hist("zb_rate")
        parts["zbr"] = 100.0 - norm_range(zbr, min(v), max(v))
        w["zbr"] = 0.20
    if lbc is not None and hist("max_lbc"):
        v = hist("max_lbc")
        parts["lbc"] = norm_range(lbc, min(v), max(v))
        w["lbc"] = 0.15
    if br is not None:
        parts["breadth"] = clamp(float(br), 0.0, 100.0)
        w["breadth"] = 0.25
    if d5 is not None and hist("drop5_count"):
        v = hist("drop5_count")
        parts["drop5"] = 100.0 - norm_range(d5, min(v), max(v))
        w["drop5"] = 0.15
    if not w:
        log("实时快照缺少全部 T 分项，跳过")
        return 1
    tot = sum(w.values())
    T = round(sum(parts[n] * w[n] for n in w) / tot, 1)
    conf = "高" if tot >= 0.95 else ("中" if tot >= 0.6 else "低")

    dT = round(T - base_T, 1)
    dB, R = None, None
    if br is not None and base_br is not None:
        dB = round(float(br) - float(base_br), 1)
        R = clamp(0.6 * (dT * 2.0) + 0.4 * (dB * 2.0), -100, 100)
    else:
        R = clamp(dT * 2.0, -100, 100)
    word, risk = word_of(T)

    try:
        sent = json.load(open(OUT, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        sent = {}
    sent["live"] = {
        "date": today,
        "as_of": as_of or "",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "temp": {"T": T, "word": word, "risk": risk,
                 "parts": {n: round(v, 1) for n, v in parts.items()},
                 "conf": conf, "coverage": round(tot, 2)},
        "repair": {"R": round(R, 1) if R is not None else None,
                   "delta_T": dT, "delta_breadth": dB,
                   "base_date": last, "base_T": base_T, "base_breadth": base_br},
        "inputs": {"zt_count": zt, "zb_rate": zbr, "max_lbc": lbc,
                   "breadth": br, "drop5_count": d5},
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sent, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    log("实时 T/R 已写入：%s T=%.1f(%s) R=%.1f（昨收 T=%.1f 广度=%s%%）" % (
        as_of or "?", T, word, R, base_T, base_br))
    return 0


def build_live():
    """读 live_amt.json（腾讯成交额 + 新浪全市场宽度 + 东财涨停/炸板池）算实时 T/R。"""
    try:
        live = json.load(open(os.path.join(DATA, "live_amt.json"), encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log("读 live_amt.json 失败：%s" % e)
        return 1
    b = live.get("breadth") or {}
    lm = live.get("limit") or {}
    return _write_live(lm.get("zt"), lm.get("zb_rate_pct"), lm.get("max_lbc"),
                       b.get("breadth"), b.get("drop5_count"),
                       live.get("as_of") or "", live.get("date") or "")


def apply_live_snapshot(rec):
    """timeline.collect 每轮调用：用分钟快照里的宽度 + 涨停池算实时 T/R。"""
    rec = rec or {}
    b = rec.get("breadth") or {}
    lm = rec.get("limit") or {}
    return _write_live(lm.get("zt"), lm.get("zb_rate_pct"), lm.get("max_lbc"),
                       b.get("up_ratio_pct"), b.get("drop5_count"),
                       rec.get("hm") or "", rec.get("day") or "")


if __name__ == "__main__":
    try:
        if "--live" in sys.argv[1:]:
            sys.exit(build_live() or 0)
        sys.exit(main() or 0)
    except Exception as e:  # noqa: BLE001
        log("失败：%r" % e)
        sys.exit(1)
