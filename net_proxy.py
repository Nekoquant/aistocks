# -*- coding: utf-8 -*-
"""代理感知：检测到本地 Clash 内核（MonoCloud）就自动走它，否则回落直连。

背景（2026-12-09 实测）
----------------------
本机 IP 被东财 push2 / push2his 掐断（走代理、绕代理、换 UA 全部远端直接断开），
导致板块完整模式不可用、近 20 日热度日历无法回补。

MonoCloud 图形界面在本机启动失败（报「系统代理有问题」），但它的 Clash 内核
可以绕过 GUI 独立拉起：

    MonoCloud_Mix.bin -d <MonoCloud目录> -f config.yaml

内核默认 mixed-port 7078；本项目用 7079 避免和 GUI 抢端口。内核起来后要把
模式切成 Global，否则东财域名会被规则判成 DIRECT 而直连失败。

用法
----
    from net_proxy import curl_env, proxy_args

    subprocess.run(["curl", "-s", ...] + proxy_args(), env=curl_env(), ...)

设计原则
--------
- 只做「探测 + 拼参数」，不改任何请求语义、不放宽任何数据完整度门槛。
- 代理不在就完全等价于原来的直连行为，脚本照旧能跑（东财仍会失败并降级）。
- 环境变量里挂的 127.0.0.1:12034 是 WorkBuddy 自己的代理，东财走它会被掐断，
  所以走 MonoCloud 时必须把环境里的代理变量清掉。
"""
import os
import socket

# 内核端口（与启动时用的 config 一致）
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 7079

_PROXY_ENV_KEYS = (
    "http_proxy", "https_proxy", "all_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
)

_state = None  # None=未探测 / True=可用 / False=不可用

# 实测（2026-12-09）：MonoCloud 东京节点对不同域名的表现
#   push2 / push2his.eastmoney.com  -> 稳定 502 Bad Gateway（服务商网关拒绝，非本机问题）
#   push2ex / datacenter-web / np-listapi.eastmoney.com -> 200
#   hq.sinajs.cn -> 200（本机直连是 403，只有走代理才通）
#   api.wallstreetcn.com -> 403（走代理也是 403）
# 所以「代理可用」不等于「所有域名都能通」。这里只列真正受益的域名，
# 其余域名继续直连，避免把本来能通的请求丢给一个会 502 的出口。
PROXY_ONLY_HOSTS = (
    "hq.sinajs.cn",            # 本机直连 403，走代理 200
    "push2ex.eastmoney.com",   # 本机直连不稳，走代理 200
)


def proxy_alive(timeout=0.4):
    """探测本地内核是否在监听。全局只探一次，结果缓存。"""
    global _state
    if _state is not None:
        return _state
    try:
        s = socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=timeout)
        s.close()
        _state = True
    except Exception:  # noqa: BLE001
        _state = False
    return _state


def reset_probe():
    """强制下次重新探测（长跑脚本里想中途切换时用）。"""
    global _state
    _state = None


def proxy_args(url=""):
    """curl 的代理参数。代理不可用或该域名不受益时返回空列表（=直连）。"""
    if not proxy_alive():
        return []
    if url:
        host = url.split("//", 1)[-1].split("/", 1)[0].split("@")[-1].split(":")[0]
        if host and not any(host == h or host.endswith("." + h) for h in PROXY_ONLY_HOSTS):
            return []
    return ["-x", "http://%s:%d" % (PROXY_HOST, PROXY_PORT)]


def curl_env():
    """给 subprocess 用的环境：清掉会干扰东财的代理变量。"""
    env = dict(os.environ)
    for k in _PROXY_ENV_KEYS:
        env.pop(k, None)
    return env


def describe(url=""):
    if not proxy_alive():
        return "代理不可用，走直连"
    if url and not proxy_args(url):
        return "代理可用但该域名不受益，走直连"
    return "代理可用 %s:%d" % (PROXY_HOST, PROXY_PORT)


if __name__ == "__main__":
    print(describe())
    print("args:", proxy_args())
    print("sinajs:", proxy_args("https://hq.sinajs.cn/list=sh000001"))
    print("push2:", proxy_args("https://push2.eastmoney.com/api/qt/clist/get"))
