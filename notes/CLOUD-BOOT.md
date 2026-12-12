# 云电脑 / 新机器冷启动

## 什么时候看这份

电脑没开、换机器、或者 WorkBuddy 会话跑在云电脑上时。此时：

- 本地没有 `D:\ashare-watchdog`，所有采集脚本、`data/` 历史、看板模板都不在
- 但远端仓库里有一套完整的快照，一条命令就能把工作区拉起来

## 一条命令

```bat
mkdir C:\ashare-watchdog
cd /d C:\ashare-watchdog
curl -o boot.py "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw/boot.py?ref=master"
python boot.py
```

拉完 61 个文件约 64 秒（GitCode 源）。之后：

```bat
cd dashboards
python build.py
```

即可产出 `review/index.html`、`watch/index.html`、`review-data.json`。

D 盘可写时优先用 `D:\ashare-watchdog`，这样所有既有脚本、任务提示词里的路径都不用改。

## boot.py 能做什么

| 参数 | 作用 |
|---|---|
| 无参数 | 全量：代码 + 配置 + 数据快照 |
| `--core` | 只拉代码与配置，不要数据 |
| `--data` | 只补数据快照 |
| `--check` | 只体检三个源的连通性与耗时 |
| `--dest <目录>` | 拉到指定目录 |
| `--force` | 覆盖 `watchlist.json` 等受保护文件 |

拉取顺序 GitCode → GitHub raw → GitHub web raw，任一成功即继续，全部失败才报错。
下载后逐个校验：`.py` 编译、`.json` 解析，坏文件不会留下半成品。

## 受保护文件

`watchlist.json`、`etf_list.json`、`remote.json` 默认**不覆盖**已有本地版本。

理由：`watchlist.json` 的 focus 组是手工维护的，本地永远比远端新。冷启动时如果无脑
覆盖，会把最新的自选股冲回旧快照 —— 12-12 账号迁移那次踩过同样的坑。

云电脑上新目录是空的，所以照常会拉下来；只有本机重跑才需要 `--force`。

## 数据快照的几个说明

| 文件 | 体积 | 没有会怎样 |
|---|---|---|
| `data/lhb_history.json` | 5.8MB | 龙虎榜历史全空，只能重新累积 20 天 |
| `data/mood.json` | 117KB | 情绪温度的历史曲线断掉 |
| `data/backtest_result.json` | 843KB | 回测板块空白 |
| `q.json` | 24KB | 复盘正文里的当日数据缺失 |
| `dashboards/review-data.json` | 433KB | 线上看板取不到最新数据（会退到页面内嵌的旧数据） |

这些都能重新采集出来，只是要花时间。冷启动拉一份等于把历史接上。

## 写操作需要令牌

`boot.py` 只读，不需要令牌。但冷启动后如果要写台账（`sync.py note`）或推数据
（`push_dashboard_data.py`），需要：

- `~/.aistocks/github_token`（GitHub 主仓）
- `~/.aistocks/gitcode_token`（GitCode 镜像）

云电脑上大概率没有这两份。缺令牌时写入会失败，**读取和建看板不受影响**，
按只读模式用即可，别当成故障。

## 两个平台不是同一个用户名

| 平台 | owner | 备注 |
|---|---|---|
| GitCode | `neko-quant` | 读主源，raw 0.2–0.5s |
| GitHub | `Nekoquant` | 抗封备份，raw 0.7–6s 会抖 |

写错 owner 会 404。`boot.py` 里每个源单独带 owner，改仓库时两处都要改。

## 自检

```bat
python boot.py --check
```

正常输出三行 OK，耗时 GitCode <1s、GitHub 1–6s、github_web 1–12s。
GitHub 那两条会抖，偶尔超时属正常，只要有一条通就能拉全。
