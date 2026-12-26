# PiDash

树莓派（Pi-Star / WPSD）上的手机端状态与控制面板。纯 Python 标准库实现，零第三方依赖，一个进程、一个端口。

- **端口 8090** — 设备状态、DMR 双时隙呼号、Nextion 屏亮度与开关、供电与温度监测

## 为什么做成这样

手机竖屏看一圈状态、横屏看两路呼号，是这个面板的全部用途。所以：

- **没有前端框架、没有构建步骤** — 页面是内嵌的三段 HTML 字符串，改完刷新即生效
- **没有数据库** — 状态全部现读现算，进程重启不丢任何东西
- **单文件** — 拷一个 `.py` 加一个 systemd 单元就能跑

## 特性

- **双时隙大字号呼号** — 左右两屏分别显示 DMR 两个时隙当前呼叫，横屏一屏看得清
- **背光调节** — 0–100 滑块，命令走 NextionDriver 的虚拟口；直写串口会被 MMDVMHost 覆盖，这条路绕开它
- **屏幕开关与自愈** — 关屏后按周期补发指令，防止被 DisplayClock 的时钟帧唤醒
- **供电与温度** — 读取 INA226 分流电阻与 `vcgencmd`，带掉电记录
- **零依赖** — 只用 `http.server`，`python3 pi_panel.py` 直接跑

## 安装

```bash
# 1. 取代码
git clone https://github.com/BH2VLF/PiDash.git ~/PiDash
cd ~/PiDash

# 2. 配置口令（不进仓库）
cp .pi_config.env.example ~/.pi_config.env
chmod 600 ~/.pi_config.env
$EDITOR ~/.pi_config.env      # 把 PANEL_TOKEN 改成你自己的口令

# 3. 装服务（systemd 里用 %h 指家目录，换用户名不用改文件）
sudo cp systemd/pi-panel.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pi-panel

# 4. 打开
#   http://<树莓派IP>:8090/?token=你的PANEL_TOKEN
```

## 配置

只有一个配置项，写在 `~/.pi_config.env`（同名环境变量优先）：

| 键 | 用途 |
|---|---|
| `PANEL_TOKEN` | 控制接口口令 |

读取顺序：**环境变量 → `~/.pi_config.env` → 空**。为空时页面照常显示，但所有 `/api/control` 请求返回 403。

口令会渲染进页面（前端发请求要用），所以它防的是误点，**不是安全边界**。别把端口直接暴露到公网。

## 接口

```
GET  /                              手机页面
GET  /api/status                    状态 JSON
GET  /health                        健康检查
POST /api/control?action=X&token=Y
```

`action` 取值：`screen_off` `screen_on` `screen_dim` `screen_repair` `power_scan` `restart_dash` `reboot`

## 配套脚本

两个独立的小脚本，不属于面板进程，建议挂 cron：

| 脚本 | 作用 |
|---|---|
| `battery_watch.py` | 采样电池电压/电流，落盘供面板读取 |
| `power_check.py` | 掉电检测与记录 |

## 硬件相关

以下路径按 Pi-Star / WPSD 默认布局写，换系统要自己改：

- `/dev/ttyNextionDriver` — Nextion 屏虚拟口，命令必须走这里才会被 NextionDriver 转发到屏
- `/dev/serial0` — 串口
- `/var/log/pi-star` — MMDVMHost 日志目录，呼号从里面解析

## 许可

MIT
