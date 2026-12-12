# aistocks · A股复盘/盯盘看板

一个仓库，三个发布站（A/B/C）。**动手前先读 [AGENTS.md](AGENTS.md)**，第一节就是 30 秒自检。

```bash
python dashboards/check_station.py --all   # 我这站是不是旧代码？FRESH / STALE / UNKNOWN
```

| 目录 | 内容 |
|---|---|
| `dashboards/` | 看板：`build.py` 生成三站共用产物，`VERSION.json` 是功能基线，`check_station.py` 是自检 |
| `notes/SYNC.md` | 变更台账，**最新一条 = 当前功能基线** |
| `*.py`（根目录） | 采集/推送脚本：`pool.py` 股池、`alert.py` 盯盘、`sync.py` 台账、`remote.py` 仓库读写 |
| `run.bat` | Windows 定时任务入口，含补跑守卫（错过一天下次启动自动补） |

约定三条：不改 `watchlist.json`；令牌不写进任何会被 push 的文件；发布只覆盖已有 App，不新建。

主仓 GitHub `Nekoquant/aistocks` · 镜像 GitCode `neko-quant/aistocks`。
