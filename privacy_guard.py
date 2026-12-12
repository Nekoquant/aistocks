# -*- coding: utf-8 -*-
"""公开仓写入门禁：任何内容进 GitHub/GitCode 公开仓之前，先过这里。

为什么要有这一层（2026-12-12 用户提的担忧）：
  「你之后如果还有什么要存的每次都要做隐私安全确认了，万一哪次漏了。」
  靠人每次记得确认，迟早漏一次。所以把闸门放在 remote.write() 里 ——
  只要走公开仓，就必然被扫；扫到硬敏感直接抛异常，一个字节都推不出去。

分级：
  BLOCK  一票否决，命中就不写（令牌、私钥、密码、身份证、银行卡、cookie）
  WARN   放行但打印，提示人工看一眼（手机号、邮箱、资金/持仓类字样）
  PASS   安静通过

放行方式（有意为之，故意做得别扭）：
  - 只有 WARN 能通过 privacy-allow.json 豁免，必须写理由和日期。
  - BLOCK 不能被豁免。确实要提交这类文件，说明它不该进公开仓，
    应该走 remote.write_private()（私有仓），而不是想办法绕过门禁。

用法：
  python privacy_guard.py scan            # 扫 boot 清单里所有要公开的文件
  python privacy_guard.py scan --all      # 扫工作目录全部文件
  python privacy_guard.py check <path>    # 单文件检查
  python privacy_guard.py allow <path> "理由"
"""

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOW_FILE = os.path.join(HERE, "privacy-allow.json")

# ------------------------------------------------------------------ 规则

# 按文件名直接拒绝：这些名字的文件天然含凭据，不该出现在公开仓
DENY_NAMES = [
    r"(^|/)\.env$", r"(^|/)\.env\..*", r"(^|/)id_rsa.*", r"(^|/)id_ed25519.*",
    r"_token\.txt$", r"(^|/)token$", r"(^|/)cookies?\.json$",
    r"\.pem$", r"\.pfx$", r"\.p12$", r"\.key$", r"\.har$",
    r"(^|/)\.netrc$", r"(^|/)credentials$", r"(^|/)secrets?\.json$",
    r"(^|/)private/",                      # private/ 目录只能进私有仓
]

# 文本内容规则：(级别, 名称, 正则, 扫描范围)
#   scope=all   全文扫描，高置信度特征（令牌前缀、私钥块、证件号）写在哪都算
#   scope=prose 只扫正文，跳过 markdown 代码块与反引号内容。
#               理由：文档里引用「密码赋值」类示例会命中自己（CLOUD-DEV.md 就中过），
#               而真实凭据几乎不会写在反引号里；高置信度特征仍走 all，不存在盲区。
RULES = [
    # --- BLOCK：凭据类 ---
    ("block", "GitHub 令牌", r"\bgh[pousr]_[A-Za-z0-9]{20,}\b", "all"),
    ("block", "私钥块", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "all"),
    ("block", "疑似令牌赋值",
     r"(?i)['\"]?\b(access_token|api_key|apikey|secret|app_secret|client_secret"
     r"|token)\b['\"]?\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{16,}", "prose"),
    ("block", "密码赋值",
     r"(?i)(password|passwd|pwd|密码|口令)\s*[:=：]\s*[\"']?\S{4,}", "prose"),
    # 身份证/银行卡：必须排除小数（行情数据里 4.4016506189821225 这类会被误判）
    ("block", "身份证号", r"(?<![\d.\-])\d{17}[\dXx](?![\d.])", "all"),
    ("block", "银行卡号", r"(?<![\d.\-])(?:62|4\d|5[1-5])\d{14,17}(?![\d.])", "all"),

    # --- WARN：可能敏感，人工看一眼 ---
    ("warn", "手机号", r"(?<!\d)1[3-9]\d{9}(?!\d)", "all"),
    ("warn", "邮箱", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", "all"),
    ("warn", "资金/持仓字样",
     r"(持仓|成本价|浮盈|浮亏|可用资金|总资产|账户余额|盈亏|买入价|卖出价|"
     r"佣金|手续费|仓位|本金|净值曲线|成交明细)", "all"),
]

# 这些后缀是二进制/压缩内容，只做文件名判定，不做内容正则
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
              ".zip", ".gz", ".7z", ".pdf", ".xlsx", ".docx", ".pptx"}

# 文档类文件：低置信度的「赋值式」规则只看正文，跳过代码块与反引号
DOC_EXT = {".md", ".txt", ".rst"}


def _strip_code(text):
    """剥掉 fenced code block 与行内反引号内容，避免文档引用规则时自我命中。"""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", " ", text)
    return text

# 扫描时跳过（体积大或本就是数据产物，含行情数字不含个人信息）
SKIP_EXT = {".log", ".pyc", ".tmp"}


class PrivacyBlocked(Exception):
    """命中硬敏感规则，拒绝写入公开仓。"""


def _load_allow():
    try:
        with open(ALLOW_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        return {e["path"]: e for e in (j.get("entries") or [])}
    except Exception:
        return {}


def _save_allow(entries):
    data = {"_note": "WARN 级规则的豁免清单。BLOCK 级不能被豁免。"
                     "每条必须有 reason 与 date，便于回溯谁为什么放行的。",
            "entries": entries}
    with open(ALLOW_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def check(path, data):
    """返回 (verdict, hits)。verdict 取 block / warn / pass。

    data 可以是 bytes 或 str；text 也接受（调用方多半已有 str）。
    """
    path = str(path).replace("\\", "/").lstrip("./")
    hits = []

    for pat in DENY_NAMES:
        if re.search(pat, path, re.I):
            hits.append(("block", "文件名命中 %s" % pat))
            break

    if isinstance(data, str):
        text, raw = data, data.encode("utf-8", "ignore")
    else:
        raw, text = data, None
        if os.path.splitext(path)[1].lower() in BINARY_EXT:
            text = ""
        else:
            try:
                text = raw.decode("utf-8")
            except Exception:
                text = raw.decode("utf-8", "ignore")

    if text:
        prose = _strip_code(text) if os.path.splitext(path)[1].lower() in DOC_EXT else text
        for level, name, pat, scope in RULES:
            m = re.search(pat, prose if scope == "prose" else text)
            if m:
                frag = m.group(0)
                if len(frag) > 40:
                    frag = frag[:24] + "…" + frag[-6:]
                hits.append((level, "%s：%s" % (name, frag)))

    if any(h[0] == "block" for h in hits):
        # 允许清单只对 WARN 生效：BLOCK 就是想绕过，直接拒绝
        return "block", hits
    if hits:
        allow = _load_allow()
        if path in allow:
            return "allow", hits
        return "warn", hits
    return "pass", hits


def assert_public(path, data, quiet=False):
    """给 remote.write() 调用的门禁。BLOCK 抛 PrivacyBlocked，WARN 打印。"""
    verdict, hits = check(path, data)
    if verdict == "block":
        detail = "；".join("%s（%s）" % (h[1], h[0]) for h in hits)
        raise PrivacyBlocked(
            "拒绝写入公开仓 %s：%s。\n"
            "如果这是个人数据，改用 remote.write_private() 走私有仓；"
            "如果是误判，请人工核对后调整 privacy_guard.py 的规则。" % (path, detail))
    if verdict == "warn" and not quiet:
        sys.stdout.write("[privacy] WARN %s：%s（已放行，可用 allow 登记豁免）\n"
                         % (path, "；".join(h[1] for h in hits)))
    return verdict


# ------------------------------------------------------------------ CLI

def _targets(all_files=False):
    try:
        import boot
        if all_files:
            raise ImportError
        return boot.CORE + boot.DATA
    except Exception:
        out = []
        for root, dirs, names in os.walk("."):
            dirs[:] = [d for d in dirs
                       if d not in (".git", "__pycache__", "backups", "node_modules")]
            for n in names:
                if os.path.splitext(n)[1].lower() in SKIP_EXT:
                    continue
                p = os.path.relpath(os.path.join(root, n), ".")
                out.append(p.replace("\\", "/"))
        return sorted(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="scan")
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    cmd = a.cmd.lower()

    if cmd == "check":
        p = a.args[0]
        with open(p, "rb") as f:
            data = f.read()
        v, hits = check(p, data)
        print("%s  %s" % (v.upper(), p))
        for lv, msg in hits:
            print("   - [%s] %s" % (lv, msg))
        return 1 if v == "block" else 0

    if cmd == "allow":
        p, reason = a.args[0], (a.args[1] if len(a.args) > 1 else "")
        entries = _load_allow()
        entries[p.replace("\\", "/")] = {
            "path": p.replace("\\", "/"), "reason": reason,
            "date": __import__("datetime").date.today().isoformat()}
        _save_allow(list(entries.values()))
        print("已豁免 %s：%s" % (p, reason or "(未填理由)"))
        return 0

    # scan
    allf = "--all" in a.args
    rows = []
    nblock = nwarn = 0
    for rel in _targets(allf):
        p = rel.replace("/", os.sep)
        if not os.path.exists(p) or os.path.isdir(p):
            continue
        try:
            with open(p, "rb") as f:
                data = f.read()
        except Exception:
            continue
        v, hits = check(rel, data)
        if v in ("block", "warn"):
            rows.append((v, rel, hits))
            nblock += 1 if v == "block" else 0
            nwarn += 1 if v in ("warn", "allow") else 0
    for v, rel, hits in rows:
        print("%-6s %-40s %s" % (v.upper(), rel, "；".join(h[1] for h in hits)[:110]))
    print("\n扫描 %d 个文件：block=%d warn=%d" % (len(_targets(allf)), nblock, nwarn))
    return 1 if nblock else 0


if __name__ == "__main__":
    sys.exit(main())
