# aistocks 协作台账

> **2026-12-12 迁移说明**：Gitee 账号 `neko9e` 与 `neko-quant` 先后被平台封禁
> （raw 与 API 同时 403，仓库不可访问）。仓库整体迁移至 GitCode
> `https://gitcode.com/neko-quant/aistocks`，API 为 Gitee v5 同构。
> 原 Gitee 上的历史台账随账号封禁丢失，此文件从迁移当日起重建；
> 关键结论已在 `MEMORY.md` 里留有完整记录，不依赖本文件回溯。

## 发布前必读（每个站、每个账号都照做）

1. 先自检：`python dashboards/check_station.py <站目录>`（或 `--all` 看六个站）。
   - `FRESH` = 代码已是当前基线，可以直接发；
   - `STALE` = 这站在跑旧代码，先 `cd dashboards && python build.py && python push_dashboard_data.py`；
   - `UNKNOWN` = 读不到 `dashboards/VERSION.json`，先查网络，别硬发。
2. 判据是 `index.html` 里的 `<meta name="feature-ver">` 对比 `dashboards/VERSION.json` 的 `feature_ver`，
   **与数据日期无关**：数据是页面运行时拉的，三站天然同步；会落后的只有功能代码。
3. 发布只覆盖已有 App（按目录认 App），不新建；A/B 站属另外的账号，当前账号发会 `SITES_ACCOUNT_MISMATCH`。
4. 完整规则：仓库根 `AGENTS.md`。

## 变更记录

- 2026-12-18 17:34 [local] 17:32 龙虎榜：上榜72只，净买入康强电子2.58亿居首(机构2家0.53亿+北向1家1.05亿+游资2家)；涨停28只中首板5只(梅雁吉祥/中创环保/新迅达/思创智联/国光连锁,中创环保机构3家0.48亿)、二波22只、新股1只；海能达/西安饮食/诚邦股份纯游资情绪接力。脚本指纹通过，watchlist本地权威版已恢复(远端少东方海洋)。看板已补当日榜单(lhb_history补12-18共72只、build lhb=15)并发布review目录成功，sharecode=3OTNE5OH66。
- 2026-12-18 16:05 [local] 15:30 收评+看板：指数分化权重护盘个股普跌（涨停50/炸板25.4%/广度31.7%）；板块源 synth 157板块5预判；ETF份额法 dataDate=2026-12-17（当日未发，预期回退）；镜像4行 meta:kept；review A 站发布成功并线上自检通过
- 2026-12-18 15:50 [local] 2026-12-18 东财探测：push2=FAIL push2his=FAIL verdict=fail 连续全通 0 天；全周窗口 12-14~12-20 已通 0/7（失败4 缺测1 未到2），全周稳定=否，切换最早 2026-12-21
- 2026-12-18 15:19 [local] 15:15 收评：上证+0.10%靠尾盘拉红、创业板-1.19%，中位-0.66%、涨1631跌3725，成交13560亿；涨停50炸板17(25.4%)跌停30，最高3板，严格首板17/二波23/新股0；轮动未达标；focus4只今日全跌；tech为12-17日K口径（159/320只破MA888）
- 2026-12-18 14:20 [local] 14:10 盘中简报：主要指数高开走低、个股普跌（涨1665/跌3688），科创50逆势微红，上海贝岭出现量价双共振，宽基ETF无较强协同放量窗口
- 2026-12-18 10:23 [local] 10:22 盘中简报：指数高开收窄、个股普涨（涨3527/跌1751，中位+0.33%），成交5903亿；酒店旅游/石油/玻璃领涨，涨停33家无集中主线；4只单边信号（九阳/常山/九安momentum、统一股份vwap_hold）无双共振；自选双成药业、峨眉山A触板；宽基ETF 183.72亿、净买入估算-1.23亿、无较强异常窗口。
- 2026-12-17 17:54 [local] 雪球KOL系统改造收尾(12-17)：①kol_fetch.js/kol_login.js 按平台分 profile（微博=.kol-profile，雪球=C:/Users/Atlas/.workbuddy/playwright-profile），修 checkLogin（雪球 /v4/user/info.json 已404→改判 title=='我的首页'）；kol.json 加3位雪球KOL(价投三天1437257875/一路向北1192466154/花匠秀4005948746)，perKolMax 6→4；实测抓到20条。②data/slang.json 36条黑话→标的（电科002268/263=002467/肉夹馍000721/猴山601579/彩田=华泰深圳彩田路），kol.py hit_pool 并入黑话命中+推送附 slang 解码注记。③stock_struct.py→data/stock_struct.json：从 mood.json 涨停池派生封单额/连板高度/反包标记（宽口径=昨未封今涨停，strict=昨在炸板池），接入 kol 推送 struct 字段；今日48涨停/最高4板/电科网安封单2.20亿。④regime.py→data/regime.json：量能四档（一路向北口径1.3/1.5/1.8-2/2万亿），今日13604亿=1.3-1.5万亿档；focus 10交易日复核清单只读不改watchlist（铁律保留）。⑤历史回溯：价投三天199条(8月~)情绪44次/反包每月都有；一路向北277条(11月爆发162条)题材193次/万亿月度12→28；花匠秀98条(3月39条→停更7月→12月56条，同一人靠#学而不思则套#标签确认)，3月已成型情绪周期框架。报告：雪球大V历史回溯_方法论稳定性_20261217.html。注意：theme_pool.py 首版曾把 focus 4只覆盖成3只，已用远端恢复并加写盘前重读+focus校验。所有模块语法校验通过。
- 2026-12-17 17:36 [local] 17:32 龙虎榜：上榜60只，广和通净买入3.97亿居首(机构2家合计1.58亿+游资3家)；首板7只、二波15只、新股1只；襄阳轴承3.09亿(北向1家+游资4)、鸣志电器2.16亿(北向1家+游资4)，国光电器/电科芯片/大连热电纯游资情绪接力。报告 lhb_review_2026-12-17.html。当日榜单已补进lhb_history(12-17榜单60只,26个交易日)并重建看板(lhb=15)，已发布上线 https://signal-review-dashboard.app.workbuddy.host/?sharecode=3OTNE5OH66
- 2026-12-17 16:57 [local] 雪球大V分析(12-17)：登录账号=神里Ayaka(uid 1869188848,浙江)，登录态在 C:\Users\Atlas\.workbuddy\playwright-profile，**不在** .kol-profile → kol_fetch.js/kol_login.js 的 PROFILE 指向错误导致雪球通道实际未登录(12-11'限流8条'结论实为profile用错)。三人=价投三天(1437257875,筹码结构派,三选一忌不强不弱,看封单排名/席位)、一路向北upupup(1192466154,量化因子派,反逻辑,量能分档1.3/1.5/1.8-2/2万亿)、花匠秀(4005948746,题材主线派,三层验证科技圈/资本圈/股票层,龙头是否反包=整个板块仓位开关)。黑话已用腾讯行情逐只验证30+条(电科=002268/263=002467/肉夹馍=000721/彩田=华泰深圳彩田路→红岭路)。**核心缺口：行情侧已看见主线但决策侧没接**——sector.json 信息安全今日+4.08%排名第1(top3绿盟+12.04/电科网安+10.02/任子行+4.56)，theme_state 通信安全1/AI安全2/网络安全3/量子科技信息12(从12-10第18名爬升)，但 watchlist 328只里这15只主线票零覆盖、focus仅4只(会稽山/古越龙山/海天瑞声/东方海洋)与主线零交集；40只提及票中30只(75%)不在池。根因：focus是手工存量叙事非行情驱动、板块排名→top3成分股无回灌通道、情绪只有全市场聚合温度无个股级结构。改进P0：candidate.py 把板块rank_delta>=10或rank<=5的top3与watchlist求差集出 candidates.json；修kol雪球profile+加3位KOL(接口/v4/statuses/user_timeline.json实测可用)；/v4/user/info.json 已404导致 checkLogin 永远判未登录，改用 title=='我的首页'或cookie xq_is_login。P1：data/slang.json 黑话映射+联动seat_alias(缺'国新北京分')；补个股级结构 limit_up_amount封单额/board_height连板高度/rebound_flag反包。P2：量能档位标签(force.actual_yi已有)、focus 10交易日到期复核。
- 2026-12-17 15:40 [local] 15:30 收评+看板：指数分化、涨停48家炸板率36%、电子信息整体红其余板块龙头拉指数个股分化；板块源synth 157无降级；份额法dataDate=2026-12-16净申购116.41亿；镜像四目录meta:kept；review目录MISMATCH改发review_b成功 https://signal-review-dashboard-b.app.workbuddy.host/?sharecode=OGGBFXW7YR；降级两处：market_mood量能腾讯日K失败退同花顺兜底13604亿、lhb_history交易日历接口失败未补历史(仍24日/至12-15)
- 2026-12-17 15:17 [local] 15:15 收评：高开低走、指数微幅分化，上证-0.17%/深成+0.07%/创业板+0.31%/科创50-0.27%，中位0.00%，成交1.36万亿(13598亿)；涨停48/炸板27(36.0%)，最高4板首开股份、3板电科芯片；首板22(电网设备/通信设备各3)、二波18(IT服务+计算机设5、前波4板以上8家)、新股0；电子信息100只全红整体红，摩托车/医疗器械龙头拉指数分化；rotation 10:00-10:30 发生。自选4只：古越龙山跌破MA888(-4.47%)，东方海洋MACD柱唯一放大。
- 2026-12-17 15:08 [local] 尾盘战法回测(新增 tail_strategy_backtest.py)：涨停次日尾盘买入(收盘涨幅<=5%)、次日开盘5/10分钟卖出。样本717条/12个涨停日(11-27~12-14)。结论负期望：10分钟口径胜率49.1%均值-0.36%盈亏比0.79，5分钟口径胜率46.6%均值-0.66%。剔除极端普涨日11-30后 n=536胜率35.6%均值-1.24%。分组看买入日大涨2~5%最差(-0.51%)、小涨0~2%最好(+0.16%)但不足覆盖成本；按日均值跨度+2.23%~-5.35%说明盈亏由情绪周期决定而非选股能力。数据源：东财涨停池+腾讯/新浪日K+新浪5分钟线(上限1023条≈22交易日)；腾讯日K拉几百次后被WAF拦，已加新浪备用源。报告 尾盘战法回测_20261217.html
- 2026-12-17 14:21 [local] 14:10 盘中简报：三大指数高开回落，上证-0.15%翻绿、创业板+0.43%，个股普涨3364涨/1954跌、中位+0.37%，两市1.16万亿；涨停45家集中通信设备/消费电子/汽车零部；青山纸业量价双共振已推微信，其余12只均为均价线上方站稳单信号；宽基ETF净买入估算+12.27亿、无明显协同放量。
- 2026-12-17 10:26 [local] 10:10 盘中简报：三大指数高开翻红、创业板领涨1.66%，个股普涨（涨3544跌1716、中位数+0.39%），权重滞涨；两市6186亿；信号23条全单信号无双共振，未推微信；ETF n_strong=0暂无明显协同放量
- 2026-12-16 21:35 [local] 海外异动阈值调整：overseas_watch.py 纽约原油CL触发阈值1.0%→1.5%，分档[1,1.5,2,3,5]→[1.5,2,3,5]（decide实际以tiers[0]为首触阈值，仅改threshold无效）；顺带修threshold解包后未使用的缺陷使其显式生效，对其余标的无影响；文档头/推送文案同步。边界实测CL1.4%skip/1.6%首触1.5档，GC1.2%仍1.0档，BTC2.9%skip；status实测CL+2.35%档2.0兼容无需reset
- 2026-12-16 19:54 [local] 19:56 热门异动扩容：hot_monitor.py 新增全市场成交额前100（新浪 Market_Center sort=amount）候选，叠加保留门槛「10日涨幅≥30% 或 10日区间最大涨幅≥30%（收盘价口径）」→新档位『热榜活跃』，行内新增 runup10/amt_rank/amt_yi/in_mkt_hot；自选+涨停 360 只 + 热榜新增 6 只，共展示 9 只（关注3+热榜活跃6）。build.py 透传 universe、FEATURE_VER 2026-12-16.2，模板加『10日最大/成交额』两列与口径注；重建 hot=9 并发布 review_b(OGGBFXW7YR)+mark_publish+push_dashboard_data 三文件校验OK，线上 feature-ver 已核 2026-12-16.2。
- 2026-12-16 19:19 [local] 19:20 量能兜底改造（用户约定：腾讯指数日K不可用时量能改用财经媒体口径）：market_mood.py 新增 fetch_turnover_media()（东财快讯/同花顺/华尔街见闻+news.json 缓存，优先「沪深两市成交额」，排除ETF口径，记 vol_amt_yi/vol_amt_source/vol_amt_quote/vol_amt_chg_yi/vol_amt_ratio，仅写最新日、不动 vol_yi 亿股）；19:15 实测腾讯恢复，--volume 补齐 12-15(947.4亿股 -13.7%)、12-16(903.0亿股 -15.8% 明显缩量)，媒体兜底实测可解析出 14017.40 亿元（华尔街见闻 15:05 收评）。build.py 系列字段透传 + 模板量能区支持媒体口径分支渲染；FEATURE_VER 2026-12-16.1。重建 generated=19:18 并重发 review_b（OGGBFXW7YR）+ mark_publish + push_dashboard_data 三文件 OK，线上 feature-ver=2026-12-16.1、generated 19:18。量能已上页面：两市成交 903 亿股、前10日均量 1072.6 亿股、-15.8%。
- 2026-12-16 19:13 [local] 19:12 手工调整focus：东方海洋(002086)/海天瑞声(688787)加入，中国长城(000066)降为watch(保留自选池)。本地权威已改，focus现为会稽山/古越龙山/海天瑞声/东方海洋。
- 2026-12-16 17:33 [local] 17:32 龙虎榜：上榜60只，净买第一兆威机电+2.69亿(机构4家净买2.43亿主导)；首板4只(千里科技/永杉锂业/思特奇/*ST动力)，二波14、新股2；review_b看板lhb=15已发布并推送数据，verify OK
- 2026-12-16 15:50 [local] 2026-12-16 东财探测：push2=FAIL push2his=OK verdict=partial 连续全通 0 天（现行口径：12-14~12-20 全周 7 天全通且不早于 12-21，窗口已通 0/7、失败 3 未到 4，ready=false）
- 2026-12-16 15:48 [local] 15:40 看板刷新(12-16)：交易日，七段采集均产出数据；build generated=15:46 mood=20 sector=157 pred=5 hot=2。板块 source=synth 157/日历10日/pred5。份额法 dataDate=2026-12-15 总净申赎+63.06亿(净申购) 有效11/16(深市0/5仅快照,预期)。T=19.3 R=-7.5，涨停32 炸板率39.6% 最高3板。发布：dashboards/review 仍 SITES_ACCOUNT_MISMATCH → 按约定改发 review_b 成功(sharecode OGGBFXW7YR)，mark_publish review B + push_dashboard_data 三文件校验OK。降级：market_mood 东财涨跌家数 empty body(rc=56)6次重试失败→新浪兜底；量能序列拉取失败跳过(不动已有)；hot_monitor 腾讯日K连续失败→新浪不复权；lhb_history 失败(东财交易日历JSON解析失败)，文件仍是今日15:30版(24天)未被破坏。线上自检通过。
- 2026-12-16 15:38 [local] 15:30 收评+看板：创业板+1.29%领涨但中位-0.84%，指数与宽度背离；板块源synth 157无降级；份额法dataDate=2026-12-15净申购63.06亿；market_mood东财涨跌家数失败退新浪兜底(5222只)、量能序列跳过；镜像四目录meta:kept；review目录MISMATCH按约定发review_b成功并mark_publish登记
- 2026-12-16 15:17 [local] 15:15 收评：指数分化（上证-0.15%/深成+0.32%/创业板+1.29%/科创50持平），个股普跌（涨跌1513/3943、中位-0.84%）背离；成交1.41万亿；涨停32、炸板21(39.6%)，最高3板首开股份，首板11分散/二波16老热点反抽/新股0；rotation空未达轮动标准。
- 2026-12-16 14:20 [local] 14:10 盘中简报：低开回升，创业板涨1.37%但个股普跌，涨停28家；8条均价线支撑信号均非双共振，未推微信；宽基ETF偏买超额占优。
- 2026-12-16 10:12 [local] 10:10 盘中简报：三大指数低开走弱、个股普跌（730涨/4777跌，中位数-1.29%），权重相对抗跌；两市成交4829亿；涨停17家集中地产/环境治理/软件；信号22个，浙大网新唯一双共振已推微信；ETF无较强协同放量（偏买占优）
- 2026-12-15 17:34 [local] 17:32 龙虎榜：上榜78只，华胜天成+6.07亿居首（跌6.3%跌幅偏离上榜，北向+游资）；首板5只（巨轮智能/华昌达/尚水智能/汉马科技/德昌股份），巨轮智能首板纯游资接力；猎奇智能4机构席位、领先股份3机构席位最集中；review_b看板已重建发布并推数据，lhb=15。
- 2026-12-15 15:50 [local] 2026-12-15 东财探测：push2=FAIL push2his=OK verdict=partial 连续全通 0 天（新口径：本周 12-14~12-20 需全周 7/7 稳定，最早 12-21 切换）
- 2026-12-15 15:48 [local] 15:40 看板刷新（2026-12-15 交易日）：涨停40/炸板28(41.2%)/最高3板，赚钱广度40.2%，情绪温度 T=17.2 修复指数 R=-58.7；板块 source=synth count=157 日历10日 预判主线5条（白酒概念/电子支付/水域改革/水产品/高压快充）；份额法净申赎 dataDate=2026-12-14 总净申赎 +34.27 亿(净申购) 有效 11/16，深市快照归属不明跳过（预期）；build generated=2026-12-15 15:45 mood=19 sector=157 pred=5 hot=1；发布 dashboards/review 报 SITES_ACCOUNT_MISMATCH（App 属 A 账号），按 12-14 约定改发 review_b 成功 https://signal-review-dashboard-b.app.workbuddy.host/?sharecode=OGGBFXW7YR ，已 mark_publish review B + push_dashboard_data 三文件校验 OK；线上自检通过（tab 顺序、份额法卡片、5 主线卡、20×10 日历、龙虎榜徽标）。降级/失败：①market_mood 东财涨跌家数 empty body(rc=56) 6 次重试失败→新浪兜底；②量能序列 sh000001/sz399106 拉取失败，跳过不动已有数据；③hot_monitor 腾讯日K连续失败→全局改新浪不复权；④lhb_history --days 20 失败（东财日历 JSON 解析失败），lhb_history.json 仍为 12-14 版（23 天），待 17:32 任务补；⑤hub 重发 SITES_ACCOUNT_MISMATCH 未发，线上入口仍指向旧状态。
- 2026-12-15 15:37 [local] 15:30 收评+看板：指数分化个股普跌（沪-0.14%/深+0.21%/创+0.28%/科创50+0.80%），成交1.36万亿，涨停40炸板率41.2%，首板15少于二波19，T=17.2冰点区R=-58.7；板块 source=synth count=157 日历10日 pred=5 无降级；mood 东财涨跌家数6次重试全败(rc=56)退新浪兜底=降级；etf_flow 份额法 dataDate=2026-12-14 净申购34.27亿 有效11/16 深市跳过；lhb 补至23交易日680只(当日榜待17:32)；build generated=15:33 mood=19 sector=157 pred=5 hot=1；sync_mirrors 四目录 meta:kept；push_dashboard_data 三文件 verify OK；review 目录 SITES_ACCOUNT_MISMATCH 改发本账号 review_b 成功 https://signal-review-dashboard-b.app.workbuddy.host/?sharecode=OGGBFXW7YR，mark_publish B 登记+SNAPSHOT 更新；线上自检通过
- 2026-12-15 15:18 [local] 15:15 收评：指数翻红个股绿、背离明显，成交1.36万亿，涨停41炸板率39.7%，二波19多于首板15，梯队断层
- 2026-12-15 14:21 [local] 14:10 盘中简报：三大指数低开回升翻红（沪-0.01%/深+0.24%/创+0.17%），个股普跌2201涨/3211跌、中位-0.32%，成交1.165万亿；信号15条全单信号、无双共振未推微信；宽基ETF协同放量偏买占优、净买入估算36.61亿（2个较强窗口10:55/14:00）
- 2026-12-15 10:13 [local] 10:10 盘中简报：三大指数低开走弱、个股普跌（涨1171跌4284，中位数-1.12%），两市成交5195亿，涨停25家集中电力/半导体/电池/燃气；突破信号9个均为单信号、无双共振未推微信；ETF偏买占优无较强协同放量。
- 2026-12-14 17:36 [local] 12-14 17:36 补发（B账号）：17:32 lhb_history 补当日 62 只→23 交易日/680 只；17:33 q.json 刷新后 build 17:34（lhb_day=2026-12-14，lhb 15 条，lhb_hist 680/23）；发布 review_b 成功（B 账号，https://signal-review-dashboard-b.app.workbuddy.host/?sharecode=OGGBFXW7YR），mark_publish B 登记(17:34)+push_dashboard_data 三文件 verify OK；线上自检通过（标题/5 tab/6 KPI/T46.2 R12.6/神秘力量单口径/份额法 +124.09 亿 12-11 比 12-10/主线 5 卡/20×10 日历/最近龙虎榜 2026-12-14 15 条/连板梯队龙虎榜徽标）；约定：以后 15:40 遇 SITES_ACCOUNT_MISMATCH 改发当前账号对应目录（本号=B→review_b）并 mark_publish 登记。
- 2026-12-14 17:33 [local] 17:32 龙虎榜：上榜62只；净买前三 神州信息+2.99亿/九安医疗+2.08亿/精锻科技+1.73亿；首板5(精锻科技/新特电气/深圳瑞捷/首开股份/华电能源)、二波17、新股1(益坤电气920222)；机构席位买入以东方海洋(2家+1.88亿)/闽东电力(3家+0.35亿)/精锻科技(1家+0.43亿)为主，神州信息/九安医疗/云鼎科技为纯游资接力。
- 2026-12-14 16:13 [local] 12-14 15:40 看板刷新（续）：review 与 review_c 两个目录均 SITES_ACCOUNT_MISMATCH（App wbapp_pjLZSkeNyY06JLaKL5BSqw / wbapp_UEZblJ20dZ7SQaCtMQj4u0 均属另一账号），当前登录账号与 15:30 那轮成功发布的账号不同；按工具指引停止重试、不改发其他目录，线上两个链接均保持旧数据未更新，需用户切回原发布账号。
- 2026-12-14 16:13 [local] 12-14 15:40 看板刷新：七段采集完成（涨停50/炸板42/炸板率45.7%/T=46.2/R=12.6），build 正常（mood=18 sector=157 pred=5 hot=6），但发布失败 SITES_ACCOUNT_MISMATCH（review 目录的 App wbapp_pjLZSkeNyY06JLaKL5BSqw 属另一账号，accounts.json 当前绑定为 C）；线上仍为旧数据。降级三处：market_mood 涨跌家数东财失败退新浪兜底(涨3450/跌1613)、量能序列空跳过、hot_monitor 腾讯日K连续失败改新浪不复权。板块 source=synth count=157 cal=10日 pred=5 正常。lhb_history 三次失败(东财交易日历请求失败)但 data/lhb_history.json 为今日15:31已刷新版本(22天/659条)。etf_flow 份额法 dataDate=2026-12-11 总净申赎+124.09亿(净申购) 有效11/16，深市快照归属不明跳过。
- 2026-12-14 16:07 [local] 12-14 东财切换判定：12-10 fail(rc56) / 12-11 缺测 / 12-12 fail(rc56) / 12-13 ok(both OK) / 12-14 partial(push2 rc56×3复核, push2his OK) → 保持合成 synth。周窗口 12-14~12-20 首日即坏，全周稳定已不可能，ready=False，最早可切 12-21
- 2026-12-14 15:54 [local] 15:50 上午推送票10:30后表现复盘：74条去重信号推送价→收盘均值-1.53%/胜率22%，10:30前批次10:30→收盘胜率仅11%；早盘追高pct(09:40-50涨超5%)n19均值-3.07%胜率5%是最大噪音源；跌超5%反而+3.32%胜率80%；10:30跌破VWAP后续-2.74%。建议：追高类加VWAP站稳过滤+涨幅>7%不追+早盘窗口收紧
- 2026-12-14 15:50 [local] 2026-12-14 东财探测：push2=FAIL(112ms,空响应) push2his=OK(102ms,n=3) verdict=partial 连续全通 0 天；下周窗口 2026-12-14~2026-12-20 已通 0/7（失败 1 缺测 0 未到 6）→ 全周稳定=否，切换最早 2026-12-21（12-09 起本机 IP 被掐断，今日板块列表仍不通，继续用成分股合成）
- 2026-12-14 15:47 [local] 15:40 看板刷新（2026-12-14 交易日）：采集七段中三段降级——①market_mood 东财涨跌家数 6 次重试全败(rc=56)退新浪兜底(涨3450/跌1613/平159 广度68.1%)，量能序列为空跳过未覆盖旧数据；②hot_monitor 腾讯日K连续失败改用新浪不复权；③lhb_history 补齐失败x3，根因 web.ifzq.gtimg.cn 被 waf.tencent.com/501 拦截(交易日历取不到)，data/lhb_history.json 保留 15:31 版(schema2/22日/659条)未损坏，17:32 任务可再试。sector --source synth 正常(source=synth count=157 degraded=false 日历10日 pred=5)；news 120条/题材15；etf_flow 份额法回退至 2026-12-11(上交所当日份额未发布，预期行为) 总净申赎 124.09亿净申购 有效11/16 深市跳过；sentiment T=46.2 R=12.6。build OK：REVIEW generated=2026-12-14 15:46 mood=18 sector=157 pred=5 hot=6 lhb=15 theme=12，feature-ver 2026-12-12.2。发布失败：workbuddy_sites_deploy 返回 SITES_ACCOUNT_MISMATCH(appId wbapp_pjLZSkeNyY06JLaKL5BSqw 属另一账号)，按纪律未重试未改投其他目录，线上 review 链接仍是旧版；需切回原发布账号后再发。
- 2026-12-14 15:36 [local] 15:30 收评+看板：2026-12-14 七段采集全通（sector source=synth count=157 pred=5 无降级；hot 371只关注6；news 119条题材15；etf_flow 份额法 dataDate=2026-12-11 净申购124.09亿；sentiment T=46.2 R=12.6；lhb 补至22交易日659只，当日榜待17:32）；market_mood 东财涨跌家数6次重试全失败(empty body rc=56)已新浪兜底=降级；review.py 指纹6efd3aab校验通过；build REVIEW generated=15:34 mood=18 sector=157 pred=5 hot=6；sync_mirrors 四目录 meta:kept；push_dashboard_data 三文件校验OK；review 目录 SITES_ACCOUNT_MISMATCH 改发 review_c 成功 https://signal-review-dashboard-c3.app.workbuddy.host/?sharecode=ABWJEYKUFO；线上自检全通过
- 2026-12-14 15:20 [local] 15:15 收评：指数微红个股偏强、科创50独跌，电力领涨且为新首板方向，权重拖累指数
- 2026-12-14 14:13 [local] 14:10 盘中简报：小盘普涨(涨3340/中位数+0.41%)、科创50领跌1.92%，涨停43家集中电力，双成药业唯一双信号共振，ETF 13:55一个较强放量窗
- 2026-12-14 10:14 [local] 10:13 盘中简报：小盘普涨、权重与科创走弱，涨停34家集中电力，6只突破信号无强共振
- 2026-12-14 09:12 [local] 12-14 东财切换判定：12-10 fail / 12-11 缺测 / 12-12 fail / 12-13 ok / 12-14 ok（今日 push2 192ms、push2his 111ms 全通）→ 暂不切换，保持 synth。口径为 12-14~12-20 全周稳定且不早于 12-21 才切，当前窗口已通 1/7、未到 6、ready=False，最早 12-21 复判。sector.json 维持 source=synth/degraded=false/157 只。
- 2026-12-13 22:06 [local] 雪球简报 12-13（周日休市）：focus 三只（601579/600059/000066）；Gitee raw 仍 403 blocked，改走 GitCode/GitHub 备份源（与本机副本 MD5 一致）；行情取 12-11 收盘；样本 63 条（会稽山34/古越龙山13/长城16），窗口 12-11 15:00→12-13 22:00
- 2026-12-13 15:54 [local] 2026-12-13 切换口径改为：下周（12-14~12-20）全周稳定可通 → 12-21 起才切回东财板块日K（原「连续3天→12-14切」作废）。em_probe.py 已同步：NEED_DAYS 3→7，新增 week 窗口判定 + switch_not_before=2026-12-21，边界自测通过
- 2026-12-13 15:50 [local] 2026-12-13 东财探测：push2=OK push2his=OK verdict=ok 连续全通 1 天（阈值 3）
- 2026-12-12 17:16 [local] A账号(uid be827290)用通用提示词完成同步：自检仅A两站STALE(线上无版本戳)，B/C四站FRESH；本地六目录已2026-12-12.2不build不push；review/watch(A)发布成功shareLink不变，mark_publish登记A两站17:15，pub-state推GitCode verify OK；线上复核六站全部feature_ver=2026-12-12.2，三站同步达成。hub线上SNAPSHOT仍C(C账号发布、A无权重发，运行时按published_at已跳A17:15)
- 2026-12-12 17:08 [local] B账号用通用提示词(PROMPT-SYNC.md)完成同步：自检六站，本地已2026-12-12.2不build不push；review_b/watch_b发布成功(shareLink不变)，review/watch(A站)SITES_ACCOUNT_MISMATCH跳过；mark_publish登记B两站17:07，pub-state推GitCode verify OK；线上复核B/C四站feature_ver=2026-12-12.2，A两站仍无版本戳待原账号；hub线上SNAPSHOT仍C需C账号重发才刷新(运行时按pub-state已跳B)
- 2026-12-12 15:55 [local] 仓库加自检入口：AGENTS.md(30秒自检) + README + 台账顶部发布前必读；build.py 注入 feature-ver 并出 VERSION.json(2026-12-12.1)，push_dashboard_data 一并推；check_station.py 同时查本地与线上站点，B 判 STALE(本地新/线上旧需重发)，C FRESH
- 2026-12-12 15:50 [local] 2026-12-12 东财探测：push2=FAIL push2his=FAIL verdict=fail 连续全通 0 天（阈值 3）
- 2026-12-12 15:47 [local] 三站同版+补跑守卫：build.py 一次写 review/review_b/review_c（仅分享域名不同，B/C 不再落后）；C 站重发成功(generated 15:46, published_at 15:47)；A 属另一账号、B 的 App(wbapp_QbxS2d7UBYY8AS4F8cx75q) 也属另一账号，均 SITES_ACCOUNT_MISMATCH 未发；run.bat 加幂等补跑守卫(generated 非今天即 build+push)，实测 STALE 补跑、FRESH 跳过；顺带修 run.bat 中文注释被 GBK 吞行导致的每分钟 python not found
- 2026-12-12 13:02 [local] 隐私分层落地：新增 privacy_guard.py 写入门禁（BLOCK 令牌/私钥/密码/身份证/银行卡 + 文件名规则，WARN 手机/邮箱/持仓字样），已接入 remote.write() 与 push_github.py，64 文件复扫 0 拦 7 提示；新建私有仓 Nekoquant/aistocks-private（private，不镜像）配 remote.write_private/read_private，实测写入+回读+公开源读不到三步通过；四个定时任务加「第零步工作区确认」，云电脑缺目录时一行 curl 拿 boot.py 自举；新增 notes/CLOUD-DEV.md 说明云端改码怎么交接。
- 2026-12-12 12:16 [local] GitHub 建为主仓（Nekoquant/aistocks，public，scope=repo，5000 次/时）：61 文件 8.11MB 经 Git Data API 单次提交 291b77ce 推完，review.py 指纹 6efd3aab 与本地逐字节一致；GitCode 补齐 13 个新增文件作镜像。云电脑冷启动实测：空目录一行 curl 拿 boot.py → 全量 61 文件 63.9s 0 失败 → build.py 产出 review 447KB / watch 57KB / review-data 319KB。修 build.py 两处：WD 优先同级 watchlist.json（原写死 D 盘）、自动建 review/watch 输出目录。
- 2026-12-12 12:15 [local] sync.py 台账读写改走 remote 多源层：GitHub 主仓 + GitCode 镜像双写，单一平台封号不再丢台账。
- 2026-12-12 11:47 [local] 全链迁 GitCode：新建 neko-quant/aistocks（public），48 个 py + watchlist/dynamic/etf_list + notes/SYNC.md + dashboards（含 433KB review-data.json）全部上传并逐字节校验；alert 自举 0.5s、台账读写、看板前端跨域取数（Origin 回显）实测通过；10:10/14:10/15:30/17:32 四个任务提示词改址并去掉 py -3。
- 2026-12-12 11:39 [local] 远端迁到 GitCode（neko-quant/aistocks，v5 同构）：alert 自举/配置读取/台账读写全部实测通过，Gitee 双号封禁后链路恢复。
<!-- AUTO:LOCAL:START -->
_更新时间：2026-12-18 15:05_

- 自选 328 只，其中 focus 4 只：601579 会稽山、600059 古越龙山、688787 海天瑞声、002086 东方海洋
- 配置指纹：watchlist.json f2e52f87a560 ／ alert.py 62edfa11ca9a ／ push.py 75566b646395
- 模块指纹：surge.py fe0ff3edb781 ／ sync.py 73b54b54d2ab ／ pool.py aff0a9f380d9
- 计划任务：AShareAlert-AM 上次=12-18 11:30 结果=0 下次=12-19 09:30 ／ AShareAlert-PM 上次=12-18 15:00 结果=0 下次=12-19 13:00 ／ AShareSync-Daily 上次=12-18 15:05 结果=267009(正在运行·快照取自本轮) 下次=12-19 15:05
- 日志累计 8817 轮，今日 241 轮，历史 WARN 889 条、ERROR 121 条
- 今日轮次 AM 0 / PM 0；缺 rc 3 轮、rc≠0 0 轮
- 半小时时点耗时（含时点后 3 分钟窗口）：10:00 4 轮 19s/19s/24s/30s ／ 14:30 4 轮 19s/21s/22s/24s
- 今日信号 52 条（去重键 代码|规则，非推送次数）；日志内推送成功 683 次、失败 1 次
- 运行环境：Windows 11，Python 3.13.14
<!-- AUTO:LOCAL:END -->
