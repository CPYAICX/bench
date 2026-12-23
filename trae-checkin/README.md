# Trae CN 每日自动签到（GUI 鼠标模拟 · Windows）

思路很简单：**定时把 Trae 窗口拉到前台 → 用模板图找到签到按钮 → 模拟鼠标点一下 → 把鼠标放回原位**。
电脑不关机、不注销即可长期无人值守。只操作自己账号，不做任何批量行为。

## 目录结构

```
trae-checkin/
├── trae_gui_checkin.py    # 主脚本：窗口激活 + 模板定位点击 + 鼠标恢复
├── capture_template.py    # 一次性截取按钮模板图（拖拽框选）
├── config.json            # 点击步骤 / 置信度 / 等待时间配置
├── register_task.bat      # 一键注册 Windows 计划任务
├── templates/             # 模板图（capture_template.py 生成）
└── logs/                  # 失败时的排查截图
```

## 使用步骤（只需配置一次）

### 1. 装依赖

```bat
cd /d %~dp0        REM 进入本目录
pip install -r requirements.txt
```

### 2. 截取两张模板图

先把 Trae 打开并点进活动页（能看到签到按钮），然后：

```bat
python capture_template.py
```

- 按回车 → 屏幕蒙上半透明膜 → **拖框选中「签到入口图标」** → 输入名字 `entry`
- 再运行一次 → **拖框选中「签到按钮」** → 输入名字 `checkin`

> 模板图尽量框得紧凑（只框按钮本身，别带周围背景），匹配更准。
> 截完不要改系统显示缩放比例；若改了，重新截一遍。

### 3. 手动试跑一次

```bat
python trae_gui_checkin.py
```

会看到：记录鼠标原位 → Trae 窗口被激活 → 自动点击入口和按钮 → 鼠标回到原位。
没点中时看 `logs/` 里的失败截图，对照调整（换模板 / 调低 `match_confidence` / 填 `fallback_xy` 坐标）。

### 4. 注册每天定时执行

双击 `register_task.bat`（默认每天 09:30，改文件里的 `TASK_TIME` 可换时间），或者手动：

```bat
schtasks /Create /F /TN TraeAutoCheckin /SC DAILY /ST 09:30 ^
  /TR "\"C:\Python312\python.exe\" \"C:\path\to\trae_gui_checkin.py\""
```

- 任务默认**只在登录时运行**——保持电脑开机且已登录即可，请勿注销。
- 立即手动触发一次：`schtasks /Run /TN TraeAutoCheckin`
- 删除任务：`schtasks /Delete /TN TraeAutoCheckin /F`

## 配置说明（config.json）

| 字段 | 说明 |
|---|---|
| `window_title_keyword` | 找窗口用的标题关键字，默认 `Trae` |
| `trae_exe` | Trae 可执行文件完整路径；客户端已在运行则留空即可 |
| `match_confidence` | 模板匹配置信度，0~1，点不准就调低（0.7），误点就调高 |
| `steps` | 点击步骤序列，每步：`name`（说明）、`template`（模板图）、`fallback_xy`（模板失灵时的备用坐标）、`wait_after`（点完等几秒） |
| `launch_wait_seconds` | 冷启动 Trae 最长等待窗口出现的秒数 |

界面若需要多步（如先切到某个 tab 再点按钮），在 `steps` 里按顺序多加几项即可。

## 常见问题

- **点击位置偏移** → 几乎都是 DPI 缩放问题：脚本已自动 `SetProcessDPIAware`，但模板图必须和当前缩放比例下重新截取。
- **找不到模板** → 看 `logs/fail-*.png`：按钮是否被遮挡/换了样式；模板太旧就重新截。
- **窗口激活失败** → 前台是否开着全屏游戏/视频，避开那个时间段定时，或改签到时间。
- **执行时鼠标会动** → 会的，这就是模拟点击的原理；流程几秒完成，结束后自动回到原位。定时时间选你不用电脑的时段体验最佳。
