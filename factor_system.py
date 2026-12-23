"""factor_system.py — A股短线因子系统

按交易体系构造候选因子，在涨停票池日线面板上做截面检验：
Rank IC / ICIR / t值 / 胜率 / 5层分层 / IC衰减 / 多重检验校正。

数据：data/factor_kline.json（849 只近 23 日涨停过票 × 184 日前复权日K含量）
输出：data/factor_ic.json
用法：
  python factor_system.py --eval            # 跑全量检验并写 data/factor_ic.json
  python factor_system.py --print           # 只打印摘要
"""
import argparse
import datetime
import json
import math
import os
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=RuntimeWarning)

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.join(HERE, "data", "factor_kline.json")
OUT = os.path.join(HERE, "data", "factor_ic.json")
MIN_XS = 50          # 截面最少有效票数
HORIZONS = (1, 3, 5, 10)


# ---------- 面板 ----------
def build_panel():
    raw = json.load(open(PANEL, encoding="utf-8"))
    dates = sorted({d for v in raw.values() for d in v})
    codes = sorted(raw.keys())
    n, m = len(codes), len(dates)
    didx = {d: j for j, d in enumerate(dates)}
    O = np.full((n, m), np.nan)
    C = np.full((n, m), np.nan)
    H = np.full((n, m), np.nan)
    L = np.full((n, m), np.nan)
    V = np.full((n, m), np.nan)
    for i, c in enumerate(codes):
        for d, bar in raw[c].items():
            j = didx.get(d)
            if j is None:
                continue
            O[i, j], C[i, j], H[i, j], L[i, j], V[i, j] = bar
    return {"dates": dates, "codes": codes, "O": O, "C": C, "H": H, "L": L, "V": V}


# ---------- 滚动工具 ----------
def _sw(X, w):
    return np.lib.stride_tricks.sliding_window_view(X, w, axis=1)


def rmean(X, w):
    out = np.full_like(X, np.nan)
    out[:, w - 1:] = np.nanmean(_sw(X, w), axis=2)
    return out


def rstd(X, w):
    out = np.full_like(X, np.nan)
    out[:, w - 1:] = np.nanstd(_sw(X, w), axis=2)
    return out


def rmin(X, w):
    out = np.full_like(X, np.nan)
    out[:, w - 1:] = np.nanmin(_sw(X, w), axis=2)
    return out


def rmax(X, w):
    out = np.full_like(X, np.nan)
    out[:, w - 1:] = np.nanmax(_sw(X, w), axis=2)
    return out


def ret_k(C, k):
    out = np.full_like(C, np.nan)
    out[:, k:] = C[:, k:] / C[:, :-k] - 1.0
    return out


def limit_pct(codes):
    lim = np.full(len(codes), 0.098)
    for i, c in enumerate(codes):
        if c.startswith(("sz30", "sh68")):
            lim[i] = 0.198
        elif c.startswith("bj"):
            lim[i] = 0.298
    return lim


# ---------- 因子库 ----------
def build_factors(P):
    C, O, H, L, V = P["C"], P["O"], P["H"], P["L"], P["V"]
    codes = P["codes"]
    n, m = C.shape
    r1 = ret_k(C, 1)
    lim = limit_pct(codes)[:, None]
    pct = r1
    zt = (pct >= lim).astype(float)
    zt[np.isnan(pct)] = np.nan

    # 连板高度（连续涨停天数）
    lbc = np.zeros_like(C)
    for j in range(m):
        prev = lbc[:, j - 1] if j > 0 else np.zeros(n)
        lbc[:, j] = np.where(zt[:, j] > 0, prev + 1, 0.0)
    lbc[np.isnan(C)] = np.nan

    # 炸板：盘中触板（最高价达涨停价）但收盘未封
    prev_c = np.full_like(C, np.nan)
    prev_c[:, 1:] = C[:, :-1]
    limit_price = np.round(prev_c * (1 + lim), 2)
    touched = (H >= limit_price - 1e-6)
    broken = (touched & (pct < lim)).astype(float)
    broken[np.isnan(pct)] = np.nan

    # 一字板：开=收=高=低 且涨停（次日买不进）
    one_word = ((O == H) & (H == L) & (L == C) & (zt > 0)).astype(float)

    # 窗口因子
    zt5 = rmean(zt, 5) * 5
    zt20 = rmean(zt, 20) * 20
    ma5 = rmean(C, 5)
    ma20 = rmean(C, 20)
    ma60 = rmean(C, 60)
    mn60, mx60 = rmin(C, 60), rmax(C, 60)
    mn120, mx120 = rmin(C, 120), rmax(C, 120)
    pos60 = (C - mn60) / (mx60 - mn60 + 1e-12)
    pos120 = (C - mn120) / (mx120 - mn120 + 1e-12)
    v5, v20 = rmean(V, 5), rmean(V, 20)
    amp5 = rmean((H - L) / prev_c, 5)
    vol20 = rstd(r1, 20)
    rng = (H - L) + 1e-12
    upper_shadow = (H - np.maximum(O, C)) / rng
    body = (C - O) / rng
    gap = O / prev_c - 1.0

    F = {
        # 类别: (方向假设, 因子值矩阵)
        "mom_5": ("动量", "5日涨幅", ret_k(C, 5)),
        "mom_20": ("动量", "20日涨幅", ret_k(C, 20)),
        "mom_60": ("动量", "60日涨幅", ret_k(C, 60)),
        "ma20_dev": ("趋势", "收盘/20日均线-1", C / ma20 - 1.0),
        "ma5_ma20": ("趋势", "5日均线/20日均线-1", ma5 / ma20 - 1.0),
        "rev_1": ("反转", "1日反转（负收益）", -r1),
        "rev_5": ("反转", "5日反转", -ret_k(C, 5)),
        "pos_60": ("位置", "60日价格位置", pos60),
        "pos_120": ("位置", "120日价格位置", pos120),
        "vol_20": ("波动", "20日收益波动率", vol20),
        "amp_5": ("波动", "5日平均振幅", amp5),
        "vol_ratio_5": ("量能", "当日量/5日均量", V / v5),
        "vol_trend": ("量能", "5日均量/20日均量", v5 / v20),
        "vol_ratio_20": ("量能", "当日量/20日均量", V / v20),
        "gap": ("形态", "开盘跳空", gap),
        "upper_shadow": ("形态", "上影线占比", upper_shadow),
        "body": ("形态", "实体占比", body),
        "zt_5": ("涨停结构", "近5日涨停次数", zt5),
        "zt_20": ("涨停结构", "近20日涨停次数", zt20),
        "lbc": ("涨停结构", "当前连板高度", lbc),
    }
    return F, {"zt": zt, "broken": broken, "one_word": one_word, "pct": pct, "lbc": lbc}


# ---------- 检验 ----------
def rankdata(a):
    n = len(a)
    order = np.argsort(a, kind="mergesort")
    r = np.empty(n, float)
    r[order] = np.arange(1, n + 1, dtype=float)
    sa = a[order]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sa[j + 1] == sa[i]:
            j += 1
        if j > i:
            r[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return r


def spearman(x, y):
    rx, ry = rankdata(x), rankdata(y)
    sx, sy = rx.std(), ry.std()
    if sx == 0 or sy == 0:
        return None
    return float(((rx - rx.mean()) * (ry - ry.mean())).mean() / (sx * sy))


def fwd_ret(C, h):
    out = np.full_like(C, np.nan)
    out[:, :-h] = C[:, h:] / C[:, :-h] - 1.0
    return out


def fwd_ret_open(O, C, h):
    """t 日收盘出信号 -> t+1 开盘买入 -> 持有 h 日收盘卖出。"""
    m = C.shape[1]
    out = np.full_like(C, np.nan)
    if h >= 1 and m > h:
        out[:, :m - h] = C[:, h:] / O[:, 1:m - h + 1] - 1.0
    return out


def ic_stats(P, F, valid, h, one_word=None):
    C = P["C"]
    R = fwd_ret_open(P["O"], C, h)
    ics = []
    m = C.shape[1]
    for t in range(m):
        x, y = F[:, t], R[:, t]
        msk = valid[:, t] & ~np.isnan(x) & ~np.isnan(y)
        if one_word is not None and t + 1 < m:
            msk = msk & (one_word[:, t + 1] < 1)
        if msk.sum() < MIN_XS:
            continue
        v = spearman(x[msk], y[msk])
        if v is not None:
            ics.append(v)
    if len(ics) < 10:
        return None
    a = np.array(ics)
    mean = float(a.mean())
    std = float(a.std(ddof=1))
    icir = mean / std if std > 0 else 0.0
    t = icir * math.sqrt(len(a))
    sub = a[::max(1, h)]
    t_no = (round(float(sub.mean() / sub.std(ddof=1) * math.sqrt(len(sub))), 2)
            if len(sub) >= 10 and sub.std(ddof=1) > 0 else None)
    return {
        "n_days": int(len(a)),
        "ic_mean": round(mean, 4),
        "ic_std": round(std, 4),
        "icir": round(icir, 3),
        "t": round(t, 2),
        "t_nonoverlap": t_no,
        "win": round(float((a > 0).mean()), 3),
        "ic_series": [round(float(v), 4) for v in a],
    }


def layer_ret(P, F, valid, h, k=5, one_word=None):
    C = P["C"]
    R = fwd_ret_open(P["O"], C, h)
    m = C.shape[1]
    acc = [[] for _ in range(k)]
    for t in range(m):
        x, y = F[:, t], R[:, t]
        msk = valid[:, t] & ~np.isnan(x) & ~np.isnan(y)
        if one_word is not None and t + 1 < m:
            msk = msk & (one_word[:, t + 1] < 1)
        if msk.sum() < MIN_XS:
            continue
        xx, yy = x[msk], y[msk]
        order = np.argsort(xx, kind="mergesort")
        grp = np.empty(len(xx), int)
        grp[order] = np.minimum(np.arange(len(xx)) * k // len(xx), k - 1)
        for g in range(k):
            acc[g].append(float(yy[grp == g].mean()))
    return [round(float(np.mean(v)), 4) if v else None for v in acc]


def z_of(p):
    lo, hi = -8.0, 8.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if 0.5 * (1 + math.erf(mid / math.sqrt(2))) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def evaluate():
    P = build_panel()
    F, aux = build_factors(P)
    C = P["C"]
    # 可出信号掩码：当日有价有量（买入可行性在 t+1 一字板过滤）
    valid = (~np.isnan(C)) & (P["V"] > 0)

    res = {}
    for name, (cat, desc, mat) in F.items():
        rec = {"category": cat, "desc": desc}
        rec["ic"] = {}
        for h in HORIZONS:
            st = ic_stats(P, mat, valid, h, aux["one_word"])
            if st:
                st.pop("ic_series", None)
                rec["ic"]["h%d" % h] = st
        rec["layers"] = {}
        for h in (1, 3, 5):
            lr = layer_ret(P, mat, valid, h, one_word=aux["one_word"])
            if all(v is not None for v in lr):
                long_short = round(lr[-1] - lr[0], 4)
                mono = spearman(np.arange(len(lr)), np.array(lr))
                rec["layers"]["h%d" % h] = {"layers": lr, "long_short": long_short,
                                            "mono": round(mono, 3) if mono is not None else None}
        res[name] = rec

    n_fac = len(F)
    bonf_t = z_of(1 - 0.05 / (2 * n_fac))
    out = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scope": {
            "universe": "近23个交易日涨停过的票（849只，存在选择偏差）",
            "panel_dates": [P["dates"][0], P["dates"][-1]],
            "n_codes": len(P["codes"]),
            "n_dates": len(P["dates"]),
            "price": "前复权日K，含成交量",
            "exclusions": "t+1 开盘一字涨停（买不进）剔除；停牌剔除",
            "return_def": "t 日收盘出信号，t+1 开盘买入，持有 h 日收盘卖出",
            "min_cross_section": MIN_XS,
        },
        "multitest": {
            "n_factors": n_fac,
            "alpha": 0.05,
            "bonferroni_t": round(bonf_t, 2),
            "rule": "|t| < %.2f 判为多重检验下不显著，降级为待验证" % bonf_t,
        },
        "factors": res,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


# ==================== 分层因子检验（市场层） ====================
SNAP = os.path.join(HERE, "data", "factor_snapshots.jsonl")
IDX = os.path.join(HERE, "data", "index_kline.json")
LAYERS_OUT = os.path.join(HERE, "data", "factor_layers.json")


def load_index():
    if not os.path.exists(IDX):
        import urllib.request
        out = {}
        for code in ("sh000001", "sz399001", "sz399006"):
            u = ("https://ifzq.gtimg.cn/appstock/app/kline/kline?param=%s,day,,,320" % code)
            raw = urllib.request.urlopen(
                urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}),
                timeout=15).read().decode()
            j = json.loads(raw)
            k = j["data"][code].get("day") or []
            out[code] = {r[0]: float(r[2]) for r in k}
        with open(IDX, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
    with open(IDX, encoding="utf-8") as f:
        return json.load(f)


MARKET_FACTORS = [
    ("T", "情绪温度", lambda m: m.get("T")),
    ("R", "修复指数", lambda m: m.get("R")),
    ("zt", "涨停家数", lambda m: m.get("zt")),
    ("zb_rate", "炸板率", lambda m: m.get("zb_rate")),
    ("max_lbc", "最高连板", lambda m: m.get("max_lbc")),
    ("breadth", "上涨占比", lambda m: m.get("breadth")),
    ("median_pct", "中位涨跌", lambda m: m.get("median_pct")),
    ("drop5", "跌超5家数", lambda m: m.get("drop5")),
    ("vol_ratio", "量能比", lambda m: m.get("vol_ratio")),
    ("vol_yi", "成交额", lambda m: m.get("vol_yi")),
    ("seal_rate", "封板率", lambda m: (
        m["zt"] / (m["zt"] + m["zb"])
        if (m.get("zt") is not None and m.get("zb") is not None
            and (m["zt"] + m["zb"]) > 0) else None)),
]


def eval_layers():
    """市场层因子：时间序列 Spearman（因子 t vs 次日上证收益）。样本少，仅登记。"""
    rows = []
    if os.path.exists(SNAP):
        for line in open(SNAP, encoding="utf-8"):
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    rows.sort(key=lambda r: r.get("date") or "")
    idx = load_index()
    closes = idx.get("sh000001") or {}
    idx_dates = sorted(closes)
    fwd = {}
    for i, d in enumerate(idx_dates[:-1]):
        fwd[d] = closes[idx_dates[i + 1]] / closes[d] - 1.0

    recs = {}
    for name, desc, fn in MARKET_FACTORS:
        xs, ys = [], []
        for r in rows:
            d = r.get("date")
            m = r.get("market") or {}
            try:
                x = fn(m)
            except Exception:
                x = None
            y = fwd.get(d)
            if x is None or y is None:
                continue
            xs.append(float(x))
            ys.append(float(y))
        if len(xs) < 8:
            recs[name] = {"desc": desc, "n": len(xs), "ic": None, "note": "样本不足"}
            continue
        ic = spearman(np.array(xs), np.array(ys))
        recs[name] = {
            "desc": desc, "n": len(xs),
            "ic": round(ic, 3) if ic is not None else None,
            "note": "时间序列相关，N=%d，未做显著性校正" % len(xs),
        }

    # 变化率类（一阶差分）
    for name, desc, base in (("dT", "温度变化", "T"), ("d_breadth", "广度变化", "breadth"),
                             ("d_zt", "涨停变化", "zt")):
        vals = []
        prev = None
        for r in rows:
            m = r.get("market") or {}
            v = m.get(base)
            if v is None:
                prev = None
                vals.append(None)
            else:
                vals.append((v - prev) if prev is not None else None)
                prev = v
        xs, ys = [], []
        for r, x in zip(rows, vals):
            y = fwd.get(r.get("date"))
            if x is None or y is None:
                continue
            xs.append(float(x))
            ys.append(float(y))
        if len(xs) >= 8:
            ic = spearman(np.array(xs), np.array(ys))
            recs[name] = {"desc": desc, "n": len(xs),
                          "ic": round(ic, 3) if ic is not None else None,
                          "note": "时间序列相关，N=%d，未做显著性校正" % len(xs)}
        else:
            recs[name] = {"desc": desc, "n": len(xs), "ic": None, "note": "样本不足"}

    out = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "layer": "market",
        "scope": {
            "snapshot_days": len(rows),
            "date_range": [rows[0]["date"], rows[-1]["date"]] if rows else [],
            "target": "次日上证指数收益",
            "method": "时间序列 Spearman，非截面 IC；样本少，仅登记不判有效",
        },
        "factors": recs,
    }
    with open(LAYERS_OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--layers", action="store_true", help="市场层因子时序检验")
    ap.add_argument("--print", dest="do_print", action="store_true")
    args = ap.parse_args()
    if args.layers:
        out = eval_layers()
        print("market layer N=%s" % out["scope"]["snapshot_days"])
        for n, r in out["factors"].items():
            print("  %-10s %-8s n=%2d ic=%s" % (n, r["desc"], r["n"], r["ic"]))
        return
    out = evaluate()
    if args.do_print:
        print("scope", out["scope"]["panel_dates"], out["scope"]["n_codes"], "只",
              "| 多重检验 |t|>", out["multitest"]["bonferroni_t"])
        for name, rec in out["factors"].items():
            ic1 = rec["ic"].get("h1") or {}
            ic5 = rec["ic"].get("h5") or {}
            print("%-13s %-8s h1 IC=%+.3f t=%+5.2f win=%.2f | h5 IC=%+.3f t=%+5.2f | LS=%s" % (
                name, rec["category"],
                ic1.get("ic_mean", 0), ic1.get("t", 0), ic1.get("win", 0),
                ic5.get("ic_mean", 0), ic5.get("t", 0),
                rec["layers"].get("h1", {}).get("long_short")))


if __name__ == "__main__":
    main()
