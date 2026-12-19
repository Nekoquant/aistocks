# 看板同步 · 通用提示词（A / B / D 账号通用，整段复制即可）

你是 A、B 或 D 账号。**不要猜自己是哪个**——第 2 步会靠发布结果自动认出来。

## 目标

把**本账号名下**的看板站升到当前功能基线：`feature_ver = 2026-12-19.1`。

## 站点地图（2026-12-19 方案甲：A=新 -a 站，M=归档主站，C=旧 c3 停更）

| 目录 | 看板 | 站别 | 固定链接（必须保持不变） | 状态 |
|---|---|---|---|---|
| `dashboards\review_a` | A股短线复盘 | A | https://signal-review-dashboard-a.app.workbuddy.host/?sharecode=O237YM2WGU | 在用 |
| `dashboards\review_b` | A股短线复盘 | B | https://signal-review-dashboard-b.app.workbuddy.host/?sharecode=OGGBFXW7YR | 在用 |
| `dashboards\review_d` | A股短线复盘 | D | https://signal-review-dashboard-d.app.workbuddy.host/?sharecode=IMV47MLAXV | 在用 |
| `dashboards\watch_a` | A股盯盘 | A | https://a-share-watch-dashboard-a.app.workbuddy.host/?sharecode=TTI4IMUK42 | 在用 |
| `dashboards\watch_b` | A股盯盘 | B | https://a-share-watch-dashboard-b.app.workbuddy.host/?sharecode=UKPLEX4ATY | 在用 |
| `dashboards\watch_d` | A股盯盘 | D | https://a-share-watch-dashboard-d.app.workbuddy.host/?sharecode=KR2YZQLLTQ | 在用 |
| `dashboards\review` / `watch` | 复盘/盯盘 | M | 裸域名 `signal-review-dashboard` / `stock-live-dashboard-82459` | 归档，不要再发 |
| `dashboards\review_c` / `watch_c` | 复盘/盯盘 | C | `signal-review-dashboard-c3` / `a-share-watch-dashboard-c3` | 停更仅观察，不要发 |

> 2026-12-19 21:37 起：**C 号 = 潇潇（当前登录号，uid be827290…，原 A 号）**，名下站点是 M 行裸域名主站，应用已改名
> 「信号复盘看板C / 盯盘看板C」（sharecode 3OTNE5OH66 / 3DT5F4Q6FT，链接不变），仍归档不再发。
> A 号（九亿猫咪的梦，uid b9076b54…）名下是 -a 新站与旧 c3（停更）。旧 c3 的 C 是站点标识，不是账号 C 号。

## 步骤

**1. 进目录**

```
cd C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards
```

本机没有这个目录，就从 GitHub `Nekoquant/aistocks` 或 GitCode `neko-quant/aistocks` 拉仓库。

**2. 一次自检，同时列出待办**

```
python check_station.py --all
```

每个站会给出 `STATUS FRESH` 或 `STALE`：
- `FRESH` = 线上已是 `2026-12-19.1`，跳过；
- `STALE` = 需要发，但**不代表都是你的**（在用站分属 A/B/D 三个账号；M/C 已停更不用管）。

**防 502 误判（重要）**：只有 `LIVE` 行**真的抓到了线上值**（显示 `feature-ver=2026-12-19.1`）时，`FRESH` 才算数。若 `LIVE` 行写的是「(抓不到)」或 `HTTPError`（502/超时），那是网络抖动、不是已更新——必须重跑一次 `python check_station.py --all`，直到 LIVE 行拿到确切结果再判断；切勿据此跳过发布。本次同步曾用这条规则在重试后确认 A/B 站仍是旧版。

**3. 本地产物要不要重建**

看第 2 步里 `LOCAL` 那行的 `feature-ver`：

- 已经是 `2026-12-19.1` → **直接进第 4 步，不要 build，也不要 push**。
- 不是 `2026-12-19.1` 或根本没有 `index.html`（说明本机没产物）→ 执行：

```
python build.py
```

**只跑 build，不要跑 `push_dashboard_data.py`。** 那个脚本会用本机数据覆盖远端 `review-data.json`，而远端数据由主账号每天更新，被旧机器覆盖会把三站的行情一起拉回旧日期。

**4. 逐站发布，靠 MISMATCH 自动认领**

对每个 `STALE` 目录**依次**发布，一次一个：

- 复盘：`review_a` → `review_b` → `review_d`
- 盯盘：`watch_a` → `watch_b` → `watch_d`
（不要发 `review`/`watch`(M 归档) 或 `review_c`/`watch_c`(旧 c3 停更)。）

判读返回：

| 返回 | 含义 | 动作 |
|---|---|---|
| 成功，带 shareLink | 这个站是你名下的 | 记下 shareLink，继续下一个目录 |
| `SITES_ACCOUNT_MISMATCH` | 不是你的站 | **跳过这个目录，继续下一个**（不要重试，也不要整轮中止） |
| 502 | 临时故障 | 重试 2 次，仍失败记为失败，继续 |

发布工具按目录认已有 App，**绝不要在同一目录新建第二个 App**。

**5. 登记（只登记发布成功的那些）**

```
python mark_publish.py <review|watch> <A|B|D|M> "<上一步返回的 shareLink>"
```

站别怎么填：目录名带 `_a` → `A`，带 `_b` → `B`，带 `_d` → `D`；station 也可省略，脚本按域名自动判断。

**6. 回报（表格，一行一个站）**

| 目录 | 发布结果 | 线上 feature-ver | shareLink |

## 红线

- **绝不新建 App**：同目录建第二个会被平台拒，且会破坏已有分享链接。
- 不改 `watchlist.json`。
- 令牌不写进任何会被 push 的文件。
- 只发第 4 步里成功认领的目录，别去动别的账号的站。
- 502 重试 2 次再判失败。
- **不要跑 `push_dashboard_data.py`**（理由见第 3 步）。

## 为什么以后不用天天补发

从 `2026-12-12.2` 起，盯盘页的股票池也外置成 `watch-data.json`（原来烤死在 HTML 里），页面打开时自动拉最新；复盘页本来就是这样。所以这次发完，只要功能代码不变，各在用站的数据会一直同步，只有改功能才需要重发。
