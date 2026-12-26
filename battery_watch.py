#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""电池供电观察：树莓派没有电量计，"电量"只能用「是否开始欠压 + 降频」来推断。
每 60 秒记一条到 ~/.pi_dash_battery.csv，直到时长用完或连续 3 次欠压后自动收尾。
用法: nohup python3 battery_watch.py 180 >/dev/null 2>&1 &
"""
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, ".pi_dash_battery.csv")


def sh(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""


def throttled():
    o = sh("vcgencmd get_throttled")
    try:
        return int(o.split("=")[1], 16)
    except Exception:
        return -1


def clock_mhz():
    o = sh("vcgencmd measure_clock arm")
    try:
        return int(o.split("=")[1]) // 1000000
    except Exception:
        return 0


def main():
    minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 180
    volt_fn = None
    try:
        sys.path.insert(0, HOME)
        import pi_dash
        volt_fn = pi_dash.read_ina
    except Exception:
        pass
    if not os.path.exists(LOG):
        with open(LOG, "w") as f:
            f.write("time,uptime_s,throttled,uv_now,freq_mhz,temp,5v\n")
    uv_streak = 0
    for i in range(minutes):
        v = throttled()
        uv = 1 if (v & 0x1) else 0
        uv_streak = uv_streak + 1 if uv else 0
        f = clock_mhz()
        t = sh("vcgencmd measure_temp").replace("temp=", "").replace("'C", "")
        volt = ""
        if volt_fn:
            try:
                d = volt_fn()
                volt = "%.2f" % d["volt"] if d else ""
            except Exception:
                pass
        up = sh("awk '{print int($1)}' /proc/uptime")
        try:
            with open(LOG, "a") as fp:
                fp.write("%s,%s,0x%x,%d,%d,%s,%s\n" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), up, v, uv, f, t, volt))
        except Exception:
            pass
        if uv_streak >= 3:
            try:
                with open(LOG, "a") as fp:
                    fp.write("%s,EVENT,连续3次欠压，电池已到临界，建议立即充电/接电源\n"
                             % time.strftime("%Y-%m-%d %H:%M:%S"))
            except Exception:
                pass
            break
        time.sleep(60)


if __name__ == "__main__":
    main()
