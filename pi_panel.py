#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pi_panel.py —— 树莓派手机状态 + 控制面板（纯标准库）

服务端口 8090。负责设备状态、DMR 时隙呼号、Nextion 屏控制与供电监测。

启动:
    python3 ~/pi_panel.py 8090

接口:
    GET  /                     手机页面
    GET  /api/status           状态 JSON
    POST /api/control?action=X&token=Y   X: screen_off|screen_on|screen_dim|screen_repair|power_scan|restart_dash|reboot
"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

def _cfg_file(path):
    """读 KEY=VALUE 形式的配置文件，读不到就返回空字典。"""
    d = {}
    try:
        with open(path, "r", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return d


_CFG = _cfg_file(os.path.join(os.path.expanduser("~"), ".pi_config.env"))


def cfg(key, default=""):
    """取值优先级：环境变量 > ~/.pi_config.env > 默认值。"""
    return os.environ.get(key) or _CFG.get(key) or default


TOKEN = cfg("PANEL_TOKEN")
HOME = os.path.expanduser("~")
SELF = os.path.join(HOME, "pi_panel.py")
SERIAL = "/dev/serial0"
VPORT = "/dev/ttyNextionDriver"   # NextionDriver 虚拟口：命令必须走这里才会被转发到屏
SCREEN_STATE = os.path.join(HOME, ".pi_panel_screen")
DIM_FILE = os.path.join(HOME, ".pi_panel_dim")
LOG_DIR = "/var/log/pi-star"


def nx(cmd):
    """向 Nextion 发指令（3 个 0xFF 结尾）。

    只走 /dev/ttyNextionDriver（NextionDriver 虚拟口）。
    注意：不要去写 /dev/serial0 —— 该口被 MMDVMHost 占着，pi-star 有 dialout 权限、
    open 会"成功"，但裸字节会被调制板丢弃不传给屏，结果变成"返回 True 却没反应"。
    """
    data = cmd.encode() + b"\xff\xff\xff"
    try:
        with open(VPORT, "wb", buffering=0) as f:
            f.write(data)
        return True
    except Exception:
        pass
    # 面板以 pi-star 运行，虚拟口属 root，权限不足时用免密 sudo tee
    try:
        with open("/tmp/nx.tmp", "wb") as f:
            f.write(data)
        r = sh("sudo -n tee %s < /tmp/nx.tmp > /dev/null && echo OK" % VPORT)
        return "OK" in r
    except Exception:
        return False


def dim_state():
    """当前背光值（0-100）。文件不存在时回 50。"""
    try:
        v = int(open(DIM_FILE).read().strip())
        return max(0, min(100, v))
    except Exception:
        return 50


def dim_set(v):
    """设置背光 0-100：同时把 0 视为关屏、>0 视为亮屏，并写状态文件。"""
    try:
        v = max(0, min(100, int(v)))
    except Exception:
        return {"ok": False, "msg": "亮度值无效"}
    ok = nx("sleep=0")
    ok &= nx("dim=%d" % v)
    try:
        open(DIM_FILE, "w").write(str(v))
        open(SCREEN_STATE, "w").write("1" if v > 0 else "0")
    except Exception:
        pass
    return {"ok": ok, "msg": "背光已设为 %d" % v if ok else "串口写入失败"}


def screen_set(on):
    """on=True 亮屏，False 关屏。不用 sleep 关屏（会被时钟帧唤醒），只压 dim。"""
    ok = True
    if on:
        ok &= nx("sleep=0")
        ok &= nx("dim=%d" % (dim_state() or 50))
        try:
            open(SCREEN_STATE, "w").write("1")
        except Exception:
            pass
    else:
        # 关键：不能用 sleep=1。MMDVMHost 开着 DisplayClock，每秒往屏推时钟帧，
        # Nextion 一收到串口数据就退出睡眠、背光又亮回来（实测“灭几秒又亮”）。
        # 改为保持唤醒 + 把背光 dim 压到 0，由守护线程每 5 秒补发一次。
        ok &= nx("sleep=0")
        ok &= nx("dim=0")
        try:
            open(SCREEN_STATE, "w").write("0")
        except Exception:
            pass
    return ok


def screen_state():
    """优先用自己记的状态；没有记录时才回落到配置文件亮度"""
    try:
        v = open(SCREEN_STATE).read().strip()
        if v in ("0", "1"):
            return v == "1"
    except Exception:
        pass
    return nextion_vals()[0] not in ("", "0")


def screen_keeper():
    """背光守护：每 5 秒补发一次当前 dim 值（<100 时才补）。
    原因：MMDVMHost 每秒推时钟帧，会被屏当成新数据；单发一次压不稳。"""
    while True:
        try:
            v = dim_state()
            if v < 100:
                nx("dim=%d" % v)
        except Exception:
            pass
        time.sleep(5)


def sh(cmd, t=10):
    try:
        r = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True, timeout=t)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def nextion_vals():
    """读取 /etc/mmdvmhost [Nextion] 段的 Brightness / IdleBrightness"""
    br, idle = "", ""
    try:
        with open("/etc/mmdvmhost", "r", errors="replace") as f:
            insec = False
            for line in f:
                s = line.strip()
                if s.startswith("["):
                    insec = (s == "[Nextion]")
                    continue
                if not insec:
                    continue
                if s.startswith("Brightness="):
                    br = s.split("=", 1)[1].strip()
                elif s.startswith("IdleBrightness="):
                    idle = s.split("=", 1)[1].strip()
    except Exception:
        pass
    return br, idle


def set_brightness(br, idle):
    """改 /etc/mmdvmhost 的 [Nextion] 亮度并重启 MMDVMHost（sudo 免密）"""
    try:
        with open("/etc/mmdvmhost", "r", errors="replace") as f:
            lines = f.readlines()
    except Exception as e:
        return False, "读配置失败: %s" % e
    out, insec = [], False
    for line in lines:
        s = line.strip()
        if s.startswith("["):
            insec = (s == "[Nextion]")
            out.append(line)
            continue
        if insec and s.startswith("Brightness="):
            out.append("Brightness=%d\n" % br)
        elif insec and s.startswith("IdleBrightness="):
            out.append("IdleBrightness=%d\n" % idle)
        else:
            out.append(line)
    try:
        with open("/tmp/mmdvmhost.new", "w") as f:
            f.writelines(out)
    except Exception as e:
        return False, "写临时文件失败: %s" % e
    r1 = sh("sudo -n cp /tmp/mmdvmhost.new /etc/mmdvmhost && echo COPIED")
    if "COPIED" not in r1:
        return False, "写入配置失败（sudo 权限？）"
    sh("sudo -n systemctl restart mmdvmhost")
    time.sleep(3)
    active = sh("systemctl is-active mmdvmhost")
    return active == "active", "MMDVMHost: " + (active or "unknown")


# ---------------- INA219 / INA226 电压电流读取（I2C，纯 ioctl，无需 smbus 库） ----------------
I2C_BUS = "/dev/i2c-1"
I2C_SLAVE = 0x0703
SHUNT_FILE = os.path.join(HOME, ".pi_dash_shunt")
_ina = {"cache": None, "ts": 0.0, "addr": None}


def _i2c_read_word(addr, reg):
    import fcntl
    fd = os.open(I2C_BUS, os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE, addr)
        os.write(fd, bytes([reg]))
        b = os.read(fd, 2)
    finally:
        os.close(fd)
    if len(b) != 2:
        return None
    return (b[0] << 8) | b[1]


def shunt_ohm():
    """分流电阻值（欧）。INA226 模块常见 0.002Ω，INA219 模块常见 0.1Ω；可用文件覆盖。"""
    try:
        return float(open(SHUNT_FILE).read().strip())
    except Exception:
        return None


def read_ina():
    """读 INA226（I2C）：{'chip','volt','curr','pwr'}；curr/pwr 在没配分流值时是 None。
    1.5 秒缓存。未接器件返回 None。"""
    now = time.time()
    if _ina["cache"] is not None and now - _ina["ts"] < 1.5:
        return _ina["cache"]
    out = None
    if os.path.exists(I2C_BUS):
        for addr in (0x40, 0x41, 0x44, 0x45, 0x42, 0x43):
            try:
                raw = _i2c_read_word(addr, 0x02)   # bus voltage，LSB=1.25mV
            except Exception:
                continue
            if raw is None:
                continue
            volt = raw * 0.00125
            if not (3.0 <= volt <= 6.5):           # 不在 5V 区间就不是我们要的量
                continue
            curr = pwr = None
            r = shunt_ohm()
            if r:
                try:
                    s = _i2c_read_word(addr, 0x01) or 0   # shunt，LSB=2.5µV
                    if s >= 0x8000:
                        s -= 65536
                    curr = abs(s) * 2.5e-6 / r
                    pwr = volt * curr
                except Exception:
                    pass
            out = {"chip": "INA226@0x%02x" % addr, "volt": volt, "curr": curr, "pwr": pwr}
            break
    _ina["cache"] = out
    _ina["ts"] = now
    return out


def volt_note():
    d = read_ina()
    if not d:
        return "未接电压计（I2C-1 上没有 INA226）"
    s = "%.2f V" % d["volt"]
    if d["curr"] is not None:
        s += " · %.0f mA · %.1f W" % (d["curr"] * 1000, d["pwr"])
    return s + " · " + d["chip"]


def power_note():
    """树莓派供电健康（vcgencmd get_throttled）：没有电池，只能看欠压/降频"""
    v = sh("vcgencmd get_throttled 2>/dev/null | cut -d= -f2")
    if not v:
        return ""
    try:
        n = int(v, 16)
    except Exception:
        return v
    f = []
    if n & 0x1: f.append("当前欠压")
    if n & 0x2: f.append("ARM已降频")
    if n & 0x4: f.append("当前限流")
    if n & 0x8: f.append("过热")
    if n & 0x10000: f.append("曾欠压")
    if n & 0x20000: f.append("曾降频")
    if n & 0x40000: f.append("曾限流")
    if n & 0x80000: f.append("曾过热")
    return ("正常" if not f else " ".join(f)) + " " + v


def slot_last():
    """从 MMDVMHost 日志末尾解析两个 DMR 时隙最后一个呼号。
    日志行形如：DMR Slot 2, received network voice header from BH3PD to TG 46001
    时间戳是 UTC，这里换算成本地（+8h）显示。
    """
    import glob
    import re
    import datetime
    res = {}
    try:
        files = sorted(glob.glob(os.path.join(LOG_DIR, "MMDVM-*.log")))
        if not files:
            return res
        with open(files[-1], "r", errors="replace") as f:
            lines = f.readlines()[-800:]
    except Exception:
        return res
    for ln in lines:
        m = re.search(r"DMR Slot (\d), (.*)", ln)
        if not m:
            continue
        slot, rest = m.group(1), m.group(2)
        if "voice header" in rest or "late entry" in rest:
            state = "tx"
        elif "end of voice transmission" in rest:
            state = "idle"
        else:
            continue
        g = re.search(r"from ([A-Za-z0-9/]+) to (?:TG ?)?(\d+)", rest)
        if not g:
            continue
        call, tg = g.group(1), g.group(2)
        t = ""
        hms = re.search(r"(\d{2}):(\d{2}):(\d{2})\.", ln)
        if hms:
            try:
                dt = datetime.datetime(2000, 1, 1, int(hms.group(1)), int(hms.group(2)), int(hms.group(3)))
                dt += datetime.timedelta(hours=8)
                t = dt.strftime("%H:%M:%S")
                # 日志里没跟到“结束”行时，超过 2 分钟就不再算发射中
                now = datetime.datetime(2000, 1, 1, time.localtime().tm_hour,
                                        time.localtime().tm_min, time.localtime().tm_sec)
                if (now - dt).total_seconds() > 120:
                    state = "idle"
            except Exception:
                t = ""
        res[slot] = {"call": call, "tg": tg, "time": t, "state": state}
    return res


def status():
    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "local": time.strftime("%m-%d %H:%M:%S"),
        "host": sh("hostname"),
        "uptime": sh("uptime -p").replace("up ", ""),
        "load": sh("cut -d' ' -f1-3 /proc/loadavg"),
        "temp": sh("vcgencmd measure_temp 2>/dev/null | tr -d \"temp='C\\n\""),
        "disk": sh("df -h / | tail -1 | awk '{print $4\" 可用\"}'"),
        "mem": sh("free -m | sed -n 2p | awk '{print $3\"/\"$2\" MB\"}'"),
        "ip": sh("ip -4 addr show | grep -oP '(?<=inet )192\\.168[0-9.]*' | head -1"),
        "bright": "%s/%s" % nextion_vals(),
        "dim": dim_state(),
        "screen_on": screen_state(),
        "power": power_note(),
        "volt": volt_note(),
        "freq": sh("vcgencmd measure_clock arm 2>/dev/null | cut -d= -f2"),
        "slots": slot_last(),
    }


def control(action, value=None):
    if action == "restart_dash":
        sh('(sleep 1; pkill -f "python3 .*pi_panel.py"; sleep 2; cd %s && setsid nohup python3 %s 8090 > %s/pi_panel.out 2>&1 < /dev/null &) > /dev/null 2>&1 &'
           % (HOME, SELF, HOME))
        return {"ok": True, "msg": "面板将在 3 秒后重启"}
    if action == "screen_off":
        ok = screen_set(False)
        return {"ok": ok, "msg": "已发 dim=0，之后每 5 秒补发一次（压住时钟帧唤醒）" if ok else "串口写入失败，检查 /dev/ttyNextionDriver 权限"}
    if action == "screen_dim":
        return dim_set(value)
    if action == "power_scan":
        out = sh("sudo -n i2cdetect -y 1 2>&1 | sed -n '2,9p'")
        d = read_ina()
        _ina["cache"] = None
        d = read_ina()
        return {"ok": bool(d), "msg": ("找到 " + volt_note()) if d else ("I2C 总线上没找到 INA226。扫描结果：\n" + (out or "（无）"))}
    if action == "screen_on":
        ok = screen_set(True)
        return {"ok": ok, "msg": "已恢复亮度：sleep=0 + dim=50" if ok else "串口写入失败，检查 /dev/ttyNextionDriver 权限"}
    if action == "screen_repair":
        # MMDVMHost 的透传接收线程失效时，命令到它那里就断了，重启这对服务可恢复
        sh("sudo -n systemctl restart nextiondriver", 30)
        time.sleep(3)
        sh("sudo -n systemctl restart mmdvmhost", 30)
        time.sleep(3)
        ok = screen_set(screen_state())
        return {"ok": ok, "msg": "已重启 nextiondriver + mmdvmhost 恢复链路，并按当前状态重发一次" if ok else "已重启服务，但串口写入仍失败"}
    if action == "reboot":
        r = sh("sudo -n reboot")
        return {"ok": not r, "msg": "树莓派正在重启，约 40 秒后回来" if not r else ("重启命令返回：" + r)}
    return {"ok": False, "msg": "未知动作"}


PAGE = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0e1116">
<title>树莓派面板</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html{-webkit-text-size-adjust:100%}
body{margin:0;padding:8px 10px calc(8px + env(safe-area-inset-bottom));background:#0e1116;color:#e7ecf3;
font:13px/1.45 -apple-system,"PingFang SC","Noto Sans SC",sans-serif;-webkit-text-size-adjust:100%}
h1{font-size:14.5px;margin:0 0 2px;font-weight:600;display:flex;justify-content:space-between;align-items:baseline;gap:8px}
h1 .cs{font-size:11px;font-weight:600;color:#3ddc84;letter-spacing:1px;font-family:ui-monospace,Menlo,Consolas,monospace}
.hint{font-size:10px;color:#4a5766;text-align:center;margin:7px 0 0;letter-spacing:.4px}
.sub{font-size:11px;color:#7b8794;margin-bottom:8px}
.card{background:#171c24;border:1px solid #222a35;border-radius:12px;padding:8px 10px;margin-bottom:7px}
.row{display:flex;justify-content:space-between;gap:8px;padding:2px 0;font-size:12px}
.k{color:#8a95a5;flex:0 0 auto}
.v{text-align:right;word-break:break-all;font-variant-numeric:tabular-nums}
.ok{color:#3ddc84}.bad{color:#ff5c5c}.warn{color:#ffb020}
.pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
.p-cap{background:#3a2a05;color:#ffb020}.p-rl{background:#3a1010;color:#ff5c5c}
.p-ok{background:#0e2f1c;color:#3ddc84}.p-un{background:#242b36;color:#9aa6b6}
pre{background:#0b0e13;border:1px solid #1e2530;border-radius:9px;padding:6px;margin:6px 0 0;
font-size:10.5px;line-height:1.4;color:#9fb0c5;overflow-x:auto;white-space:pre-wrap;word-break:break-all}
button{width:100%;padding:9px 6px;border-radius:10px;border:1px solid #2a3442;background:#1d2532;
color:#e7ecf3;font-size:13px;font-weight:600;line-height:1.2}
button:active{background:#26303f}
button.danger{border-color:#5a2020;background:#2a1414;color:#ff8a8a}
button.primary{border-color:#1f6b43;background:#12301f;color:#5be89b}
.g2{display:grid;grid-template-columns:1fr 1fr;gap:6px}
a.btn{display:flex;align-items:center;justify-content:center;text-decoration:none}
a.btn.primary{border-color:#1f6b43;background:#12301f;color:#5be89b}
.g3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px}
.lbl{font-size:11px;color:#8a95a5;margin:0 0 5px}
.msg{margin-top:6px;font-size:11.5px;color:#8a95a5;min-height:15px}
.msg.err{color:#ff5c5c}.msg.good{color:#3ddc84}
.slider{width:100%;height:26px;margin:4px 0 0;accent-color:#4ade80}
.grid2{display:grid;grid-template-columns:1fr 1fr;column-gap:14px}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.pane{background:#0b0e13;border:1px solid #1e2530;border-radius:10px;padding:7px 5px;text-align:center;
display:flex;flex-direction:column;justify-content:center;min-height:76px;overflow:hidden}
.pane .sl{font-size:10.5px;color:#8a95a5;letter-spacing:.5px}
.pane .call{font-size:clamp(17px,7.2vw,27px);font-weight:700;line-height:1.12;margin:2px 0;
letter-spacing:.5px;font-variant-numeric:tabular-nums;word-break:break-all}
.pane .meta{font-size:10.5px;color:#7b8794}
.pane.tx{background:#0c1f16;border-color:#1f6b43}
.pane.tx .call{color:#5be89b}
.pane.tx .sl{color:#3ddc84}
.card.tight{padding:7px 10px;margin-bottom:7px}
.row.t{padding:1.5px 0;font-size:11.5px;line-height:1.35}
.pill.sm{padding:2px 7px;font-size:10.5px}
.last1{font-size:10.5px;color:#7b8794;padding-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
</style></head><body>
<h1><span>树莓派面板</span><span class="cs">DE BH2VLF</span></h1>
<div class="sub" id="sub">连接中…</div>

<div class="card">
  <div class="lbl">Nextion 屏 · 背光 <span id="dimtxt">–</span></div>
  <input id="dimr" class="slider" type="range" min="0" max="100" step="1" value="50"
    oninput="document.getElementById('dimtxt').textContent=this.value;dimTouch()"
    onchange="setDim(this.value)">
</div>

<div class="card">
  <div class="lbl">DMR 时隙 · 最后呼号</div>
  <div class="duo">
    <div class="pane" id="p1"><div class="sl">TS1</div><div class="call" id="c1">–</div><div class="meta" id="m1">–</div></div>
    <div class="pane" id="p2"><div class="sl">TS2</div><div class="call" id="c2">–</div><div class="meta" id="m2">–</div></div>
  </div>
</div>

<div class="card">
  <div class="lbl">系统状态</div>
  <div class="grid2">
    <div class="row"><span class="k">温度</span><span class="v" id="temp">–</span></div>
    <div class="row"><span class="k">供电</span><span class="v" id="power">–</span></div>
    <div class="row"><span class="k">负载</span><span class="v" id="load">–</span></div>
    <div class="row"><span class="k">5V 实测</span><span class="v" id="volt">–</span></div>
    <div class="row"><span class="k">内存</span><span class="v" id="mem">–</span></div>
    <div class="row"><span class="k">ARM 频率</span><span class="v" id="freq">–</span></div>
    <div class="row"><span class="k">磁盘</span><span class="v" id="disk">–</span></div>
    <div class="row"><span class="k">屏背光</span><span class="v" id="screen">–</span></div>
    <div class="row"><span class="k">内网 IP</span><span class="v" id="ip">–</span></div>
  </div>
  <div class="msg" id="msg"></div>
</div>

<div class="card" id="resc" style="display:none">
  <div class="lbl">实例信息</div>
  <pre id="resctext"></pre>
</div>

<div class="g2">
  <button onclick="act('restart_dash')">重启面板</button>
  <button class="danger" onclick="rebootPi()">重启树莓派</button>
</div>
<div class="hint" id="lhint">BH2VLF</div>
<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '__TOKEN__';
(function(){
  var el = document.getElementById('lhint');
  if(!el) return;
  var ua = navigator.userAgent || '';
  var inApp = /PiDashApp/.test(ua) || /\bwv\b/.test(ua);
  el.textContent = inApp ? '长按屏幕 · 改地址 / 重新搜索' : '长按改地址仅在 PiDash App 内生效';
})();
function txt(id,v,cls){const e=document.getElementById(id);e.textContent=v;if(cls)e.className=cls;}
function msg(t,cls){var e=document.getElementById('msg');e.textContent=t;e.className='msg '+(cls||'');}
function slotTxt(k,d){
  var s=((d.slots||{})[k])||null;
  var pane=document.getElementById('p'+k), callEl=document.getElementById('c'+k), metaEl=document.getElementById('m'+k);
  if(!s){callEl.textContent='无';metaEl.textContent='—';pane.className='pane';return;}
  callEl.textContent=s.call;
  metaEl.textContent=(s.tg?'TG'+s.tg:'')+(s.time?(s.tg?' · ':'')+s.time:'');
  pane.className='pane'+(s.state==='tx'?' tx':'');
}
async function load(){
  try{
    var r=await fetch('/api/status',{cache:'no-store'});var d=await r.json();
    document.getElementById('sub').textContent=d.host+' · '+d.local+' · 开机 '+d.uptime;
    slotTxt('1',d); slotTxt('2',d);
    txt('temp', d.temp?d.temp+' °C':'–','v'); txt('load', d.load,'v');
    txt('mem', d.mem,'v'); txt('disk', d.disk,'v'); txt('ip', d.ip||'–','v');
    txt('screen', (d.screen_on?'亮 · ':'已关 · ')+(d.bright||''),'v '+(d.screen_on?'':'warn'));
    if(!dimBusy&&d.dim!==undefined){
      document.getElementById('dimr').value=d.dim;
      document.getElementById('dimtxt').textContent=d.dim;
    }
    txt('power', d.power||'–','v '+((d.power||'').indexOf('正常')===0?'ok':'warn'));
    txt('volt', d.volt||'–','v '+((d.volt||'').indexOf('未接')===0?'warn':'ok'));
    var fq=parseInt(d.freq||'0',10); txt('freq', fq?Math.round(fq/1e6)+' MHz':'–','v '+(fq&&fq>=1200000?'ok':'warn'));
    var rc=document.getElementById('resc');
    if(d.result){rc.style.display='block';document.getElementById('resctext').textContent=d.result;}
    else{rc.style.display='none';}
  }catch(e){msg('连接失败：'+e,'err');}
}
var dimBusy=false, dimTimer=null;
function dimTouch(){dimBusy=true;clearTimeout(dimTimer);}
async function setDim(v){
  dimBusy=true;
  msg('背光 '+v+' …');
  try{
    var r=await fetch('/api/control?action=screen_dim&value='+encodeURIComponent(v)+'&token='+encodeURIComponent(TOKEN),{method:'POST'});
    var d=await r.json();
    msg(d.msg||(d.ok?'完成':'失败'), d.ok?'good':'err');
  }catch(e){msg('请求失败：'+e,'err');}
  clearTimeout(dimTimer);
  dimTimer=setTimeout(function(){dimBusy=false;load();},1200);
}
async function act(a){
  msg('执行中…');
  try{
    var r=await fetch('/api/control?action='+a+'&token='+encodeURIComponent(TOKEN),{method:'POST'});
    var d=await r.json();
    msg(d.msg||(d.ok?'完成':'失败'), d.ok?'good':'err');
    setTimeout(load,1200);
  }catch(e){msg('请求失败：'+e,'err');}
}
function rebootPi(){
  if(!confirm('确认重启树莓派？约 40 秒内面板会断开。')) return;
  if(!confirm('再确认一次：重启会中断当前 DMR 中继。')) return;
  act('reboot');
}
load();setInterval(load,10000);
</script></body></html>
"""




class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self._send(200, PAGE.replace("__TOKEN__", TOKEN), "text/html; charset=utf-8")
        elif u.path == "/api/status":
            self._send(200, json.dumps(status(), ensure_ascii=False))
        elif u.path == "/health":
            self._send(200, json.dumps({"ok": True}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path != "/api/control":
            self._send(404, json.dumps({"error": "not found"}))
            return
        if (q.get("token") or [""])[0] != TOKEN:
            self._send(403, json.dumps({"ok": False, "msg": "token 不对"}, ensure_ascii=False))
            return
        action = (q.get("action") or [""])[0]
        value = (q.get("value") or [""])[0]
        self._send(200, json.dumps(control(action, value), ensure_ascii=False))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    print("pi_panel on 0.0.0.0:%d" % port, flush=True)
    threading.Thread(target=screen_keeper, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
