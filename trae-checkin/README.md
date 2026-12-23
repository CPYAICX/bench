# Trae CN 每日自动签到（GUI 鼠标模拟 · Windows）

流程：**弹窗询问 → 启动 Trae CN → 窗口最大化 → 回放你录制的签到点击 → 关闭本次新开的窗口 → 鼠标指针复原**。

- 弹窗规则：点「确认」立即执行；点「延迟10分钟」稍后再问；**15 秒无操作自动确认执行**。
- 点击内容来自你**手动录制的一次签到**（record_checkin.py），不是写死的坐标。

## 使用步骤（配置一次）

### 1. 装依赖

```bat
cd /d %~dp0
pip install -r requirements.txt
```

### 2. 录制一次签到

打开 Trae CN（脚本会自动把它最大化），然后运行：

```bat
python record_checkin.py
```

按回车开始 → 手动照常完成一次签到（你的每次左键点击都会被记录）→ 按 `Esc` 结束。
生成 `checkin_script.json`。录制期间不要移动 Trae 窗口、不要点其他程序。

### 3. 手动验证回放

```bat
python trae_gui_checkin.py --no-prompt
```

预期：Trae 被激活并最大化 → 逐步回放点击 → 若窗口是脚本新开的会被关闭 → 鼠标回到原位。
点错位置时看 `logs/fail-*.png`，或重新录制。

### 4. 注册每天定时执行

右键 `register_task.bat` 以**管理员身份运行**（默认每天 09:30，改 bat 里 `TASK_TIME` 可换时间）：

- 手动触发一次：`schtasks /Run /TN TraeAutoCheckin`
- 删除任务：`schtasks /Delete /TN TraeAutoCheckin /F`
- 任务默认**只在登录时运行**，保持电脑开机且已登录，请勿注销。

## 配置说明（config.json）

| 字段 | 说明 |
|---|---|
| `window_title_keyword` | 找窗口用的标题关键字，默认 `Trae` |
| `trae_exe` | Trae 可执行文件完整路径；客户端已在运行则留空即可 |
| `popup_countdown_seconds` | 弹窗无操作自动确认的秒数，默认 15 |
| `delay_minutes` | 点「延迟」后多少分钟再次询问，默认 10 |
| `popup_max_delays` | 最多允许延迟几次（超过直接执行），默认 6 |
| `checkin_script` | 录制脚本文件名，默认 `checkin_script.json` |
| `max_step_delay_seconds` | 回放时单步最大间隔秒数（录制中发呆会被截断） |
| `close_window_after` | 执行完是否关闭本次新开的 Trae 窗口 |

## 常见问题

- **回放点错位置** → 界面改版或分辨率/缩放变了：重新录制一遍即可。
- **窗口激活失败** → 前台有全屏窗口；换定时时段，脚本已内置 Alt 激活技巧重试 3 次。
- **执行时鼠标会动** → 模拟点击的原理如此；全流程约一分钟内完成，结束自动复原。
- **弹窗没出现** → 计划任务需"只在用户登录时运行"；确认没注销、没切到其他用户。
