# AGENTS.md — 在这个仓库里动手前，先读这一页

> 给任何账号、任何机器、任何 AI 会话。四个发布站（A/B/C/D）谁都不用记住上次改了什么：
> **判据在文件里，不在日志里、也不在脑子里。** 完整映射见 `dashboards/切号任务清单.md`。

## 0. 30 秒自检（每次开工第一步）

```bash
python sync_brief.py                          # 读远端判据：最近变更 + 四号参数 + 功能基线 + 当前号
python dashboards/check_station.py --all      # 全部站一起看
python dashboards/check_station.py review_a   # 只看自己这一站（A 站 = -a 新域名）
```

> `sync_brief.py` 只读、失败静默降级。四号看板刷新任务的 `build.py` 开头已内置同一钩子，
> 每天定时跑任务会自动读远端并打印简报——"读到判据"已自动化；发布仍按账号隔离，只发本号目录。

| 输出 | 含义 | 下一步 |
|---|---|---|
| `FRESH` | 这个站的代码 = 当前基线 | 只差数据/发布，不用重 build |
| `STALE` | 这个站还在跑旧代码 | `cd dashboards && python build.py && python push_dashboard_data.py`，然后重发该目录 |
| `UNKNOWN` | 读不到 `dashboards/VERSION.json` | 先查网络，别猜、别硬发 |

判据只有一条：站点 `index.html` 里的 `<meta name="feature-ver">` 是否等于
`dashboards/VERSION.json` 的 `feature_ver`。

**数据不吃这个判据**：数据是页面运行时从 GitCode 外置的 `review-data.json` 拉的，四站天然同步；
会落后的只有 HTML/JS 里的功能代码。所以「页面数据是今天的」≠「代码是最新的」。

## 1. 站点 ↔ 目录 ↔ 域名（2026-12-19 四号 A/B/C/D）

账号代号与站点标识一一对应：`accounts.json` 里 A=b9076b54（九亿猫咪的梦）、C=be827290（潇潇，当前登录，原 A 号）。C 号名下是裸域名主站（应用改名「信号复盘看板C / 盯盘看板C」），A 号名下是 `-a` 新站。B=西山雨、D=156****0002 未在本机绑定 uid，但各有独立目录与站点。

| 站别 | 复盘目录 | 盯盘目录 | 复盘域名 | 状态 |
|---|---|---|---|---|
| A | `dashboards/review_a` | `dashboards/watch_a` | `signal-review-dashboard-a.app.workbuddy.host` | 在用 |
| B | `dashboards/review_b` | `dashboards/watch_b` | `signal-review-dashboard-b.app.workbuddy.host` | 在用 |
| C（裸域名主站） | `dashboards/review` | `dashboards/watch` | `signal-review-dashboard.app.workbuddy.host` | 在用（看板C） |
| D | `dashboards/review_d` | `dashboards/watch_d` | `signal-review-dashboard-d.app.workbuddy.host` | 在用 |
| 旧 c3 | `dashboards/review_c` | `dashboards/watch_c` | `signal-review-dashboard-c3.app.workbuddy.host` | **停更仅观察，不要发** |

父入口 `dashboards/hub`（固定链接）读 `dashboards/pub-state.json`，按 A/B/C/D 四号的 `published_at` 取最新站跳转；GitHub 与 GitCode 两份副本已同步。

## 2. 发布规则

- 发布工具**按目录认 App**：同一个目录反复发布会覆盖原来那个 App，链接不变；**不要新建 App**。
- 每个账号只能发自己名下的目录（A→review_a、B→review_b、C→review 裸域名、D→review_d）；跨账号发布会返回 `SITES_ACCOUNT_MISMATCH`（`retryable=false`），必须切回原账号再发，不要重试、不要换目录绕。旧 c3（review_c/watch_c）停更仅观察，任何账号都不要发。
- 自动化任务由 `wb_sync` 强制「当前登录号 ACTIVE、其余 PAUSED」，不要手动把别号任务改 ACTIVE（会被改回且并发冲突）。B 号刷新任务提示词仍写旧目录 `review`，切到 B 号登录后按 `切号任务清单.md` 改成 review_b/信号复盘看板B。
- 每发完一站必须登记，否则 hub 不会跳过去：
  `python mark_publish.py review A <shareLink>`（board = `review`/`watch`，station = `A`/`B`/`C`/`D`；
  station 可省略，脚本按域名自动判断：-a→A，b→B，d→D，裸域名→C，旧 c3→C 仅观察）。
- 502 先重试 2 次再判失败；**防 502 误判 FRESH**：`LIVE` 行必须真的抓到线上值才算，
  「(抓不到)」/HTTPError 是网络抖动，需重跑确认，不能据此跳过发布。

## 3. 铁律

- **不改 `watchlist.json`**：本机手工维护的唯一权威，云端只读。
- **令牌不写进任何会被 push 的文件**：`privacy_guard.py` 会拦（命中的一个字节都不发）。
  运行时只从 `~/.aistocks/{gitcode,github}_token`、`D:\ashare-watchdog\{gitcode,gitee}_token.txt`
  或环境变量读。
- 不要删 `.workbuddy/`、`.wbapp_*.genie`（App 归属靠它们）。

## 4. 改完功能代码的标准动作

1. 改 `dashboards/build.py` 顶部的 `FEATURE_VER`（格式 `日期.n`，如 `2026-12-19.1`）——不 +1 的话，
   别的站永远看不出你改过。
2. `cd dashboards && python build.py`：一次生成 `review_a` / `review_b` / `review_d`（复盘）与
   `watch_a` / `watch_b` / `watch_d`（盯盘），外加归档的 `review`/`watch` 与停更的 c3，各自只差分享图域名，
   同时刷新 `VERSION.json`。新站首次发布要发两次：第一次拿 sharecode，回填 `build.py` 的 og 表 + `patch_og.py` 的
   SITES 后重 build + 第二次发，否则 og 图 403。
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
