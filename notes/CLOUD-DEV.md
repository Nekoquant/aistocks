# 在云电脑上改代码：怎么准备、怎么跟 AI 说

写于 2026-12-12。适用于「这台 PC 没开，但我要在 WorkBuddy 云电脑上改脚本/改看板」的场景。

---

## 一、你不需要做任何准备

云电脑上唯一缺的东西是文件，而文件都在远端仓库里。**一句话就能补齐**，不用你手动上传、不用装环境（脚本只用 Python 标准库，云电脑自带）。

真正要准备的只有三样，而且都已经在仓库里了：

| 项 | 值 | 在哪 |
|---|---|---|
| 公开仓 | `Nekoquant/aistocks`（GitHub）/ `neko-quant/aistocks`（GitCode 镜像） | — |
| 私有仓 | `Nekoquant/aistocks-private`（存个人数据，永不同步镜像） | — |
| 令牌 | GitHub `ghp_...`、GitCode 32 位 | 本机 `D:\ashare-watchdog\{github,gitcode}_token.txt`、`~/.aistocks/` |

**令牌是唯一需要你临时提供的东西。** 云电脑上没有 `~/.aistocks/`，读私有仓、往仓库写东西都要求带令牌。公开仓读不需要令牌，所以「只看不改」可以不提供。

---

## 二、跟 AI 怎么说（直接复制这段）

> 工作区在云电脑上是空的。先这样起步：
>
> 1. 建目录 `~/ashare` 进去；
> 2. `curl -fsSL -o boot.py "https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw/boot.py?ref=master"`；
> 3. `python3 boot.py`（约 60-70 秒，拉 62 个文件，会自己校验）；
> 4. 之后所有脚本都在 `~/ashare` 下跑，原本文档里的 `D:\ashare-watchdog` 一律换成 `~/ashare`。
>
> GitHub 令牌：`ghp_xxx`（要写仓库或读私有仓时才需要，环境变量 `GITHUB_TOKEN`）。
> 部署目录约定：云端用 `~/ashare`，本机用 `D:\ashare-watchdog`，两边靠 `WATCHDOG_DIR` 环境变量切换。
>
> 改完代码必须做三件事：`python3 -c "import py_compile;py_compile.compile('文件名',doraise=True)"`、跑一次真实入口验证、用 `remote.write()` 推回仓库（公开仓会自动过隐私门禁）。
> 不要改 `watchlist.json`，那是本机手工维护的唯一权威，云端只读不写。

---

## 三、为什么只需要这么一句话

三个能力已经内建在仓库里，AI 读完代码就知道该怎么干：

1. **`boot.py`** —— 多源兜底（GitCode 0.2s → GitHub raw → GitHub web raw），每个文件下载后都校验（py 编译 / json 解析），坏文件当场报，不留半成品。默认**不覆盖** `watchlist.json`、`dynamic.json`、`etf_list.json`，避免云端旧快照盖掉本机手工维护的池子。
2. **`remote.py`** —— 所有读写都走它，路径不写死。`remote.write()` 写公开仓（GitHub 主 + GitCode 镜像），`remote.write_private()` 写私有仓（不镜像）。
3. **`build.py`** —— `WD` 不再写死 D 盘，优先找「同级目录有没有 `watchlist.json`」，其次环境变量 `WATCHDOG_DIR`，最后才回落 D 盘。所以云端直接 `python3 dashboards/build.py` 就能出看板。

---

## 四、云电脑上能做什么、不能做什么

| 事项 | 云端 | 说明 |
|---|---|---|
| 跑采集脚本（sector/hot/news/mood/lhb） | ✅ | 纯 HTTP 抓公开行情 |
| 重建看板 `build.py` | ✅ | 已实测：空目录 62 文件 63.9s → review 447KB |
| 改脚本、改看板模板 | ✅ | 改完推仓库，本机下次自举自动拿到新版 |
| 发布看板 `workbuddy_sites_deploy` | ⚠️ | 绑定当前登录账号。换号会新建一个域名分叉，不是覆盖原链接 |
| 定时任务 | ⚠️ | 任务跟着账号走。换号要各自建一套；已有 4 个任务的提示词都带「工作区不存在就先 boot」 |
| 读私有仓 | ✅ 需令牌 | `remote.read_private()`，令牌走 `GITHUB_TOKEN` 环境变量 |

**不会坏的部分**：看板前端每次打开都实时拉 `review-data.json`，所以换账号后你手上那几个链接照样显示最新数据，不需要重新发布。

---

## 五、隐私边界（这块是机制，不靠记性）

公开仓的写入路径上装了门禁 `privacy_guard.py`，`remote.write()` 每次调用都过：

- **BLOCK**：GitHub 令牌、私钥、`password/密码 =`、`access_token =`、身份证号、银行卡号、`*_token.txt`、`.env`、`private/` 目录 —— 命中就抛 `PrivacyBlocked`，**一个字节都不发出去**。`push_github.py` 批量推同样过一遍，60 个文件一次推也没有缝隙。
- **WARN**：手机号、邮箱、「持仓/成本价/可用资金」这类字样 —— 放行但打印。确实要放行的，`python privacy_guard.py allow <path> "理由"` 登记，带日期，可回溯。

所以**你不需要每次跟我说「这个别公开」**。判断在规则里，不在对话里：

- 行情、代码、看板 → 公开仓，自动过门禁；
- 持仓明细、账户流水、任何带钱和身份的 → 直接 `write_private()`，进 `aistocks-private`，不镜像、不公开、前端读不到。

唯一需要你开口的情况：某个文件被 BLOCK 拦了但你认为该公开。那时候是**规则误判**，我改规则，而不是绕过门禁。

### 扫描一遍随时可做

```bash
python privacy_guard.py scan          # 扫所有要公开的文件
python privacy_guard.py check <路径>   # 单文件
```
