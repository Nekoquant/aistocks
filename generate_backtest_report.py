# -*- coding: utf-8 -*-
"""把 backtest_result.json 渲染成星辰风格决策仪表盘（深色主题 / ECharts）。"""
import json
import os
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "data", "backtest_result.json")
OUT = r"C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\signal-backtest-20261204.html"


def stat(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return (0, 0.0, 0.0)
    return (len(vals), sum(1 for v in vals if v > 0) / len(vals) * 100,
            sum(vals) / len(vals))


def main():
    d = json.load(open(SRC, encoding="utf-8"))
    sigs = d.get("signals", [])
    meta = d.get("meta", {})

    by = defaultdict(list)
    for s in sigs:
        by[s["rule"]].append(s)
    rules = []
    for r, g in by.items():
        n1, w1, a1 = stat(g, "r1")
        _, _, a3 = stat(g, "r3")
        _, _, a5 = stat(g, "r5")
        _, _, e5 = stat(g, "e5")
        rules.append({"rule": r, "n": len(g), "win": w1, "t1": a1,
                      "t3": a3, "t5": a5, "e5": e5})
    rules.sort(key=lambda x: x["t5"])

    # 阈值敏感性
    flow = [s for s in sigs if s["rule"] == "flow-dyn"]
    dyn = [s for s in sigs if s["rule"] == "dyn_pct"]
    flow_sens = []
    for th in (15, 20, 25, 30, 35):
        n, w, a = stat([s for s in flow if s["fp"] >= th], "r1")
        _, _, b = stat([s for s in flow if s["fp"] >= th], "r5")
        flow_sens.append({"th": th, "n": n, "win": w, "t5": b})
    dyn_sens = []
    for th in (5, 6, 7, 8, 9):
        n, w, a = stat([s for s in dyn if s["pct"] >= th], "r1")
        _, _, b = stat([s for s in dyn if s["pct"] >= th], "r5")
        dyn_sens.append({"th": th, "n": n, "win": w, "t5": b})

    colors = ["#00d4aa" if x["t5"] < 0 else "#ff4757" for x in rules]
    names = [x["rule"] for x in rules]
    t5s = [x["t5"] for x in rules]

    rows = "\n".join(
        "<tr><td><b>%s</b></td><td>%d</td><td>%.1f%%</td>"
        "<td style='color:%s'>%+.2f%%</td><td style='color:%s'>%+.2f%%</td>"
        "<td style='color:%s'>%+.2f%%</td><td>%+.2f%%</td></tr>" %
        (x["rule"], x["n"], x["win"],
         "#ff4757" if x["t1"] > 0 else "#00d4aa", x["t1"],
         "#ff4757" if x["t5"] > 0 else "#00d4aa", x["t5"],
         "#ff4757" if x["e5"] > 0 else "#00d4aa", x["t5"], x["e5"])
        for x in rules)

    frows = "\n".join(
        "<tr><td>≥%d%%</td><td>%d</td><td>%.1f%%</td><td style='color:%s'>%+.2f%%</td></tr>" %
        (x["th"], x["n"], x["win"], "#ff4757" if x["t5"] > 0 else "#00d4aa", x["t5"])
        for x in flow_sens)
    drows = "\n".join(
        "<tr><td>≥%d%%</td><td>%d</td><td>%.1f%%</td><td style='color:%s'>%+.2f%%</td></tr>" %
        (x["th"], x["n"], x["win"], "#ff4757" if x["t5"] > 0 else "#00d4aa", x["t5"])
        for x in dyn_sens)

    html = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>异动信号有效性回测 · 2026-12-04</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>
<style>
*{box-sizing:border-box}body{margin:0;background:#0f0f23;color:#e2e8f0;
font-family:"Microsoft YaHei","PingFang SC",sans-serif;line-height:1.6}
.wrap{max-width:1100px;margin:auto;padding:28px 20px 60px}
h1{font-size:26px;margin:0 0 6px;background:linear-gradient(90deg,#667eea,#764ba2);
-webkit-background-clip:text;color:transparent}
.sub{color:#94a3b8;font-size:13px;margin-bottom:24px}
.card{background:#1a1a2e;border:1px solid #2d2d44;border-radius:14px;padding:20px 22px;margin-bottom:18px}
h2{font-size:17px;margin:0 0 14px;color:#cbd5e1;border-left:3px solid #667eea;padding-left:10px}
table{width:100%%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 10px;text-align:left;border-bottom:1px solid #2d2d44}
th{color:#94a3b8;font-weight:500}
.big{font-size:30px;font-weight:700;color:#00d4aa}
.kpi{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:14px 0}
.kpi div{background:#141428;border-radius:10px;padding:14px;text-align:center}
.kpi span{display:block;font-size:12px;color:#94a3b8}
.kpi b{font-size:20px}
.warn{background:#2a1620;border-left:3px solid #ff4757;padding:12px 16px;border-radius:8px;margin:12px 0}
.ok{background:#122922;border-left:3px solid #00d4aa;padding:12px 16px;border-radius:8px;margin:12px 0}
.note{color:#94a3b8;font-size:12px}
#chart{height:300px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:800px){.two,.kpi{grid-template-columns:1fr}}
</style></head><body><div class="wrap">
<h1>异动信号有效性回测 · 决策仪表盘</h1>
<div class="sub">规则回放法 · 回测日 2026-12-04 · 样本 %(codes)d 只 / 触发点 %(sigs)d 个 · 红=正收益 绿=负收益（A股习惯）</div>

<div class="card"><h2>核心结论</h2>
<div class="kpi"><div><span>回测规则数</span><b>%(nrules)d</b></div>
<div><span>触发点总数</span><b>%(sigs)d</b></div>
<div><span>最差信号</span><b style="color:#00d4aa">%(worst)s</b></div>
<div><span>最差T+5</span><b class="big">%(worstt5)+.2f%%</b></div></div>
<div class="warn"><b>资金榜异动 flow-dyn 是唯一 T+5 稳定负收益的信号</b>：原始规则（净占比≥15%%）T+5 平均 %(ft5)+.2f%%、超额 -2.19%%。
把门槛提到 <b>≥25%%</b> 后，T+1 胜率从 %(fw).1f%% 升至 %(fw25).1f%%、T+5 改善到 %(ft25)+.2f%% —— 但仍为负。
结论：它是<b>短线情绪信号</b>，只适合当日/次日兑现，拿 5 天必亏；15~25%% 那批是"报了不涨"的元凶。</div>
<div class="ok"><b>已落地改进</b>：本机投递层 push.py 加质量阈值（flow-dyn 净占比≥25%%）+ 腾讯行情名字兜底，
不动远端生产脚本与指纹。<b>dyn_pct 涨幅阈值按用户 12-04 决定维持原始 5%%，不因回测负收益而过滤</b>——回测为收盘价理想化口径、
未计涨停买不到的滑点，用户选择保留全部动态池异动信号由自己判断。被过滤信号不写去重状态，后续若涨幅确认仍可正常推送。</div>
<div class="warn"><b>分档真相（供参考，未据此过滤 dyn_pct）</b>：涨幅 5~7%% 共 394 次，T+1 胜率仅 37.1%%、T+5 均 -1.31%%；
7~8%% 共 112 次，T+1 胜率 38.4%%、T+5 均 -2.71%%；<b>≥8%% 的 388 次才是正收益</b>（T+1 胜率 55.4%%、T+5 均 +2.52%%）。
即 5%%→7%% 胜率上升只是因为剔除了 5~7%% 那批亏钱样本；这几档虽负收益，按用户意愿仍完整推送。</div>
</div>

<div class="card"><h2>一、各信号 T+5 表现排行</h2><div id="chart"></div>
<table><tr><th>规则</th><th>触发次数</th><th>T+1胜率</th><th>T+1均</th><th>T+3均</th><th>T+5均</th><th>T+5超额</th></tr>
%(rows)s</table>
<p class="note">volup_like / ma20_up / macd_gold 为日线近似回放（真实 volup 用 5 分钟 K、MACD 有时点闸门），结论仅作相对参考。</p>
</div>

<div class="two">
<div class="card"><h2>二、资金榜净占比阈值</h2>
<table><tr><th>门槛</th><th>次数</th><th>T+1胜率</th><th>T+5均</th></tr>%(frows)s</table>
<p class="note">净占比 15~25%% 区间是负收益来源，≥25%% 后胜率与收益同步改善。</p></div>
<div class="card"><h2>三、动态池涨幅阈值</h2>
<table><tr><th>门槛</th><th>次数</th><th>T+1胜率</th><th>T+5均</th></tr>%(drows)s</table>
<p class="note">数据上 7~8%% 档 T+5 均 -2.71%%、≥8%% 才转正；但当前配置维持 5%% 全量推送（用户决定），此表仅供自行判断参考。</p></div>
</div>

<div class="card"><h2>四、方法与局限（诚实边界）</h2>
<p class="note">1. 本地 push_state.json 每日重置、alert.log 只记"成功/跳过"不记推送正文；PushPlus 历史接口需独立 access-key（发送 token 无权调用）。
因此<b>无法直接回测真实推送明细</b>，改用「规则回放」：用历史日K + 东财历史资金流重建各规则触发点。</p>
<p class="note">2. 样本为 watchlist 全部候选池 324 只（含今日推过的股票），回放 4177 个触发点；跨规则对比在同一批股票、同一时间窗内进行，公平可比。
绝对收益受 2026 年 9~12 月市场环境影响，不宜外推到别的行情阶段。</p>
<p class="note">3. 腾讯日K在连续批量拉取时触发 501 限流，已用新浪源回落；部分 ETF/指数/港股无有效K线，未纳入。</p>
<p class="note">4. T+1/T+3/T+5 按收盘价计算，未扣除交易成本与涨停无法买入的滑点；不构成投资建议。</p>
</div>

<div class="card"><h2>五、下一步可选</h2>
<p class="note">• dyn_pct 门槛经 7%%→8%%→按用户决定回到 5%%（全量保留）：回测显示 ≥8%% 档 T+1 胜率 %(d8).1f%%，但理想化口径未计滑点，用户选择不据此过滤。</p>
<p class="note">• 若想永久留痕：从今天起把每次推送正文落 data/push_history.jsonl，几周后即可用真实推送明细回测，替换规则回放。</p>
<p class="note">• macd_gold 在回放中表现偏弱，但实盘仅 focus 组、每半小时判定，实际推送量很小，暂不调整。</p>
</div>

<div class="sub" style="margin-top:24px">生成时间：2026-12-04 · 数据源：腾讯/新浪日K、东财历史资金流 ·
<b>本分析仅供学习和研究参考，不构成任何投资建议。股市有风险，投资需谨慎。</b></div>
</div>
<script>
var c=echarts.init(document.getElementById('chart'));
c.setOption({backgroundColor:'transparent',
tooltip:{trigger:'axis',axisPointer:{type:'shadow'}},
grid:{left:90,right:40,top:20,bottom:30},
xAxis:{type:'value',axisLabel:{color:'#94a3b8',formatter:'{value}%%'},splitLine:{lineStyle:{color:'#2d2d44'}}},
yAxis:{type:'category',data:%(names)s,axisLabel:{color:'#cbd5e1'}},
series:[{type:'bar',data:%(bars)s,itemStyle:{color:function(p){return p.value<0?'#00d4aa':'#ff4757'}},
label:{show:true,position:'right',color:'#e2e8f0',formatter:'{c}%%'}}]});
window.addEventListener('resize',function(){c.resize()});
</script></body></html>""" % {
        "codes": meta.get("codes", 0), "sigs": meta.get("signals", 0),
        "nrules": len(rules), "worst": rules[0]["rule"], "worstt5": rules[0]["t5"],
        "fw": next((x["win"] for x in flow_sens if x["th"] == 15), 0),
        "ft5": next((x["t5"] for x in flow_sens if x["th"] == 15), 0),
        "fw25": next((x["win"] for x in flow_sens if x["th"] == 25), 0),
        "ft25": next((x["t5"] for x in flow_sens if x["th"] == 25), 0),
        "d8": next((x["win"] for x in dyn_sens if x["th"] == 8), 0),
        "rows": rows, "frows": frows, "drows": drows,
        "names": json.dumps(names, ensure_ascii=False),
        "bars": json.dumps([round(x, 2) for x in t5s]),
    }

    open(OUT, "w", encoding="utf-8").write(html)
    print("报告已生成:", OUT, len(html), "bytes")


if __name__ == "__main__":
    main()
