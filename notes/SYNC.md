# aistocks 协作台账

> **2026-12-12 迁移说明**：Gitee 账号 `neko9e` 与 `neko-quant` 先后被平台封禁
> （raw 与 API 同时 403，仓库不可访问）。仓库整体迁移至 GitCode
> `https://gitcode.com/neko-quant/aistocks`，API 为 Gitee v5 同构。
> 原 Gitee 上的历史台账随账号封禁丢失，此文件从迁移当日起重建；
> 关键结论已在 `MEMORY.md` 里留有完整记录，不依赖本文件回溯。

## 变更记录

- 2026-12-12 12:15 [local] sync.py 台账读写改走 remote 多源层：GitHub 主仓 + GitCode 镜像双写，单一平台封号不再丢台账。
- 2026-12-12 11:47 [local] 全链迁 GitCode：新建 neko-quant/aistocks（public），48 个 py + watchlist/dynamic/etf_list + notes/SYNC.md + dashboards（含 433KB review-data.json）全部上传并逐字节校验；alert 自举 0.5s、台账读写、看板前端跨域取数（Origin 回显）实测通过；10:10/14:10/15:30/17:32 四个任务提示词改址并去掉 py -3。
- 2026-12-12 11:39 [local] 远端迁到 GitCode（neko-quant/aistocks，v5 同构）：alert 自举/配置读取/台账读写全部实测通过，Gitee 双号封禁后链路恢复。
<!-- AUTO:LOCAL:START -->
<!-- AUTO:LOCAL:END -->
