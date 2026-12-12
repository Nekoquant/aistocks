# AGENTS.md — 在这个仓库里动手前，先读这一页

> 给任何账号、任何机器、任何 AI 会话。三个发布站（A/B/C）谁都不用记住上次改了什么：
> **判据在文件里，不在日志里、也不在脑子里。**

## 0. 30 秒自检（每次开工第一步）

```bash
python dashboards/check_station.py --all      # 六个站一起看
python dashboards/check_station.py review_c   # 只看自己这一站
```

| 输出 | 含义 | 下一步 |
|---|---|---|
| `FRESH` | 这个站的代码 = 当前基线 | 只差数据/发布，不用重 build |
| `STALE` | 这个站还在跑旧代码 | `cd dashboards && python build.py && python push_dashboard_data.py`，然后重发该目录 |
| `UNKNOWN` | 读不到 `dashboards/VERSION.json` | 先查网络，别猜、别硬发 |

判据只有一条：站点 `index.html` 里的 `<meta name="feature-ver">` 是否等于
`dashboards/VERSION.json` 的 `feature_ver`。

**数据不吃这个判据**：数据是页面运行时从 `dashboards/review-data.json` 拉的，三站天然同步；
会落后的只有 HTML/JS 里的功能代码。所以「页面数据是今天的」≠「代码是最新的」。

## 1. 三站 ↔ 目录 ↔ 域名

| 站 | 复盘目录 | 盯盘目录 | 复盘域名 |
|---|---|---|---|
| A（主账号） | `dashboards/review` | `dashboards/watch` | `signal-review-dashboard.app.workbuddy.host` |
| B（账号B） | `dashboards/review_b` | `dashboards/watch_b` | `signal-review-dashboard-b.app.workbuddy.host` |
| C（账号C） | `dashboards/review_c` | `dashboards/watch_c` | `signal-review-dashboard-c3.app.workbuddy.host` |

父入口 `dashboards/hub`（固定链接）读 `dashboards/pub-state.json`，挑 `published_at` 最新的一站跳转。

## 2. 发布规则

- 发布工具**按目录认 App**：同一个目录反复发布会覆盖原来那个 App，链接不变；**不要新建 App**。
- A、B 两站的 App 属另外的账号。当前账号发布会返回 `SITES_ACCOUNT_MISMATCH`（`retryable=false`），
  必须切回原账号再发，不要重试、不要换目录绕。
- 每发完一站必须登记，否则 hub 不会跳过去：
  `python mark_publish.py review C <shareLink>`（board = `review`/`watch`，station = `A`/`B`/`C`）。
- 502 先重试 2 次再判失败。

## 3. 铁律

- **不改 `watchlist.json`**：本机手工维护的唯一权威，云端只读。
- **令牌不写进任何会被 push 的文件**：`privacy_guard.py` 会拦（命中的一个字节都不发）。
  运行时只从 `~/.aistocks/{gitcode,github}_token`、`D:\ashare-watchdog\{gitcode,gitee}_token.txt`
  或环境变量读。
- 不要删 `.workbuddy/`、`.wbapp_*.genie`（App 归属靠它们）。

## 4. 改完功能代码的标准动作

1. 改 `dashboards/build.py` 顶部的 `FEATURE_VER`（格式 `日期.n`，如 `2026-12-12.2`）——不 +1 的话，
   别的站永远看不出你改过。
2. `cd dashboards && python build.py`：一次生成 `review` / `review_b` / `review_c` 三份（只差分享图域名），
   同时刷新 `VERSION.json`。
3. `python push_dashboard_data.py`：推 `review-data.json` + `VERSION.json`（各站自检靠它）。
4. 推送代码本身：
   `python -c "import remote;remote.write('dashboards/build.py',open('dashboards/build.py','rb').read(),'build: ...')"`
5. 在自己能发的站上重发该目录，然后 `mark_publish.py` 登记。
6. 记一笔台账：`python sync.py note "..."`
7. 盯盘侧另有 `run.bat` 的**补跑守卫**：启动时若 `review-data.json` 的 `generated` 不是今天，
   自动 `build.py` + `push_dashboard_data.py`。幂等，不重复。

## 5. 背景（为什么长这样）

- 主仓 GitHub `Nekoquant/aistocks`，镜像 GitCode `neko-quant/aistocks`；前端与采集读写都走 GitCode v5 API。
- Gitee 两个账号（`neko9e`、`neko-quant`）先后被平台封禁，历史台账随仓库丢失，
  `notes/SYNC.md` 自 2026-12-12 起重建，最新一条即当前功能基线。
- 站点对无 `sharecode` 的静态资源返回 403：页面里引用同站资源必须带 `?sharecode=`；
  页面 fetch 同源文件要拼 `location.search`。
