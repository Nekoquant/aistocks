# -*- coding: utf-8 -*-
"""交易日收盘后：跑一次热词扫描，再推一条摘要。

串行放在一个进程里，避免「扫描还没跑完、摘要先跑」导致推到昨天的快照。
日志追加到 data/theme_run.log（只留最近 200 行）。
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "data", "theme_run.log")


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        with open(LOG, encoding="utf-8") as f:
            tail = f.readlines()[-200:]
        with open(LOG, "w", encoding="utf-8") as f:
            f.writelines(tail)
    except OSError:
        pass


def run(args, timeout=900):
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable] + args, cwd=HERE, timeout=timeout,
                           capture_output=True, text=True, encoding="utf-8", errors="ignore")
        out = (p.stdout or "").strip().splitlines()
        err = (p.stderr or "").strip().splitlines()
        log("  %s rc=%d %.0fs%s" % (args[0], p.returncode, time.time() - t0,
                                    (" | " + out[-1][:160]) if out else ""))
        if p.returncode != 0 and err:
            log("  stderr: " + err[-1][:300])
        return p.returncode
    except Exception as e:
        log("  %s 异常 %s" % (args[0], e))
        return -1


def main():
    log("=== theme_run 开始 ===")
    rc = 0
    if run(["theme_scan.py", "--guba-top", "6"]) != 0:
        rc = 1
        log("扫描失败，跳过推送（避免推旧快照）")
    else:
        run(["theme_digest.py"])
    log("=== theme_run 结束 rc=%d ===" % rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
