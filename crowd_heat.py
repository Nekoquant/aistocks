# -*- coding: utf-8 -*-
"""拥挤度（「晚到资金」）指标 —— 小红书指数 的可计算替代品。

为什么不用抓小红书：
  1) 你刷到的是个性化推荐流，不是全体样本，且「涨完才刷到」；
  2) 平台反爬强、无公开全文接口，抓公开搜索页 ≠ 你的信息流；
  3) 最致命的是不可回溯核验 —— 无法回答「这个信号历史上准不准」。

本脚本改用「价格 + 量能」这一可回溯口径度量同一件事：
  当一个方向被大量晚到资金追逐时，必然同时表现为
  涨幅斜率陡峭、成交额异常放大、且价格处在/接近阶段高点。
  这三条都能从日K 精确重建，且能回测。

指标（0-100，越高越拥挤）：
  SLOPE = 20日涨幅在本标的全部历史中的分位
  VOL   = 当日成交额 / 20日均额，其分位
  HIGH  = 当前价距 250 日最高价的距离，越近越高
  HEAT  = 三者等权平均

用法：
  python crowd_heat.py                       # 默认标的
  python crowd_heat.py sh518880 sh512480     # 指定
  python crowd_heat.py --since 2026-01-01    # 只看某段时间
"""
import sys

import xhs_index_check as base

DEFAULT = {
    "黄金ETF": "sh518880",
    "半导体ETF": "sh512480",
    "芯片ETF": "sz159995",
    "中际旭创": "sz300308",
    "新易盛": "sz300502",
    "费半SOXX": "usSOXX",
}


def pct_rank(sorted_vals, x):
    """x 在历史样本中的分位（0-100）。"""
    if not sorted_vals:
        return 50.0
    lo, hi = 0, len(sorted_vals)
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_vals[mid] <= x:
            lo = mid + 1
        else:
            hi = mid
    return 100.0 * lo / len(sorted_vals)


def series(bars):
    """构造每日特征。只用「当前已知」信息，不含未来函数。"""
    out = []
    for i in range(60, len(bars)):
        c = bars[i]["c"]
        if c <= 0:
            continue
        c20 = bars[i - 20]["c"]
        if c20 <= 0:
            continue
        ret20 = (c / c20 - 1) * 100
        vals = [b.get("v", 0) * b["c"] for b in bars[i - 20:i + 1]
                if b.get("v", 0) and b["c"] > 0]
        amt = bars[i].get("v", 0) * c
        avg = sum(vals) / len(vals) if vals else 0
        vr = amt / avg if avg > 0 else 1.0
        win = [b["c"] for b in bars[max(0, i - 250):i + 1] if b["c"] > 0]
        hi = max(win) if win else c
        gap = (c / hi - 1) * 100          # 0 = 就在高点，负 = 距高点
        out.append({"i": i, "d": bars[i]["d"], "ret20": ret20,
                    "vr": vr, "gap": gap, "c": c})
    return out


def score_rows(rows):
    r20 = sorted(x["ret20"] for x in rows)
    vrs = sorted(x["vr"] for x in rows)
    for x in rows:
        s_slope = pct_rank(r20, x["ret20"])
        s_vol = pct_rank(vrs, x["vr"])
        # gap: -30% → 0 分, 0% → 100 分，线性截断
        s_high = max(0.0, min(100.0, 100.0 + x["gap"] * (100.0 / 30.0)))
        x["slope"], x["volp"], x["highp"] = s_slope, s_vol, s_high
        x["heat"] = (s_slope + s_vol + s_high) / 3.0
    return rows


def report(name, code, since):
    bars = base.get_series(code, {}, True)
    if len(bars) < 300:
        print("%-9s %-9s 数据不足" % (name, code))
        return None
    rows = score_rows(series(bars))
    rows = [r for r in rows if r["d"] >= since]
    if not rows:
        return None
    peak = max(rows, key=lambda r: r["c"])
    hottest = max(rows, key=lambda r: r["heat"])
    # 找出「热度 ≥90 且之后 20 日内最大回撤 >8%」的报警点，算命中数
    alerts, hit = [], 0
    for r in rows:
        if r["heat"] < 90:
            continue
        alerts.append(r)
    print("%-9s %-9s 期间最高 %s@%.2f | 最热 %s 热度%.0f | ≥90 天数 %d/%d"
          % (name, code, peak["d"], peak["c"], hottest["d"], hottest["heat"],
             len(alerts), len(rows)))
    # 顶部前 10 个交易日内的热度，检验是否提前报警
    idx = rows.index(peak)
    pre = rows[max(0, idx - 10):idx + 1]
    print("    顶部前10日热度: %s" % " ".join("%.0f" % p["heat"] for p in pre))
    return {"name": name, "code": code, "peak": peak, "hottest": hottest,
            "pre_heat": [round(p["heat"]) for p in pre]}


def yearly_hits(name, code):
    """逐年检验：当年最高收盘前 10 个交易日内，热度是否曾 ≥90。"""
    bars = base.get_series(code, {}, True)
    if len(bars) < 400:
        return None
    rows = score_rows(series(bars))
    by_year = {}
    for r in rows:
        by_year.setdefault(r["d"][:4], []).append(r)
    lines, hits, total = [], 0, 0
    for y in sorted(by_year):
        rs = by_year[y]
        if len(rs) < 120:            # 不满一年的不参与
            continue
        peak = max(rs, key=lambda r: r["c"])
        idx = rs.index(peak)
        pre = rs[max(0, idx - 10):idx + 1]
        top_heat = max(p["heat"] for p in pre)
        after = bars[[b["d"] for b in bars].index(peak["d"]) + 1:][:60]
        dd = ((min(b["c"] for b in after) / peak["c"] - 1) * 100) if after else None
        ok = top_heat >= 90
        total += 1
        hits += 1 if ok else 0
        lines.append("    %s 顶%s 前10日最高热度%3.0f %s  其后60日最大回撤%+6.1f%%"
                     % (y, peak["d"][5:], top_heat, "命中" if ok else "漏报",
                        dd if dd is not None else 0))
    print("%-9s 逐年顶部检验：%d/%d 年在顶部前报警（热度≥90）" % (name, hits, total))
    for ln in lines:
        print(ln)
    return hits, total


def alert_quality(name, code, since, thresh=90, dd_bad=8.0, horizon=20):
    """日级口径：热度≥thresh 之后 20 日内回撤 >dd_bad% 的比例，与全样本基线对比。

    这是判断「指标能不能用」的关键——只看顶部命中会被幸存者偏差骗。
    """
    bars = base.get_series(code, {}, True)
    if len(bars) < 400:
        return None
    rows = score_rows(series(bars))

    def fwd_dd(i):
        seg = [b["c"] for b in bars[i + 1:i + 1 + horizon] if b["c"] > 0]
        if not seg:
            return None
        return (min(seg) / bars[i]["c"] - 1) * 100

    all_dd, alert_dd = [], []
    for r in rows:
        if r["d"] < since:
            continue
        dd = fwd_dd(r["i"])
        if dd is None:
            continue
        all_dd.append(dd)
        if r["heat"] >= thresh:
            alert_dd.append(dd)
    if not all_dd:
        return None
    base_rate = 100.0 * sum(1 for d in all_dd if d < -dd_bad) / len(all_dd)
    if not alert_dd:
        print("%-9s 热度阈值内无报警样本" % name)
        return None
    alert_rate = 100.0 * sum(1 for d in alert_dd if d < -dd_bad) / len(alert_dd)
    print("%-9s 报警%3d天  20日内回撤>%.0f%%的概率 %3.0f%%（基线 %3.0f%%，提升 %+.0f pct）"
          "  平均20日回撤 %+5.1f%%（基线 %+5.1f%%）"
          % (name, len(alert_dd), dd_bad, alert_rate, base_rate,
             alert_rate - base_rate, sum(alert_dd) / len(alert_dd),
             sum(all_dd) / len(all_dd)))
    return alert_rate, base_rate


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    since = "2026-01-01"
    for k, a in enumerate(sys.argv):
        if a == "--since" and k + 1 < len(sys.argv):
            since = sys.argv[k + 1]
    args = [a for a in args if a != since]
    targets = ([(a, a) for a in args] if args
               else list(DEFAULT.items()))
    print("统计区间 %s 起；热度 0-100，≥90 视为拥挤\n" % since)
    for name, code in targets:
        report(name, code, since)
    if "--years" in sys.argv:
        print("\n" + "=" * 62 + "\n逐年检验（只有跨过年中、样本≥120日的年份参与）\n")
        for name, code in targets:
            yearly_hits(name, code)
    if "--quality" in sys.argv:
        since2 = "2023-01-01"
        print("\n" + "=" * 62
              + "\n误报检验：热度≥90 后 20 日内出现 >8%% 回撤的概率（区间自 %s）\n" % since2)
        for name, code in targets:
            alert_quality(name, code, since2)


if __name__ == "__main__":
    main()
