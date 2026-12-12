# aistocks 协作台账

> **2026-12-12 迁移说明**：Gitee 账号 `neko9e` 与 `neko-quant` 先后被平台封禁
> （raw 与 API 同时 403，仓库不可访问）。仓库整体迁移至 GitCode
> `https://gitcode.com/neko-quant/aistocks`，API 为 Gitee v5 同构。
> 原 Gitee 上的历史台账随账号封禁丢失，此文件从迁移当日起重建；
> 关键结论已在 `MEMORY.md` 里留有完整记录，不依赖本文件回溯。

## 变更记录

- 2026-12-12 13:02 [local] 隐私分层落地：新增 privacy_guard.py 写入门禁（BLOCK 令牌/私钥/密码/身份证/银行卡 + 文件名规则，WARN 手机/邮箱/持仓字样），已接入 remote.write() 与 push_github.py，64 文件复扫 0 拦 7 提示；新建私有仓 Nekoquant/aistocks-private（private，不镜像）配 remote.write_private/read_private，实测写入+回读+公开源读不到三步通过；四个定时任务加「第零步工作区确认」，云电脑缺目录时一行 curl 拿 boot.py 自举；新增 notes/CLOUD-DEV.md 说明云端改码怎么交接。
- 2026-12-12 12:16 [local] GitHub 建为主仓（Nekoquant/aistocks，public，scope=repo，5000 次/时）：61 文件 8.11MB 经 Git Data API 单次提交 291b77ce 推完，review.py 指纹 6efd3aab 与本地逐字节一致；GitCode 补齐 13 个新增文件作镜像。云电脑冷启动实测：空目录一行 curl 拿 boot.py → 全量 61 文件 63.9s 0 失败 → build.py 产出 review 447KB / watch 57KB / review-data 319KB。修 build.py 两处：WD 优先同级 watchlist.json（原写死 D 盘）、自动建 review/watch 输出目录。
- 2026-12-12 12:15 [local] sync.py 台账读写改走 remote 多源层：GitHub 主仓 + GitCode 镜像双写，单一平台封号不再丢台账。
- 2026-12-12 11:47 [local] 全链迁 GitCode：新建 neko-quant/aistocks（public），48 个 py + watchlist/dynamic/etf_list + notes/SYNC.md + dashboards（含 433KB review-data.json）全部上传并逐字节校验；alert 自举 0.5s、台账读写、看板前端跨域取数（Origin 回显）实测通过；10:10/14:10/15:30/17:32 四个任务提示词改址并去掉 py -3。
- 2026-12-12 11:39 [local] 远端迁到 GitCode（neko-quant/aistocks，v5 同构）：alert 自举/配置读取/台账读写全部实测通过，Gitee 双号封禁后链路恢复。
<!-- AUTO:LOCAL:START -->
<!-- AUTO:LOCAL:END -->
