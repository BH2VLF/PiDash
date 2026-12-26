#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""供电健康采样：给「换电源/换线前后」做客观对比。
用法: python3 power_check.py [采样秒数，默认60]
输出一行汇总并追加到 ~/power_log.txt
"""
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, "power_log.txt")


def run(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""


def throttled():
    o = run("vcgencmd get_throttled")
    try:
        return int(o.split("=")[1], 16)
    except Exception:
        return -1


def clock():
    o = run("vcgencmd measure_clock arm")
    try:
        return int(o.split("=")[1])
    except Exception:
        return 0


def main():
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    n = max(5, secs // 2)
    uv = 0
    fr = []
    t0 = time.time()
    for _ in range(n):
        v = throttled()
        if v & 0x1:
            uv += 1
        fr.append(clock())
        time.sleep(2)
    temp = run("vcgencmd measure_temp").replace("temp=", "").replace("'C", "")
    volt = "NA"
    try:
        sys.path.insert(0, HOME)
        import pi_dash
        d = pi_dash.read_ina()
        if d:
            volt = "%.2f" % d["volt"]
    except Exception:
        pass
    now = throttled()
    line = ("%s  采样%ds  欠压占比%d%%  ARM频率min/max=%d/%dMHz  温度%s  "
            "5V实测=%s  throttled=0x%x  uptime=%s"
            % (time.strftime("%Y-%m-%d %H:%M:%S"), n * 2, round(uv * 100.0 / n),
               min(fr) // 1000000, max(fr) // 1000000, temp, volt, now,
               run("uptime -p").replace("up ", "")))
    print(line)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    main()
